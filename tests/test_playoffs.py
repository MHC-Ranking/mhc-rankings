"""Tests for the current-rankings playoff page generator."""

import csv
import re
from pathlib import Path

from mhc_rankings.playoffs import PLAYOFFS_FILE, main

RANKING_COLUMNS = ["Rank", "Team", "Rating", "SOS", "GP", "W", "OTW", "T", "OTL", "L"]
TEAM_NAMES = [f"Team {letter}" for letter in "ABCDEFGHIJK"]


def _playoff_inputs(tmp_path: Path) -> tuple[Path, Path]:
    """Create a complete 11-team configuration and rankings snapshot."""
    division = tmp_path / "varsity2026-27"
    logos = division / "logos"
    output = division / "rankings"
    logos.mkdir(parents=True)
    output.mkdir()
    (logos / "team.svg").write_text("<svg xmlns='http://www.w3.org/2000/svg'></svg>", encoding="utf-8")
    (division / "games.tsv").write_text(
        "Date\tAway Team\tScore\tHome Team\tLocation\tGame ID\tOvertime\n"
        "Dec 11, 2026\tTeam A\t1-0\tTeam B\tRink\t1\t\n",
        encoding="utf-8",
    )

    teams_file = division / "teams.toml"
    team_entries = []
    for index, name in enumerate(TEAM_NAMES):
        team_entries.append(
            f'[[team]]\nname = "{name}"\nabbreviation = "T{index + 1}"\n'
            f'colors = ["#123456"]\nurl = "https://example.com/team/{index + 1}"\n'
            'logo = "logos/team.svg"\n'
        )
    teams_file.write_text(
        'division = "Varsity"\ngames_file = "games.tsv"\n\n' + "\n".join(team_entries),
        encoding="utf-8",
    )

    rankings_file = output / "rankings_output.tsv"
    with rankings_file.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file, delimiter="\t")
        writer.writerow(RANKING_COLUMNS)
        for rank, name in enumerate(TEAM_NAMES, start=1):
            writer.writerow([rank, name, f"{1 - rank / 20:.4f}", "0.4321", 1, 1, 0, 0, 0, 0])
    return teams_file, rankings_file


def test_playoffs_renders_current_seeds_and_embeds_logos(tmp_path: Path) -> None:
    """The page embeds logos and links each one to its team report section."""
    teams_file, rankings_file = _playoff_inputs(tmp_path)

    assert main([str(teams_file)]) == 0

    page = (rankings_file.parent / PLAYOFFS_FILE).read_text(encoding="utf-8")
    normalized_page = re.sub(r"\s+", " ", page)
    assert "MHC Varsity Playoff Bracket" in page
    assert "Rankings as of Dec 11, 2026" in page
    assert "Opening game 1: seed 8 versus seed 9" in page
    assert "Team H" in page and "Team I" in page
    assert "Team F" in page and "Team K" in page
    assert "data:image/svg+xml;base64," in page
    assert page.count("data:image/svg+xml;base64,") == 11
    assert page.count('href="mhc_team_reports.html#team-') == 11
    assert 'href="mhc_team_reports.html#team-Team-A"' in page
    assert "example.com/team/" not in page
    assert 'href="mhc_rankings_report.html"' in page
    assert 'href="mhc_team_reports.html"' in page
    assert 'href="mhc_look_ahead_report.html"' in page
    assert 'href="mhc_playoffs.html"' in page
    assert "<th scope=\"col\">Strength of Schedule</th>" in page
    assert "<th scope=\"col\">Points</th>" in page
    assert "<th scope=\"col\">Points %</th>" in page
    assert "<td>0.4321</td>" in page
    assert "<td>6</td>\n                            <td>1.000</td>" in page
    assert "MSHL Playing Rules Section N.2" in page
    assert "Points awarded in a head-to-head competition." in page
    assert "greatest differential for a single game is 10 goals" in normalized_page
    assert "Conference Commissioner shall resolve the matter." in normalized_page


def test_current_seeds_points_and_points_percentage_use_hockey_points(tmp_path: Path) -> None:
    """Points use 6/4/3/2/0 for W/OTW/T/OTL/L and normalize against six per game."""
    teams_file, rankings_file = _playoff_inputs(tmp_path)
    rows = list(csv.reader(rankings_file.open(encoding="utf-8"), delimiter="\t"))
    rows[1] = ["1", "Team A", "0.9500", "0.6123", "5", "2", "1", "1", "1", "0"]
    with rankings_file.open("w", encoding="utf-8", newline="") as file:
        csv.writer(file, delimiter="\t").writerows(rows)

    assert main([str(teams_file)]) == 0

    page = (rankings_file.parent / PLAYOFFS_FILE).read_text(encoding="utf-8")
    assert "<td>0.6123</td>" in page
    assert "<td>21</td>\n                            <td>0.700</td>" in page


def test_playoffs_rejects_incomplete_current_rankings(tmp_path: Path, capsys) -> None:
    """A partial rankings snapshot must not produce a success-shaped bracket."""
    teams_file, rankings_file = _playoff_inputs(tmp_path)
    rankings_file.write_text(
        rankings_file.read_text(encoding="utf-8").rsplit("\n", 2)[0] + "\n",
        encoding="utf-8",
    )

    assert main([str(teams_file)]) == 1
    assert "requires exactly 11 teams and rankings" in capsys.readouterr().err
    assert not (rankings_file.parent / PLAYOFFS_FILE).exists()
