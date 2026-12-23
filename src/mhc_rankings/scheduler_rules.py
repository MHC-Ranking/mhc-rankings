"""Single source of truth for the MHC matchup scheduling policy."""

from dataclasses import dataclass
from itertools import combinations
from typing import Sequence


@dataclass(frozen=True)
class SchedulingRules:
    """Hard limits and preferences applied by both scheduler phases."""

    upper_division_size: int = 5
    default_protected_group_size: int = 3
    allowed_protected_group_sizes: tuple[int, ...] = (2, 3, 4)
    target_games_per_team: int = 10
    max_pairings_per_half: int = 1
    max_pairings_per_season: int = 2
    close_rank_distance: int = 3
    first_half_cutoff_week: int = 6


RULES = SchedulingRules()

OPTIMIZATION_PRIORITIES = (
    "middle_opponent_coverage",
    "middle_coverage_balance",
    "overall_unique_matchups",
    "close_rank_return_matchups",
    "smallest_close_rank_gap",
)


def validate_protected_group_size(size: int, team_count: int) -> None:
    """Reject unsupported or overlapping top/bottom group sizes."""
    if size not in RULES.allowed_protected_group_sizes:
        allowed = ", ".join(str(value) for value in RULES.allowed_protected_group_sizes)
        raise ValueError(f"Protected group size must be one of: {allowed}.")
    if 2 * size >= team_count:
        raise ValueError("Top and bottom protected groups must not overlap.")


def protected_groups(
    ranked_teams: Sequence[str],
    size: int,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return top and bottom protected team sets from a rank-ordered team list."""
    validate_protected_group_size(size, len(ranked_teams))
    return frozenset(ranked_teams[:size]), frozenset(ranked_teams[-size:])


def is_protected_pair(team_a: str, team_b: str, top: frozenset[str], bottom: frozenset[str]) -> bool:
    """Return whether a pairing crosses the protected top and bottom groups."""
    return (team_a in top and team_b in bottom) or (team_b in top and team_a in bottom)


def pair_key(team_a: str, team_b: str) -> tuple[str, str]:
    """Return a stable, direction-independent key for a matchup."""
    if team_a == team_b:
        raise ValueError("A team cannot play itself.")
    return tuple(sorted((team_a, team_b)))


def unique_pairs(teams: Sequence[str]) -> list[tuple[str, str]]:
    """Return each unordered team pairing once."""
    return list(combinations(teams, 2))
