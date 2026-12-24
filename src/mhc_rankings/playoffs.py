"""Generate the MHC playoff bracket from the current rankings."""

import argparse
import csv
import math
import re
import sys
from dataclasses import dataclass
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .images import image_data_uri
from .io import get_latest_game_date, load_games_data
from .reporting import TEAM_REPORTS_FILE, team_anchor
from .teams import Roster, load_roster

TEMPLATE_DIR = Path(__file__).parent / "templates"
RANKINGS_FILE = "rankings_output.tsv"
PLAYOFFS_FILE = "mhc_playoffs.html"
TEAM_COUNT = 11


@dataclass(frozen=True)
class RankedTeam:
    """A current seed and the display data needed by the bracket template."""

    rank: int
    name: str
    report_url: str
    logo_data: str
    rating: str
    sos: str
    gp: int
    wins: int
    overtime_wins: int
    ties: int
    overtime_losses: int
    losses: int

    @property
    def record(self) -> str:
        """Return the compact W-OTW-T-OTL-L record used in the seeds table."""
        return f"{self.wins}-{self.overtime_wins}-{self.ties}-{self.overtime_losses}-{self.losses}"

    @property
    def points(self) -> int:
        """Return standings points using the league's regulation/overtime result values."""
        return (
            6 * self.wins
            + 4 * self.overtime_wins
            + 3 * self.ties
            + 2 * self.overtime_losses
        )

    @property
    def points_pct(self) -> str:
        """Return standings points as a fraction of the maximum six points per game."""
        return f"{self.points / (6 * self.gp):.3f}" if self.gp else "0.000"


def _read_rankings(path: Path, roster: Roster) -> list[RankedTeam]:
    """Read and validate the current 11-team rankings TSV."""
    required = ("Rank", "Team", "Rating", "SOS", "GP", "W", "OTW", "T", "OTL", "L")
    with path.open(encoding="utf-8", newline="") as file:
        reader = csv.DictReader(file, delimiter="\t")
        if reader.fieldnames is None or any(column not in reader.fieldnames for column in required):
            raise ValueError(f"{path} is missing one or more required ranking columns.")
        rows = list(reader)

    if len(roster) != TEAM_COUNT or len(rows) != TEAM_COUNT:
        raise ValueError(f"The playoff bracket requires exactly {TEAM_COUNT} teams and rankings.")

    ranked: list[RankedTeam] = []
    seen_names: set[str] = set()
    seen_ranks: set[int] = set()
    for row in rows:
        name = row["Team"].strip()
        if not name:
            raise ValueError(f"{path} contains a ranking row without a team name.")
        team = roster.resolve(name)
        if team.name in seen_names:
            raise ValueError(f"{path} contains duplicate rankings for {team.name!r}.")
        if not team.logo_path:
            raise ValueError(f"Team {team.name!r} has no logo path configured in teams.toml.")
        if not team.logo_path.is_file():
            raise FileNotFoundError(f"Logo file for {team.name!r} was not found: {team.logo_path}")

        try:
            rank = int(row["Rank"])
            rating = float(row["Rating"])
            sos = float(row["SOS"])
            gp = int(row["GP"])
            wins = int(row["W"])
            overtime_wins = int(row["OTW"])
            ties = int(row["T"])
            overtime_losses = int(row["OTL"])
            losses = int(row["L"])
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{path} contains invalid ranking data for {team.name!r}.") from exc
        if (
            rank < 1
            or rank > TEAM_COUNT
            or rank in seen_ranks
            or not math.isfinite(rating)
            or not math.isfinite(sos)
            or gp < 0
        ):
            raise ValueError(f"{path} contains invalid ranking data for {team.name!r}.")

        ranked.append(
            RankedTeam(
                rank=rank,
                name=team.name,
                report_url=f"{TEAM_REPORTS_FILE}#{team_anchor(team.name)}",
                logo_data=image_data_uri(team.logo_path),
                rating=f"{rating:.4f}",
                sos=f"{sos:.4f}",
                gp=gp,
                wins=wins,
                overtime_wins=overtime_wins,
                ties=ties,
                overtime_losses=overtime_losses,
                losses=losses,
            )
        )
        seen_names.add(team.name)
        seen_ranks.add(rank)

    if seen_names != {team.name for team in roster.teams}:
        raise ValueError(f"{path} does not contain a ranking for every team in the roster.")
    if seen_ranks != set(range(1, TEAM_COUNT + 1)):
        raise ValueError(f"{path} must contain each rank from 1 through {TEAM_COUNT} exactly once.")
    return sorted(ranked, key=lambda team: team.rank)


def _season_label(teams_file: Path) -> str:
    """Get the season suffix from the division directory name, such as `2026-27`."""
    match = re.search(r"(\d{4}-\d{2})$", teams_file.parent.name)
    return match.group(1).replace("-", "–") if match else ""


def _render_bracket(teams_file: Path, roster: Roster, ranked: list[RankedTeam]) -> str:
    """Render the standalone bracket and its current-seed table."""
    by_rank = {team.rank: team for team in ranked}
    opening_games = [
        {"number": 1, "team_a": by_rank[8], "team_b": by_rank[9]},
        {"number": 2, "team_a": by_rank[6], "team_b": by_rank[11]},
        {"number": 3, "team_a": by_rank[7], "team_b": by_rank[10]},
    ]
    quarterfinals = [
        {"number": 1, "team_a": by_rank[1], "team_b": None, "opponent": "3rd-ranked Round 1 Winner"},
        {"number": 2, "team_a": by_rank[2], "team_b": None, "opponent": "2nd-ranked Round 1 Winner"},
        {"number": 3, "team_a": by_rank[3], "team_b": None, "opponent": "Highest-ranked Round 1 Winner"},
        {"number": 4, "team_a": by_rank[4], "team_b": by_rank[5], "opponent": ""},
    ]
    if not roster.games_file:
        raise ValueError(f"No games_file configured in {teams_file}.")
    if not roster.games_file.is_file():
        raise FileNotFoundError(f"Games file not found: {roster.games_file}")
    latest_date = get_latest_game_date(load_games_data(roster.games_file))
    env = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(("html", "xml")),
    )
    return env.get_template("playoffs.html").render(
        division=roster.division,
        season=_season_label(teams_file),
        latest_date=latest_date,
        teams=ranked,
        opening_games=opening_games,
        quarterfinals=quarterfinals,
    )


def main(argv: list[str] | None = None) -> int:
    """Read a division's teams.toml and current rankings, then write its playoff page."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("teams", type=Path, help="Path to the division's teams.toml")
    args = parser.parse_args(argv)
    teams_file = args.teams.resolve()

    try:
        if not teams_file.is_file():
            raise FileNotFoundError(f"{teams_file} not found.")
        roster = load_roster(teams_file)
        rankings_file = teams_file.parent / "rankings" / RANKINGS_FILE
        if not rankings_file.is_file():
            raise FileNotFoundError(f"Current rankings file not found: {rankings_file}")
        ranked = _read_rankings(rankings_file, roster)
        html = _render_bracket(teams_file, roster, ranked)
        output_file = rankings_file.parent / PLAYOFFS_FILE
        output_file.write_text(html, encoding="utf-8")
    except (OSError, ValueError, csv.Error) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    print(f"Playoff page saved to {output_file}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
