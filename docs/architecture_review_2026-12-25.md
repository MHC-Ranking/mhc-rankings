# Architectural review — December 25, 2026

**Overall:** This is a local, batch-oriented Python application with a useful separation between ranking calculations and presentation. Its main architectural weakness is not the number of files, but that different commands can combine **different generations of results, schedules, rankings, and configuration** without recording their lineage.

The review reflects the working tree at the time, including uncommitted changes to [season_review.py](../src/mhc_rankings/season_review.py).

## Architecture today

```mermaid
flowchart LR
    GS[GameSheet API or saved HTML] --> S[scraper]
    T[teams.toml and roster] --> W[mhc-weekly]
    GS --> W
    W --> S
    S --> G[Games TSV]
    W --> A[mhc-rankings / app]

    G --> A
    T --> A
    A --> IO[TSV loader]
    A --> R[rankings_math]
    R --> E[Colley engine]
    R --> ST[Statistics tracker]
    A --> LA[looking_ahead]
    GS --> LA
    A --> REP[reporting + Plotly + Jinja]
    REP --> OUT[HTML and TSV reports]

    G --> SR[mhc-season-review]
    T --> SR
    GS --> SR
    SR --> E

    G --> SCH[mhc-scheduler]
    T --> SCH
    SCH --> MATCH[Matchup TSVs]

    OUT --> P[mhc-playoffs]
    G --> P
    T --> P
```

Arrows summarize data and operational dependencies, not exclusively Python imports.

- **Ingestion:** [scraper.py](../src/mhc_rankings/scraper.py) reads the paginated GameSheet JSON API or extracts embedded data from a saved HTML page. It converts final games into records and writes TSV.
- **Ranking:** [rankings_math.py](../src/mhc_rankings/rankings_math.py) converts game rows into Colley ratings, weekly snapshots, and team logs. The ranking engine and statistics tracker are separate components.
- **Reports:** [app.py](../src/mhc_rankings/app.py) coordinates calculations and HTML/TSV output. Schedule-based forecasts use a separately fetched live schedule.
- **Other commands:** Season review recalculates rankings and fetches a schedule; the scheduler calculates prior-season and midseason rankings; playoffs reads an existing rankings TSV and separately reads the current games TSV.

### Weekly program flow

```mermaid
flowchart TD
    Start[mhc-weekly teams.toml] --> Fetch[Fetch GameSheet pages or read saved HTML]
    Fetch --> Normalize[Filter final games and resolve roster names]
    Normalize --> Validate[Check IDs, scores, teams and missing prior games]
    Validate --> Changed{Previously recorded results changed?}
    Changed -- Yes --> Confirm{Operator accepts changes?}
    Confirm -- No --> Stop[Stop without replacing games]
    Confirm -- Yes --> Write
    Changed -- No --> Write[Back up previous TSV and write new TSV]
    Write --> Rank[Run ranking application]
    Rank --> Schedule[Fetch live schedule separately]
    Schedule --> Calculate[Calculate rankings, history and projections]
    Calculate --> Reports[Write TSVs and HTML reports]
    Reports --> Index[Write index page]
```

The pre-write validation and changed-result confirmation are valuable safeguards. They are tested in [test_weekly.py](../tests/test_weekly.py).

## Key findings

1. **A report can mix different points in time.** Weekly ingestion writes results first; the ranking application then fetches the schedule separately. Season review fetches it again. A GameSheet change between requests can make reports disagree. See [weekly.py](../src/mhc_rankings/weekly.py) and [season_review.py](../src/mhc_rankings/season_review.py).

2. **Publication is not atomic.** The games TSV is replaced before report generation completes, and reports are written individually. A later error can leave updated input alongside older or partially updated outputs. The single backup is overwritten on the next run. See [weekly.py](../src/mhc_rankings/weekly.py).

3. **A derived ranking is sometimes treated as input.** Playoffs reads `rankings_output.tsv`, but gets its displayed latest-game date from the current games file. A stale rankings TSV can therefore be presented with a newer date. See [playoffs.py](../src/mhc_rankings/playoffs.py).

4. **Raw source evidence is discarded.** The API responses are transformed in memory; the TSV loses fields including the upstream `gameId`. The scraper deduplicates on `gameId`, but stores GameSheet's `number` as `Game ID`, which later reconciliation uses. That identity distinction deserves an explicit contract. See [scraper.py](../src/mhc_rankings/scraper.py).

5. **Completeness and validation differ by entry point.** Weekly validates against the previous TSV, but direct TSV consumers use [io.py](../src/mhc_rankings/io.py), where an unrecognized score shape becomes missing scores and ranking calculations subsequently drop incomplete rows. The pagination loop also accepts an empty page as termination even if the reported filtered count has not been reached. Saved HTML contains only embedded page data, not necessarily every result.

6. **Schedule failures have different semantics.** Ranking reports warn and proceed with an empty schedule; season review fails. That may be acceptable, but the resulting report does not have a durable, machine-readable indication that its schedule was unavailable. See [app.py](../src/mhc_rankings/app.py).

7. **Some policy and workflow logic is repeated.** Several commands independently canonicalize team names or calculate rankings. Season review also has its own Week 6 handling, while the scheduler has a configured cutoff in [scheduler_rules.py](../src/mhc_rankings/scheduler_rules.py). These are opportunities for shared services, not a reason to rewrite the project.

## Recommended data architecture

**Yes: save the JSON responses.** Treat them as immutable evidence of what GameSheet returned—not as another independently editable source of truth. Keep a single *accepted canonical season snapshot* as the input to all processing commands.

```mermaid
flowchart LR
    API[GameSheet API] --> RAW[Immutable raw response pages + fetch metadata]
    HTML[Imported saved HTML] --> RAW
    ROSTER[Versioned roster and aliases] --> NORMALIZE
    RAW --> NORMALIZE[Normalize, validate and reconcile]
    NORMALIZE --> REVIEW{Changes accepted?}
    REVIEW -- Yes --> SNAP[Immutable canonical season snapshot]
    REVIEW -- No --> QUAR[Retain rejected fetch and diagnostics]

    SNAP --> BUILD[Ranking / review / scheduler / playoffs]
    CONFIG[Versioned rules and report inputs] --> BUILD
    BUILD --> RELEASE[Staged output release + manifest]
    RELEASE --> CURRENT[Atomic current-release pointer]
```

### Define authority explicitly

| Data | Authority | How commands use it |
|---|---|---|
| Upstream game observations | GameSheet responses or clearly marked manual import | Immutable evidence; never edited |
| Accepted games and schedule | One versioned canonical season snapshot | Common input to every command |
| Roster, aliases and policies | Versioned project configuration | Explicit inputs to normalization and calculations |
| Rankings, matchup proposals and reports | Derived artifacts | Rebuildable outputs; not independently authoritative |

A generated schedule proposal is not automatically an official GameSheet schedule. Preserve that distinction rather than merging the two silently.

### Practical implementation

1. **Capture raw pages per acquisition.** Save exact response bodies, endpoint and filters, page offsets, retrieval time, reported counts, response status and checksums. Capture saved-HTML imports with their own source type and mark their completeness as unverified. Do not retain credentials or sensitive headers.

2. **Build a canonical snapshot.** Initially, a versioned JSON file or SQLite database is sufficient; a database server is unnecessary. Preserve both the upstream `gameId` and displayed game number, names before and after alias resolution, status, date, scores and location. Use a season/source-scoped stable upstream identity for reconciliation.

3. **Make corrections explicit.** Compare against the last accepted snapshot; show additions, changes, removals and status transitions. Require approval for disputed changes and record the decision and reason. A legitimate cancellation or correction should not require deleting the previous file.

4. **Require completeness checks.** Validate schema, dates, scores, team identities, duplicate/conflicting IDs and pagination counts before acceptance. Detect a changing collection across pages where possible; an offset-paginated API does not guarantee a transactionally consistent snapshot. Retry transient failures with bounded backoff, but never silently accept partial data.

5. **Produce a manifest for every build.** Record snapshot IDs/checksums; roster and policy checksums; command and options; code revision **and dirty-worktree state**; dependency lockfile checksum; schema and algorithm versions; build time; and output checksums. Include inputs such as prior-season snapshots, the first-half matchup file, and the season-review order file when applicable. Distinguish an unavailable schedule from an intentionally empty one.

6. **Stage and publish a complete release.** Generate and validate all required outputs in a new directory, then atomically switch one `current` pointer or equivalent on the same filesystem. Keep the prior release available for rollback. Do not claim an atomic multi-file update from separate renames alone.

7. **Make builds offline by default.** Fetching should be an explicit acquisition step; ranking, season review and playoffs should consume a specified snapshot or the accepted current snapshot. If stale data is permitted, require an explicit choice and display its age and snapshot ID.

For existing TSVs without raw history, import them as **legacy snapshots with unknown upstream provenance**. Do not invent historical lineage. Continue exporting TSV for compatibility during migration, but make it a projection of the canonical snapshot rather than a second editable master.

## Maintainability priorities

1. **First:** introduce shared validation, stable identities, raw capture, snapshot manifests, and failure-safe publication. Add tests for truncated pages, conflicting duplicates, changed results, stale rankings, and failures during publication.
2. **Next:** extract a shared season-loading/build service used by all CLIs. Keep CLI argument parsing thin, and pass an explicit snapshot and configuration into calculation functions.
3. **Then:** split the large scheduler by responsibility—policy, matching/search, validation, and CLI—while retaining [scheduler_rules.py](../src/mhc_rankings/scheduler_rules.py) as the policy authority. Share the relevant cutoff rule with season review if the business meaning is indeed the same.
4. **Finally:** consolidate generated-output locations and document which files are authoritative. For example, [generate_all.sh](../generate_all.sh) names a varsity file that differs from the configured filename in [teams.toml](../mhc-results/varsity2026-27/teams.toml). Also reconcile the Python prerequisite in [README.md](../README.md) with [pyproject.toml](../pyproject.toml).

## Graph and verification

The local code graph was refreshed: [graph report](../graphify-out/GRAPH_REPORT.md) and [interactive graph](../graphify-out/graph.html). The refresh did not perform semantic extraction of documents or images; 24 unclassified files are not represented. Its diagnostic reported four self-loop edges, so graph relationships should remain navigation aids rather than proof.

This was a source review; the test suite was not run.
