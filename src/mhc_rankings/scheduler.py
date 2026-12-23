"""Generate MHC season matchups in two phases."""

import argparse
import csv
import sys
from collections import Counter, deque
from dataclasses import dataclass
from functools import lru_cache
from itertools import combinations
from pathlib import Path
from typing import Sequence

import pandas as pd

from .io import load_games_data
from .models import TeamRecord
from .rankings_math import compute_final_rankings, game_week_ends
from .scheduler_rules import (
    OPTIMIZATION_PRIORITIES,
    RULES,
    is_protected_pair,
    pair_key,
    protected_groups,
    unique_pairs,
    validate_protected_group_size,
)
from .teams import Roster, UnknownTeamError, load_roster

MATCHUP_COLUMNS = ("Half", "Game Week", "Home Team", "Away Team")


@dataclass(frozen=True)
class Matchup:
    """A home/away matchup assigned to a game week."""

    team_a: str
    team_b: str
    game_week: int = 1

    @property
    def key(self) -> tuple[str, str]:
        """Return the direction-independent key for this matchup."""
        return pair_key(self.team_a, self.team_b)


@dataclass(frozen=True)
class _MatchingObjective:
    """Lexicographic score for the second-half optimization goals."""

    middle_coverage: int
    middle_balance: int
    unique_matchups: int
    close_returns: int
    negative_rank_gap: int

    def key(self) -> tuple[int, ...]:
        values = {
            "middle_opponent_coverage": self.middle_coverage,
            "middle_coverage_balance": self.middle_balance,
            "overall_unique_matchups": self.unique_matchups,
            "close_rank_return_matchups": self.close_returns,
            "smallest_close_rank_gap": self.negative_rank_gap,
        }
        return tuple(values[priority] for priority in OPTIMIZATION_PRIORITIES)


def _canonicalize_games(df: pd.DataFrame, roster: Roster) -> pd.DataFrame:
    """Resolve each game name to its canonical roster team."""
    result = df.copy()
    try:
        for column in ("Away Team", "Home Team"):
            result[column] = result[column].map(
                lambda name: roster.resolve(name).name,
                na_action="ignore",
            )
    except UnknownTeamError as exc:
        raise ValueError(str(exc)) from exc
    return result


def _rank_current_teams_from_prior_season(
    current_roster: Roster,
    previous_teams_file: str | Path,
) -> list[str]:
    """Order current teams by prior results, inserting new teams at the midpoint."""
    previous_roster = load_roster(previous_teams_file)
    if not previous_roster.games_file or not previous_roster.games_file.is_file():
        raise ValueError(f"No existing games_file is configured in {previous_teams_file}.")

    previous_games = _canonicalize_games(
        load_games_data(previous_roster.games_file),
        previous_roster,
    )
    prior_rankings, _, _ = compute_final_rankings(
        previous_games,
        abbreviations=previous_roster.abbreviations,
        extra_teams=[team.name for team in previous_roster.teams],
    )
    current_names = {team.name for team in current_roster.teams}
    ranked_current: list[str] = []
    for record in prior_rankings:
        current_team = current_roster.find(record.team)
        if current_team and current_team.name in current_names and current_team.name not in ranked_current:
            ranked_current.append(current_team.name)

    new_teams = sorted(current_names - set(ranked_current))
    midpoint = len(current_names) // 2
    return ranked_current[:midpoint] + new_teams + ranked_current[midpoint:]


def _division_assignments(ranked_teams: Sequence[str]) -> dict[str, str]:
    """Place the highest prior-year ranked teams in the configured upper division."""
    if len(ranked_teams) <= RULES.upper_division_size:
        raise ValueError(
            f"The current roster must have more than {RULES.upper_division_size} teams."
        )
    upper = set(ranked_teams[:RULES.upper_division_size])
    return {team: "Upper" if team in upper else "Lower" for team in ranked_teams}


def _round_robin_rounds(teams: Sequence[str]) -> list[list[tuple[str, str]]]:
    """Return one round-robin game list per week, with a rotating bye if needed."""
    rotation: list[str | None] = list(teams)
    if len(rotation) % 2:
        rotation.append(None)
    rounds: list[list[tuple[str, str]]] = []
    for _ in range(len(rotation) - 1):
        games = []
        for index in range(len(rotation) // 2):
            team_a, team_b = rotation[index], rotation[-index - 1]
            if team_a is not None and team_b is not None:
                games.append((team_a, team_b))
        rounds.append(games)
        rotation = [rotation[0], rotation[-1], *rotation[1:-1]]
    return rounds


def _orient_matchups(
    scheduled_pairs: Sequence[tuple[int, str, str]],
    home_targets: dict[str, int],
) -> list[Matchup] | None:
    """Assign one home team per game while meeting every team's home target."""
    if sum(home_targets.values()) != len(scheduled_pairs):
        return None
    teams = tuple(home_targets)
    game_count = len(scheduled_pairs)
    source = 0
    game_start = 1
    team_start = game_start + game_count
    sink = team_start + len(teams)
    node_count = sink + 1
    capacities: list[dict[int, int]] = [{} for _ in range(node_count)]
    neighbors: list[list[int]] = [[] for _ in range(node_count)]

    def add_edge(start: int, end: int, capacity: int) -> None:
        capacities[start][end] = capacity
        capacities[end].setdefault(start, 0)
        neighbors[start].append(end)
        neighbors[end].append(start)

    team_nodes = {team: team_start + index for index, team in enumerate(teams)}
    for game_index, (_, team_a, team_b) in enumerate(scheduled_pairs):
        game_node = game_start + game_index
        add_edge(source, game_node, 1)
        add_edge(game_node, team_nodes[team_a], 1)
        add_edge(game_node, team_nodes[team_b], 1)
    for team, target in home_targets.items():
        if target < 0:
            return None
        add_edge(team_nodes[team], sink, target)

    flow = 0
    while True:
        parent = [-1] * node_count
        parent[source] = source
        queue = deque([source])
        while queue and parent[sink] == -1:
            node = queue.popleft()
            for neighbor in neighbors[node]:
                if capacities[node].get(neighbor, 0) > 0 and parent[neighbor] == -1:
                    parent[neighbor] = node
                    queue.append(neighbor)
        if parent[sink] == -1:
            break
        node = sink
        while node != source:
            previous = parent[node]
            capacities[previous][node] -= 1
            capacities[node][previous] += 1
            node = previous
        flow += 1
    if flow != game_count:
        return None

    oriented: list[Matchup] = []
    for game_index, (game_week, team_a, team_b) in enumerate(scheduled_pairs):
        game_node = game_start + game_index
        home_team = next(
            team
            for team in (team_a, team_b)
            if capacities[team_nodes[team]].get(game_node, 0) == 1
        )
        away_team = team_b if home_team == team_a else team_a
        oriented.append(Matchup(home_team, away_team, game_week))
    return oriented


def _balanced_first_half_orientation(
    scheduled_pairs: Sequence[tuple[int, str, str]],
    teams: Sequence[str],
) -> list[Matchup] | None:
    """Balance first-half home counts at two or three per team."""
    games_by_team = Counter(team for _, a, b in scheduled_pairs for team in (a, b))
    targets = {
        team: 3 if games_by_team[team] == 6 else 2
        for team in teams
    }
    upgrades = len(scheduled_pairs) - sum(targets.values())
    eligible = [team for team in teams if games_by_team[team] == 5]
    for upgraded in combinations(eligible, upgrades):
        candidate = targets.copy()
        for team in upgraded:
            candidate[team] = 3
        oriented = _orient_matchups(scheduled_pairs, candidate)
        if oriented is not None:
            return oriented
    return None


def _week_six_cross_matchings(
    upper: Sequence[str],
    lower: Sequence[str],
    top: frozenset[str],
    bottom: frozenset[str],
):
    """Yield matchings that cross every upper team to a distinct eligible lower team."""
    for bye_team in lower:
        available_lower = set(lower) - {bye_team}

        def match_remaining(
            remaining_upper: tuple[str, ...],
            remaining_lower: frozenset[str],
            chosen: tuple[tuple[str, str], ...],
        ):
            if not remaining_upper:
                yield chosen
                return
            team = min(
                remaining_upper,
                key=lambda upper_team: sum(
                    not is_protected_pair(upper_team, lower_team, top, bottom)
                    for lower_team in remaining_lower
                ),
            )
            next_upper = tuple(value for value in remaining_upper if value != team)
            for opponent in sorted(remaining_lower):
                if is_protected_pair(team, opponent, top, bottom):
                    continue
                yield from match_remaining(
                    next_upper,
                    remaining_lower - {opponent},
                    (*chosen, (team, opponent)),
                )

        yield from match_remaining(tuple(upper), frozenset(available_lower), ())


def generate_first_half_matchups(
    ranked_teams: Sequence[str],
    protected_group_size: int = RULES.default_protected_group_size,
) -> list[Matchup]:
    """Schedule division round robins, then one cross-division game week."""
    validate_protected_group_size(protected_group_size, len(ranked_teams))
    top, bottom = protected_groups(ranked_teams, protected_group_size)
    upper = list(ranked_teams[:RULES.upper_division_size])
    lower = list(ranked_teams[RULES.upper_division_size:])
    upper_rounds = _round_robin_rounds(upper)
    lower_rounds = _round_robin_rounds(lower)
    if len(upper_rounds) != 5 or len(lower_rounds) != 5 or len(lower) < 5:
        raise ValueError("The scheduled first half requires five upper and at least five lower teams.")

    scheduled_pairs = [
        (week, team_a, team_b)
        for week, (upper_games, lower_games) in enumerate(
            zip(upper_rounds, lower_rounds, strict=True),
            start=1,
        )
        for team_a, team_b in (*upper_games, *lower_games)
    ]
    for cross_matchups in _week_six_cross_matchings(upper, lower, top, bottom):
        week_six_pairs = [(6, team_a, team_b) for team_a, team_b in cross_matchups]
        oriented = _balanced_first_half_orientation(
            (*scheduled_pairs, *week_six_pairs),
            ranked_teams,
        )
        if oriented is not None:
            return oriented
    raise ValueError(
        "No first-half schedule can assign a protected-group-safe cross-division matchup "
        "to each upper-division team in Game Week 6 while balancing home games."
    )


def _best_b_matching(
    teams: Sequence[str],
    required_games: dict[str, int],
    candidates: set[tuple[str, str]],
    first_half_pairs: set[tuple[str, str]],
    middle_teams: set[str],
    ranks: dict[str, int],
) -> list[Matchup]:
    """Find the best exact degree-constrained second-half matchup set."""
    team_order = tuple(sorted(
        teams,
        key=lambda team: (
            sum(team in pair for pair in candidates),
            -required_games[team],
            team,
        ),
    ))
    indices = {team: index for index, team in enumerate(team_order)}
    candidate_indices = {
        (min(indices[a], indices[b]), max(indices[a], indices[b]))
        for a, b in candidates
    }
    prior_opponents: dict[str, set[str]] = {team: set() for team in middle_teams}
    for team_a, team_b in first_half_pairs:
        if team_a in prior_opponents:
            prior_opponents[team_a].add(team_b)
        if team_b in prior_opponents:
            prior_opponents[team_b].add(team_a)
    max_prior_coverage = max((len(opponents) for opponents in prior_opponents.values()), default=0)

    initial = tuple(required_games[team] for team in team_order)
    team_count = len(team_order)

    def matchup_increment(
        team_a: str,
        team_b: str,
    ) -> tuple[int, int, int, int, int]:
        """Return middle coverage, fairness, uniqueness, and close-return score increments."""
        pair = pair_key(team_a, team_b)
        if pair in first_half_pairs:
            gap = abs(ranks[team_a] - ranks[team_b])
            if gap <= RULES.close_rank_distance:
                return 0, 0, 0, 1, -gap
            return 0, 0, 0, 0, 0
        middle = [team for team in (team_a, team_b) if team in middle_teams]
        balance = sum(max_prior_coverage - len(prior_opponents[team]) for team in middle)
        return len(middle), balance, 1, 0, 0

    def capacity_is_sufficient(position: int, residual: tuple[int, ...]) -> bool:
        """Apply degree and cut-capacity bounds before branching."""
        active = list(range(position, team_count))
        if sum(residual[index] for index in active) % 2:
            return False
        for index in active:
            available = sum(
                residual[other] > 0
                and (min(index, other), max(index, other)) in candidate_indices
                for other in active
                if other != index
            )
            if residual[index] > available:
                return False

        remaining = ((1 << team_count) - 1) ^ ((1 << position) - 1)
        subset = (remaining - 1) & remaining
        while subset:
            inside = [index for index in active if subset & (1 << index)]
            outside = [index for index in active if not subset & (1 << index)]
            if outside:
                internal_edges = sum(
                    (min(i, j), max(i, j)) in candidate_indices
                    for i, j in combinations(inside, 2)
                    if residual[i] > 0 and residual[j] > 0
                )
                crossing_edges = sum(
                    (min(i, j), max(i, j)) in candidate_indices
                    for i in inside
                    for j in outside
                    if residual[i] > 0 and residual[j] > 0
                )
                inside_need = sum(residual[index] for index in inside)
                outside_capacity = sum(residual[index] for index in outside)
                max_inside_degree = 2 * internal_edges + min(crossing_edges, outside_capacity)
                if inside_need > max_inside_degree:
                    return False
            subset = (subset - 1) & remaining
        return True

    @lru_cache(maxsize=None)
    def search(
        position: int,
        residual: tuple[int, ...],
    ) -> tuple[_MatchingObjective, tuple[tuple[str, str], ...]] | None:
        if position == team_count:
            if any(residual):
                return None
            return _MatchingObjective(0, 0, 0, 0, 0), ()
        needed = residual[position]
        neighbors = [
            j for j in range(position + 1, team_count)
            if (position, j) in candidate_indices and residual[j] > 0
        ]
        if needed > len(neighbors) or not capacity_is_sufficient(position, residual):
            return None
        best: tuple[_MatchingObjective, tuple[tuple[str, str], ...]] | None = None
        for selected in combinations(neighbors, needed):
            next_residual = list(residual)
            next_residual[position] = 0
            for j in selected:
                next_residual[j] -= 1
            middle_coverage = 0
            middle_balance = 0
            new_matchups = 0
            close_returns = 0
            close_rank_gap = 0
            for j in selected:
                coverage, balance, unique, close, gap = matchup_increment(
                    team_order[position],
                    team_order[j],
                )
                middle_coverage += coverage
                middle_balance += balance
                new_matchups += unique
                close_returns += close
                close_rank_gap += gap
            tail = search(position + 1, tuple(next_residual))
            if tail is None:
                continue

            tail_score, tail_edges = tail
            score = _MatchingObjective(
                tail_score.middle_coverage + middle_coverage,
                tail_score.middle_balance + middle_balance,
                tail_score.unique_matchups + new_matchups,
                tail_score.close_returns + close_returns,
                tail_score.negative_rank_gap + close_rank_gap,
            )
            edges = tuple(sorted((
                *tail_edges,
                *(pair_key(team_order[position], team_order[j]) for j in selected),
            )))
            if best is None or score.key() > best[0].key():
                best = (score, edges)
        return best

    result = search(0, initial)
    if result is None:
        remaining = ", ".join(
            f"{team}: {required_games[team]}"
            for team in teams
            if required_games[team] > 0
        )
        raise ValueError(
            "No second-half schedule satisfies the game totals and matchup restrictions. "
            f"Remaining team game counts: {remaining}"
        )

    return [
        Matchup(team_a, team_b)
        for team_a, team_b in result[1]
    ]


def _schedule_second_half_pairs(
    teams: Sequence[str],
    pair_candidates: set[tuple[str, str]],
    required_games: dict[str, int],
    first_half_pairs: set[tuple[str, str]],
    middle_teams: set[str],
    first_half_opponents: dict[str, set[str]],
    ranks: dict[str, int],
    home_targets: dict[str, int],
) -> list[Matchup] | None:
    """Create five weekly perfect matchings with one distinct bye each week."""
    week_count = max(required_games.values(), default=0)
    bye_teams = frozenset(
        team for team, count in required_games.items()
        if count == week_count - 1
    )
    if week_count != 5 or len(bye_teams) != week_count:
        return None

    def pair_score(pair: tuple[str, str]) -> tuple[int, ...]:
        if pair in first_half_pairs:
            gap = abs(ranks[pair[0]] - ranks[pair[1]])
            if gap <= RULES.close_rank_distance:
                values = {
                    "middle_opponent_coverage": 0,
                    "middle_coverage_balance": 0,
                    "overall_unique_matchups": 0,
                    "close_rank_return_matchups": 1,
                    "smallest_close_rank_gap": -gap,
                }
            else:
                values = {
                    "middle_opponent_coverage": 0,
                    "middle_coverage_balance": 0,
                    "overall_unique_matchups": 0,
                    "close_rank_return_matchups": 0,
                    "smallest_close_rank_gap": 0,
                }
        else:
            middle = [team for team in pair if team in middle_teams]
            max_coverage = max(
                (len(opponents) for opponents in first_half_opponents.values()),
                default=0,
            )
            values = {
                "middle_opponent_coverage": len(middle),
                "middle_coverage_balance": sum(
                    max_coverage - len(first_half_opponents[team])
                    for team in middle
                ),
                "overall_unique_matchups": 1,
                "close_rank_return_matchups": 0,
                "smallest_close_rank_gap": 0,
            }
        return tuple(values[priority] for priority in OPTIMIZATION_PRIORITIES)

    candidate_neighbors = {
        team: {
            opponent
            for pair in pair_candidates
            if team in pair
            for opponent in pair
            if opponent != team
        }
        for team in teams
    }
    failed_states: set[
        tuple[int, tuple[int, ...], frozenset[str], frozenset[tuple[str, str]]]
    ] = set()
    team_order = tuple(teams)

    def schedule_week(
        week_index: int,
        remaining_games: dict[str, int],
        pending_byes: frozenset[str],
        used_pairs: frozenset[tuple[str, str]],
        scheduled: tuple[tuple[int, str, str], ...],
    ) -> list[Matchup] | None:
        if week_index == week_count:
            if pending_byes or any(remaining_games.values()):
                return None
            return _orient_matchups(scheduled, home_targets)

        state = (
            week_index,
            tuple(remaining_games[team] for team in team_order),
            pending_byes,
            used_pairs,
        )
        if state in failed_states:
            return None

        weeks_after = week_count - week_index - 1
        bye_options = sorted(
            pending_byes,
            key=lambda team: (
                len(candidate_neighbors[team]),
                team,
            ),
        )
        for bye_team in bye_options:
            next_pending_byes = pending_byes - {bye_team}
            after_bye = dict(remaining_games)
            valid = True
            for team in team_order:
                if team != bye_team:
                    after_bye[team] -= 1
                remaining = after_bye[team]
                if remaining < 0:
                    valid = False
                    break
                if team in next_pending_byes:
                    if not 0 < remaining < weeks_after:
                        valid = False
                        break
                elif remaining != weeks_after:
                    valid = False
                    break
            if not valid:
                continue

            active_teams = frozenset(team for team in team_order if team != bye_team)

            def choose_week_pairs(
                unpaired: frozenset[str],
                chosen: tuple[tuple[str, str], ...],
                week_pairs: frozenset[tuple[str, str]],
            ) -> list[Matchup] | None:
                if not unpaired:
                    week_number = RULES.first_half_cutoff_week + week_index + 1
                    return schedule_week(
                        week_index + 1,
                        after_bye,
                        next_pending_byes,
                        used_pairs | week_pairs,
                        (*scheduled, *((week_number, a, b) for a, b in chosen)),
                    )

                available_by_team = {
                    team: sorted(
                        (
                            opponent
                            for opponent in unpaired
                            if opponent != team
                            and pair_key(team, opponent) in pair_candidates
                            and pair_key(team, opponent) not in used_pairs
                            and pair_key(team, opponent) not in week_pairs
                        ),
                        key=lambda opponent: (
                            pair_score(pair_key(team, opponent)),
                            opponent,
                        ),
                        reverse=True,
                    )
                    for team in unpaired
                }
                team = min(
                    unpaired,
                    key=lambda value: (len(available_by_team[value]), value),
                )
                for opponent in available_by_team[team]:
                    pair = pair_key(team, opponent)
                    result = choose_week_pairs(
                        unpaired - {team, opponent},
                        (*chosen, pair),
                        week_pairs | {pair},
                    )
                    if result is not None:
                        return result
                return None

            result = choose_week_pairs(active_teams, (), frozenset())
            if result is not None:
                return result

        failed_states.add(state)
        return None

    return schedule_week(
        0,
        required_games,
        bye_teams,
        frozenset(),
        (),
    )


def _color_second_half_pairs(
    matchups: Sequence[Matchup],
    required_games: dict[str, int],
    home_targets: dict[str, int],
) -> list[Matchup] | None:
    """Assign a selected pairing set to five weeks without repeating a team."""
    week_count = max(required_games.values(), default=0)
    if week_count != 5:
        return None
    edges = tuple(sorted(matchup.key for matchup in matchups))
    if len(edges) != week_count * (len(required_games) // 2):
        return None
    degrees = Counter(team for edge in edges for team in edge)
    if any(degrees[team] != required_games[team] for team in required_games):
        return None

    colors = [-1] * len(edges)
    used_colors = {team: set() for team in required_games}
    games_per_week = [0] * week_count

    def color_edges(assigned_count: int) -> list[Matchup] | None:
        if assigned_count == len(edges):
            scheduled_pairs = [
                (RULES.first_half_cutoff_week + colors[index] + 1, team_a, team_b)
                for index, (team_a, team_b) in enumerate(edges)
            ]
            return _orient_matchups(scheduled_pairs, home_targets)

        selected_index = -1
        selected_options: list[int] = []
        selected_key: tuple[int, int, int, tuple[str, str]] | None = None
        for index, (team_a, team_b) in enumerate(edges):
            if colors[index] >= 0:
                continue
            options = [
                color
                for color in range(week_count)
                if color not in used_colors[team_a]
                and color not in used_colors[team_b]
                and games_per_week[color] < len(required_games) // 2
            ]
            if not options:
                return None
            key = (
                len(options),
                -(len(used_colors[team_a]) + len(used_colors[team_b])),
                index,
                (team_a, team_b),
            )
            if selected_key is None or key < selected_key:
                selected_index = index
                selected_options = options
                selected_key = key

        team_a, team_b = edges[selected_index]
        for color in sorted(selected_options, key=lambda value: (games_per_week[value], value)):
            colors[selected_index] = color
            used_colors[team_a].add(color)
            used_colors[team_b].add(color)
            games_per_week[color] += 1
            result = color_edges(assigned_count + 1)
            if result is not None:
                return result
            games_per_week[color] -= 1
            used_colors[team_a].remove(color)
            used_colors[team_b].remove(color)
            colors[selected_index] = -1
        return None

    return color_edges(0)


def generate_second_half_matchups(
    teams: Sequence[str],
    first_half: Sequence[Matchup],
    midseason_rankings: Sequence[TeamRecord],
    protected_group_size: int = RULES.default_protected_group_size,
) -> list[Matchup]:
    """Schedule each team's remaining games into weekly matchings."""
    team_set = set(teams)
    if len(team_set) != len(teams):
        raise ValueError("The current roster contains duplicate team names.")
    validate_protected_group_size(protected_group_size, len(team_set))

    first_half_counts = Counter(matchup.key for matchup in first_half)
    if any(count > RULES.max_pairings_per_half for count in first_half_counts.values()):
        raise ValueError("The first-half input repeats a matchup within that half.")
    if len(first_half) != 30:
        raise ValueError("The scheduled first half must contain 30 games across Game Weeks 1-6.")
    _validate_weekly_schedule(first_half, teams, range(1, RULES.first_half_cutoff_week + 1))
    for matchup in first_half:
        if matchup.team_a not in team_set or matchup.team_b not in team_set:
            raise ValueError(f"First-half matchup has a team outside the current roster: {matchup}.")

    ranked = sorted(midseason_rankings, key=lambda record: record.rank)
    rank_order = [record.team for record in ranked]
    if set(rank_order) != team_set or len(rank_order) != len(team_set):
        raise ValueError("Midseason rankings must contain each current team exactly once.")
    ranks = {record.team: record.rank for record in ranked}
    top, bottom = protected_groups(rank_order, protected_group_size)
    middle = team_set - top - bottom

    first_game_counts = Counter(
        team
        for matchup in first_half
        for team in (matchup.team_a, matchup.team_b)
    )
    required_games = {
        team: RULES.target_games_per_team - first_game_counts[team]
        for team in teams
    }
    if any(count not in {4, 5} for count in required_games.values()):
        raise ValueError(
            "The first-half schedule must leave each team exactly four or five games to play."
        )

    first_pairs = set(first_half_counts)
    candidates = {
        pair_key(*pair)
        for pair in unique_pairs(teams)
        if not is_protected_pair(pair[0], pair[1], top, bottom)
        and first_half_counts[pair_key(*pair)] < RULES.max_pairings_per_season
    }
    first_half_opponents = {
        team: {
            opponent
            for matchup in first_half
            for left, right in ((matchup.team_a, matchup.team_b),)
            if left == team or right == team
            for opponent in (right if left == team else left,)
        }
        for team in team_set
    }
    first_home_counts = Counter(matchup.team_a for matchup in first_half)
    home_targets = {
        team: 5 - first_home_counts[team]
        for team in teams
    }
    if any(
        target < 0 or target > required_games[team]
        for team, target in home_targets.items()
    ):
        raise ValueError("The first-half home assignments cannot be balanced to five home games.")

    optimized_pairs = _best_b_matching(
        teams,
        required_games,
        candidates,
        first_pairs,
        middle,
        ranks,
    )
    scheduled = _color_second_half_pairs(
        optimized_pairs,
        required_games,
        home_targets,
    )
    if scheduled is None:
        scheduled = _schedule_second_half_pairs(
            teams,
            candidates,
            required_games,
            first_pairs,
            middle,
            first_half_opponents,
            ranks,
            home_targets,
        )
    if scheduled is None:
        raise ValueError(
            "No second-half schedule satisfies the game totals, bye weeks, matchup restrictions, "
            "and season home/away balance."
        )
    return scheduled


def read_matchups(path: str | Path, teams: Sequence[str]) -> list[Matchup]:
    """Read and validate the home/away game-week TSV."""
    with Path(path).open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file, delimiter="\t")
        missing = set(MATCHUP_COLUMNS) - set(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path} is missing columns: {', '.join(sorted(missing))}.")
        matchups = []
        for row in reader:
            if (row["Half"] or "").strip().lower() not in {"first", "first-half"}:
                raise ValueError(f"{path} must contain first-half matchups only.")
            home_team = (row["Home Team"] or "").strip()
            away_team = (row["Away Team"] or "").strip()
            if not home_team or not away_team:
                raise ValueError(f"{path} contains a matchup with an empty team name.")
            try:
                game_week = int(row["Game Week"])
            except (TypeError, ValueError) as exc:
                raise ValueError(f"{path} contains an invalid game week.") from exc
            if game_week < 1:
                raise ValueError(f"{path} contains an invalid game week.")
            matchups.append(Matchup(home_team, away_team, game_week))
    team_set = set(teams)
    for matchup in matchups:
        if matchup.team_a not in team_set or matchup.team_b not in team_set:
            raise ValueError(f"Matchup has a team outside the current roster: {matchup}.")
        if matchup.team_a == matchup.team_b:
            raise ValueError("A team cannot play itself.")
    _validate_weekly_schedule(matchups, teams)
    return matchups


def _validate_weekly_schedule(
    matchups: Sequence[Matchup],
    teams: Sequence[str],
    expected_weeks: Sequence[int] | range | None = None,
) -> None:
    """Require one game per active team and one distinct bye each odd-team week."""
    games_by_week: dict[int, list[Matchup]] = {}
    for matchup in matchups:
        games_by_week.setdefault(matchup.game_week, []).append(matchup)
    weeks = tuple(expected_weeks) if expected_weeks is not None else tuple(sorted(games_by_week))
    if tuple(sorted(games_by_week)) != weeks:
        raise ValueError(f"The schedule must include each game week exactly once: {weeks}.")

    all_byes: list[str] = []
    expected_games = len(teams) // 2
    expected_byes = len(teams) % 2
    for week in weeks:
        games = games_by_week.get(week, [])
        if len(games) != expected_games:
            raise ValueError(f"Game Week {week} must contain exactly {expected_games} matchups.")
        active = [
            team
            for matchup in games
            for team in (matchup.team_a, matchup.team_b)
        ]
        if len(active) != len(set(active)):
            raise ValueError(f"A team is scheduled more than once in Game Week {week}.")
        byes = set(teams) - set(active)
        if len(byes) != expected_byes:
            raise ValueError(f"Game Week {week} must have exactly {expected_byes} bye team(s).")
        all_byes.extend(byes)
    if len(all_byes) != len(set(all_byes)):
        raise ValueError("Each team may receive at most one bye in a half-season schedule.")


def write_matchups(path: str | Path, matchups: Sequence[Matchup], half: str) -> Path:
    """Write game-week and home/away assignments to a TSV."""
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, delimiter="\t")
        writer.writerow(MATCHUP_COLUMNS)
        writer.writerows(
            (half, matchup.game_week, matchup.team_a, matchup.team_b)
            for matchup in matchups
        )
    return output


def _first_half_policy_checks(
    matchups: Sequence[Matchup],
    ranked_teams: Sequence[str],
    protected_group_size: int,
) -> tuple[int, int]:
    """Count allowed cross-division games and protected-pair violations."""
    divisions = _division_assignments(ranked_teams)
    top, bottom = protected_groups(ranked_teams, protected_group_size)
    cross_division_games = sum(
        divisions[matchup.team_a] != divisions[matchup.team_b]
        for matchup in matchups
    )
    protected_violations = sum(
        is_protected_pair(matchup.team_a, matchup.team_b, top, bottom)
        for matchup in matchups
    )
    return cross_division_games, protected_violations


def summarize_first_half(
    matchups: Sequence[Matchup],
    ranked_teams: Sequence[str],
    protected_group_size: int,
) -> str:
    """Report first-half constraints, weekly byes, home balance, and coverage."""
    divisions = _division_assignments(ranked_teams)
    cross_division_games, protected_violations = _first_half_policy_checks(
        matchups,
        ranked_teams,
        protected_group_size,
    )
    top, bottom = protected_groups(ranked_teams, protected_group_size)
    keys = [matchup.key for matchup in matchups]
    repeats = len(keys) - len(set(keys))
    eligible = [
        pair for pair in unique_pairs(ranked_teams)
        if divisions[pair[0]] == divisions[pair[1]]
        and not is_protected_pair(pair[0], pair[1], top, bottom)
    ]
    counts = Counter(team for match in matchups for team in (match.team_a, match.team_b))
    home_counts = Counter(matchup.team_a for matchup in matchups)
    weeks_valid = True
    try:
        _validate_weekly_schedule(
            matchups,
            ranked_teams,
            range(1, RULES.first_half_cutoff_week + 1),
        )
    except ValueError:
        weeks_valid = False
    games_by_team = ", ".join(f"{team} {counts[team]}" for team in ranked_teams)
    return "\n".join([
        "Schedule summary — first half",
        f"  Game weeks with one bye: {'PASS' if weeks_valid else 'FAIL'} "
        f"({RULES.first_half_cutoff_week} weeks, {len(ranked_teams) // 2} games/week)",
        f"  Division crossovers: {cross_division_games} allowed matchup(s)",
        f"  Prior-year top/bottom violations: {protected_violations}",
        f"  No same-half repeats: {repeats} repeated matchup(s)",
        f"  Eligible within-division coverage: "
        f"{len(set(keys) & {pair_key(*pair) for pair in eligible})}/{len(eligible)} matchups",
        f"  Teams with at least two first-half home games: "
        f"{sum(home_counts[team] >= 2 for team in ranked_teams)}/{len(ranked_teams)}",
        f"  Home counts: {', '.join(f'{team} {home_counts[team]}' for team in ranked_teams)}",
        f"  Games per team so far: {games_by_team}",
        f"  10-game season target: pending second half ({RULES.target_games_per_team} total)",
    ])


def summarize_full_schedule(
    first_half: Sequence[Matchup],
    second_half: Sequence[Matchup],
    teams: Sequence[str],
    prior_ranked_teams: Sequence[str],
    midseason_rankings: Sequence[TeamRecord],
    protected_group_size: int,
) -> str:
    """Report hard-rule compliance and soft-goal achievement for both halves."""
    prior_top, prior_bottom = protected_groups(prior_ranked_teams, protected_group_size)
    current_ranked = sorted(midseason_rankings, key=lambda record: record.rank)
    current_order = [record.team for record in current_ranked]
    current_top, current_bottom = protected_groups(current_order, protected_group_size)
    rank = {record.team: record.rank for record in current_ranked}
    middle = set(teams) - current_top - current_bottom

    first_keys = [matchup.key for matchup in first_half]
    second_keys = [matchup.key for matchup in second_half]
    all_keys = first_keys + second_keys
    total_counts = Counter(all_keys)
    team_counts = Counter(
        team
        for matchup in (*first_half, *second_half)
        for team in (matchup.team_a, matchup.team_b)
    )

    cross_division_games, first_protected_violations = _first_half_policy_checks(
        first_half,
        prior_ranked_teams,
        protected_group_size,
    )
    prior_divisions = _division_assignments(prior_ranked_teams)
    prior_eligible_pairs = {
        pair_key(*pair) for pair in unique_pairs(prior_ranked_teams)
        if prior_divisions[pair[0]] == prior_divisions[pair[1]]
        and not is_protected_pair(pair[0], pair[1], prior_top, prior_bottom)
    }
    first_half_coverage = len(set(first_keys) & prior_eligible_pairs)
    second_protected_violations = sum(
        is_protected_pair(matchup.team_a, matchup.team_b, current_top, current_bottom)
        for matchup in second_half
    )
    first_repeats = len(first_keys) - len(set(first_keys))
    second_repeats = len(second_keys) - len(set(second_keys))
    season_overages = sum(count > RULES.max_pairings_per_season for count in total_counts.values())
    exact_ten = sum(count == RULES.target_games_per_team for count in team_counts.values())
    close_returns = [
        matchup for matchup in second_half
        if matchup.key in set(first_keys)
        and abs(rank[matchup.team_a] - rank[matchup.team_b]) <= RULES.close_rank_distance
    ]
    returns = [matchup for matchup in second_half if matchup.key in set(first_keys)]
    unique_pairs_count = len(set(all_keys))
    possible_pairs_count = len(unique_pairs(teams))
    coverage_by_middle = {
        team: sum(team in pair for pair in set(all_keys))
        for team in sorted(middle)
    }
    middle_average = (
        sum(coverage_by_middle.values()) / len(coverage_by_middle)
        if coverage_by_middle
        else 0.0
    )
    total_violation_count = (
        first_protected_violations
        + second_protected_violations
        + first_repeats
        + second_repeats
        + season_overages
        + (len(teams) - exact_ten)
    )
    first_home_counts = Counter(matchup.team_a for matchup in first_half)
    first_team_counts = Counter(
        team
        for matchup in first_half
        for team in (matchup.team_a, matchup.team_b)
    )
    total_home_counts = Counter(
        matchup.team_a for matchup in (*first_half, *second_half)
    )
    first_home_minimum_met = sum(
        first_home_counts[team] >= 2 for team in teams
    )
    balanced_home_counts = sum(total_home_counts[team] == 5 for team in teams)
    first_weeks_valid = second_weeks_valid = True
    try:
        _validate_weekly_schedule(
            first_half,
            teams,
            range(1, RULES.first_half_cutoff_week + 1),
        )
    except ValueError:
        first_weeks_valid = False
    second_week_count = max(
        (RULES.target_games_per_team - count for count in first_team_counts.values()),
        default=0,
    )
    try:
        _validate_weekly_schedule(
            second_half,
            teams,
            range(
                RULES.first_half_cutoff_week + 1,
                RULES.first_half_cutoff_week + second_week_count + 1,
            ),
        )
    except ValueError:
        second_weeks_valid = False
    total_violation_count += (
        int(not first_weeks_valid)
        + int(not second_weeks_valid)
        + (len(teams) - first_home_minimum_met)
        + (len(teams) - balanced_home_counts)
    )

    coverage_text = ", ".join(
        f"{team} {count}/10" for team, count in coverage_by_middle.items()
    ) or "no middle teams"
    return "\n".join([
        "Schedule summary — full season",
        f"  Hard rules: {'PASS' if total_violation_count == 0 else 'FAIL'} ({total_violation_count} violation(s))",
        f"    First-half weekly bye schedule: {'PASS' if first_weeks_valid else 'FAIL'}",
        f"    Second-half weekly bye schedule: {'PASS' if second_weeks_valid else 'FAIL'}",
        f"    First-half division crossovers: {cross_division_games} allowed",
        f"    First-half prior-rank top/bottom matchups: {first_protected_violations}",
        f"    Second-half midseason top/bottom matchups: {second_protected_violations}",
        f"    Same-half repeated pairs: first {first_repeats}, second {second_repeats}",
        f"    Pairs played more than twice in season: {season_overages}",
        f"    Teams finishing at exactly {RULES.target_games_per_team} games: {exact_ten}/{len(teams)}",
        f"    Teams with at least two first-half home games: "
        f"{first_home_minimum_met}/{len(teams)}",
        f"    Teams finishing with exactly five home games: {balanced_home_counts}/{len(teams)}",
        f"  First-half eligible within-division coverage: {first_half_coverage}/{len(prior_eligible_pairs)}",
        f"  Middle-team opponent coverage: {middle_average:.1f}/10 average ({coverage_text})",
        f"  Overall unique matchups: {unique_pairs_count}/{possible_pairs_count}",
        f"  Return matchups within {RULES.close_rank_distance} midseason rank places: "
        f"{len(close_returns)}/{len(returns)} return matchup(s)",
    ])


def _load_current_games_through_break(
    teams_file: str | Path,
    roster: Roster,
) -> tuple[pd.DataFrame, list[TeamRecord]]:
    """Load current results, rank all teams through the configured break week."""
    if not roster.games_file or not roster.games_file.is_file():
        raise ValueError(f"No existing games_file is configured in {teams_file}.")
    games = _canonicalize_games(load_games_data(roster.games_file), roster)
    weeks = game_week_ends(games)
    week_label = f"Week {RULES.first_half_cutoff_week:02d}"
    if week_label not in weeks:
        raise ValueError(
            f"The current games file does not contain completed games through {week_label}."
        )
    end = pd.Timestamp(weeks[week_label])
    through_break = games[games["Date"] <= end].copy()
    rankings, _, _ = compute_final_rankings(
        through_break,
        abbreviations=roster.abbreviations,
        extra_teams=[team.name for team in roster.teams],
    )
    return through_break, rankings


def _first_half_command(args: argparse.Namespace) -> int:
    current_roster = load_roster(args.teams)
    if len(current_roster.teams) <= RULES.upper_division_size:
        raise ValueError("The current roster is too small for the configured division split.")
    ranked_teams = _rank_current_teams_from_prior_season(current_roster, args.previous_teams)
    matchups = generate_first_half_matchups(ranked_teams, args.protected_group_size)
    output = args.output or args.teams.parent / "mhc_schedule_first_half.tsv"
    write_matchups(output, matchups, "First")
    print(summarize_first_half(matchups, ranked_teams, args.protected_group_size))
    print(f"First-half matchup list saved to {output}")
    return 0


def _second_half_command(args: argparse.Namespace) -> int:
    current_roster = load_roster(args.teams)
    prior_ranked_teams = _rank_current_teams_from_prior_season(
        current_roster,
        args.previous_teams,
    )
    first_half = read_matchups(args.first_half, [team.name for team in current_roster.teams])
    _, first_protected_violations = _first_half_policy_checks(
        first_half,
        prior_ranked_teams,
        args.protected_group_size,
    )
    if first_protected_violations:
        raise ValueError(
            "The supplied first-half matchup list violates prior-year top/bottom rules."
        )
    _, midseason_rankings = _load_current_games_through_break(args.teams, current_roster)
    second_half = generate_second_half_matchups(
        [team.name for team in current_roster.teams],
        first_half,
        midseason_rankings,
        args.protected_group_size,
    )
    output = args.output or args.teams.parent / "mhc_schedule_second_half.tsv"
    write_matchups(output, second_half, "Second")
    print(summarize_full_schedule(
        first_half,
        second_half,
        [team.name for team in current_roster.teams],
        prior_ranked_teams,
        midseason_rankings,
        args.protected_group_size,
    ))
    print(f"Second-half matchup list saved to {output}")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Generate first- or second-half date-free matchup lists."""
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="phase", required=True)

    first = subparsers.add_parser("first-half", help="Generate the initial within-division matchups.")
    first.add_argument("teams", type=Path, help="Current season teams.toml.")
    first.add_argument("--previous-teams", type=Path, required=True, help="Previous season teams.toml.")
    first.add_argument("--protected-group-size", type=int, default=RULES.default_protected_group_size)
    first.add_argument("--output", type=Path, help="Output TSV; defaults beside current teams.toml.")
    first.set_defaults(run=_first_half_command)

    second = subparsers.add_parser("second-half", help="Generate matchups using standings at the break.")
    second.add_argument("teams", type=Path, help="Current season teams.toml with results through Game Week 6.")
    second.add_argument("--previous-teams", type=Path, required=True, help="Previous season teams.toml.")
    second.add_argument("--first-half", type=Path, required=True, help="First-half matchup TSV.")
    second.add_argument("--protected-group-size", type=int, default=RULES.default_protected_group_size)
    second.add_argument("--output", type=Path, help="Output TSV; defaults beside current teams.toml.")
    second.set_defaults(run=_second_half_command)

    args = parser.parse_args(argv)
    try:
        if not args.teams.is_file():
            raise ValueError(f"{args.teams} not found.")
        if args.phase == "second-half" and not args.first_half.is_file():
            raise ValueError(f"{args.first_half} not found.")
        return args.run(args)
    except (OSError, UnknownTeamError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
