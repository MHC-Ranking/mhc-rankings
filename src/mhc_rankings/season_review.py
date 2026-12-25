"""Generate a standalone review of team strength of schedule and game scheduling."""

import argparse
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd
import plotly.graph_objects as go
from jinja2 import Environment, FileSystemLoader
from plotly.offline import get_plotlyjs_version

from .io import get_latest_game_date, load_games_data
from .looking_ahead import get_upcoming_games
from .models import TeamRecord
from .rankings_math import compute_final_rankings, game_week_ends
from .reporting import league_name
from .scraper import ScheduledGame, canonicalize_scheduled_games, load_scheduled_games
from .teams import Roster, UnknownTeamError, load_roster

TEMPLATE_DIR = Path(__file__).parent / "templates"
SEASON_REVIEW_FILE = "mhc_season_review.html"
GAME_WEEK_SIX_ORDER_FILE = "default_team_order.txt"
_PLOT_CONFIG = {
    "responsive": True,
    "displayModeBar": False,
    "displaylogo": False,
    "scrollZoom": False,
    "doubleClick": False,
}


def _sos_line_plot(records: Sequence[TeamRecord]) -> str:
    ordered = sorted(records, key=lambda record: (record.sos, record.team))
    teams = [record.team for record in ordered]
    fig = go.Figure(go.Scatter(
        x=teams,
        y=[record.sos for record in ordered],
        customdata=teams,
        mode="lines+markers",
        line={"color": "#0f204b", "width": 2},
        marker={"color": "#d11241", "size": 9},
        hovertemplate="%{customdata}<br>SOS: %{y:.4f}<extra></extra>",
    ))
    fig.update_layout(
        title="Strength of Schedule by Team",
        xaxis_title="Teams, lowest to highest SOS",
        yaxis_title="Strength of Schedule (SOS)",
        template="plotly_white",
        dragmode=False,
        margin={"l": 60, "r": 20, "t": 60, "b": 110},
    )
    fig.update_xaxes(tickangle=-35)
    fig.update_yaxes(range=[0, 1])
    return fig.to_html(full_html=False, include_plotlyjs=False, config=_PLOT_CONFIG)


def _sos_rating_scatter(records: Sequence[TeamRecord]) -> str:
    fig = go.Figure(go.Scatter(
        x=[record.sos for record in records],
        y=[record.rating for record in records],
        customdata=[record.team for record in records],
        mode="markers",
        marker={"color": "#d11241", "size": 11},
        hovertemplate="%{customdata}<br>SOS: %{x:.4f}<br>Rating: %{y:.4f}<extra></extra>",
    ))
    fig.update_layout(
        title="Strength of Schedule vs Rating",
        xaxis_title="Strength of Schedule (SOS)",
        yaxis_title="Current Rating",
        template="plotly_white",
        dragmode=False,
        margin={"l": 60, "r": 20, "t": 60, "b": 60},
    )
    fig.update_xaxes(range=[0, 1])
    fig.update_yaxes(range=[0, 1])
    return fig.to_html(full_html=False, include_plotlyjs=False, config=_PLOT_CONFIG)


def _game_matrix_table(
    table_id: str,
    title: str,
    note: str,
    ordered_teams: Sequence[str],
    played_games: pd.DataFrame,
    upcoming_games: Sequence[ScheduledGame],
    after_week_six_pairs: set[frozenset[str]],
    abbreviations: Mapping[str, str],
) -> dict[str, Any]:
    played_counts: Counter[frozenset[str]] = Counter()
    for _, game in played_games.dropna(subset=["Away Score", "Home Score"]).iterrows():
        played_counts[frozenset((game["Away Team"], game["Home Team"]))] += 1

    upcoming_counts: Counter[frozenset[str]] = Counter(
        frozenset((game.away, game.home)) for game in upcoming_games
    )
    headers = [
        {"team": team, "label": abbreviations.get(team, team)}
        for team in ordered_teams
    ]
    rows = []
    for team in ordered_teams:
        cells = []
        for opponent in ordered_teams:
            if team == opponent:
                cells.append({"self": True})
                continue
            pair = frozenset((team, opponent))
            played = played_counts[pair]
            upcoming = upcoming_counts[pair]
            total = played + upcoming
            cells.append({
                "self": False,
                "games": str(total) if total else "",
                "level": min(total, 3),
                "after_week_six": pair in after_week_six_pairs,
                "title": f"{team} vs {opponent}: {played} played, {upcoming} upcoming",
            })
        rows.append({
            "team": team,
            "label": abbreviations.get(team, team),
            "cells": cells,
        })
    return {
        "id": table_id,
        "title": title,
        "note": note,
        "teams": headers,
        "rows": rows,
    }


def _read_game_week_six_order(path: Path, team_names: Sequence[str]) -> list[str]:
    """Read a complete season-specific team ordering from a one-team-per-line text file."""
    if not path.is_file():
        raise ValueError(f"Game Week 6 order file not found: {path}")
    order = [
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if len(order) != len(set(order)):
        raise ValueError(f"{path} contains duplicate team names.")
    unknown = set(order) - set(team_names)
    missing = set(team_names) - set(order)
    if unknown or missing:
        details = []
        if missing:
            details.append(f"missing: {', '.join(sorted(missing))}")
        if unknown:
            details.append(f"not in teams.toml: {', '.join(sorted(unknown))}")
        raise ValueError(f"{path} must list every team exactly once ({'; '.join(details)}).")
    return order


def generate_season_review_report(
    df: pd.DataFrame,
    roster: Roster,
    scheduled_games: Sequence[ScheduledGame],
    output_path: str | Path,
    game_week_six_order: Sequence[str],
) -> None:
    """Write the SOS plots and historical/current game matrices to a standalone HTML page."""
    team_names = [team.name for team in roster.teams]
    if len(game_week_six_order) != len(set(game_week_six_order)) or set(game_week_six_order) != set(team_names):
        raise ValueError("The Game Week 6 order must list every roster team exactly once.")

    completed = df.dropna(subset=["Away Score", "Home Score", "Date"]).copy()
    week_ends = game_week_ends(completed)
    if "Week 06" not in week_ends:
        raise ValueError("The season review requires completed games through Game Week 6.")
    week_six_end = week_ends["Week 06"]
    through_week_six = completed[completed["Date"] <= pd.Timestamp(week_six_end)].copy()

    current_rankings, _, _ = compute_final_rankings(
        completed,
        abbreviations=roster.abbreviations,
        extra_teams=team_names,
    )
    week_six_rankings, _, _ = compute_final_rankings(
        through_week_six,
        abbreviations=roster.abbreviations,
        extra_teams=team_names,
    )
    abbreviations = roster.abbreviations
    upcoming_games = get_upcoming_games(completed, scheduled_games)
    after_week_six_pairs = {
        frozenset((game["Away Team"], game["Home Team"]))
        for _, game in completed[pd.to_datetime(completed["Date"]) > pd.Timestamp(week_six_end)].iterrows()
    }
    after_week_six_pairs.update(
        frozenset((game.away, game.home))
        for game in upcoming_games
        if pd.Timestamp(game.date) > pd.Timestamp(week_six_end)
    )
    week_six_note = f"Completed results through Game Week 6, ending {week_six_end:%b} {week_six_end.day}, {week_six_end.year}."
    full_season_note = (
        f"Includes completed games and {len(upcoming_games)} scheduled games not yet played. "
        "Purple cells include games after Game Week 6."
    )
    matrix_tables = [
        _game_matrix_table(
            "game-week-6-fixed-order",
            "Game Matrix After Game Week 6 - Configured Team Order",
            week_six_note,
            game_week_six_order,
            through_week_six,
            (),
            set(),
            abbreviations,
        ),
        _game_matrix_table(
            "game-week-6-rank-order",
            "Game Matrix After Game Week 6 - Sorted by Rank",
            week_six_note,
            [record.team for record in week_six_rankings],
            through_week_six,
            (),
            set(),
            abbreviations,
        ),
        _game_matrix_table(
            "full-season-post-week-6-rank",
            "Full Season Game Matrix - Post Game Week 6 Ranking",
            full_season_note,
            [record.team for record in week_six_rankings],
            completed,
            upcoming_games,
            after_week_six_pairs,
            abbreviations,
        ),
        _game_matrix_table(
            "full-season-current-rank",
            "Full Season Game Matrix - Current Ranking Order",
            full_season_note,
            [record.team for record in current_rankings],
            completed,
            upcoming_games,
            after_week_six_pairs,
            abbreviations,
        ),
    ]

    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
    html = env.get_template("season_review.html").render(
        league=league_name(roster),
        date=get_latest_game_date(completed),
        sos_plot_data=_sos_line_plot(current_rankings),
        sos_rating_plot_data=_sos_rating_scatter(current_rankings),
        matrix_tables=matrix_tables,
        plotly_version=get_plotlyjs_version(),
    )
    Path(output_path).write_text(html, encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    """Generate a season-review HTML page from one division's teams.toml and configured schedule."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("teams", type=Path, help="Path to teams.toml with games_file and schedule_url configured.")
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="Directory for the HTML page; defaults to 'rankings' beside teams.toml.",
    )
    args = parser.parse_args(argv)

    try:
        if not args.teams.is_file():
            raise ValueError(f"{args.teams} not found.")
        roster = load_roster(args.teams)
        if not roster.games_file or not roster.games_file.is_file():
            raise ValueError(f"No existing games_file is configured in {args.teams}.")
        if not roster.schedule_url:
            raise ValueError(f"No schedule_url is configured in {args.teams}.")

        df = load_games_data(roster.games_file)
        try:
            for column in ("Away Team", "Home Team"):
                df[column] = df[column].map(
                    lambda name: roster.resolve(name).name,
                    na_action="ignore",
                )
        except UnknownTeamError as exc:
            raise ValueError(str(exc)) from exc

        scheduled_games = canonicalize_scheduled_games(
            load_scheduled_games(roster.schedule_url),
            roster,
        )
        game_week_six_order = _read_game_week_six_order(
            args.teams.parent / GAME_WEEK_SIX_ORDER_FILE,
            [team.name for team in roster.teams],
        )
        output_dir = args.output_dir or args.teams.parent / "rankings"
        output_dir.mkdir(parents=True, exist_ok=True)
        output_path = output_dir / SEASON_REVIEW_FILE
        generate_season_review_report(
            df,
            roster,
            scheduled_games,
            output_path,
            game_week_six_order,
        )
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Season review saved to {output_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
