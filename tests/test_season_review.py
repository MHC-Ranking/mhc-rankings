"""Tests for the standalone schedule and strength-of-schedule review."""

import re
from pathlib import Path

import pandas as pd
import pytest

from mhc_rankings.models import TeamRecord
from mhc_rankings.rankings_math import compute_final_rankings
from mhc_rankings.scraper import ScheduledGame
from mhc_rankings.season_review import (
    _read_game_week_six_order,
    _sos_line_plot,
    _sos_rating_scatter,
    generate_season_review_report,
)
from mhc_rankings.teams import Roster, Team

TEAM_ORDER = (
    "Winston Churchill",
    "Walter Johnson",
    "Sherwood",
    "Silver Spring",
    "Rockville-Magruder",
    "Central MOCO",
    "Walt Whitman",
    "DC Stars",
    "Bethesda-Chevy Chase",
    "Richard Montgomery",
    "Upper Montgomery",
)


def _review_inputs(
    team_names: tuple[str, ...] = TEAM_ORDER,
) -> tuple[pd.DataFrame, Roster, list[ScheduledGame]]:
    roster = Roster(
        [
            Team(name=name, abbreviation=f"T{index}", url="", colors=("#123456",))
            for index, name in enumerate(team_names, start=1)
        ],
        division="Varsity",
    )
    games = pd.DataFrame(
        [
            {
                "Date": date,
                "Away Team": team_names[index],
                "Home Team": team_names[index + 1],
                "Away Score": 3,
                "Home Score": 1,
                "Overtime": "No",
                "Game ID": f"played-{index}",
            }
            for index, date in enumerate(pd.date_range("2026-10-05", periods=7, freq="7D"))
        ]
    )
    games.loc[6, ["Away Team", "Home Team"]] = [
        team_names[10],
        team_names[0],
    ]
    scheduled = ScheduledGame(
        "Nov 16, 2026",
        team_names[0],
        team_names[1],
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

    generate_season_review_report(games, roster, scheduled, output, TEAM_ORDER)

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

    assert _table_rows(html, "game-week-6-fixed-order") == list(TEAM_ORDER)
    assert len(week_six_rankings) == len(TEAM_ORDER)
    assert _table_rows(html, "game-week-6-rank-order") == expected_week_six_order
    assert _table_rows(html, "full-season-post-week-6-rank") == expected_week_six_order
    assert _table_rows(html, "full-season-current-rank") == expected_current_order
    assert html.index('id="full-season-post-week-6-rank"') < html.index(
        'id="full-season-current-rank"'
    )
    assert "Full Season Game Matrix - Post Game Week 6 Ranking" in html

    full_matrix = re.search(
        r'<table id="full-season-current-rank".*?</table>',
        html,
        flags=re.DOTALL,
    )
    assert full_matrix is not None
    assert full_matrix.group().count('class="g2 after-week-six"') == 2
    assert full_matrix.group().count('class="g1 after-week-six"') == 2
    assert re.search(
        r'class="g2 after-week-six"\s+title="[^"]+: 1 played, 1 upcoming">2</td>',
        full_matrix.group(),
    )
    assert "1 played, 1 upcoming" in full_matrix.group()
    assert "Purple cells include games after Game Week 6." in html

    assert "Game Week 6, ending Nov 15, 2026" in html
    assert "mhc_season_review.html" not in html
    assert 'href="mhc_rankings_report.html"' in html
    assert 'href="mhc_team_reports.html"' in html
    assert 'href="mhc_look_ahead_report.html"' in html
    assert 'href="mhc_playoffs.html"' in html
    assert '"dragmode":false' in html
    assert '"displayModeBar": false' in html
    assert '"doubleClick": false' in html


def test_game_week_six_order_supports_legacy_rosters_with_additional_teams(
    tmp_path: Path,
) -> None:
    """A season-specific order can include teams absent from the current roster."""
    team_names = tuple(
        team for team in TEAM_ORDER if team != "Central MOCO"
    ) + ("Wootton", "NWQO")
    games, roster, scheduled = _review_inputs(team_names)
    output = tmp_path / "legacy_season_review.html"

    order = [
        team for team in TEAM_ORDER if team in team_names
    ] + ["Wootton", "NWQO"]
    generate_season_review_report(games, roster, scheduled, output, order)

    html = output.read_text(encoding="utf-8")
    assert _table_rows(html, "game-week-6-fixed-order") == order
    assert len(_table_rows(html, "game-week-6-fixed-order")) == len(team_names)


def test_read_game_week_six_order_ignores_blank_and_comment_lines(tmp_path: Path) -> None:
    path = tmp_path / "default_team_order.txt"
    path.write_text(
        "# Approximate prior-season finish\n\n" + "\n".join(TEAM_ORDER) + "\n",
        encoding="utf-8",
    )

    assert _read_game_week_six_order(path, TEAM_ORDER) == list(TEAM_ORDER)


def test_read_game_week_six_order_rejects_duplicates_and_incomplete_rosters(
    tmp_path: Path,
) -> None:
    path = tmp_path / "default_team_order.txt"
    path.write_text("\n".join((*TEAM_ORDER, TEAM_ORDER[0])), encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        _read_game_week_six_order(path, TEAM_ORDER)

    path.write_text("\n".join(TEAM_ORDER[:-1]), encoding="utf-8")
    with pytest.raises(ValueError, match="missing"):
        _read_game_week_six_order(path, TEAM_ORDER)


def test_read_game_week_six_order_rejects_unknown_teams_and_missing_file(
    tmp_path: Path,
) -> None:
    path = tmp_path / "default_team_order.txt"
    path.write_text("\n".join((*TEAM_ORDER[:-1], "Unknown Team")), encoding="utf-8")
    with pytest.raises(ValueError, match="not in teams.toml"):
        _read_game_week_six_order(path, TEAM_ORDER)

    path.unlink()
    with pytest.raises(ValueError, match="not found"):
        _read_game_week_six_order(path, TEAM_ORDER)
