"""Tests for the links and chart colors shown in the rankings report."""

from datetime import date
from pathlib import Path

from mhc_rankings.looking_ahead import (
    EndOfSeasonProjectionWeek,
    TeamLookingAhead,
    TeamProjectionRanges,
)
from mhc_rankings.models import TeamRecord
from mhc_rankings.scraper import ScheduledGame
from mhc_rankings.reporting import (
    _with_html_cells,
    generate_end_of_season_look_ahead_report,
    generate_looking_ahead_report,
    generate_team_reports,
    link_html,
    plot_line_colors,
    safe_http_url,
    team_cell_html,
    week_option_label,
)
from mhc_rankings.stats import StatsTracker
from mhc_rankings.teams import Roster, Team

TEAM = Team("Sherwood", "Sher", "https://example.com/team?a=1&b=2", ("#5b4fcf", "#ffffff"))


def test_safe_http_url_allows_only_web_links() -> None:
    """Only http(s) URLs may become links; scripts and blanks are dropped."""
    assert safe_http_url("https://example.com/x") == "https://example.com/x"
    assert safe_http_url("javascript:alert(1)") == ""
    assert safe_http_url("data:text/html,hi") == ""
    assert safe_http_url("") == ""


def test_link_html_escapes_text_and_url() -> None:
    """Link text and address are escaped so data cannot inject markup."""
    html = link_html('<b>@ A W 3-1</b>', 'https://example.com/g?a=1&b="2"')
    assert "<b>" not in html
    assert 'href="https://example.com/g?a=1&amp;b=&quot;2&quot;"' in html
    assert 'rel="noopener noreferrer"' in html


def test_link_html_is_plain_text_without_a_safe_url() -> None:
    """Without a usable URL the text is shown escaped and unlinked."""
    assert link_html("@ A W 3-1", "") == "@ A W 3-1"
    assert link_html("<i>x</i>", "javascript:alert(1)") == "&lt;i&gt;x&lt;/i&gt;"
    assert link_html("", "https://example.com") == ""


def test_team_cell_links_to_the_teams_report_section_in_the_same_tab() -> None:
    """A team name links to its section of the team reports page, with no new tab or color chips."""
    html = team_cell_html("Walt Whitman")
    assert html == '<a href="mhc_team_reports.html#team-Walt-Whitman">Walt Whitman</a>'
    assert "target" not in html
    assert "chip" not in html


def test_team_cell_escapes_unusual_names() -> None:
    """Markup and URL characters in a name cannot break out of the link."""
    html = team_cell_html('A & <B>')
    assert html == '<a href="mhc_team_reports.html#team-A-%26-%3CB%3E">A &amp; &lt;B&gt;</a>'


def test_week_option_label_shows_the_sunday_that_ends_the_week() -> None:
    """The selector text is the week label, a dash and the end date without a padded day."""
    assert week_option_label("Week 03", date(2026, 10, 25)) == "Week 03 - Oct 25, 2026"
    assert week_option_label("Week 01", date(2026, 10, 4)) == "Week 01 - Oct 4, 2026"


def test_team_reports_link_to_gamesheet_when_a_team_has_a_url(tmp_path: Path) -> None:
    """Each team report links to its GameSheet page, and teams without one get no link."""
    logs = {"Sherwood": [], "Other": []}
    out = tmp_path / "team_reports.html"
    generate_team_reports("Oct 9, 2026", [], logs, str(out), Roster([TEAM, Team("Other", "Oth", "", ("Red",))]))
    html = out.read_text(encoding="utf-8")
    assert html.count("Team page on GameSheet</a>") == 1
    assert 'href="https://example.com/team?a=1&amp;b=2"' in html
    assert 'id="team-Sherwood"' in html and 'href="#team-Sherwood"' in html


def test_team_report_repeats_looking_ahead_values_after_the_game_log(tmp_path: Path) -> None:
    """The closing bar repeats header projection values and future games use placeholders."""
    outlook = {
        "Sherwood": TeamLookingAhead(
            sosf=0.42,
            sosp=0.56,
            rating_range=(0.44, 0.61),
            rank_range=(2, 4),
        )
    }
    future_logs = {
        "Sherwood": [{
            "date": "2026-10-16", "opponent": "Other", "is_home": True,
            "team_score": "-", "opp_score": "-", "gd": "-", "ot": False,
            "rating_post": "-", "rank_post": "-",
        }]
    }
    out = tmp_path / "team_reports.html"
    generate_team_reports(
        "Oct 9, 2026",
        [TeamRecord(team="Sherwood", rating=0.6, sos=0.35, rank=1)],
        {"Sherwood": []},
        str(out),
        looking_ahead=outlook,
        future_logs=future_logs,
    )

    html = out.read_text(encoding="utf-8")
    header = html[html.index('class="current-ranking-heading"') : html.index('<div class="plots-row">')]
    assert ">Current Ranking</h3>" in header
    assert header.index("Current Ranking") < header.index('class="summary-stats"')
    looking_ahead = html[html.index('class="summary-stats looking-ahead-stats"') :]
    assert "Next Week Rating" not in header and "SOSF" not in header
    assert "0.4400 - 0.6100" in looking_ahead
    assert "2 - 4" in looking_ahead
    assert "0.4200" in looking_ahead and "0.5600" in looking_ahead
    labels = ["SOS<br>Current", "SOS<br>Future Games", "SOS<br>Projected", "Next Week Rating", "Next Week Ranking"]
    assert [looking_ahead.index(label) for label in labels] == sorted(looking_ahead.index(label) for label in labels)
    assert "0.3500" in header and "0.3500" in looking_ahead
    assert ".stat-value {\n            font-size: 1.3rem;" in html
    assert ".looking-ahead-stats .stat-value {\n            font-size: 1.1rem;" in html
    assert "color: #467c6b;" in html
    assert html.count('class="summary-stats looking-ahead-stats"') == 1
    assert "Looking Ahead - After the next game against Other" in html
    assert html.index("Looking Ahead - After") < html.index('class="summary-stats looking-ahead-stats"')
    assert "looking-ahead-heading" not in looking_ahead
    assert html.index('class="future-game"') < html.index('class="log-note"') < html.index('class="looking-ahead-heading"')
    assert "Average rating of the opponents in all future scheduled regular-season games." in html
    future_row = html[html.index('class="future-game"') : html.index("</tr>", html.index('class="future-game"'))]
    assert future_row.count("<td>-</td>") == 5


def test_end_of_season_report_shows_final_projection_and_game_logs(tmp_path: Path) -> None:
    weeks = [
        EndOfSeasonProjectionWeek(
            "Week 02",
            "2026-10-11",
            4,
            {
                "Sherwood": TeamProjectionRanges((0.44, 0.61), (0.32, 0.55), (1, 2)),
                "Other": TeamProjectionRanges((0.34, 0.56), (0.42, 0.58), (1, 2)),
            },
        ),
        EndOfSeasonProjectionWeek("Week 03", "2026-10-18", 131_072, None),
    ]
    output = tmp_path / "end_of_season.html"
    rankings = [
        TeamRecord(team="Sherwood", rating=0.6, sos=0.35, rank=1),
        TeamRecord(team="Other", rating=0.4, sos=0.55, rank=2),
    ]
    weekly_records = {"Week 01": rankings}
    scheduled_games = [ScheduledGame(
        "Oct 16, 2026", "Sherwood", "Other", "Rink 1", "G2", "https://example.com/games/2",
    )]
    logo_path = tmp_path / "logo.svg"
    logo_path.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
    roster = Roster([
        Team("Sherwood", "Sher", "", ("#5b4fcf",), logo_path=logo_path),
        Team("Other", "Oth", "", ("#336699",), logo_path=logo_path),
    ])

    generate_end_of_season_look_ahead_report(
        "Oct 9, 2026",
        rankings=rankings,
        weekly_records=weekly_records,
        teams=["Other", "Sherwood"],
        details=[[3, -1], [-1, 3]],
        projection_weeks=weeks,
        upcoming_games=scheduled_games,
        output_path=output,
        roster=roster,
    )

    html = output.read_text(encoding="utf-8")
    assert "End of Season Look Ahead" in html
    table_section = html[
        html.index("<h2>Current Standings and End-of-Season Projection</h2>") :
        html.index("<h2>Upcoming Games</h2>")
    ]
    assert "Week 03" in table_section and "unavailable: 131,072 scenarios" in table_section
    assert "Week 02" not in table_section
    assert "End-of-season rank range" in table_section
    assert table_section.count('<td class="unavailable">-</td>') == 6
    assert "Projections are unavailable when the scenario count exceeds" in table_section
    assert "65,536 scenarios.</p>" in html
    assert "mhc_end_of_season_look_ahead_report.html" not in html
    assert "Week 02 (2026-10-11)" in html
    assert html.index("<h2>Upcoming Games</h2>") < html.index("<h2>Projected Game Matrix</h2>")
    assert html.index("<h2>Projected Game Matrix</h2>") < html.index("<h2>Ratings</h2>")
    upcoming_section = html[
        html.index("<h2>Upcoming Games</h2>") :
        html.index("<h2>Projected Game Matrix</h2>")
    ]
    assert upcoming_section.count("<th scope=\"col\">") == 4
    assert all(f"<th scope=\"col\">{heading}</th>" in upcoming_section
               for heading in ("Date", "Visitor", "Home", "Location"))
    assert upcoming_section.count("<td>Oct 16, 2026</td>") == 1
    assert upcoming_section.count('class="team-logo"') == 2
    assert "Sher" in upcoming_section and "Oth" in upcoming_section
    assert "Rink 1" in upcoming_section
    assert 'href="https://example.com/games/2"' in upcoming_section
    assert 'class="g2 upcoming" title="Sherwood vs Other: 1 played, 1 upcoming">2</td>' in html
    assert html.count('"fill":"tonexty"') == 6


def test_end_of_season_table_uses_only_the_final_checkpoint(tmp_path: Path) -> None:
    rankings = [
        TeamRecord(team="Sherwood", rating=0.6, sos=0.35, rank=1),
        TeamRecord(team="Other", rating=0.4, sos=0.55, rank=2),
    ]
    weeks = [
        EndOfSeasonProjectionWeek(
            "Week 02",
            "2026-10-11",
            4,
            {
                "Sherwood": TeamProjectionRanges((0.44, 0.61), (0.32, 0.55), (1, 2)),
                "Other": TeamProjectionRanges((0.34, 0.56), (0.42, 0.58), (1, 2)),
            },
        ),
        EndOfSeasonProjectionWeek(
            "Week 03",
            "2026-10-18",
            8,
            {
                "Sherwood": TeamProjectionRanges((0.54, 0.71), (0.42, 0.65), (1, 1)),
                "Other": TeamProjectionRanges((0.24, 0.46), (0.32, 0.48), (2, 2)),
            },
        ),
    ]
    output = tmp_path / "end_of_season.html"
    generate_end_of_season_look_ahead_report(
        "Oct 9, 2026",
        rankings=rankings,
        weekly_records={"Week 01": rankings},
        teams=["Sherwood", "Other"],
        details=[[3, -1], [-1, 3]],
        projection_weeks=weeks,
        upcoming_games=[],
        output_path=output,
    )

    html = output.read_text(encoding="utf-8")
    table_section = html[
        html.index("<h2>Current Standings and End-of-Season Projection</h2>") :
        html.index("<h2>Upcoming Games</h2>")
    ]
    assert "Week 03 · through 2026-10-18" in table_section
    assert "Week 02" not in table_section
    assert "0.5400 - 0.7100" in table_section
    assert "0.4400 - 0.6100" not in table_section
    assert "Week 02 (2026-10-11)" in html
    assert "Week 03 (2026-10-18)" in html


def test_looking_ahead_report_starts_with_current_standings_and_shows_all_ranges(tmp_path: Path) -> None:
    rankings = [
        TeamRecord(team="Alpha", rating=0.7, sos=0.52, rank=1),
        TeamRecord(team="Beta", rating=0.3, sos=0.48, rank=2),
    ]
    weekly_records = {
        "Week 01": [
            TeamRecord(team="Alpha", rating=0.6, sos=0.5, rank=1),
            TeamRecord(team="Beta", rating=0.4, sos=0.5, rank=2),
        ],
        "Week 02": [
            TeamRecord(team="Alpha", rating=0.7, sos=0.52, rank=1),
            TeamRecord(team="Beta", rating=0.3, sos=0.48, rank=2),
        ],
    }
    outlooks = {
        "Alpha": TeamLookingAhead(
            sosf=0.4, sosp=0.46, rating_range=(0.62, 0.76), sos_range=(0.48, 0.56),
            rank_range=(1, 2), projection_date="2026-10-18",
        ),
        "Beta": TeamLookingAhead(
            sosf=0.6, sosp=0.54, rating_range=(0.24, 0.38), sos_range=(0.44, 0.52),
            rank_range=(1, 2), projection_date="2026-10-18",
        ),
    }
    out = tmp_path / "look_ahead.html"
    upcoming_games = [
        ScheduledGame("Oct 23, 2026", "Alpha", "Beta", "Rink 1", "G3", "https://example.com/games/3"),
    ]
    logo_path = tmp_path / "logo.svg"
    logo_path.write_text('<svg xmlns="http://www.w3.org/2000/svg"></svg>', encoding="utf-8")
    roster = Roster([
        Team("Alpha", "A", "", ("#111111",), logo_path=logo_path),
        Team("Beta", "B", "", ("#222222",), logo_path=logo_path),
    ])

    generate_looking_ahead_report(
        "Oct 16, 2026", rankings, weekly_records, ["Alpha", "Beta"], outlooks, out,
        roster=roster,
        upcoming_games=upcoming_games,
    )

    html = out.read_text(encoding="utf-8")
    upcoming_section = html[
        html.index("<h2>Upcoming Games - Next Game Week</h2>") :
        html.index("<h2>Ratings</h2>")
    ]
    assert html.index("<h2>Current Standings and Look Ahead</h2>") < html.index("<h2>Ratings</h2>")
    assert html.index("<h2>Current Standings and Look Ahead</h2>") < html.index("<h2>Upcoming Games - Next Game Week</h2>")
    assert html.index("<h2>Upcoming Games - Next Game Week</h2>") < html.index("<h2>Ratings</h2>")
    assert upcoming_section.count("<th scope=\"col\">") == 4
    assert all(f"<th scope=\"col\">{heading}</th>" in upcoming_section
               for heading in ("Date", "Visitor", "Home", "Location"))
    assert upcoming_section.count("<td>Oct 23, 2026</td>") == 1
    assert upcoming_section.count('class="team-logo"') == 2
    assert "A" in upcoming_section and "B" in upcoming_section
    assert "Rink 1" in upcoming_section
    assert 'href="https://example.com/games/3"' in upcoming_section
    columns = [
        ">Rank</th>", ">Team</th>", ">GP</th>", ">Rating</th>", ">Next Week Rating</th>", ">Next Week Rank</th>",
        ">Current SOS</th>", ">SOSF</th>", ">SOSP</th>",
    ]
    assert [html.index(column) for column in columns] == sorted(html.index(column) for column in columns)
    assert "Next Week SOS" not in html
    assert "Current Colley rating. Click to sort." in html
    assert "Strength of Schedule, Future:" in html
    assert 'data-sort-type="range"' in html
    assert 'aria-sort="none"' in html and "sortLookAheadTable" in html
    assert "Array.from(lookAheadTable.tHead.rows[0].cells)" in html
    assert "addEventListener('keydown'" in html
    assert ".look-ahead-table td.look-ahead-value" in html
    assert "0.7000" in html and "0.5200" in html
    assert "0.6200 - 0.7600" in html
    assert "1 - 2" in html and "0.4000" in html and "0.4600" in html
    assert "<h2>Rankings Progress</h2>" in html
    assert "<h2>Strength of Schedule</h2>" in html
    assert html.count('"fill":"tonexty"') == 6


def test_record_cells_link_last_game_and_team() -> None:
    """A record's last game links to its game page and the team links to its report section."""
    stats = StatsTracker(["Sherwood", "Other"], {"Sherwood": "Sher", "Other": "Oth"})
    stats.add_game("Other", "Sherwood", 1, 3, game_url="https://example.com/games/7")
    record = next(r for r in stats.build_records({"Sherwood": 0.6, "Other": 0.4}, {}) if r.team == "Sherwood")
    data = _with_html_cells(record)
    assert data["last_game_url"] == "https://example.com/games/7"
    assert 'href="https://example.com/games/7"' in data["last_game_html"]
    assert data["last_game_html"].endswith(">vs Oth W 3-1</a>")
    assert data["team_html"].startswith('<a href="mhc_team_reports.html#team-Sherwood"')


def test_plot_line_colors_use_each_teams_first_hex_color() -> None:
    """Chart lines take the first team color; unknown teams, no roster and non-hex colors are skipped."""
    roster = Roster([TEAM, Team("Other", "Oth", "", ("Red",))])
    assert plot_line_colors(["Sherwood", "Other", "Nobody"], roster) == {"Sherwood": "#5b4fcf"}
    assert plot_line_colors(["Sherwood"], None) == {}


def test_record_cells_work_without_roster_or_game_url() -> None:
    """With no game URL the last game is plain escaped text and the team name is still linked."""
    data = _with_html_cells(TeamRecord(team="A <B>", last_game="@ C W 2-1"))
    assert data["team_html"].endswith(">A &lt;B&gt;</a>")
    assert data["last_game_html"] == "@ C W 2-1"
