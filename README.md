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
| `combined_injuries.csv` | Overwrite | Identifier, Pos, Player, Status |
| `league_results.csv` | **Season-to-date rebuild** on each daily export (reuses on-disk lines) | Identifier, Date, OPP, RESULT, ATS/OU, Spread, Total |
| `odds_lines.csv` | Overwrite for **today only** (catch-up ranges skip; empty skips) | Full sportsbook lines by market |
| `odds.csv` | Overwrite for **today only** via `export-daily` or `odds` CLI | One row per game with spread/total/moneyline |
| `scoreboard.csv` | Overwrite | Daily scoreboard rows |

Use either `--date` or `--from` / `--to` (not both). `--from` and `--to` must be used together.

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

## Other commands

```bash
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
└── utils.py

data/exports/          # Flat current CSV output
```

## Data sources

| Feature | Source |
|---------|--------|
| Player box scores | `PlayerGameLogs` (date filter) |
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
