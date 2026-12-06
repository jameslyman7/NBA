"""Unattended daily update: catch-up export -> clean injuries -> validate.

Usage:
    uv run python -m nba_stats update            # catch up through yesterday
    uv run python -m nba_stats update --dry-run  # show the plan only

State lives in data/exports/.update_state.json:
    last_success_date  last game date exported AND validated
    row_counts         row counts from that run (used by the shrink check)

On validation failure the pre-run CSVs are restored, the bad set is kept in
data/backups/failed/ for inspection, the state file is NOT advanced, and the
process exits non-zero (so Task Scheduler / the next step can react).
"""

from __future__ import annotations

import json
import logging
import shutil
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd

from nba_stats.clean_combined_injuries import clean_injuries
from nba_stats.export import (
    DAILY_FILES,
    run_daily_export_range,
    write_current_odds_csv,
    write_current_schedules_csv,
)
from nba_stats.utils import DEFAULT_EXPORT_DIR, atomic_to_csv
from nba_stats.validate import INJURIES_CLEAN_FILE, PLAYER_FILE, validate_exports

PROJECT_ROOT = DEFAULT_EXPORT_DIR.parents[1]
STATE_FILE_NAME = ".update_state.json"
LOG_DIR = PROJECT_ROOT / "logs"
BACKUP_DIR = PROJECT_ROOT / "data" / "backups"

EXIT_OK = 0
EXIT_VALIDATION_FAILED = 2
EXIT_EXPORT_FAILED = 3
EXIT_CONFIG = 4

log = logging.getLogger("nba_stats.update")


# --------------------------------------------------------------------------- state

def load_state(export_dir: Path) -> dict:
    path = export_dir / STATE_FILE_NAME
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        log.warning("Could not read %s; treating as no prior state", path)
        return {}


def save_state(export_dir: Path, state: dict) -> None:
    path = export_dir / STATE_FILE_NAME
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(path)


def _latest_boxscore_date(export_dir: Path) -> date | None:
    """Bootstrap: newest Date already in boxscores.csv."""
    path = export_dir / PLAYER_FILE
    if not path.exists():
        return None
    try:
        dates = pd.to_datetime(pd.read_csv(path, usecols=["Date"])["Date"], errors="coerce")
    except (ValueError, pd.errors.EmptyDataError):
        return None
    latest = dates.max()
    return None if pd.isna(latest) else latest.date()


def plan_range(
    export_dir: Path,
    state: dict,
    *,
    through: date,
    overlap_days: int,
) -> tuple[date, date] | None:
    """
    Dates to export: (last_success - overlap + 1) .. through.

    overlap_days=1 re-fetches the last good date too, picking up stat corrections
    and late ATS/OU. Returns None when there is nothing new to export.
    """
    last = state.get("last_success_date")
    last_date = date.fromisoformat(last) if last else _latest_boxscore_date(export_dir)
    if last_date is None:
        return through, through
    if last_date >= through:
        return None
    start = last_date + timedelta(days=1) - timedelta(days=max(overlap_days, 0))
    return start, through


# --------------------------------------------------------------------------- backups

def _snapshot(src_dir: Path, dest_dir: Path) -> None:
    dest_dir.mkdir(parents=True, exist_ok=True)
    for name in [*DAILY_FILES.values(), INJURIES_CLEAN_FILE]:
        src = src_dir / name
        if src.exists():
            shutil.copy2(src, dest_dir / name)


def _restore(backup_dir: Path, export_dir: Path) -> None:
    for src in backup_dir.glob("*.csv"):
        shutil.copy2(src, export_dir / (src.name + ".tmp"))
        (export_dir / (src.name + ".tmp")).replace(export_dir / src.name)


# --------------------------------------------------------------------------- steps

def _with_retries(fn, *, attempts: int, base_delay: float, what: str):
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except Exception as exc:  # nba_api raises a mix of requests/JSON/timeout errors
            if attempt == attempts:
                raise
            delay = base_delay * (2 ** (attempt - 1))
            log.warning("%s failed (attempt %d/%d): %s; retrying in %.0fs",
                        what, attempt, attempts, exc, delay)
            time.sleep(delay)


def _refresh_today(export_dir: Path) -> None:
    """Nothing to catch up: still refresh odds, schedules, and ESPN injuries."""
    from nba_stats.injuries import get_daily_injuries

    write_current_odds_csv(export_dir)
    write_current_schedules_csv(export_dir)
    injuries = get_daily_injuries(game_ids=None, include_espn=True, export_date=date.today())
    if injuries.empty:
        raise RuntimeError("ESPN injury report came back empty; keeping existing file")
    atomic_to_csv(injuries, export_dir / DAILY_FILES["injuries"])


def first_tip_today() -> datetime | None:
    """Earliest scheduled tip-off today, in local time (None if no games / lookup fails)."""
    from nba_stats.schedules import get_scoreboard

    try:
        games = get_scoreboard(date.today())["games"]
    except Exception as exc:
        log.warning("Could not look up today's first tip-off: %s", exc)
        return None
    if games.empty or "gameTimeUTC" not in games.columns:
        return None
    tips = pd.to_datetime(games["gameTimeUTC"], utc=True, errors="coerce").dropna()
    if tips.empty:
        return None
    return tips.min().to_pydatetime().astimezone()  # system local time zone


def _capture_reminder(state: dict) -> None:
    """Results_Ledger capture is manual and must happen before the first tip."""
    tip = first_tip_today()
    if tip is None:
        log.info("No games today; no Todays_Slate capture needed")
        return
    state["first_tip_today"] = tip.isoformat(timespec="minutes")
    when = tip.strftime("%I:%M %p").lstrip("0")
    if datetime.now().astimezone() >= tip:
        log.info("First game tipped at %s. If today's Todays_Slate -> Results_Ledger capture "
                 "isn't done yet, it's now late (lines may have moved)", when)
    else:
        log.warning("MANUAL STEP: after NBAUpdater loads today's data, copy the new Todays_Slate "
                    "entries into Results_Ledger before the first tip at %s", when)


def setup_logging(log_dir: Path = LOG_DIR) -> Path:
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"update_{date.today().isoformat()}.log"
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger("nba_stats")
    root.setLevel(logging.INFO)
    if not root.handlers:
        for handler in (logging.FileHandler(log_path, encoding="utf-8"), logging.StreamHandler(sys.stdout)):
            handler.setFormatter(fmt)
            root.addHandler(handler)
    return log_path


def run_update(
    export_dir: Path | str | None = None,
    *,
    through: date | None = None,
    overlap_days: int = 1,
    max_days: int = 21,
    retries: int = 3,
    retry_delay: float = 30.0,
    include_espn_injuries: bool = True,
    dry_run: bool = False,
) -> int:
    """Run the full unattended update. Returns a process exit code."""
    export_dir = Path(export_dir) if export_dir else DEFAULT_EXPORT_DIR
    through = through or (date.today() - timedelta(days=1))
    state = load_state(export_dir)
    window = plan_range(export_dir, state, through=through, overlap_days=overlap_days)

    if window:
        start, end = window
        n_days = (end - start).days + 1
        log.info("Plan: export %s .. %s (%d day(s)); last good date: %s",
                 start, end, n_days, state.get("last_success_date", "none (bootstrapped from boxscores.csv)"))
        if n_days > max_days:
            log.error("Catch-up window is %d days (> --max-days %d). For a gap that large run "
                      "`export-season-boxscores` / `export-season-league-results`, or pass a larger --max-days.",
                      n_days, max_days)
            return EXIT_CONFIG
    else:
        log.info("Plan: already current through %s; refreshing today's odds, schedules + injuries only", through)

    if dry_run:
        return EXIT_OK

    pre_dir = BACKUP_DIR / "pre_update"
    _snapshot(export_dir, pre_dir)

    try:
        if window:
            _with_retries(
                lambda: run_daily_export_range(
                    start_date=start,
                    end_date=end,
                    output_base=export_dir,
                    include_espn_injuries=include_espn_injuries,
                ),
                attempts=retries, base_delay=retry_delay, what=f"export {start}..{end}",
            )
        else:
            _with_retries(lambda: _refresh_today(export_dir),
                          attempts=retries, base_delay=retry_delay, what="today's refresh")
        clean_injuries(export_dir)
    except Exception:
        log.exception("Export failed; restoring pre-run CSVs")
        _restore(pre_dir, export_dir)
        return EXIT_EXPORT_FAILED

    report = validate_exports(export_dir, previous_counts=state.get("row_counts"))
    for line in report.summary().splitlines():
        (log.info if report.ok else log.error)(line)

    if not report.ok:
        failed_dir = BACKUP_DIR / "failed"
        _snapshot(export_dir, failed_dir)
        _restore(pre_dir, export_dir)
        log.error("Validation failed: restored pre-run CSVs; bad set kept in %s", failed_dir)
        return EXIT_VALIDATION_FAILED

    new_state = {
        "last_success_date": (window[1] if window else
                              date.fromisoformat(state["last_success_date"]) if state.get("last_success_date")
                              else through).isoformat(),
        "last_run": datetime.now().isoformat(timespec="seconds"),
        "row_counts": report.row_counts,
        "warnings": report.warnings,
    }
    _capture_reminder(new_state)
    save_state(export_dir, new_state)
    log.info("Update OK; last good date is now %s", new_state["last_success_date"])
    return EXIT_OK
