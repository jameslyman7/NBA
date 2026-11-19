"""Validation gate for data/exports CSVs before they are handed to NBAUpdater.

Self-contained (pandas + stdlib only) so it can be run on its own:

    uv run python -m nba_stats validate

Errors block the handoff; warnings are logged but do not.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd

PLAYER_FILE = "boxscores.csv"
TEAM_FILE = "team_boxscores.csv"
RESULTS_FILE = "league_results.csv"
INJURIES_FILE = "combined_injuries.csv"
INJURIES_CLEAN_FILE = "combined_injuries_clean.csv"
SCOREBOARD_FILE = "scoreboard.csv"

# Files whose row counts should never shrink between successful runs.
GROWTH_FILES = (PLAYER_FILE, TEAM_FILE, RESULTS_FILE)

REQUIRED_COLUMNS = {
    PLAYER_FILE: ["Player", "Player ID", "Team", "Match up", "Date", "W/L", "Pts"],
    TEAM_FILE: ["Team", "Match up", "Date", "W/L", "Pts", "Opp Pts"],
    RESULTS_FILE: ["Identifier", "Date", "OPP", "RESULT"],
    INJURIES_FILE: ["Team", "Date", "Player", "Pos", "Status", "Comments"],
}

MIN_INJURY_ROWS_WARN = 20


@dataclass
class ValidationReport:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    row_counts: dict[str, int] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors

    def error(self, msg: str) -> None:
        self.errors.append(msg)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)

    def summary(self) -> str:
        lines = [f"Validation {'PASSED' if self.ok else 'FAILED'}"]
        lines += [f"  rows {name}: {n}" for name, n in self.row_counts.items()]
        lines += [f"  ERROR: {e}" for e in self.errors]
        lines += [f"  warning: {w}" for w in self.warnings]
        return "\n".join(lines)


def _read(path: Path, report: ValidationReport) -> pd.DataFrame | None:
    if not path.exists():
        report.error(f"{path.name} is missing")
        return None
    try:
        df = pd.read_csv(path)
    except pd.errors.EmptyDataError:
        report.error(f"{path.name} is empty")
        return None
    except (OSError, pd.errors.ParserError) as exc:
        report.error(f"{path.name} could not be parsed: {exc}")
        return None
    report.row_counts[path.name] = len(df)
    missing = [c for c in REQUIRED_COLUMNS.get(path.name, []) if c not in df.columns]
    if missing:
        report.error(f"{path.name} is missing columns: {', '.join(missing)}")
        return None
    return df


def _opponent(matchup: str) -> str | None:
    # "BOS @ DET" / "NYK vs. PHI" -> last token is the opponent tricode.
    if not isinstance(matchup, str) or not matchup.strip():
        return None
    return matchup.split()[-1].strip()


def _sample(keys, limit: int = 5) -> str:
    keys = list(keys)
    shown = ", ".join(str(k) for k in keys[:limit])
    return shown + (f" (+{len(keys) - limit} more)" if len(keys) > limit else "")


def _check_boxscores(players: pd.DataFrame, teams: pd.DataFrame, report: ValidationReport) -> None:
    players = players.copy()
    teams = teams.copy()
    players["_date"] = pd.to_datetime(players["Date"], errors="coerce").dt.normalize()
    teams["_date"] = pd.to_datetime(teams["Date"], errors="coerce").dt.normalize()

    for name, df in ((PLAYER_FILE, players), (TEAM_FILE, teams)):
        bad = int(df["_date"].isna().sum())
        if bad:
            report.error(f"{name}: {bad} row(s) with an unparseable Date")

    dup_players = players[players.duplicated(subset=["Player ID", "_date"], keep=False)]
    if not dup_players.empty:
        keys = dup_players[["Player", "Date"]].drop_duplicates().itertuples(index=False, name=None)
        report.error(f"{PLAYER_FILE}: duplicate Player ID + Date rows: {_sample(keys)}")

    dup_teams = teams[teams.duplicated(subset=["Team", "_date"], keep=False)]
    if not dup_teams.empty:
        keys = dup_teams[["Team", "Date"]].drop_duplicates().itertuples(index=False, name=None)
        report.error(f"{TEAM_FILE}: duplicate Team + Date rows: {_sample(keys)}")

    # Every team row needs its opponent's row, and the scores must agree.
    team_pts = {
        (team, day): pts
        for team, day, pts in teams[["Team", "_date", "Pts"]].itertuples(index=False, name=None)
    }
    unpaired, score_mismatch = [], []
    for row in teams[["Team", "Match up", "Date", "_date", "Opp Pts"]].itertuples(index=False, name=None):
        opp = _opponent(row[1])
        key = (opp, row[3])
        if key not in team_pts:
            unpaired.append(f"{row[0]} {row[2]}")
        elif team_pts[key] != row[4]:
            score_mismatch.append(f"{row[0]} {row[2]} (Opp Pts {row[4]} vs {opp} Pts {team_pts[key]})")
    if unpaired:
        report.error(f"{TEAM_FILE}: games missing the opponent's row: {_sample(unpaired)}")
    if score_mismatch:
        report.error(f"{TEAM_FILE}: Opp Pts disagrees with opponent's Pts: {_sample(score_mismatch)}")

    # Player points must add up to team points for every team-game.
    player_sum = players.groupby(["Team", "_date"])["Pts"].sum()
    missing_players, pts_mismatch = [], []
    for row in teams[["Team", "Date", "_date", "Pts"]].itertuples(index=False, name=None):
        key = (row[0], row[2])
        if key not in player_sum.index:
            missing_players.append(f"{row[0]} {row[1]}")
        elif int(player_sum.loc[key]) != int(row[3]):
            pts_mismatch.append(f"{row[0]} {row[1]} (players {int(player_sum.loc[key])} vs team {int(row[3])})")
    if missing_players:
        report.error(f"{PLAYER_FILE}: no player rows for team-games: {_sample(missing_players)}")
    if pts_mismatch:
        report.error(f"{PLAYER_FILE}: player Pts do not sum to team Pts: {_sample(pts_mismatch)}")

    team_keys = set(team_pts)
    orphans = sorted({f"{t} {d.date()}" for t, d in player_sum.index if (t, d) not in team_keys})
    if orphans:
        report.warn(f"{PLAYER_FILE}: player rows with no team row (team log may lag): {_sample(orphans)}")


def _check_scoreboard(path: Path, teams: pd.DataFrame | None, report: ValidationReport) -> None:
    """Final games on the latest scoreboard should all be present in team_boxscores."""
    if teams is None or not path.exists():
        return
    try:
        sb = pd.read_csv(path, dtype=str)
    except (pd.errors.EmptyDataError, pd.errors.ParserError, OSError):
        return
    if sb.empty or "gameCode" not in sb.columns or "gameStatus" not in sb.columns:
        return
    finals = sb[sb["gameStatus"].str.strip().isin({"3", "Final"})]
    if finals.empty:
        return
    team_dates = pd.to_datetime(teams["Date"], errors="coerce").dt.normalize()
    have = set(zip(teams["Team"], team_dates))
    missing = []
    for code in finals["gameCode"]:
        # gameCode looks like "20261030/CHAWAS"
        try:
            day, tricodes = code.split("/")
            game_date = pd.Timestamp(day)
        except (ValueError, AttributeError):
            continue
        for tri in (tricodes[:3], tricodes[3:6]):
            if (tri, game_date) not in have:
                missing.append(f"{tri} {game_date.date()}")
    if missing:
        report.error(f"{TEAM_FILE}: final games on the scoreboard are missing: {_sample(missing)}")


def validate_exports(
    export_dir: Path | str,
    previous_counts: dict[str, int] | None = None,
) -> ValidationReport:
    """Run all checks against the CSVs in export_dir."""
    export_dir = Path(export_dir)
    report = ValidationReport()

    players = _read(export_dir / PLAYER_FILE, report)
    teams = _read(export_dir / TEAM_FILE, report)
    results = _read(export_dir / RESULTS_FILE, report)
    injuries = _read(export_dir / INJURIES_FILE, report)

    if players is not None and teams is not None:
        _check_boxscores(players, teams, report)
    _check_scoreboard(export_dir / SCOREBOARD_FILE, teams, report)

    if results is not None and results.empty:
        report.error(f"{RESULTS_FILE} has no rows")

    if injuries is not None:
        if injuries.empty:
            report.error(f"{INJURIES_FILE} has no rows (ESPN fetch likely failed)")
        elif len(injuries) < MIN_INJURY_ROWS_WARN:
            report.warn(f"{INJURIES_FILE} has only {len(injuries)} rows")

    clean = export_dir / INJURIES_CLEAN_FILE
    if injuries is not None and clean.exists():
        try:
            n_clean = len(pd.read_csv(clean))
            if n_clean != len(injuries):
                report.error(f"{INJURIES_CLEAN_FILE} has {n_clean} rows but {INJURIES_FILE} has {len(injuries)}")
        except (pd.errors.EmptyDataError, pd.errors.ParserError, OSError):
            report.error(f"{INJURIES_CLEAN_FILE} could not be read")

    for name in GROWTH_FILES:
        before = (previous_counts or {}).get(name)
        now = report.row_counts.get(name)
        if before is not None and now is not None and now < before:
            report.error(f"{name} shrank from {before} to {now} rows since the last good run")

    return report
