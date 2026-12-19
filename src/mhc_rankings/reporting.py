import re
from dataclasses import asdict
from datetime import date
from html import escape
from pathlib import Path
from typing import Any, Dict, List, Mapping, Sequence, Tuple
from urllib.parse import quote

import pandas as pd
from jinja2 import Environment, FileSystemLoader
from plotly.offline import get_plotlyjs_version

from .images import image_data_uri
from .looking_ahead import (
    MAX_EXACT_PROJECTION_SCENARIOS,
    EndOfSeasonProjectionWeek,
    TeamLookingAhead,
)
from .models import TeamRecord
from .plotting import (
    get_plotly_html,
    get_team_gd_plot_html,
    get_team_rating_sos_plot_html,
)
from .rankings_math import WEEK_ZERO, game_week_ends
from .scraper import ScheduledGame
from .teams import Roster

# Assuming this file is at src/mhc_rankings/reporting.py
# and the template is at src/mhc_rankings/templates/report.html
TEMPLATE_DIR = Path(__file__).parent / "templates"
TEAM_REPORTS_FILE = "mhc_team_reports.html"
LOOKING_AHEAD_FILE = "mhc_look_ahead_report.html"
END_OF_SEASON_LOOK_AHEAD_FILE = "mhc_end_of_season_look_ahead_report.html"
_HEX_RE = re.compile(r"#[0-9a-fA-F]{6}")


def safe_http_url(url: str) -> str:
    """Return `url` when it is an http(s) link, otherwise "" so it is never used as a link."""
    return url if url.startswith(("https://", "http://")) else ""


def link_html(text: str, url: str) -> str:
    """Return `text` escaped for HTML, wrapped in a new-tab link when `url` is a safe http(s) URL."""
    label = escape(text)
    safe = safe_http_url(url)
    if not label or not safe:
        return label
    return f'<a href="{escape(safe)}" target="_blank" rel="noopener noreferrer">{label}</a>'


def league_name(roster: Roster | None) -> str:
    """Return the name used in report titles: "MHC Varsity" when the roster names its division, else "MHC"."""
    return f"MHC {roster.division}" if roster and roster.division else "MHC"


def team_anchor(name: str) -> str:
    """Return the id of a team's section on the team reports page."""
    return "team-" + name.replace(" ", "-")


def team_cell_html(name: str) -> str:
    """Return the table cell for a team: its name, linked (same tab) to its section of the team reports."""
    return f'<a href="{TEAM_REPORTS_FILE}#{escape(quote(team_anchor(name)))}">{escape(name)}</a>'


def _team_logo_data(names: list[str], roster: Roster | None) -> Dict[str, str]:
    """Return configured team logos as data URIs, keyed by canonical team name."""
    if roster is None:
        return {}
    return {
        name: image_data_uri(team.logo_path)
        for name in names
        if (team := roster.find(name)) is not None and team.logo_path is not None
    }


def plot_line_colors(teams: List[str], roster: Roster | None) -> Dict[str, str]:
    """Return each rostered team's first color as its chart line color, skipping non-hex colors."""
    if roster is None:
        return {}
    found = ((name, roster.find(name)) for name in teams)
    return {
        name: team.colors[0]
        for name, team in found
        if team is not None and team.colors and _HEX_RE.fullmatch(team.colors[0])
    }


def _with_html_cells(record: TeamRecord) -> Dict[str, Any]:
    """Return `record` as a dict plus the ready-to-display `team_html` and `last_game_html` cells."""
    data = asdict(record)
    data["team_html"] = team_cell_html(record.team)
    data["last_game_html"] = link_html(record.last_game, record.last_game_url)
    return data


def _scheduled_game_rows(games: Sequence[ScheduledGame], roster: Roster | None) -> list[dict[str, str]]:
    abbreviations = roster.abbreviations if roster else {}
    team_names = sorted({team for game in games for team in (game.away, game.home)})
    logos = _team_logo_data(team_names, roster)
    return [
        {
            "date": game.date,
            "visitor": abbreviations.get(game.away, game.away),
            "visitor_logo": logos.get(game.away, ""),
            "home": abbreviations.get(game.home, game.home),
            "home_logo": logos.get(game.home, ""),
            "location": game.location or "TBD",
            "game_url": safe_http_url(game.game_url),
        }
        for game in games
    ]


def _end_of_season_matrix(
    details: Any,
    teams: Sequence[str],
    rankings: Sequence[TeamRecord],
    upcoming_games: Sequence[ScheduledGame],
    roster: Roster | None,
) -> tuple[list[dict[str, str]], list[dict[str, Any]]]:
    matrix_teams = [record.team for record in rankings]
    source_indices = {team: index for index, team in enumerate(teams)}
    matrix_indices = [source_indices[team] for team in matrix_teams]
    upcoming_counts = [[0] * len(matrix_teams) for _ in matrix_teams]
    ranked_indices = {team: index for index, team in enumerate(matrix_teams)}
    for game in upcoming_games:
        away = ranked_indices[game.away]
        home = ranked_indices[game.home]
        upcoming_counts[away][home] += 1
        upcoming_counts[home][away] += 1

    abbreviations = roster.abbreviations if roster else {}
    matrix_labels = [
        {"team": team, "label": abbreviations.get(team, team)}
        for team in matrix_teams
    ]
    matrix_rows = []
    for row_index, team in enumerate(matrix_teams):
        cells = []
        for column_index, opponent in enumerate(matrix_teams):
            if row_index == column_index:
                cells.append({"self": True})
                continue
            played = int(round(-float(details[matrix_indices[row_index]][matrix_indices[column_index]])))
            future = upcoming_counts[row_index][column_index]
            total = played + future
            cells.append({
                "self": False,
                "games": str(total) if total else "",
                "level": min(total, 3),
                "upcoming": future > 0,
                "title": f"{team} vs {opponent}: {played} played, {future} upcoming",
            })
        matrix_rows.append({
            "team": team,
            "label": matrix_labels[row_index]["label"],
            "cells": cells,
        })
    return matrix_labels, matrix_rows


def week_option_label(week: str, week_end: date) -> str:
    """Return the week selector text, such as "Week 03 - Oct 25, 2026" (the Sunday that ends the week)."""
    return f"{week} - {week_end:%b} {week_end.day}, {week_end.year}"


def generate_html_report(
    date_str: str,
    details: Any,
    teams: List[str],
    weekly_records: Dict[str, List[TeamRecord]],
    output_path: str | Path,
    df: pd.DataFrame,
    roster: Roster | None = None
) -> None:
    """
    Generates the final HTML report using Jinja2 and writes it to the output path.

    The rankings table has one choice per game week (the last is the final ranking); Week 00, the
    0.5 starting point, appears only in the Ratings and Strength of Schedule charts.
    `roster` adds the schedule link and team-colored chart lines when given.
    """
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
    template = env.get_template("report.html")

    game_weeks = {week: records for week, records in weekly_records.items() if week != WEEK_ZERO}
    table_weeks = game_weeks or weekly_records  # before any game, the table shows the Week 00 start
    all_weeks_data = {
        week: [_with_html_cells(r) for r in records] for week, records in table_weeks.items()
    }
    logo_data_by_team = _team_logo_data(teams, roster)
    sorted_weeks = sorted(all_weeks_data.keys())
    week_options = [
        {"key": week, "label": week_option_label(week, week_end)}
        for week, week_end in game_week_ends(df).items()
    ] or [{"key": week, "label": f"{week} - Start of season"} for week in sorted_weeks]

    title_method = "Colley"

    line_colors = plot_line_colors(teams, roster)
    abbreviations = roster.abbreviations if roster else {}
    plot_data = get_plotly_html(
        weekly_records, teams, f"MHC {title_method} Ratings Plot", f"{title_method} Rating", "rating",
        line_colors, abbreviations=abbreviations,
    )
    rank_plot_data = get_plotly_html(
        game_weeks, teams, "Rankings Progress", "Rank", "rank", line_colors, include_plotlyjs=False,
        abbreviations=abbreviations,
    )
    sos_plot_data = get_plotly_html(
        weekly_records, teams, "Strength of Schedule Progress", "SOS", "sos", line_colors,
        include_plotlyjs=False, abbreviations=abbreviations,
    )

    # Format the dataframe for display
    # Fill NA values with empty strings or reasonable defaults
    display_df = df.copy()
    display_df["Date"] = display_df["Date"].dt.strftime("%Y-%m-%d")
    display_df = display_df.fillna("")
    games_data = display_df.to_dict(orient="records")

    matrix_rank_by_team = {record.team: record.rank for record in table_weeks[sorted_weeks[-1]]}
    matrix_teams = sorted(teams, key=matrix_rank_by_team.__getitem__)
    team_indices = {team: index for index, team in enumerate(teams)}
    matrix_indices = [team_indices[team] for team in matrix_teams]
    matrix_details = [[details[i][j] for j in matrix_indices] for i in matrix_indices]
    matrix_labels = [abbreviations.get(team, team) for team in matrix_teams]

    html_content = template.render(
        date=date_str,
        league=league_name(roster),
        details=details,
        teams=teams,
        matrix_details=matrix_details,
        matrix_teams=matrix_teams,
        matrix_labels=matrix_labels,
        plot_data=plot_data,
        rank_plot_data=rank_plot_data,
        sos_plot_data=sos_plot_data,
        all_weeks_data=all_weeks_data,
        team_logo_data=logo_data_by_team,
        sorted_weeks=sorted_weeks,
        week_options=week_options,
        title_method=title_method,
        games_data=games_data,
        schedule_url=safe_http_url(roster.schedule_url) if roster else ""
    )

    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_content)

def generate_team_reports(
    date_str: str,
    rankings: list,
    team_logs: dict,
    output_path: str,
    roster: Roster | None = None,
    looking_ahead: Mapping[str, TeamLookingAhead] | None = None,
    future_logs: Mapping[str, list[dict[str, object]]] | None = None,
) -> None:
    """Generates the HTML team reports; `roster` adds each team's GameSheet page link and the division name."""
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR))
    template = env.get_template("team_reports.html")

    team_names = sorted(team_logs.keys())
    logo_data_by_team = _team_logo_data(team_names, roster)

    teams_data = []
    for tname in team_names:
        record = next((r for r in rankings if r.team == tname), None)
        logs = team_logs[tname]
        team = roster.find(tname) if roster else None
        outlook = looking_ahead.get(tname) if looking_ahead else None
        team_future_logs = future_logs.get(tname, []) if future_logs else []

        plot_html = get_team_gd_plot_html(logs, tname)
        rating_sos_plot_html = get_team_rating_sos_plot_html(logs, tname)

        team_dict = {
            "name": tname,
            "logo_data": logo_data_by_team.get(tname, ""),
            "anchor": team_anchor(tname),
            "gamesheet_url": safe_http_url(team.url) if team else "",
            "rank": record.rank if record else "-",
            "rating": record.rating if record else 0.0,
            "w": record.wins + record.ot_wins if record else 0,
            "l": record.losses + record.ot_losses if record else 0,
            "t": record.t if record else 0,
            "sos": record.sos if record else 0.0,
            "gf": record.gf if record else 0,
            "ga": record.ga if record else 0,
            "logs": logs,
            "future_logs": team_future_logs,
            "next_opponent": team_future_logs[0]["opponent"] if team_future_logs else None,
            "looking_ahead_rating_range": _format_range(outlook.rating_range) if outlook else "-",
            "looking_ahead_rank_range": _format_range(outlook.rank_range, 0) if outlook else "-",
            "sosf": f"{outlook.sosf:.4f}" if outlook and outlook.sosf is not None else "-",
            "sosp": f"{outlook.sosp:.4f}" if outlook and outlook.sosp is not None else "-",
            "plot_html": plot_html,
            "rating_sos_plot_html": rating_sos_plot_html
        }
        teams_data.append(team_dict)

    title_method = "Colley Matrix"

    html_out = template.render(
        date=date_str,
        league=league_name(roster),
        team_names=team_names,
        teams_data=teams_data,
        title_method=title_method,
        plotly_version=get_plotlyjs_version(),
    )

    with open(output_path, 'w', encoding='utf-8') as f:
        f.write(html_out)


def generate_looking_ahead_report(
    date_str: str,
    rankings: list[TeamRecord],
    weekly_records: Dict[str, List[TeamRecord]],
    teams: List[str],
    looking_ahead: Mapping[str, TeamLookingAhead],
    output_path: str | Path,
    roster: Roster | None = None,
    upcoming_games: Sequence[ScheduledGame] = (),
) -> None:
    """Write a standings and weekly-chart report with next-week projection ranges."""
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
    template = env.get_template("looking_ahead.html")
    line_colors = plot_line_colors(teams, roster)
    abbreviations = roster.abbreviations if roster else {}

    charts = {
        "rating_plot_data": get_plotly_html(
            weekly_records, teams, "Ratings with Look Ahead", "Rating", "rating",
            line_colors, abbreviations=abbreviations, outlooks=looking_ahead,
        ),
        "rank_plot_data": get_plotly_html(
            weekly_records, teams, "Rankings Progress with Look Ahead", "Rank", "rank",
            line_colors, include_plotlyjs=False, abbreviations=abbreviations, outlooks=looking_ahead,
        ),
        "sos_plot_data": get_plotly_html(
            weekly_records, teams, "Strength of Schedule with Look Ahead", "SOS", "sos",
            line_colors, include_plotlyjs=False, abbreviations=abbreviations, outlooks=looking_ahead,
        ),
    }

    rows = []
    for record in rankings:
        outlook = looking_ahead.get(record.team)
        rows.append({
            "rank": record.rank,
            "team_html": team_cell_html(record.team),
            "gp": record.gp,
            "rating": f"{record.rating:.4f}",
            "sos": f"{record.sos:.4f}",
            "rating_range": _format_range(outlook.rating_range) if outlook else "-",
            "sos_range": _format_range(outlook.sos_range) if outlook else "-",
            "rank_range": _format_range(outlook.rank_range, 0) if outlook else "-",
            "sosf": f"{outlook.sosf:.4f}" if outlook and outlook.sosf is not None else "-",
            "sosp": f"{outlook.sosp:.4f}" if outlook and outlook.sosp is not None else "-",
        })

    html = template.render(
        league=league_name(roster),
        date=date_str,
        rows=rows,
        upcoming_games=_scheduled_game_rows(upcoming_games, roster),
        **charts,
    )
    Path(output_path).write_text(html, encoding="utf-8")


def generate_end_of_season_look_ahead_report(
    date_str: str,
    rankings: list[TeamRecord],
    weekly_records: Dict[str, List[TeamRecord]],
    teams: List[str],
    details: Any,
    projection_weeks: list[EndOfSeasonProjectionWeek],
    upcoming_games: Sequence[ScheduledGame],
    output_path: str | Path,
    roster: Roster | None = None,
) -> None:
    """Write the final projection, projection charts, game logs and future-game matrix."""
    env = Environment(loader=FileSystemLoader(TEMPLATE_DIR), autoescape=True)
    template = env.get_template("end_of_season_look_ahead.html")
    line_colors = plot_line_colors(teams, roster)
    abbreviations = roster.abbreviations if roster else {}
    available_weeks = [week for week in projection_weeks if week.team_ranges is not None]
    projection_labels = [f"{week.label} ({week.projection_date})" for week in available_weeks]

    def chart_ranges(attribute: str) -> dict[str, dict[str, tuple[float, float]]]:
        return {
            team: {
                label: getattr(week.team_ranges[team], attribute)
                for label, week in zip(projection_labels, available_weeks)
                if week.team_ranges is not None and team in week.team_ranges
            }
            for team in teams
        }

    charts = {
        "rating_plot_data": get_plotly_html(
            weekly_records,
            teams,
            "Ratings with End of Season Projections",
            "Rating",
            "rating",
            line_colors,
            abbreviations=abbreviations,
            weekly_outlooks=chart_ranges("rating_range"),
            weekly_projection_labels=projection_labels,
        ),
        "rank_plot_data": get_plotly_html(
            weekly_records,
            teams,
            "Rankings Progress with End of Season Projections",
            "Rank",
            "rank",
            line_colors,
            include_plotlyjs=False,
            abbreviations=abbreviations,
            weekly_outlooks=chart_ranges("rank_range"),
            weekly_projection_labels=projection_labels,
        ),
        "sos_plot_data": get_plotly_html(
            weekly_records,
            teams,
            "Strength of Schedule with End of Season Projections",
            "SOS",
            "sos",
            line_colors,
            include_plotlyjs=False,
            abbreviations=abbreviations,
            weekly_outlooks=chart_ranges("sos_range"),
            weekly_projection_labels=projection_labels,
        ),
    }

    final_projection_week = projection_weeks[-1] if projection_weeks else None
    final_week = {
        "label": final_projection_week.label,
        "projection_date": final_projection_week.projection_date,
        "scenario_count": f"{final_projection_week.scenario_count:,}",
        "available": final_projection_week.team_ranges is not None,
    } if final_projection_week else None

    rows = []
    for record in rankings:
        final_ranges = (
            final_projection_week.team_ranges.get(record.team)
            if final_projection_week and final_projection_week.team_ranges is not None
            else None
        )
        rows.append({
            "rank": record.rank,
            "team_html": team_cell_html(record.team),
            "gp": record.gp,
            "rating": f"{record.rating:.4f}",
            "sos": f"{record.sos:.4f}",
            "projection_available": final_ranges is not None,
            "rank_range": _format_range(final_ranges.rank_range, 0) if final_ranges else "-",
            "rating_range": _format_range(final_ranges.rating_range) if final_ranges else "-",
            "sos_range": _format_range(final_ranges.sos_range) if final_ranges else "-",
        })

    matrix_teams, matrix_rows = _end_of_season_matrix(details, teams, rankings, upcoming_games, roster)
    html = template.render(
        league=league_name(roster),
        date=date_str,
        rows=rows,
        final_week=final_week,
        scenario_cap=f"{MAX_EXACT_PROJECTION_SCENARIOS:,}",
        upcoming_games=_scheduled_game_rows(upcoming_games, roster),
        matrix_teams=matrix_teams,
        matrix_rows=matrix_rows,
        **charts,
    )
    Path(output_path).write_text(html, encoding="utf-8")


def _format_range(bounds: tuple[float, float] | tuple[int, int] | None, precision: int = 4) -> str:
    """Format a projected lower/upper bound pair, or a dash when unavailable."""
    if bounds is None:
        return "-"
    return f"{bounds[0]:.{precision}f} - {bounds[1]:.{precision}f}"
