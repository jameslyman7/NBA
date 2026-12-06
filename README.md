# NBA Stats

Fetch NBA data — box scores, schedules, injuries, betting lines, and results — using the [nba_api](https://github.com/swar/nba_api) Python library.

This project replaces the Selenium scrapers in `C:\Users\crgly\PythonProjects\NBA` with API-based daily exports that produce the same CSV column layouts for Excel (NBAUpdater), PostgreSQL, and pgvector ingestion.

## Setup

This project uses [uv](https://docs.astral.sh/uv/). From the project root:

```bash
uv sync --system-certs
```

> **Note:** The project is named `nba-stats` (not `nba-api`) to avoid a naming conflict with the PyPI `nba_api` package.

## Daily export (primary workflow)

Once the season starts, run this to refresh flat CSVs under `data/exports/`:

```bash
# Single day (omit --date to use calendar today)
uv run python -m nba_stats export-daily --date 2026-10-23

# Catch up on multiple missed days (inclusive range; upserts boxscores by date)
uv run python -m nba_stats export-daily --from 2026-10-20 --to 2026-10-23

# Full-season rebuild of player + team boxscores (overwrites those files)
uv run python -m nba_stats export-season-boxscores --season 2026-27
```

**Today vs yesterday:** with no `--date`, `export-daily` uses **calendar today**. After overnight games, a morning run will not include last night unless you pass yesterday explicitly, e.g. `--date 2026-10-23` or a `--from` / `--to` range that covers it. Re-run a date after finals post to refresh that day's box scores and ATS/OU.

All current files live flat in `data/exports/` (no dated subfolders):

| File | Write mode | Columns |
|------|------------|---------|
| `boxscores.csv` | **Upsert by Date** (`--date` / `--from`--`--to`) or full overwrite via season export | Player, Player ID, Pos, Team, Match up, Date, W/L, Min, Pts, ... FP |
| `team_boxscores.csv` | **Upsert by Date** (same as player boxscores) | Team, Match up, Date, W/L, Min, Pts, Opp Pts, ... +/- |
| `combined_injuries.csv` | Overwrite | Team, Date, Player, Pos, Status, Comments |
| `combined_injuries_clean.csv` | Derived (same layout for NBA.xlsm) | Team, Date, Player, Pos, Status, Comments |
| `league_results.csv` | **Season-to-date rebuild** on each daily export (reuses on-disk lines) | Identifier, Date, OPP, RESULT, ATS/OU, Spread, Total |
| `odds_lines.csv` | Always refreshed to **calendar today** at end of `export-daily` / `odds` | Full sportsbook lines by market |
| `odds.csv` | Always refreshed to **calendar today** at end of `export-daily` / `odds` | One row per game with spread/total/moneyline |
| `schedules.csv` | Always refreshed (no Preseason; includes NBA Cup) at end of `export-daily` / `update` | Identifier, Date, OPP, Time, Location, Game Type |
| `scoreboard.csv` | Overwrite | Daily scoreboard rows |

Use either `--date` or `--from` / `--to` (not both). A date with no games (or no final games yet) prints a note and leaves the box score files unchanged; injuries, league_results, schedules, and today's odds still refresh. `--from` and `--to` must be used together.

### Python API

```python
from datetime import date
from nba_stats import run_daily_export, run_daily_export_range

export, paths = run_daily_export(game_date=date(2026, 10, 23))
print(paths["player_boxscores"])
print(export.league_results.head())

# Multi-day catch-up:
# - player/team boxscores upserted by Date
# - league_results rebuilt once season-to-date at the end
# - odds files written only if the range includes calendar today
# - injuries/scoreboard reflect the last day in the range
results = run_daily_export_range(
    start_date=date(2026, 10, 20),
    end_date=date(2026, 10, 23),
)
```

## Unattended update (scheduled)

`update` is the hands-off version of `export-daily`, meant for Windows Task Scheduler:

```bash
uv run python -m nba_stats update              # catch up through yesterday
uv run python -m nba_stats update --dry-run    # print the plan only
uv run python -m nba_stats validate            # run the checks on data/exports
```

What one run does:

1. **Plans the dates.** Reads `data/exports/.update_state.json` (`last_success_date`) and exports `last_success_date` .. yesterday, re-fetching the last good day too (`--overlap-days 1`) to pick up stat corrections and late ATS/OU. With no state file it starts from the newest `Date` in `boxscores.csv`. If already current, it only refreshes today's odds and ESPN injuries. Gaps longer than `--max-days` (21) are refused; use the season exports for those.
2. **Exports** with retry and backoff (`--retries 3`, 30s / 60s ...), then writes `combined_injuries_clean.csv`.
3. **Validates** before anything downstream sees the files:
   - no duplicate `Player ID + Date` / `Team + Date`
   - every team row has its opponent's row, and `Opp Pts` matches
   - player `Pts` sum to team `Pts` for every team-game
   - every final game on `scoreboard.csv` is in `team_boxscores.csv`
   - injuries file not empty; clean file row count matches
   - boxscores / team_boxscores / league_results never shrink vs. the last good run
4. **On success** looks up today's first tip-off and logs a reminder for the manual Results_Ledger capture (below), then advances the state file. **On failure** restores the pre-run CSVs, keeps the bad set in `data/backups/failed/`, leaves the state alone (the next run retries the same dates), and exits non-zero.

All CSV writes go through a temp file + rename, so a reader never sees a half-written file.

| Exit code | Meaning |
|-----------|---------|
| 0 | OK |
| 2 | Validation failed (CSVs rolled back) |
| 3 | Export failed after retries (CSVs rolled back) |
| 4 | Catch-up window too long |

Logs: `logs/update_YYYY-MM-DD.log`.

### Manual step: capture Todays_Slate into Results_Ledger

Copying the new Todays_Slate entries into Results_Ledger stays **manual**, and it must be done **before tip-off of the first game on that day's schedule**, so the ledger records pre-game lines and ratings. Order: `update` → NBAUpdater loads results and today's odds → capture. Each successful `update` logs the deadline, e.g. `MANUAL STEP: ... before the first tip at 4:00 PM` (also saved as `first_tip_today` in the state file), and, if the first game has already started, notes that an uncaptured slate is now late (it can't see whether you already did the capture). Weekend and holiday slates can tip mid-morning, so check the time rather than assuming an evening start.

### Task Scheduler

Schedule: **at every startup (+5 min)**, **Thu–Sun 3:00 AM** and **Mon–Wed 12:00 PM** (local clock time, unaffected by daylight-saving changes). The startup trigger is the one that matters when the PC is off overnight: Windows' "run missed task" option proved unreliable after a full shutdown. Register it once from an elevated PowerShell in this folder:

```powershell
powershell -ExecutionPolicy Bypass -File scripts\register_update_task.ps1
```

The task (`NBA Stats Update`) runs hidden whether or not you're logged on, and stops after an hour. Check `logs\update_YYYY-MM-DD.log` and the task's *Last Run Result* (exit codes above). Test it any time with `Start-ScheduledTask -TaskName 'NBA Stats Update'`.

Before the Results_Ledger capture, run `update` by hand for the freshest odds and injuries.

## Other commands

```bash
# Dates with games in a range (one YYYY-MM-DD per line; used by NBAUpdater's Python Runner)
uv run python -m nba_stats game-days --from 2026-11-01 --to 2026-11-04

# Today's scoreboard
uv run python -m nba_stats scoreboard

# Today's betting lines (prints table + overwrites data/exports/odds.csv)
uv run python -m nba_stats odds
uv run python -m nba_stats odds --date 2026-10-23
uv run python -m nba_stats odds --book DraftKings --lines
uv run python -m nba_stats odds --output path/to/odds.csv

# Full season schedule
uv run python -m nba_stats schedule --season 2026-27

# League standings
uv run python -m nba_stats standings 

# Single-game box score / inactives
uv run python -m nba_stats boxscore 0022400001
uv run python -m nba_stats inactives 0022400001

# Season exports (flat overwrite into data/exports/)
uv run python -m nba_stats export-season-boxscores --season 2026-27
uv run python -m nba_stats export-season-league-results --season 2026-27
uv run python -m nba_stats export-season-schedules --season 2026-27
```

## Project layout

```
src/nba_stats/
├── __init__.py
├── __main__.py        # CLI
├── _ssl.py            # OS cert store (truststore) before HTTPS
├── boxscores.py       # Daily player/team box scores
├── daily.py           # Daily collection bundle
├── export.py          # CSV export
├── injuries.py        # ESPN + game inactive lists
├── odds.py            # Spread/total/moneyline from NBA CDN
├── schedules.py       # Scoreboard + league results w/ lines
├── standings.py
├── teams.py           # Tricode mapping (LAC, NOP, etc.)
├── transform.py       # Legacy CSV schema transforms
├── update.py          # Unattended catch-up + validate + rollback
├── validate.py        # Validation gate for data/exports
├── clean_combined_injuries.py  # combined_injuries_clean.csv
└── utils.py

data/exports/          # Flat current CSV output
```

## Data sources

| Feature | Source |
|---------|--------|
| Player box scores (daily) | `BoxScoreTraditionalV3` per final game |
| Player box scores (season) | `PlayerGameLogs` |
| Team box scores | `LeagueGameLog` (team rows, date filter) |
| Daily scoreboard | `ScoreboardV3` |
| Spread / total / ML | NBA live odds (today) + ESPN odds (historical / future dates) |
| League injuries | ESPN public API (replaces Vegas Insider scrape) |
| Game inactives | `BoxScoreSummaryV3` |
| Season schedule | `ScheduleLeagueV2` |
| Standings | `LeagueStandingsV3` |

## Legacy project mapping

Your Selenium project at `C:\Users\crgly\PythonProjects\NBA` used:

- **nba.com/stats** player & team box score pages → now `PlayerGameLogs` + `LeagueGameLog`
- **Vegas Insider** injuries & schedule/lines → now ESPN injuries + NBA live odds + scoreboard results
- **Per-team CSV concat scripts** → single daily export with the same combined schemas

## Rate limiting

The NBA stats API can throttle requests. The export pipeline adds pauses between per-game inactive lookups. Re-run `export-daily --date YYYY-MM-DD` after games finish to refresh that day's box scores and ATS/OU results.

## Next steps for your pipeline

1. Run `export-daily` for the game date you care about (often yesterday in the morning, or `--from` / `--to` to catch up)
2. Or rebuild player/team boxscores with `export-season-boxscores` when you want a complete file
3. Load CSVs into Excel via NBAUpdater, and/or into PostgreSQL / pgvector
