# Source Index: `src/mhc_rankings`

Map of the package so the structure is clear without reading every file. Line numbers are the line where each
definition starts (for decorated items, the `def`/`class` line) and drift as files change. Refresh them with the
command at the bottom. Maintenance rules are in [.github/copilot-instructions.md](../.github/copilot-instructions.md).

- Package: `mhc_rankings` (src layout, Python >= 3.14, built with `uv_build`).
- Dependencies: jinja2, markdown-it-py, mdit-py-plugins, numpy, pandas, plotly. Tests use pytest.
- Purpose: scrape MHC hockey results from GameSheet, rank teams with the Colley matrix method, and write HTML/TSV reports.

## Entry points (`pyproject.toml` `[project.scripts]`)

| Command | Target | Purpose |
| --- | --- | --- |
| `mhc-rankings` | `mhc_rankings:main` -> `app.main` | Rank a games TSV and write reports |
| `mhc-weekly` | `mhc_rankings.weekly:main` | Read a `teams.toml`, scrape its configured games file, rank and write the index page |
| `mhc-playoffs` | `mhc_rankings.playoffs:main` | Read current rankings and generate a self-contained playoff page |
| `mhc-season-review` | `mhc_rankings.season_review:main` | Read a `teams.toml` and generate a standalone schedule/SOS review page |
| `mhc-scheduler` | `mhc_rankings.scheduler:main` | Generate weekly first- and second-half schedules with byes and home/away assignments |
| `mkdoc` | `mhc_rankings.mkdoc:main` | Convert a Markdown file to a styled HTML page with TOC |
| (module) | `python -m mhc_rankings.scraper SOURCE OUTPUT` | Scrape only, write a games TSV |

## Data flow

```
GameSheet URL / saved HTML
   -> scraper.load_games -> scraper.canonicalize (uses teams.Roster) -> weekly.check_games -> scraper.write_tsv
games TSV + teams.toml configuration
   -> io.load_games_data -> DataFrame
   -> rankings_math.compute_final_rankings   (engines.ColleyEngine + stats.StatsTracker -> list[TeamRecord])
   -> rankings_math.compute_weekly_ratings   (same, snapshot per game week -> dict[week label, list[TeamRecord]])
   -> rankings_math.compute_team_game_logs   (per-team game-by-game rating/rank)
    -> scraper.load_scheduled_games -> looking_ahead.compute_looking_ahead / compute_end_of_season_projections / get_upcoming_games / build_future_game_logs
   -> io.save_*_tsv                          (rankings, weekly ratings, Colley matrix)
   -> reporting.generate_html_report         (plotting.get_plotly_html + templates/report.html)
   -> reporting.generate_looking_ahead_report (templates/looking_ahead.html; next-week schedule and outlook charts)
   -> reporting.generate_end_of_season_look_ahead_report (templates/end_of_season_look_ahead.html; final projection table, four-column schedule, weekly charts and matrix; standalone, unlinked)
   -> reporting.generate_team_reports        (plotting.get_team_*_plot_html + templates/team_reports.html)
   -> season_review.generate_season_review_report (templates/season_review.html; SOS plots, Week 6 matrices, and full-season matrices ordered by post-Week 6 and current rankings; standalone, unlinked)
   -> console.print_rankings_table
   -> weekly.write_index_page                (templates/index.html)  [weekly only]

teams.toml + rankings/rankings_output.tsv
   -> playoffs.main -> templates/playoffs.html
   -> rankings/mhc_playoffs.html (team logos embedded as data URIs)

current teams.toml + previous teams.toml
   -> scheduler first-half (prior rankings, divisions, protected groups)
   -> six game weeks of first-half games, byes, and home/away TSV
current games through Week 06 + first-half TSV
   -> scheduler second-half (midseason rankings, remaining game counts)
   -> five game weeks of second-half games, byes, and home/away TSV
```

Module dependency summary (arrow = imports): `app` -> `io`, `console`, `rankings_math`, `reporting`, `teams`;
`app` -> `looking_ahead`, `scraper`; `playoffs` -> `io`, `reporting`, `teams`, `templates/playoffs.html`;
`looking_ahead` -> `rankings_math`, `scraper`, `stats`, `models`;
`season_review` -> `io`, `looking_ahead`, `models`, `rankings_math`, `reporting`, `scraper`, `teams`, `templates/season_review.html`;
`scheduler` -> `io`, `rankings_math`, `scheduler_rules`, `teams`;
`weekly` -> `app`, `io`, `scraper`, `teams`; `reporting` -> `plotting`, `rankings_math`, `models`, `teams`, `looking_ahead`, `scraper`;
`rankings_math` -> `stats`, `engines`, `models`; `stats`/`io`/`console`/`plotting` -> `models`;
`scraper` -> `teams`; `mkdoc` is standalone.

Conventions worth knowing:

- Games DataFrame columns: `Date`, `Away Team`, `Score` ("a-h"), `Home Team`, `Location`, `Game ID`, `Overtime`, `Game URL`;
  `io.load_games_data` adds `Away Score` and `Home Score`.
- A tied game is always treated as overtime for rating purposes (`rankings_math`).
- Rank order is `stats.ranking_key`: rating, then goal differential, then goals against, then name. Ranks are always
  distinct. The tie-break is deliberately not mentioned on any web page.
- When `teams.toml` exists, every roster team is ranked even with no games (rating 0.5, SOS 0.5); game team names are
  resolved to canonical roster names and an unknown name is an error.
- Weeks run Monday-Sunday and are labelled `"Week 01"`...; `"Week 00"` (`WEEK_ZERO`) is the 0.5 starting point.
- `teams.toml` lists `[[team]]` entries (`name`, `abbreviation`, `colors`, optional `url`, `aliases`, and `logo`)
  and top-level `division`, `schedule_url`, `games_url`, and `games_file`. Paths in `games_file` and `logo` are resolved
  relative to the TOML file. It is optional for `app.main`, required for `weekly.main`; the playoffs app requires local
  logos and 11 current rankings.
- `mhc-scheduler` reads current/previous `teams.toml` files, seeds current-only teams at the prior-ranking midpoint,
  writes weekly home/away TSVs, and evaluates byes, game counts, protections, and home balance.
- `TeamRecord.rank_change` = previous rank - current rank (positive = moved up).

## `__init__.py` (3 lines)

Re-exports `main` from `app` (`__all__ = ["main"]`).

## `app.py` (204 lines) - ranking CLI

| Line | Item | Description |
| --- | --- | --- |
| 38 | `main(argv=None) -> None` | CLI `--input` (games TSV, required), optional `--teams` override (defaults beside input), `--output-dir` (default `.`), `--skip-raw`. Canonicalizes games and ranks every roster team; writes raw TSVs unless skipped, all four HTML reports, and prints the table. |

## `weekly.py` (164 lines) - one-command weekly update

| Line | Item | Description |
| --- | --- | --- |
| 29 | `TEMPLATE_DIR` | Path to `templates/`. |
| 30 | `BACKUP_PREFIX` | `"~backup-"`, prefix for the games-file backup. |
| 33 | `load_recorded_games(games_file)` | Existing games keyed by Game ID; `{}` if the file is missing. |
| 41 | `_changed_games(games, recorded)` | Finds scraped games whose date, teams, score, location or overtime differs from the recorded row. |
| 53 | `check_games(games, games_file, allow_changed=False)` | Validates a scrape (no duplicate IDs, invalid scores or self-play, or missing recorded games); changed results raise `ValueError` unless explicitly allowed. Returns count of new games. |
| 85 | `back_up_games_file(games_file)` | Copies the file to `~backup-<name>`; returns path or `None`. |
| 97 | `write_index_page(output_dir, title, latest_date, game_count)` | Renders `templates/index.html` to `index.html`; returns path. |
| 106 | `main(argv=None) -> int` | CLI `teams.toml`, `--source`, `--output-dir`, `--title`. Reads its configured `games_file` and `games_url`, scrapes and validates; prompts before updating changed results. On acceptance backs up and writes the TSV, calls `app.main` with the explicit teams file, then writes the index. Returns 0 on success or 1 on error/decline. |

## `playoffs.py` (198 lines) - playoff page generation

| Line | Item | Description |
| --- | --- | --- |
| 18-21 | Constants | Template directory, current rankings filename, output filename, and 11-team bracket size. |
| 25 | `RankedTeam` | Current seed with standings, SOS, rating, report URL, and embedded logo data. |
| 42 | `RankedTeam.record` | Compact W-OTW-T-OTL-L record used in the seeds table. |
| 47 | `RankedTeam.points` | Calculates standings points: 6 per win, 4 per overtime win, 3 per tie, 2 per overtime loss, and 0 per loss. |
| 52 | `RankedTeam.points_pct` | Formats points earned over the maximum six points per game. |
| 57 | `_read_rankings(path, roster)` | Validates current rankings against the 11-team roster, including SOS, then builds each display record. |
| 132 | `_season_label(teams_file)` | Reads the `YYYY-YY` season suffix from the division directory. |
| 138 | `_render_bracket(teams_file, roster, ranked)` | Builds reseeded-round placeholders and renders `templates/playoffs.html`. |
| 171 | `main(argv=None) -> int` | CLI `teams.toml`; reads `rankings/rankings_output.tsv` and writes `rankings/mhc_playoffs.html`. |

## `season_review.py` (315 lines) - standalone season schedule review

| Line | Item | Description |
| --- | --- | --- |
| 23-32 | Constants | Template/output paths, per-season Game Week 6 order filename, and Plotly interaction settings with pan/zoom controls disabled. |
| 35 | `_sos_line_plot(records)` | Returns a Plotly line chart with teams ordered by SOS from lowest to highest. |
| 60 | `_sos_rating_scatter(records)` | Returns a Plotly scatter chart of SOS against current rating. |
| 82 | `_game_matrix_table(table_id, title, note, ordered_teams, played_games, upcoming_games, after_week_six_pairs, abbreviations)` | Builds a matrix of played and scheduled game counts, highlighting any team pairing with a game after Week 6. |
| 135 | `_read_game_week_six_order(path, team_names)` | Reads and validates the season-specific order file, requiring every roster team exactly once. |
| 158 | `generate_season_review_report(df, roster, scheduled_games, output_path, game_week_six_order)` | Generates two Plotly charts and four matrices, including full-season matrices ordered by post-Week 6 and current rankings. |
| 258 | `main(argv=None) -> int` | CLI `teams.toml` and optional `--output-dir`; loads configured games, schedule, and the adjacent order file, then writes the standalone report. |

## `scheduler.py` (1226 lines) - two-phase weekly scheduling

| Line | Item | Description |
| --- | --- | --- |
| 29 | `MATCHUP_COLUMNS` | TSV fields: half, game week, home team, and away team. |
| 33 | `Matchup` | One game-week matchup with assigned home and away teams. |
| 41 | `Matchup.key` | Direction-independent key for the pairing. |
| 47 | `_MatchingObjective` | Lexicographic objective for middle-team coverage, coverage balance, unique matchups, and close-ranked returns. |
| 56 | `_MatchingObjective.key()` | Flattens the configured objective order for score comparison. |
| 67 | `_canonicalize_games(df, roster)` | Resolves completed-game names to canonical roster names. |
| 81 | `_rank_current_teams_from_prior_season(current_roster, previous_teams_file)` | Ranks returning teams from the previous season and inserts current-only teams at the midpoint. |
| 111 | `_division_assignments(ranked_teams)` | Assigns the first five prior-ranked current teams to Upper and the rest to Lower. |
| 121 | `_round_robin_rounds(teams)` | Builds round-robin weeks with rotating byes. |
| 138 | `_orient_matchups(scheduled_pairs, home_targets)` | Uses a flow assignment to meet exact home-game targets. |
| 208 | `_balanced_first_half_orientation(...)` | Assigns two or three home games per first-half team. |
| 230 | `_week_six_cross_matchings(...)` | Finds protected-group-safe cross-division pairings for Week 6. |
| 268 | `generate_first_half_matchups(ranked_teams, protected_group_size=3)` | Schedules division round robins, Week 6 crossovers, byes, and home/away sides. |
| 304 | `_best_b_matching(...)` | Finds an exact second-half pairing set maximizing configured objectives. |
| 467 | `_schedule_second_half_pairs(...)` | Fallback weekly matching search with bye and home-balance constraints. |
| 654 | `_color_second_half_pairs(...)` | Assigns a pairing set to five weeks without repeat appearances. |
| 726 | `generate_second_half_matchups(teams, first_half, midseason_rankings, protected_group_size=3)` | Enforces weekly byes, midseason protections, 10 games, and five home games per team. |
| 830 | `read_matchups(path, teams)` | Reads and validates weekly home/away matchup TSVs. |
| 862 | `_validate_weekly_schedule(matchups, teams, expected_weeks=None)` | Checks weekly game totals, one-game limits, and distinct byes. |
| 897 | `write_matchups(path, matchups, half)` | Writes game-week and home/away assignments to a TSV. |
| 911 | `_first_half_policy_checks(matchups, ranked_teams, protected_group_size)` | Counts allowed cross-division games and prior-ranking protection violations. |
| 930 | `summarize_first_half(matchups, ranked_teams, protected_group_size)` | Reports weekly byes, crossovers, home minimums, and matchup coverage. |
| 979 | `summarize_full_schedule(...)` | Reports weekly compliance, game/home totals, opponent coverage, and close-ranked returns. |
| 1119 | `_load_current_games_through_break(teams_file, roster)` | Ranks the current season through the configured Game Week 6 cutoff. |
| 1143 | `_first_half_command(args)` | CLI workflow for first-half weekly schedule generation. |
| 1156 | `_second_half_command(args)` | CLI workflow for second-half weekly schedule generation and summary. |
| 1193 | `main(argv=None) -> int` | `first-half` and `second-half` CLI subcommands; writes weekly home/away TSVs. |

## `scheduler_rules.py` (65 lines) - scheduling policy source of truth

| Line | Item | Description |
| --- | --- | --- |
| 9 | `SchedulingRules` | Central rule values: upper division size, allowed protected-group sizes, 10-game target, per-half/season pair caps, rank-gap preference, and break week. |
| 22 | `RULES` | Default MHC scheduling policy (`5` upper teams, protected group size `3`, 10 games/team, Week 6 break). |
| 24 | `OPTIMIZATION_PRIORITIES` | Lexicographic soft-goal order shared by the solver. |
| 33 | `validate_protected_group_size(size, team_count)` | Validates the configured top/bottom group size. |
| 42 | `protected_groups(ranked_teams, size)` | Returns top and bottom groups from a rank-ordered team list. |
| 51 | `is_protected_pair(team_a, team_b, top, bottom)` | Tests the top-versus-bottom restriction. |
| 56 | `pair_key(team_a, team_b)` | Returns a stable, unordered matchup key. |
| 63 | `unique_pairs(teams)` | Returns all unordered pairs once. |

## `scraper.py` (270 lines) - GameSheet scraping

| Line | Item | Description |
| --- | --- | --- |
| 25-36 | Constants | `TSV_HEADER`, `DATE_FORMAT`, `GAME_URL`, `API_URL`, `API_PAGE_SIZE`, `USER_AGENT`, regexes (`_SEASON_RE`, `_PUSH_RE`, `_GAMES_RE`), `_REGULATION_PERIODS`, `_BLOCK_MARKERS`, `_BLOCKED_MESSAGE`. |
| 39 | `class ScrapeBlockedError(RuntimeError)` | Site served a bot challenge instead of results. |
| 44 | `class Game` (frozen dataclass) | One completed game: `date`, `away`, `away_score`, `home_score`, `home`, `location`, `game_id`, `overtime`, `game_url`. |
| 57 | `Game.as_row()` | Row of strings matching `TSV_HEADER`. |
| 64 | `class ScheduledGame` (frozen dataclass) | Scheduled game details without a result: `date`, `away`, `home`, `location`, `game_id`, optional `game_url`. |
| 63 | `_embedded_text(html)` | Joins Next.js flight-data chunks embedded in the page. |
| 75 | `_embedded_text(html)` | Joins Next.js flight-data chunks embedded in the page. |
| 80 | `_game_dicts(text)` | Game objects from every `"games":[...]` array in the payload. |
| 90 | `_overtime_marker(team)` | `"OT"` if the team has goals in non-regulation periods. |
| 95 | `_tie_marker(game)` | `"OT"` if final scores are equal. |
| 100 | `season_id_from_url(source)` | Season id from `/seasons/<id>/`, or `""`. |
| 106 | `games_from_dicts(raw, season_id="")` | Final games only, de-duplicated, oldest first, with game URLs. |
| 129 | `scheduled_games_from_dicts(raw, season_id="")` | Scheduled API records only, de-duplicated and sorted by date; adds GameSheet links when a season id is known. |
| 146 | `parse_games(html, season_id="")` | Games from saved page HTML; raises `ScrapeBlockedError` or `ValueError` (no data). |
| 162 | `_get_json(url)` | HTTP GET JSON; 403/429/503 or non-JSON -> `ScrapeBlockedError`. |
| 180 | `fetch_game_dicts(source)` | Pages through the site JSON API honoring `filter[division]` / `filter[type]` of the URL. |
| 201 | `load_games(source, season_id="")` | URL (all pages) or saved HTML file -> `list[Game]`. |
| 216 | `load_scheduled_games(source, season_id="")` | Loads scheduled games from the paginated GameSheet API; an empty source returns `[]`. |
| 225 | `canonicalize(games, roster)` | Replace team names with canonical roster names; raises `UnknownTeamError`. |
| 234 | `canonicalize_scheduled_games(games, roster)` | Replace scheduled-game team names with canonical roster names. |
| 239 | `write_tsv(games, output)` | Write games TSV with `TSV_HEADER`. |
| 248 | `main(argv=None) -> int` | CLI `source output [--teams] [--season-id]`. |

## `teams.py` (150 lines) - roster

| Line | Item | Description |
| --- | --- | --- |
| 8 | `COLOR_HEX` | Color-name -> `#rrggbb` map. |
| 22 | `class UnknownTeamError(ValueError)` | Name not in the roster. |
| 27 | `class Team` (frozen dataclass) | `name`, `abbreviation`, `url`, `colors` (hex tuple), `aliases`, and optional resolved `logo_path`. |
| 38 | `class Roster` | Teams in a division, lookup by name or alias. Attributes: `teams`, `schedule_url`, `games_url`, `division`, and optional resolved `games_file`. |
| 41 | `Roster.__init__(teams, schedule_url, games_url, division, games_file)` | Indexes names and aliases; raises `ValueError` on duplicates. |
| 67 | `Roster.__len__()` | Number of teams. |
| 71 | `Roster.find(name)` | `Team` or `None`. |
| 75 | `Roster.resolve(name)` | `Team` or raises `UnknownTeamError` listing known names. |
| 88 | `Roster.abbreviations` (property) | name/alias -> abbreviation. |
| 93 | `_color_to_hex(color, team)` | Hex or named color -> `#rrggbb`; raises `ValueError`. |
| 103 | `load_roster(path)` | Parse `teams.toml` into a `Roster`; resolves configured games/logo paths relative to it and raises `ValueError` for invalid fields. |

## `models.py` (27 lines)

| Line | Item | Description |
| --- | --- | --- |
| 4 | `class TeamRecord` (dataclass) | `team`, `rating`, `sos`, `wins`, `ot_wins`, `losses`, `ot_losses`, `t`, `gf`, `ga`, `rank`, `rank_change`, `last_game`, `last_game_url`; derived `gp`, `win_pct`, `gd`. |
| 23 | `TeamRecord.__post_init__()` | Computes `gp` (games played), `win_pct` (OTW = 0.667, OTL = 0.333, T = 0.5 of a win) and `gd`. |

## `stats.py` (81 lines)

| Line | Item | Description |
| --- | --- | --- |
| 6 | `ranking_key(rating, gd, ga, team)` | Standings sort key: rating rounded to 4 decimals (high first), then goal differential (high first), then goals against (low first), then name. Used for every ranking order. |
| 11 | `class StatsTracker` | Cumulative W/OTW/L/OTL/T/GF/GA and Last Game text per team. |
| 14 | `StatsTracker.__init__(teams, abbreviations=None)` | Zeroed stats; abbreviations used in Last Game text. |
| 20 | `StatsTracker.add_game(away, home, away_score, home_score, is_overtime=False, game_url="")` | Update both teams; Last Game reads `@ ABB W 3-1` (away) / `vs ABB L 1-3` (home), with ` (OT)` suffix. |
| 60 | `StatsTracker.build_records(ratings, sos)` | Merge stats with engine output into `TeamRecord`s ordered by `ranking_key` (rank not set). |

## `engines/`

### `engines/base.py` (29 lines)

| Line | Item | Description |
| --- | --- | --- |
| 4 | `class RankingEngine(ABC)` | Interface for ranking methods. |
| 8 | `__init__(teams)` | Abstract. |
| 13 | `add_game(away, home, away_score, home_score, is_overtime=False)` | Abstract; process one result. |
| 18 | `solve()` | Abstract; returns `(ratings, sos)` dicts. |
| 27 | `details` (abstract property) | Method-specific data for reports (the Colley matrix). |

### `engines/colley.py` (102 lines)

| Line | Item | Description |
| --- | --- | --- |
| 23 | `class ColleyEngine(RankingEngine)` | Colley matrix: solves `C r = b`; SOS = average opponent rating. |
| 26 | `__init__(teams)` | `C` starts with 2 on the diagonal, `b` all ones. |
| 39 | `add_game(...)` | Increments `C` diagonals, decrements off-diagonals, updates `b`: regulation win/loss = +/-0.5, overtime win/loss = +/-0.167, ties add nothing. |
| 73 | `solve()` | `numpy.linalg.solve`; SOS = (C[i,i]*r[i] - b[i]) / games played (0.5, the starting rating, if none). |
| 101 | `details` (property) | Returns the `C` ndarray. |

`engines/__init__.py` is empty.

## `rankings_math.py` (221 lines) - computations over the games DataFrame

| Line | Item | Description |
| --- | --- | --- |
| 11 | `START_RATING` | 0.5. |
| 14 | `week_label(number)` | `"Week 03"` style label. |
| 19 | `WEEK_ZERO` | `"Week 00"`. |
| 22 | `_week_ends(dates)` | Sunday ending each date's Monday-Sunday week. |
| 28 | `game_week_ends(df)` | Ordered `{week label: Sunday date}` for weeks with a completed game (no gaps, excludes Week 00). |
| 39 | `get_teams(df, extra_teams=())` | Sorted unique team names from the games plus `extra_teams` (roster teams that have not played). |
| 45 | `_game_url(row)` | Optional `Game URL` or `""`. |
| 50 | `get_engine(teams)` | Returns `ColleyEngine`; change here to swap methods. |
| 54 | `compute_final_rankings(df, abbreviations=None, extra_teams=())` | `(records sorted with rank set, engine.details, teams)` over all games; `extra_teams` are ranked at 0.5 if unplayed. |
| 97 | `compute_weekly_ratings(df, abbreviations=None, extra_teams=())` | `({week label: records}, teams)`: Week 00 start plus a snapshot after each game week, with `rank` and `rank_change`. With no completed games, `{}` unless `extra_teams` are given (then Week 00 only). |
| 156 | `compute_team_game_logs(df, extra_teams=())` | `{team: [dict per game]}` (empty list for unplayed `extra_teams`) with `date`, `opponent`, `is_home`, `team_score`, `opp_score`, `gd`, `ot`, `rating_post`, `sos_post`, `rank_post` (ranked with `ranking_key` using goals to date). |

## `looking_ahead.py` (315 lines) - schedule-derived team metrics and projections

| Line | Item | Description |
| --- | --- | --- |
| 16 | `MAX_EXACT_PROJECTION_SCENARIOS` | Scenario limit for exact cumulative end-of-season projections. |
| 20 | `class TeamLookingAhead` (frozen dataclass) | SOSF/SOSP and optional next-week rating, SOS, rank ranges and projection date. |
| 32 | `class TeamProjectionRanges` (frozen dataclass) | Exact rating, SOS and rank ranges at an upcoming week. |
| 41 | `class EndOfSeasonProjectionWeek` (frozen dataclass) | Week label/date, exact scenario count and per-team ranges when within the scenario limit. |
| 50 | `_game_date(game)` | Parses a scheduled game's date. |
| 54 | `_is_overtime(value)` | Recognizes overtime markers in completed games. |
| 58 | `_remaining_games(df, scheduled_games)` | Deduplicates future games and removes games already present in the results. |
| 72 | `_next_week(games, played)` | Selects the next scheduled Monday-Sunday week and its Sunday projection date. |
| 92 | `get_upcoming_games(df, scheduled_games, next_week_only=False)` | Returns unique unplayed games from the current date onward, optionally limited to the next game week. |
| 106 | `compute_looking_ahead(df, scheduled_games, current_rankings, extra_teams=())` | Computes future-opponent SOSF, season SOSP, and exact outcome-enumerated rating/SOS/rank ranges using the shared ranking engine and tie-break key. |
| 185 | `compute_end_of_season_projections(df, scheduled_games, current_rankings, extra_teams=())` | Exhaustively projects cumulative rating, SOS and rank ranges through each scheduled week; marks checkpoints over the exact scenario limit unavailable. |
| 285 | `build_future_game_logs(df, scheduled_games, teams)` | Builds per-team scheduled log rows with known date/opponent/home-away and placeholders for unknown results. |

## `images.py` (14 lines) - shared image helpers

| Line | Item | Description |
| --- | --- | --- |
| 8 | `image_data_uri(path)` | Encodes a supported PNG, JPEG or SVG as a self-contained data URI for generated pages. |

## `reporting.py` (491 lines) - HTML report generation

| Line | Item | Description |
| --- | --- | --- |
| 31 | `TEMPLATE_DIR` | Path to `templates/`. |
| 32 | `TEAM_REPORTS_FILE` | `"mhc_team_reports.html"`. |
| 33 | `LOOKING_AHEAD_FILE` | `"mhc_look_ahead_report.html"`. |
| 34 | `END_OF_SEASON_LOOK_AHEAD_FILE` | `"mhc_end_of_season_look_ahead_report.html"`; not linked from other pages. |
| 38 | `safe_http_url(url)` | URL if http(s), else `""`. |
| 43 | `link_html(text, url)` | Escaped text, as a new-tab link when the URL is safe. |
| 52 | `league_name(roster)` | `"MHC <division>"` or `"MHC"`. |
| 57 | `team_anchor(name)` | `"team-<Name-With-Dashes>"` section id. |
| 62 | `team_cell_html(name)` | Link cell to the team's section in the team reports. |
| 67 | `_team_logo_data(names, roster)` | Configured team logos as data URIs keyed by canonical name. |
| 78 | `plot_line_colors(teams, roster)` | Team -> first hex color for chart line color. |
| 90 | `_with_html_cells(record)` | Record dict plus `team_html` and `last_game_html` cells. |
| 98 | `_scheduled_game_rows(games, roster)` | Formats upcoming games with visitor/home abbreviations, logos, locations and safe GameSheet links. |
| 116 | `_end_of_season_matrix(details, teams, rankings, upcoming_games, roster)` | Adds remaining schedule counts to the played-game matrix, ordered by current rank. |
| 164 | `week_option_label(week, week_end)` | `"Week 03 - Oct 25, 2026"`. |
| 169 | `generate_html_report(date_str, details, teams, weekly_records, output_path, df, roster=None)` | Renders the rankings report and a game matrix ordered by the final displayed week’s ranks. |
| 254 | `generate_team_reports(date_str, rankings, team_logs, output_path, roster=None, looking_ahead=None, future_logs=None)` | Renders team navigation and headings with configured logos, actual and future game rows, stats, and charts. |
| 321 | `generate_looking_ahead_report(date_str, rankings, weekly_records, teams, looking_ahead, output_path, roster=None, upcoming_games=())` | Renders current standings, next-week projections and a four-column schedule table. |
| 378 | `generate_end_of_season_look_ahead_report(date_str, rankings, weekly_records, teams, details, projection_weeks, upcoming_games, output_path, roster=None)` | Writes an unlinked final-projection report with weekly charts, a four-column schedule table, and a future-game matrix. |
| 487 | `_format_range(bounds, precision=4)` | Formats optional numeric range bounds or returns `-`. |

## `plotting.py` (364 lines) - Plotly charts (return HTML div strings)

| Line | Item | Description |
| --- | --- | --- |
| 10-14 | Constants | `PLOT_HEIGHT`, `FONT_FAMILY`, `LEGEND_MARGIN_MAX`, `TEAM_CHART_CONFIG`. |
| 16-22 | `_DASHES`, `_MARKERS`, `_FALLBACK_COLORS` | Style cycles so similar-colored teams stay distinct. |
| 30 | `get_plotly_html(weekly_records, teams, title, ylabel, metric="rating", colors=None, include_plotlyjs=True, abbreviations=None, outlooks=None, weekly_outlooks=None, weekly_projection_labels=())` | Multi-team weekly line chart for rating, rank or SOS, with a shaded single- or multi-week projection range; legend is rank-ordered and dropdowns filter each team and its ranges together. |
| 291 | `get_team_gd_plot_html(team_logs, team_name)` | Per-game goal-differential bar chart (green/red/grey). |
| 325 | `get_team_rating_sos_plot_html(team_logs, team_name)` | Actual rating/SOS history on a fixed 0-1 scale; no projected ranges. |

## `io.py` (93 lines) - TSV read/write

| Line | Item | Description |
| --- | --- | --- |
| 9 | `load_games_data(file_path)` | Read games TSV (a header-only file gives an empty frame), parse `Date`, split `Score` into `Away Score`/`Home Score`, sort by date. |
| 41 | `get_latest_game_date(df)` | Latest date as `"Oct 16, 2026"` or `"Unknown Date"`. |
| 58 | `save_rankings_tsv(rankings, output_path)` | Rank table TSV (`rankings_output.tsv`). |
| 69 | `save_colley_matrix_tsv(C, teams, output_path)` | Colley matrix TSV (`colley_matrix_output.tsv`). |
| 81 | `save_weekly_ratings_tsv(weekly_records, teams, output_path)` | Rating per team per week TSV (`weekly_ratings_output.tsv`). |

## `console.py` (23 lines)

| Line | Item | Description |
| --- | --- | --- |
| 4 | `print_rankings_table(rankings)` | Prints the ranking table with colored rank-change arrows. |

## `mkdoc.py` (103 lines) - Markdown to HTML docs

| Line | Item | Description |
| --- | --- | --- |
| 9 | `slugify(text)` | Heading text -> HTML id. |
| 15 | `extract_text_from_tokens(tokens, start_idx)` | Heading text from inline tokens. |
| 25 | `convert_markdown_to_html(input_path, output_path=None)` | markdown-it + dollarmath (converted to MathJax delimiters), builds TOC, renders `templates/doc.html`. |
| 94 | `main()` | CLI `input_md [-o OUTPUT]`. |

## `templates/` (Jinja2)

| File | Lines | Used by | Content |
| --- | --- | --- | --- |
| `end_of_season_look_ahead.html` | 481 | `reporting.generate_end_of_season_look_ahead_report` | Standalone, unlinked report with a final-projection table, standard page navigation, four-column upcoming-game table with logos, three projection charts, and a purple-highlighted future-game matrix. |
| `report.html` | 998 | `reporting.generate_html_report` | Rankings page: standard page navigation, week selector, rankings table with team logos, charts, matrix, games, and explanation of Colley. |
| `team_reports.html` | 662 | `reporting.generate_team_reports` | Team reports page with a Rankings-style header and standard page navigation, team-logo navigation and section headings, game rows, stats, and charts. |
| `looking_ahead.html` | 395 | `reporting.generate_looking_ahead_report` | Look Ahead report: standard page navigation, sortable current standings, next-week ranges, a four-column upcoming-game table with logos, and three shaded weekly charts. |
| `season_review.html` | 237 | `season_review.generate_season_review_report` | Standalone, unlinked season review with standard page navigation, non-interactive Plotly SOS charts and four game matrices; games after Game Week 6 are highlighted purple in both full-season matrices. |
| `index.html` | 87 | `weekly.write_index_page` | Landing page linking the rankings, Look Ahead, team reports and Playoffs (`title`, `latest_date`, `game_count`). |
| `playoffs.html` | 1091 | `playoffs.main` | Top-down 11-team bracket with standard page navigation, playoff schedule/rules, MSHL tie-breakers, current seeds with SOS/points/points percentage, and embedded logos. |
| `site_nav.html` | 9 | Included by report-page templates | Shared header navigation linking Rankings, Team reports, Look Ahead report, and Playoffs. |
| `doc.html` | 298 | `mkdoc.convert_markdown_to_html` | Document page with TOC sidebar and MathJax (`title`, `toc`, `html_content`). |

## Outside `src/`

| Path | Description |
| --- | --- |
| `tests/test_<module>.py` | One pytest file per module (`app`, `engines`, `io`, `looking_ahead`, `mkdoc`, `playoffs`, `plotting`, `rankings_math`, `reporting`, `scheduler`, `scraper`, `season_review`, `stats`, `teams`, `weekly`); `tests/fixtures/games_page.html` is a saved GameSheet page. |
| `generate_all.sh` | Reruns `mhc-rankings` (via `uv run`) for each division's games TSV. |
| `colley_matrix.py` | Legacy standalone script (uses matplotlib, not a project dependency); not part of the package. |
| `docs/algorithms.md` -> `docs/algorithms.html` | Algorithm write-up, built with `mkdoc`. |
| `docs/scheduling.md` | Scheduling rules, two-phase workflow, objectives, CLI usage, and success-summary definitions. |
| `mhc-results/<division><season>/` | Games TSV, `teams.toml`, and generated `rankings/` output. |

## Refreshing line numbers

```bash
grep -nE '^\s*(def |class )|^[A-Z_][A-Z0-9_]* *(:|=)' src/mhc_rankings/*.py src/mhc_rankings/engines/*.py
wc -l src/mhc_rankings/*.py src/mhc_rankings/engines/*.py src/mhc_rankings/templates/*
```
