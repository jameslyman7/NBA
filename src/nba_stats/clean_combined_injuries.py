"""Produce combined_injuries_clean.csv in NBA.xlsm / MONSTER column order.

Layout: Team | Date | Player | Pos | Status | Comments
Called by `nba_stats update`; can still be run directly as a script.
"""

from __future__ import annotations

import os
from pathlib import Path

import pandas as pd

# Project root data/exports (same as utils.DEFAULT_EXPORT_DIR; kept local so this
# file still runs standalone without importing the nba_api-backed package).
EXPORT_DIR = Path(__file__).resolve().parents[2] / "data" / "exports"

INJURY_COLUMNS = ["Team", "Date", "Player", "Pos", "Status", "Comments"]


def clean_injuries(export_dir: Path | str | None = None) -> Path:
    export_dir = Path(export_dir) if export_dir else EXPORT_DIR
    df = pd.read_csv(export_dir / "combined_injuries.csv", header=0)
    rename_map = {
        "Identifier": "Team",
        "Injured Date": "Date",
        "Comment": "Comments",
    }
    df = df.rename(columns={k: v for k, v in rename_map.items() if k in df.columns})
    for column in INJURY_COLUMNS:
        if column not in df.columns:
            df[column] = ""
    df = df[INJURY_COLUMNS]
    out = export_dir / "combined_injuries_clean.csv"
    tmp = out.with_name(out.name + ".tmp")
    df.to_csv(tmp, index=False)
    os.replace(tmp, out)
    return out


if __name__ == "__main__":
    path = clean_injuries()
    print(pd.read_csv(path).head())
    print(f"Wrote {path}")
