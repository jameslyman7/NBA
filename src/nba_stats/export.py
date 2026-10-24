"""CSV export utilities for daily NBA data."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from nba_stats.boxscores import get_season_player_boxscores, get_season_team_boxscores
from nba_stats.daily import DailyExport, collect_daily_export
from nba_stats.schedules import build_season_league_results, build_season_schedules
from nba_stats.utils import DEFAULT_EXPORT_DIR, api_pause, current_season, parse_game_date

# Flat files under data/exports/. Player/team boxscores are upserted by Date;
# league_results is rebuilt season-to-date on each daily export; other files overwrite.
DAILY_FILES = {
    "player_boxscores": "boxscores.csv",
    "team_boxscores": "team_boxscores.csv",
    "injuries": "combined_injuries.csv",
    "league_results": "league_results.csv",
    "odds_lines": "odds_lines.csv",
    "odds_summary": "odds.csv",
    "scoreboard": "scoreboard.csv",
}

UPSERT_KEYS = {"player_boxscores", "team_boxscores"}

# Current betting lines should not be wiped by historical catch-up exports.
ODDS_KEYS = {"odds_lines", "odds_summary"}


def _load_existing_csv(path: Path) -> pd.DataFrame | None:
    if not path.exists():
        return None
    try:
        return pd.read_csv(path)
    except (OSError, pd.errors.EmptyDataError, pd.errors.ParserError):
        return None


def refresh_season_league_results_csv(
    output_dir: Path | str,
    season: str | None = None,
    fresh_odds_by_date: dict[date, pd.DataFrame] | None = None,
    include_odds: bool = True,
) -> tuple[pd.DataFrame, Path]:
    """Rebuild season-to-date league_results.csv, reusing on-disk lines when possible."""
    target_dir = Path(output_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    path = target_dir / DAILY_FILES["league_results"]
    reuse = _load_existing_csv(path)
    df = build_season_league_results(
        season=season,
        include_odds=include_odds,
        reuse_results=reuse,
        fresh_odds_by_date=fresh_odds_by_date,
    )
    df.to_csv(path, index=False)
    return df, path


def _normalize_date_series(series: pd.Series) -> pd.Series:
    """Normalize Date column values for comparison across formats."""
    return pd.to_datetime(series, errors="coerce").dt.normalize()


def upsert_csv_by_date(path: Path, new_rows: pd.DataFrame, date_column: str = "Date") -> Path:
    """
    Merge new_rows into path by replacing any existing rows for the same Date(s).

    Creates the file when missing. No-ops when new_rows is empty (keeps existing).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    if new_rows is None or new_rows.empty:
        if not path.exists():
            pd.DataFrame(new_rows).to_csv(path, index=False)
        return path

    if not path.exists():
        new_rows.to_csv(path, index=False)
        return path

    existing = pd.read_csv(path)
    if existing.empty or date_column not in existing.columns:
        new_rows.to_csv(path, index=False)
        return path
    if date_column not in new_rows.columns:
        new_rows.to_csv(path, index=False)
        return path

    new_dates = set(_normalize_date_series(new_rows[date_column]).dropna())
    if not new_dates:
        new_rows.to_csv(path, index=False)
        return path

    keep_mask = ~_normalize_date_series(existing[date_column]).isin(new_dates)
    combined = pd.concat([existing.loc[keep_mask], new_rows], ignore_index=True)
    sort_key = _normalize_date_series(combined[date_column])
    combined = combined.assign(_sort=sort_key).sort_values("_sort", kind="stable").drop(columns=["_sort"])
    combined.to_csv(path, index=False)
    return path


def export_daily_csv(
    export: DailyExport,
    output_dir: Path | str | None = None,
    *,
    write_league_results: bool = True,
    write_odds: bool = True,
) -> dict[str, Path]:
    """
    Write daily export DataFrames to flat CSVs under data/exports/.

    player/team boxscores.csv are upserted by Date; other files are overwritten.
    Odds files are skipped when write_odds is False or the day's odds are empty
    (so catch-up runs do not wipe a fresher odds.csv).
    """
    output_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    output_dir.mkdir(parents=True, exist_ok=True)

    written: dict[str, Path] = {}
    payload = {
        "player_boxscores": export.player_boxscores,
        "team_boxscores": export.team_boxscores,
        "injuries": export.injuries,
        "league_results": export.league_results,
        "odds_lines": export.odds_lines,
        "odds_summary": export.odds_summary,
        "scoreboard": export.scoreboard,
    }

    for key, filename in DAILY_FILES.items():
        if key == "league_results" and not write_league_results:
            continue
        path = output_dir / filename
        if key in ODDS_KEYS:
            if not write_odds:
                if path.exists():
                    written[key] = path
                continue
            df = payload[key]
            if df is None or df.empty:
                if path.exists():
                    written[key] = path
                continue
            df.to_csv(path, index=False)
            written[key] = path
            continue

        df = payload[key]
        if key in UPSERT_KEYS:
            upsert_csv_by_date(path, df)
        else:
            df.to_csv(path, index=False)
        written[key] = path

    return written


def run_daily_export(
    game_date: date | str | None = None,
    output_dir: Path | str | None = None,
    include_espn_injuries: bool = True,
    *,
    refresh_league_results: bool = True,
    write_odds: bool | None = None,
) -> tuple[DailyExport, dict[str, Path]]:
    """Collect and export daily NBA data in one call."""
    export_date = parse_game_date(game_date)
    target_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    export = collect_daily_export(
        game_date=export_date,
        include_espn_injuries=include_espn_injuries,
    )
    # Only refresh flat odds files when exporting today's slate (or caller forces it).
    if write_odds is None:
        write_odds = export_date == date.today()
    paths = export_daily_csv(
        export,
        output_dir=target_dir,
        write_league_results=False,
        write_odds=write_odds,
    )
    if refresh_league_results:
        season = current_season(export_date)
        fresh = {export_date: export.odds_summary} if not export.odds_summary.empty else None
        print(f"Refreshing season-to-date league_results for {season}...", flush=True)
        league_df, league_path = refresh_season_league_results_csv(
            target_dir,
            season=season,
            fresh_odds_by_date=fresh,
        )
        export.league_results = league_df
        paths["league_results"] = league_path
    return export, paths


def run_daily_export_range(
    start_date: date | str,
    end_date: date | str,
    output_base: Path | str | None = None,
    include_espn_injuries: bool = True,
) -> dict[date, dict[str, Path]]:
    """
    Export each date from start_date through end_date (inclusive) into the same
    flat output directory.

    Player and team boxscores are upserted per day. league_results is rebuilt
    once at the end for the full season-to-date. Odds files are only written
    when the range includes today. Injuries/scoreboard reflect the last day.
    """
    start = parse_game_date(start_date)
    end = parse_game_date(end_date)
    if end < start:
        raise ValueError(f"end_date {end.isoformat()} is before start_date {start.isoformat()}")

    target_dir = Path(output_base) if output_base else DEFAULT_EXPORT_DIR
    results: dict[date, dict[str, Path]] = {}
    current = start
    last_odds: dict[date, pd.DataFrame] = {}
    while current <= end:
        print(f"Exporting {current.isoformat()}...", flush=True)
        export, paths = run_daily_export(
            game_date=current,
            output_dir=target_dir,
            include_espn_injuries=include_espn_injuries,
            refresh_league_results=False,
            write_odds=(current == date.today()),
        )
        if not export.odds_summary.empty:
            last_odds[current] = export.odds_summary
        results[current] = paths
        if current < end:
            api_pause()
        current += timedelta(days=1)

    season = current_season(end)
    print(f"Refreshing season-to-date league_results for {season}...", flush=True)
    league_df, league_path = refresh_season_league_results_csv(
        target_dir,
        season=season,
        fresh_odds_by_date=last_odds or None,
    )
    for paths in results.values():
        paths["league_results"] = league_path
    return results


def run_season_boxscores_export(
    season: str | None = None,
    output_dir: Path | str | None = None,
    season_type: str = "Regular Season",
) -> dict[str, Path]:
    """
    Write full-season player and team box score CSVs (complete overwrite).

    Default paths:
        data/exports/boxscores.csv
        data/exports/team_boxscores.csv
    """
    season = season or current_season()
    target_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    player_df = get_season_player_boxscores(season=season, season_type=season_type)
    api_pause()
    team_df = get_season_team_boxscores(season=season, season_type=season_type)

    paths = {
        "player_boxscores": target_dir / "boxscores.csv",
        "team_boxscores": target_dir / "team_boxscores.csv",
    }
    player_df.to_csv(paths["player_boxscores"], index=False)
    team_df.to_csv(paths["team_boxscores"], index=False)
    return paths


def run_season_league_results_export(
    season: str | None = None,
    output_dir: Path | str | None = None,
    include_odds: bool = True,
) -> tuple[pd.DataFrame, Path]:
    """
    Write a full-season league_results.csv (complete overwrite).

    Default path: data/exports/league_results.csv
    """
    season = season or current_season()
    target_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    df = build_season_league_results(season=season, include_odds=include_odds)
    path = target_dir / "league_results.csv"
    df.to_csv(path, index=False)
    return df, path


def run_season_schedules_export(
    season: str | None = None,
    output_dir: Path | str | None = None,
    game_types: list[str] | None = None,
) -> tuple[pd.DataFrame, Path]:
    """
    Write a concatenated team schedules.csv for a season (complete overwrite).

    Default path: data/exports/schedules.csv
    """
    season = season or current_season()
    target_dir = Path(output_dir) if output_dir else DEFAULT_EXPORT_DIR
    target_dir.mkdir(parents=True, exist_ok=True)

    df = build_season_schedules(season=season, game_types=game_types)
    path = target_dir / "schedules.csv"
    df.to_csv(path, index=False)
    return df, path
