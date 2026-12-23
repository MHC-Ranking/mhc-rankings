"""Tests for the two-phase matchup scheduler."""

from collections import Counter
from pathlib import Path

import pytest
import pandas as pd

from mhc_rankings.models import TeamRecord
from mhc_rankings import scheduler
from mhc_rankings.scheduler import (
    Matchup,
    generate_first_half_matchups,
    generate_second_half_matchups,
    read_matchups,
    summarize_first_half,
    summarize_full_schedule,
    write_matchups,
)
from mhc_rankings.scheduler_rules import is_protected_pair, protected_groups
from mhc_rankings.teams import Roster, Team


def _teams() -> list[str]:
    return [f"Team {index:02d}" for index in range(1, 12)]


def _rankings(teams: list[str]) -> list[TeamRecord]:
    return [
        TeamRecord(team=team, rank=rank, rating=1 - rank / 20)
        for rank, team in enumerate(teams, start=1)
    ]


def test_first_half_is_single_round_robin_within_prior_rank_divisions() -> None:
    teams = _teams()
    matchups = generate_first_half_matchups(teams, protected_group_size=3)
    divisions = scheduler._division_assignments(teams)
    games_by_week = Counter(matchup.game_week for matchup in matchups)
    byes = []
    for week in range(1, 7):
        active = {
            team
            for matchup in matchups
            if matchup.game_week == week
            for team in (matchup.team_a, matchup.team_b)
        }
        byes.extend(set(teams) - active)

    assert len(matchups) == 30
    assert games_by_week == Counter({week: 5 for week in range(1, 7)})
    assert len(byes) == 6 and len(set(byes)) == 6
    assert all(matchup.team_a != matchup.team_b for matchup in matchups)
    assert len({matchup.key for matchup in matchups}) == len(matchups)
    assert sum(
        divisions[matchup.team_a] != divisions[matchup.team_b]
        for matchup in matchups
    ) == 5
    assert set(Counter(
        team for matchup in matchups for team in (matchup.team_a, matchup.team_b)
    ).values()) == {5, 6}
    home_counts = Counter(matchup.team_a for matchup in matchups)
    assert all(home_counts[team] >= 2 for team in teams)
    assert "Eligible within-division coverage: 25/25 matchups" in summarize_first_half(
        matchups,
        teams,
        protected_group_size=3,
    )


def test_second_half_meets_game_totals_and_optimizes_coverage_and_close_returns() -> None:
    teams = _teams()
    first_half = generate_first_half_matchups(teams, protected_group_size=3)
    rankings = _rankings(teams)

    second_half = generate_second_half_matchups(
        teams,
        first_half,
        rankings,
        protected_group_size=3,
    )

    assert len(second_half) == 25
    assert Counter(matchup.game_week for matchup in second_half) == Counter(
        {week: 5 for week in range(7, 12)}
    )
    assert len({matchup.key for matchup in second_half}) == len(second_half)
    season_counts = Counter(
        team
        for matchup in (*first_half, *second_half)
        for team in (matchup.team_a, matchup.team_b)
    )
    assert set(season_counts.values()) == {10}

    top, bottom = protected_groups(teams, 3)
    assert all(
        not is_protected_pair(matchup.team_a, matchup.team_b, top, bottom)
        for matchup in second_half
    )
    pair_counts = Counter(matchup.key for matchup in (*first_half, *second_half))
    assert max(pair_counts.values()) == 2
    assert len(pair_counts) == 43

    summary = summarize_full_schedule(
        first_half,
        second_half,
        teams,
        teams,
        rankings,
        protected_group_size=3,
    )
    assert "Hard rules: PASS" in summary
    assert "Teams finishing at exactly 10 games: 11/11" in summary
    assert "First-half eligible within-division coverage: 25/25" in summary
    assert "Teams with at least two first-half home games: 11/11" in summary
    assert "Teams finishing with exactly five home games: 11/11" in summary


def test_second_half_rejects_an_infeasible_first_half() -> None:
    teams = _teams()
    first_half = [Matchup(teams[0], team, 1) for team in teams[1:]]

    with pytest.raises(ValueError, match="must contain 30 games"):
        generate_second_half_matchups(
            teams,
            first_half,
            _rankings(teams),
            protected_group_size=3,
        )


def test_protected_group_size_must_be_supported() -> None:
    with pytest.raises(ValueError, match="one of: 2, 3, 4"):
        generate_first_half_matchups(_teams(), protected_group_size=5)


@pytest.mark.parametrize("group_size", [2, 3])
def test_each_supported_protected_group_size_produces_a_valid_second_half(
    group_size: int,
) -> None:
    teams = _teams()
    first_half = generate_first_half_matchups(teams, protected_group_size=group_size)
    second_half = generate_second_half_matchups(
        teams,
        first_half,
        _rankings(teams),
        protected_group_size=group_size,
    )
    top, bottom = protected_groups(teams, group_size)
    season_counts = Counter(
        team
        for matchup in (*first_half, *second_half)
        for team in (matchup.team_a, matchup.team_b)
    )

    assert set(season_counts.values()) == {10}
    assert len({matchup.key for matchup in second_half}) == len(second_half)
    assert all(
        not is_protected_pair(matchup.team_a, matchup.team_b, top, bottom)
        for matchup in second_half
    )


def test_group_size_four_reports_no_protected_week_six_matching() -> None:
    teams = _teams()
    with pytest.raises(ValueError, match="No first-half schedule can assign"):
        generate_first_half_matchups(teams, protected_group_size=4)


def test_matchup_tsv_round_trip_preserves_weeks_and_home_away(tmp_path: Path) -> None:
    matchups = [
        Matchup("Team A", "Team B", 1),
        Matchup("Team C", "Team D", 1),
        Matchup("Team A", "Team C", 2),
        Matchup("Team B", "Team D", 2),
    ]
    output = write_matchups(tmp_path / "nested" / "first.tsv", matchups, "First")

    assert output.read_text(encoding="utf-8").splitlines()[0] == (
        "Half\tGame Week\tHome Team\tAway Team"
    )
    assert read_matchups(output, ["Team A", "Team B", "Team C", "Team D"]) == matchups


def test_new_team_is_seeded_in_the_middle_and_assigned_to_the_lower_division(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous_names = [f"Returning {index:02d}" for index in range(1, 13)]
    current_names = [
        name for name in previous_names if name not in {previous_names[2], previous_names[10]}
    ] + ["Central MOCO"]
    previous_games = tmp_path / "previous.tsv"
    previous_games.write_text("placeholder", encoding="utf-8")
    current_path = tmp_path / "current" / "teams.toml"
    previous_path = tmp_path / "previous" / "teams.toml"
    current_roster = Roster([
        Team(name=name, abbreviation=name, url="", colors=("#123456",))
        for name in current_names
    ])
    previous_roster = Roster(
        [
            Team(name=name, abbreviation=name, url="", colors=("#123456",))
            for name in previous_names
        ],
        games_file=previous_games,
    )
    prior_rankings = [
        TeamRecord(team=name, rank=rank)
        for rank, name in enumerate(previous_names, start=1)
    ]
    monkeypatch.setattr(
        scheduler,
        "load_roster",
        lambda path: current_roster if Path(path) == current_path else previous_roster,
    )
    monkeypatch.setattr(
        scheduler,
        "load_games_data",
        lambda _: pd.DataFrame(columns=["Away Team", "Home Team"]),
    )
    monkeypatch.setattr(
        scheduler,
        "compute_final_rankings",
        lambda *args, **kwargs: (prior_rankings, None, previous_names),
    )

    rank_order = scheduler._rank_current_teams_from_prior_season(
        current_roster,
        previous_path,
    )
    divisions = scheduler._division_assignments(rank_order)

    assert rank_order[5] == "Central MOCO"
    assert divisions["Central MOCO"] == "Lower"
    assert sum(division == "Upper" for division in divisions.values()) == 5
