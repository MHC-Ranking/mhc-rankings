# MHC matchup scheduling

`mhc-scheduler` builds a two-phase weekly schedule with home and away teams.
It does not assign calendar dates or venues.

The policy defaults and optimization priorities live together in
[`src/mhc_rankings/scheduler_rules.py`](../src/mhc_rankings/scheduler_rules.py).
The scheduler and its success summary use those same definitions so that a
policy change has one implementation source of truth.

## Inputs and workflow

The current season's `teams.toml` provides the roster and its `games_file`.
The previous season's `teams.toml` provides the prior results for initial
rankings. Teams present in the current roster but absent from prior results are
seeded in the middle of the prior ranking order. For the 2026-27 Varsity roster,
this places Central MOCO in the lower division.

Generate the first-half schedule for Game Weeks 1-6:

```bash
uv run mhc-scheduler first-half \
  mhc-results/varsity2026-27/teams.toml \
  --previous-teams mhc-results/varsity2025-26/teams.toml
```

By default, the first five current teams in prior-year ranking order are in the
upper division; the remaining teams are in the lower division. The default
output is `mhc_schedule_first_half.tsv` beside the current `teams.toml`.

At the break, generate the second-half list using the saved first-half list and
the current season's results:

```bash
uv run mhc-scheduler second-half \
  mhc-results/varsity2026-27/teams.toml \
  --previous-teams mhc-results/varsity2025-26/teams.toml \
  --first-half mhc-results/varsity2026-27/mhc_schedule_first_half.tsv
```

The default breakpoint is after Game Week 6. The current standings are
calculated only from completed games through that week, even if the configured
games file also contains later results. The default output is
`mhc_schedule_second_half.tsv` beside the current `teams.toml`.

The first half places the within-division round robins in Game Weeks 1-5 and
cross-division matchups in Week 6. The second half fills Game Weeks 7-11. Each
week has five games and exactly one bye. A team never plays twice in the same
week, and each team receives one bye in each half.

Both commands accept `--protected-group-size 2`, `3`, or `4`. The default is
three. They emit TSV files with `Half`, `Game Week`, `Home Team`, and
`Away Team` columns and print a criteria summary. Output paths can be changed
with `--output`.

## Rules to enforce

### First half

1. Schedule each eligible within-division pairing once in Weeks 1-5.
2. In Week 6, schedule one cross-division game for each upper-division team;
   leave one lower-division team on bye. Choose pairings that do not cross the
   prior-year protected top and bottom groups.
3. Use exactly five games per week, one bye per week, and no team more than
   once in a week. Each team has one bye in the first half.
4. Schedule a pair at most once in the first half and give each team at least
   two first-half home games.
5. Use prior-year ranking order for division placement; current-roster teams
   without a prior rank are placed at the middle seed before splitting into
   divisions.

### Second half

1. Determine the protected top and bottom groups from the standings at the
   break. Do not schedule games between those groups in the second half.
2. Schedule five games per week in Weeks 7-11, with one distinct bye each week
   and no team playing twice in a week.
3. Schedule a pair at most once in the second half.
4. Finish with exactly 10 games and five home games per team across both halves.
5. A pair may meet at most twice in the season. A second meeting is possible
   only when the pair met once in each half.

These are hard constraints. If they cannot all be met, the scheduler reports
the infeasibility and does not write a success-shaped schedule.

## Goals to maximize

The second-half solver compares feasible schedules in this order:

1. Maximize the total number of new eligible opponents played by middle teams.
2. Among ties, prioritize new matchups for middle teams with fewer distinct
   opponents in the first half.
3. Maximize new opponent pairings across the league.
4. Maximize return matchups whose teams are within three places of each other
   at the break. Prefer smaller rank gaps among those return matchups.

The second criterion is a deterministic tie-break based on first-half opponent
counts; it does not claim to equalize final opponent totals.

The first-half generator schedules every eligible within-division pairing
once and adds the Week 6 cross-division games needed to keep the weekly bye
format. The second-half goals are preferences: a hard constraint can prevent
full coverage.

## Success summary

After generation, the summary reports hard-rule results and optimization
outcomes separately. It includes weekly bye validation, allowed cross-division
games, protected-group violations, same-half and season-long duplicate
pairings, exact game and home totals, first-half home minimums, eligible
matchup coverage, per-middle-team distinct opponent counts, and return
matchups within the three-place preference.

The second-half solver finds an exact game-count schedule and assigns each
matchup to a valid week. It never relaxes hard rules to improve a soft goal.
Dates, venues, and rest periods are outside the current scope.
