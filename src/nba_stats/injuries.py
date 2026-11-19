"""Injury and inactive-player data."""

from __future__ import annotations

import re
import unicodedata
from datetime import date

import pandas as pd
import requests
from nba_api.stats.endpoints import boxscoresummaryv3, playergamelog

from nba_stats.boxscores import get_player_position_map
from nba_stats.odds import ESPN_HEADERS
from nba_stats.teams import normalize_espn_tricode, team_tricode, tricode_from_team_id
from nba_stats.transform import injuries_to_legacy
from nba_stats.utils import api_pause, current_season, normalize_game_id, to_dataframe

ESPN_INJURIES_URL = "https://site.api.espn.com/apis/site/v2/sports/basketball/nba/injuries"


def get_game_inactives(game_id: str) -> pd.DataFrame:
    """Fetch inactive/out players for a specific game via BoxScoreSummaryV3."""
    summary = boxscoresummaryv3.BoxScoreSummaryV3(game_id=game_id)
    df = to_dataframe(summary.inactive_players)
    if df.empty:
        return df

    out = df.copy()
    # Normalize V3 camelCase columns to the legacy inactive schema used below.
    if "PLAYER_NAME" not in out.columns:
        first = out.get("firstName", out.get("FIRST_NAME", pd.Series("", index=out.index)))
        last = out.get("familyName", out.get("FAMILY_NAME", pd.Series("", index=out.index)))
        out["PLAYER_NAME"] = (
            first.fillna("").astype(str).str.strip()
            + " "
            + last.fillna("").astype(str).str.strip()
        ).str.strip()
    if "TEAM_ABBREVIATION" not in out.columns:
        team_ids = out.get("teamId", out.get("TEAM_ID", pd.Series(dtype=object)))
        out["TEAM_ABBREVIATION"] = team_ids.map(tricode_from_team_id)
    if "POSITION" not in out.columns:
        out["POSITION"] = ""
    return out


def get_player_dnp_comments(
    player_id: int,
    season: str | None = None,
) -> pd.DataFrame:
    """Fetch a player's game log rows with DNP/injury comments."""
    season = season or current_season()
    log = playergamelog.PlayerGameLog(player_id=player_id, season=season)
    df = to_dataframe(log.player_game_log)

    if df.empty or "COMMENT" not in df.columns:
        return df

    comments = df["COMMENT"].fillna("").astype(str).str.strip()
    return df.loc[comments != ""].copy()


def get_espn_injury_report(timeout: int = 30) -> pd.DataFrame:
    """
    Fetch the league-wide injury report from ESPN's public API.

    Returns a DataFrame compatible with the legacy combined_injuries.csv schema.
    """
    response = requests.get(
        ESPN_INJURIES_URL,
        headers=ESPN_HEADERS,
        timeout=timeout,
    )
    response.raise_for_status()
    payload = response.json()

    rows: list[dict[str, str]] = []
    for team_block in payload.get("injuries", []):
        # Current ESPN shape: team name on the block (displayName). Older shape
        # nested team under team_block["team"].
        team_info = team_block.get("team") or {}
        team_name = (
            team_block.get("displayName")
            or team_info.get("displayName")
            or team_info.get("name")
            or ""
        )
        abbr = (team_info.get("abbreviation") or "").strip()
        identifier = (
            normalize_espn_tricode(abbr) if abbr else team_tricode(str(team_name))
        )

        for injury in team_block.get("injuries", []):
            athlete = injury.get("athlete", {})
            player_name = athlete.get("displayName") or athlete.get("shortName") or ""
            position = athlete.get("position", {}).get("abbreviation", "")
            status = injury.get("status") or injury.get("type", {}).get("description", "")

            details = injury.get("details") or {}
            detail_type = details.get("type") or details.get("detail") or ""
            side = details.get("side") or ""
            injury_note = " ".join(part for part in [side, detail_type] if part).strip()
            comments = (
                injury.get("shortComment")
                or injury.get("longComment")
                or injury_note
                or ""
            )

            rows.append(
                {
                    "Team": identifier,
                    "Date": injury.get("date") or "",
                    "Player": player_name,
                    "Pos": position,
                    "Status": status,
                    "Comments": comments,
                }
            )

    return injuries_to_legacy(pd.DataFrame(rows))


def _player_key(name: object) -> str:
    """'Nikola Jokić' and 'Nikola Jokic' -> 'nikola jokic', for matching across sources."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return re.sub(r"[^a-z0-9 ]", "", text.lower()).strip()


def _fill_roster_positions(raw: pd.DataFrame, export_date: date | None) -> pd.DataFrame:
    """Fill blank inactive-player positions from that season's PlayerIndex roster."""
    id_column = next(
        (c for c in ("personId", "PERSON_ID", "PLAYER_ID") if c in raw.columns), None
    )
    if id_column is None:
        return raw
    try:
        positions = get_player_position_map(current_season(export_date))
    except Exception:
        # A roster lookup failure should not abort the daily export.
        return raw
    finally:
        api_pause()
    out = raw.copy()
    ids = pd.to_numeric(out[id_column], errors="coerce").astype("Int64")
    roster = ids.map(positions).fillna("")
    current = out["POSITION"].fillna("").astype(str).str.strip()
    out["POSITION"] = current.where(current != "", roster)
    return out


def get_daily_injuries(
    game_ids: list[str] | None = None,
    include_espn: bool = True,
    export_date: date | None = None,
) -> pd.DataFrame:
    """
    Build a daily injury report.

    Uses ESPN league-wide injuries by default (closest to the legacy Vegas Insider
    scraper). Optionally merges game inactive lists when game_ids are provided.
    An inactive player ESPN already lists is dropped (ESPN's row has the
    position and note); the rest get their position from the season roster.
    """
    frames: list[pd.DataFrame] = []
    espn_players: set[str] = set()

    if include_espn:
        try:
            espn = get_espn_injury_report()
            frames.append(espn)
            espn_players = set(espn["Player"].map(_player_key))
        except requests.RequestException:
            pass

    if game_ids:
        inactive_rows: list[pd.DataFrame] = []
        for game_id in game_ids:
            try:
                inactives = get_game_inactives(game_id)
                if inactives.empty:
                    continue
                inactives = inactives.copy()
                inactives["game_id"] = normalize_game_id(game_id)
                if export_date is not None:
                    inactives["export_date"] = export_date.isoformat()
                inactive_rows.append(inactives)
            except Exception:
                # One bad/missing summary should not abort the daily export.
                pass
            finally:
                api_pause()

        if inactive_rows:
            raw = pd.concat(inactive_rows, ignore_index=True)
            raw = raw.loc[~raw["PLAYER_NAME"].map(_player_key).isin(espn_players)]
            if not raw.empty:
                raw = _fill_roster_positions(raw.reset_index(drop=True), export_date)
            injured_date = (
                export_date.isoformat()
                if export_date is not None
                else ""
            )
            mapped = pd.DataFrame(
                {
                    "Team": raw.get("TEAM_ABBREVIATION", raw.get("TEAM_CITY", "")),
                    "Date": injured_date,
                    "Player": raw.get("PLAYER_NAME", ""),
                    "Pos": raw.get("POSITION", ""),
                    "Status": "Out",
                    "Comments": "",
                }
            )
            frames.append(injuries_to_legacy(mapped))

    if not frames:
        return injuries_to_legacy(pd.DataFrame())

    combined = pd.concat(frames, ignore_index=True)
    combined = combined.drop_duplicates(
        subset=["Team", "Date", "Player", "Status"],
        keep="last",
    )
    return injuries_to_legacy(combined)
