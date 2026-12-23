"""Tests for the standalone schedule and strength-of-schedule review."""

import re
from pathlib import Path

import pandas as pd

from mhc_rankings.models import TeamRecord
from mhc_rankings.rankings_math import compute_final_rankings
from mhc_rankings.scraper import ScheduledGame
from mhc_rankings.season_review import (
    GAME_WEEK_SIX_ORDER,
    _sos_line_plot,
    _sos_rating_scatter,
    generate_season_review_report,
)
from mhc_rankings.teams import Roster, Team


def _review_inputs() -> tuple[pd.DataFrame, Roster, list[ScheduledGame]]:
    roster = Roster(
        [
            Team(name=name, abbreviation=f"T{index}", url="", colors=("#123456",))
            for index, name in enumerate(GAME_WEEK_SIX_ORDER, start=1)
        ],
        division="Varsity",
    )
    games = pd.DataFrame(
        [
            {
                "Date": date,
                "Away Team": GAME_WEEK_SIX_ORDER[index],
                "Home Team": GAME_WEEK_SIX_ORDER[index + 1],
                "Away Score": 3,
                "Home Score": 1,
                "Overtime": "No",
                "Game ID": f"played-{index}",
            }
            for index, date in enumerate(pd.date_range("2026-10-05", periods=7, freq="7D"))
        ]
    )
    games.loc[6, ["Away Team", "Home Team"]] = [
        GAME_WEEK_SIX_ORDER[10],
        GAME_WEEK_SIX_ORDER[0],
    ]
    scheduled = ScheduledGame(
        "Nov 16, 2026",
        GAME_WEEK_SIX_ORDER[0],
        GAME_WEEK_SIX_ORDER[1],
        "Rink",
        "upcoming-1",
    )
    return games, roster, [scheduled, scheduled]


def _table_rows(html: str, table_id: str) -> list[str]:
    table = re.search(
        rf'<table id="{table_id}".*?</table>',
        html,
        flags=re.DOTALL,
    )
    assert table is not None
    return re.findall(r'<th scope="row" title="([^"]+)">', table.group())


def test_sos_line_plot_orders_teams_from_lowest_to_highest() -> None:
    html = _sos_line_plot([
        TeamRecord(team="B", sos=0.8),
        TeamRecord(team="C", sos=0.2),
        TeamRecord(team="A", sos=0.2),
    ])

    assert '"x":["A","C","B"]' in html
    assert '"dragmode":false' in html
    assert '"displayModeBar": false' in html
    assert '"scrollZoom": false' in html


def test_sos_rating_scatter_uses_sos_and_current_rating_axes() -> None:
    html = _sos_rating_scatter([
        TeamRecord(team="A", sos=0.25, rating=0.75),
        TeamRecord(team="B", sos=0.75, rating=0.25),
    ])

    assert '"x":[0.25,0.75]' in html
    assert '"y":[0.75,0.25]' in html
    assert "Strength of Schedule (SOS)" in html
    assert "Current Rating" in html


def test_season_review_has_week_six_snapshots_and_deduplicated_future_matrix(tmp_path: Path) -> None:
    games, roster, scheduled = _review_inputs()
    output = tmp_path / "season_review.html"

    generate_season_review_report(games, roster, scheduled, output)

    html = output.read_text(encoding="utf-8")
    through_week_six = games[games["Date"] <= pd.Timestamp("2026-11-15")]
    week_six_rankings, _, _ = compute_final_rankings(
        through_week_six,
        abbreviations=roster.abbreviations,
        extra_teams=[team.name for team in roster.teams],
    )
    expected_week_six_order = [
        record.team
        for record in compute_final_rankings(
            through_week_six,
            abbreviations=roster.abbreviations,
            extra_teams=[team.name for team in roster.teams],
        )[0]
    ]
    expected_current_order = [
        record.team
        for record in compute_final_rankings(
            games,
            abbreviations=roster.abbreviations,
            extra_teams=[team.name for team in roster.teams],
        )[0]
    ]

    assert _table_rows(html, "game-week-6-fixed-order") == list(GAME_WEEK_SIX_ORDER)
    assert len(week_six_rankings) == len(GAME_WEEK_SIX_ORDER)
    assert _table_rows(html, "game-week-6-rank-order") == expected_week_six_order
    assert _table_rows(html, "full-season-current-rank") == expected_current_order

    full_matrix = re.search(
        r'<table id="full-season-current-rank".*?</table>',
        html,
        flags=re.DOTALL,
    )
    assert full_matrix is not None
    assert full_matrix.group().count('class="g2 upcoming"') == 2
    assert "1 played, 1 upcoming" in full_matrix.group()

    assert "Game Week 6, ending Nov 15, 2026" in html
    assert "mhc_season_review.html" not in html
    assert '"dragmode":false' in html
    assert '"displayModeBar": false' in html
    assert '"doubleClick": false' in html
