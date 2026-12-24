"""Capa de persistencia SQLite 100% local separada en dos bases:
- `reports.db`: Toda la información de jugadores reportados, incidentes, sanciones de Riot y alertas.
- `user.db`: Historial de partidas del usuario, LP, matchups, bans, jugadores encontrados y ajustes.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator


_TIER_BASE_LP: dict[str, int] = {
    "hierro": 0, "iron": 0,
    "bronce": 400, "bronze": 400,
    "plata": 800, "silver": 800,
    "oro": 1200, "gold": 1200,
    "platino": 1600, "platinum": 1600,
    "esmeralda": 2000, "emerald": 2000,
    "diamante": 2400, "diamond": 2400,
    "maestro": 2800, "master": 2800,
    "gran maestro": 2800, "grandmaster": 2800,
    "retador": 2800, "challenger": 2800,
}

_DIV_OFFSET_LP: dict[str, int] = {"IV": 0, "III": 100, "II": 200, "I": 300}
_BASE_TO_TIER_ES: list[tuple[int, str]] = [
    (2800, "Maestro"),
    (2400, "Diamante"),
    (2000, "Esmeralda"),
    (1600, "Platino"),
    (1200, "Oro"),
    (800, "Plata"),
    (400, "Bronce"),
    (0, "Hierro"),
]
_OFFSET_TO_DIV: dict[int, str] = {0: "IV", 100: "III", 200: "II", 300: "I"}


def parse_rank_to_total_lp(rank_str: str | None) -> int | None:
    """Convierte 'Bronce III · 6 LP' en una escala numérica continua de LP para graficar y restar deltas."""
    if not rank_str:
        return None
    s = str(rank_str).strip()
    m = re.match(r"^([A-Za-zÁÉÍÓÚáéíóúñÑ ]+?)(?:\s+(IV|III|II|I))?\s*·\s*(-?\d+)\s*LP$", s, re.IGNORECASE)
    if not m:
        return None
    tier_key = m.group(1).strip().lower()
    div_key = (m.group(2) or "").upper()
    lp = int(m.group(3))
    if tier_key not in _TIER_BASE_LP:
        return None
    base = _TIER_BASE_LP[tier_key]
    if base >= 2800:
        return base + lp
    return base + _DIV_OFFSET_LP.get(div_key, 0) + lp


def format_total_lp_to_rank(total_lp: int) -> str:
    """Convierte un valor continuo de LP de vuelta a 'Bronce III · 15 LP'."""
    val = max(0, int(round(total_lp)))
    for base, name in _BASE_TO_TIER_ES:
        if val >= base:
            rem = val - base
            if base >= 2800:
                return f"{name} · {rem} LP"
            div_off = (rem // 100) * 100
            div_off = min(300, max(0, div_off))
            lp = rem - div_off
            return f"{name} {_OFFSET_TO_DIV[div_off]} · {lp} LP"
    return f"Hierro IV · {val} LP"


PLACEHOLDER_RIOT_IDS: set[str] = {
    "",
    "jugador",
    "jugador#???",
    "player",
    "desconocido",
    "unknown",
}


def normalize_riot_id(riot_id: str | None) -> str:
    if not riot_id:
        return ""
    cleaned = " ".join(riot_id.strip().lower().split())
    if "#" in cleaned:
        left, right = cleaned.split("#", 1)
        cleaned = f"{left.strip()}#{right.strip()}"
    return cleaned


def is_placeholder_riot_id(riot_id: str | None) -> bool:
    norm = normalize_riot_id(riot_id)
    if norm in PLACEHOLDER_RIOT_IDS or norm.startswith("jugador#") or norm.endswith("#???"):
        return True
    if norm == "#" or norm.startswith("#"):
        return True
    return False


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


DEFAULT_SETTINGS: dict[str, Any] = {
    "sound_alert": True,
    "flash_window": True,
    "alert_enemy_reported": True,
    "auto_launch_with_lol": False,
}


class BanNoobsDB:
    """
    Gestor local de dos bases SQLite enlazadas vía ATTACH:
    - `user_db_path` (`data/user.db`): partidas, participantes, LP, matchups, bans, ajustes.
    - `reports_db_path` (`data/reports.db`): jugadores reportados, incidentes, sanciones de Riot y alertas.
    """

    def __init__(self, path_or_dir: Path, reports_db_path: Path | None = None) -> None:
        p = Path(path_or_dir)
        if reports_db_path is not None:
            self.user_db_path = p
            self.reports_db_path = Path(reports_db_path)
            self.data_dir = self.user_db_path.parent
            legacy_path = self.data_dir / "bannoobs.db"
        elif p.suffix.lower() == ".db":
            self.data_dir = p.parent
            if p.stem.lower() == "bannoobs":
                self.user_db_path = self.data_dir / "user.db"
                self.reports_db_path = self.data_dir / "reports.db"
                legacy_path = p
            else:
                self.user_db_path = self.data_dir / f"{p.stem}_user.db"
                self.reports_db_path = self.data_dir / f"{p.stem}_reports.db"
                legacy_path = p
        else:
            self.data_dir = p
            self.user_db_path = self.data_dir / "user.db"
            self.reports_db_path = self.data_dir / "reports.db"
            legacy_path = self.data_dir / "bannoobs.db"

        # Alias para compatibilidad
        self.db_path = self.user_db_path
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()
        self._maybe_migrate_legacy_db(legacy_path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.user_db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        rep_escaped = str(self.reports_db_path).replace("'", "''")
        conn.execute(f"ATTACH DATABASE '{rep_escaped}' AS rep;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        # Asegurar modo WAL en reports.db también
        rep_init = sqlite3.connect(str(self.reports_db_path), timeout=15.0)
        try:
            rep_init.execute("PRAGMA journal_mode = WAL;")
            rep_init.execute("PRAGMA foreign_keys = ON;")
            rep_init.executescript(
                """
                CREATE TABLE IF NOT EXISTS reported_players (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    puuid TEXT UNIQUE,
                    riot_id TEXT NOT NULL,
                    riot_id_norm TEXT NOT NULL,
                    summoner_name TEXT DEFAULT '',
                    previous_names TEXT NOT NULL DEFAULT '[]',
                    watch_status TEXT NOT NULL DEFAULT 'reported',
                    notes TEXT NOT NULL DEFAULT '',
                    riot_sanctioned INTEGER NOT NULL DEFAULT 0,
                    riot_sanction_reason TEXT NOT NULL DEFAULT '',
                    riot_sanctioned_at TEXT NOT NULL DEFAULT '',
                    alert_muted INTEGER NOT NULL DEFAULT 0,
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rep_players_riot_norm ON reported_players(riot_id_norm);

                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    player_id INTEGER NOT NULL REFERENCES reported_players(id) ON DELETE CASCADE,
                    match_id INTEGER,
                    game_id TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    team TEXT NOT NULL DEFAULT 'ALLY',
                    champion TEXT NOT NULL DEFAULT '',
                    kda_text TEXT NOT NULL DEFAULT '',
                    categories TEXT NOT NULL DEFAULT '[]',
                    severity INTEGER NOT NULL DEFAULT 2,
                    minute_ref TEXT NOT NULL DEFAULT '',
                    details TEXT NOT NULL DEFAULT '',
                    screenshot_path TEXT NOT NULL DEFAULT '',
                    is_demo INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_rep_incidents_player ON incidents(player_id);

                CREATE TABLE IF NOT EXISTS riot_sanctions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    player_id INTEGER NOT NULL REFERENCES reported_players(id) ON DELETE CASCADE,
                    transgression_id TEXT UNIQUE NOT NULL,
                    reason TEXT NOT NULL DEFAULT '',
                    raw_category TEXT NOT NULL DEFAULT '',
                    did_report_offender INTEGER NOT NULL DEFAULT 1,
                    sanctioned_at TEXT NOT NULL DEFAULT '',
                    detected_at TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_rep_sanctions_player ON riot_sanctions(player_id);
                """
            )
            rep_init.commit()
        finally:
            rep_init.close()

        with self._lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS players (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    puuid TEXT UNIQUE,
                    riot_id TEXT NOT NULL,
                    riot_id_norm TEXT NOT NULL,
                    summoner_name TEXT DEFAULT '',
                    previous_names TEXT NOT NULL DEFAULT '[]',
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_players_riot_norm ON players(riot_id_norm);

                CREATE TABLE IF NOT EXISTS matches (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id TEXT UNIQUE NOT NULL,
                    queue_name TEXT NOT NULL DEFAULT 'League of Legends',
                    game_mode TEXT NOT NULL DEFAULT 'CLASSIC',
                    phase_recorded TEXT NOT NULL DEFAULT 'InProgress',
                    started_at TEXT NOT NULL,
                    ended_at TEXT,
                    duration_sec INTEGER NOT NULL DEFAULT 0,
                    my_riot_id TEXT NOT NULL DEFAULT '',
                    my_champion TEXT NOT NULL DEFAULT '',
                    win INTEGER,
                    loading_screenshot TEXT NOT NULL DEFAULT '',
                    postgame_screenshot TEXT NOT NULL DEFAULT '',
                    is_demo INTEGER NOT NULL DEFAULT 0,
                    ally_bans TEXT NOT NULL DEFAULT '[]',
                    enemy_bans TEXT NOT NULL DEFAULT '[]',
                    enemy_role_bans TEXT NOT NULL DEFAULT '{}',
                    my_rank TEXT NOT NULL DEFAULT '',
                    lp_before INTEGER,
                    lp_after INTEGER,
                    lp_delta INTEGER
                );

                CREATE TABLE IF NOT EXISTS match_players (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    match_id INTEGER NOT NULL REFERENCES matches(id) ON DELETE CASCADE,
                    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
                    team TEXT NOT NULL DEFAULT 'ALLY',
                    is_me INTEGER NOT NULL DEFAULT 0,
                    champion TEXT NOT NULL DEFAULT '',
                    position TEXT NOT NULL DEFAULT '',
                    kills INTEGER NOT NULL DEFAULT 0,
                    deaths INTEGER NOT NULL DEFAULT 0,
                    assists INTEGER NOT NULL DEFAULT 0,
                    cs INTEGER NOT NULL DEFAULT 0,
                    gold INTEGER NOT NULL DEFAULT 0,
                    damage_dealt INTEGER NOT NULL DEFAULT 0,
                    UNIQUE(match_id, player_id)
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )
            for k, v in DEFAULT_SETTINGS.items():
                conn.execute(
                    "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
                    (k, json.dumps(v)),
                )

    def _maybe_migrate_legacy_db(self, legacy_path: Path) -> None:
        """Migra automáticamente el archivo monolítico `bannoobs.db` a `user.db` + `reports.db` sin perder datos."""
        if not legacy_path.is_file() or legacy_path in (self.user_db_path, self.reports_db_path):
            return

        with self._lock, self._connect() as conn:
            has_user_data = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] > 0
            has_rep_data = conn.execute("SELECT COUNT(*) FROM rep.incidents").fetchone()[0] > 0
            if has_user_data or has_rep_data:
                return

            leg = sqlite3.connect(str(legacy_path), timeout=15.0)
            leg.row_factory = sqlite3.Row
            try:
                tables = {r["name"] for r in leg.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
                if "players" not in tables:
                    return

                # 1. Migrar tablas de usuario -> user.db
                for r in leg.execute("SELECT * FROM players").fetchall():
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO players (
                            id, puuid, riot_id, riot_id_norm, summoner_name,
                            previous_names, is_demo, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            r["id"], r["puuid"], r["riot_id"], r["riot_id_norm"],
                            r["summoner_name"], r["previous_names"], r["is_demo"],
                            r["created_at"], r["updated_at"],
                        ),
                    )

                if "matches" in tables:
                    m_cols = {c["name"] for c in leg.execute("PRAGMA table_info(matches)").fetchall()}
                    for m in leg.execute("SELECT * FROM matches").fetchall():
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO matches (
                                id, game_id, queue_name, game_mode, phase_recorded, started_at, ended_at,
                                duration_sec, my_riot_id, my_champion, win, loading_screenshot,
                                postgame_screenshot, is_demo, ally_bans, enemy_bans, enemy_role_bans,
                                my_rank, lp_before, lp_after, lp_delta
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                m["id"], m["game_id"], m["queue_name"], m["game_mode"], m["phase_recorded"],
                                m["started_at"], m["ended_at"], m["duration_sec"], m["my_riot_id"],
                                m["my_champion"], m["win"], m["loading_screenshot"], m["postgame_screenshot"],
                                m["is_demo"],
                                m["ally_bans"] if "ally_bans" in m_cols else "[]",
                                m["enemy_bans"] if "enemy_bans" in m_cols else "[]",
                                m["enemy_role_bans"] if "enemy_role_bans" in m_cols else "{}",
                                m["my_rank"] if "my_rank" in m_cols else "",
                                m["lp_before"] if "lp_before" in m_cols else None,
                                m["lp_after"] if "lp_after" in m_cols else None,
                                m["lp_delta"] if "lp_delta" in m_cols else None,
                            ),
                        )

                if "match_players" in tables:
                    for mp in leg.execute("SELECT * FROM match_players").fetchall():
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO match_players (
                                id, match_id, player_id, team, is_me, champion, position,
                                kills, deaths, assists, cs, gold, damage_dealt
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                mp["id"], mp["match_id"], mp["player_id"], mp["team"], mp["is_me"],
                                mp["champion"], mp["position"], mp["kills"], mp["deaths"],
                                mp["assists"], mp["cs"], mp["gold"], mp["damage_dealt"],
                            ),
                        )

                if "settings" in tables:
                    for s in leg.execute("SELECT key, value FROM settings").fetchall():
                        if s["key"] in DEFAULT_SETTINGS:
                            conn.execute(
                                "INSERT INTO settings(key, value) VALUES (?, ?) "
                                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                                (s["key"], s["value"]),
                            )

                # 2. Migrar jugadores reportados/sancionados e incidentes -> reports.db
                p_cols = {c["name"] for c in leg.execute("PRAGMA table_info(players)").fetchall()}
                rep_rows = leg.execute(
                    f"""
                    SELECT DISTINCT p.*
                    FROM players p
                    LEFT JOIN incidents i ON i.player_id = p.id
                    WHERE i.id IS NOT NULL
                       OR p.watch_status IN ('reported', 'watch')
                       {"OR p.riot_sanctioned = 1" if "riot_sanctioned" in p_cols else ""}
                    """
                ).fetchall()
                for r in rep_rows:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO rep.reported_players (
                            id, puuid, riot_id, riot_id_norm, summoner_name, previous_names,
                            watch_status, notes, riot_sanctioned, riot_sanction_reason,
                            riot_sanctioned_at, alert_muted, is_demo, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            r["id"], r["puuid"], r["riot_id"], r["riot_id_norm"],
                            r["summoner_name"], r["previous_names"], r["watch_status"],
                            r["notes"] if "notes" in p_cols else "",
                            r["riot_sanctioned"] if "riot_sanctioned" in p_cols else 0,
                            r["riot_sanction_reason"] if "riot_sanction_reason" in p_cols else "",
                            r["riot_sanctioned_at"] if "riot_sanctioned_at" in p_cols else "",
                            r["alert_muted"] if "alert_muted" in p_cols else 0,
                            r["is_demo"], r["created_at"], r["updated_at"],
                        ),
                    )

                if "incidents" in tables:
                    for inc in leg.execute("SELECT * FROM incidents").fetchall():
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO rep.incidents (
                                id, player_id, match_id, game_id, created_at, team, champion,
                                kda_text, categories, severity, minute_ref, details,
                                screenshot_path, is_demo
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                inc["id"], inc["player_id"], inc["match_id"], inc["game_id"],
                                inc["created_at"], inc["team"], inc["champion"], inc["kda_text"],
                                inc["categories"], inc["severity"], inc["minute_ref"],
                                inc["details"], inc["screenshot_path"], inc["is_demo"],
                            ),
                        )
            finally:
                leg.close()

        # Archivar bannoobs.db legado en data/backups/ para mantener data/ limpio con solo user.db y reports.db
        try:
            bkp_dir = self.data_dir / "backups"
            bkp_dir.mkdir(parents=True, exist_ok=True)
            archived = bkp_dir / "bannoobs_legacy_migrated.db"
            if not archived.exists():
                shutil.move(str(legacy_path), str(archived))
            else:
                legacy_path.unlink(missing_ok=True)
            for suffix in ("-wal", "-shm"):
                side = Path(str(legacy_path) + suffix)
                if side.exists():
                    side.unlink(missing_ok=True)
        except Exception:
            pass

    # -------------------- SETTINGS (user.db) --------------------

    def get_settings(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        result = dict(DEFAULT_SETTINGS)
        for r in rows:
            try:
                result[r["key"]] = json.loads(r["value"])
            except Exception:
                result[r["key"]] = r["value"]
        return result

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            for k, v in updates.items():
                if k in DEFAULT_SETTINGS:
                    conn.execute(
                        "INSERT INTO settings(key, value) VALUES (?, ?) "
                        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                        (k, json.dumps(v)),
                    )
        return self.get_settings()

    # -------------------- HELPERS DE IDENTIDAD EN AMBAS BASES --------------------

    def _upsert_table_player_conn(
        self,
        conn: sqlite3.Connection,
        table: str,
        riot_id: str,
        puuid: str | None = None,
        summoner_name: str = "",
        is_demo: bool = False,
        default_watch_status: str | None = None,
    ) -> int:
        """Upsert genérico con protección de identidad por PUUID para `players` (user.db) o `rep.reported_players` (reports.db)."""
        raw_riot = (riot_id or summoner_name or "").strip()
        is_placeholder = is_placeholder_riot_id(raw_riot)
        clean_riot_id = "Jugador" if is_placeholder else raw_riot
        norm = "" if is_placeholder else normalize_riot_id(clean_riot_id)
        clean_puuid = puuid.strip() if puuid and puuid.strip() else None
        ts = now_iso()

        if not clean_puuid and is_placeholder:
            raise ValueError("No se puede registrar un jugador sin PUUID ni Riot ID real.")

        by_puuid = None
        by_norm = None
        if clean_puuid:
            by_puuid = conn.execute(f"SELECT * FROM {table} WHERE puuid = ?", (clean_puuid,)).fetchone()
        if norm:
            by_norm = conn.execute(
                f"SELECT * FROM {table} WHERE riot_id_norm = ? ORDER BY id ASC LIMIT 1",
                (norm,),
            ).fetchone()
            if by_norm and clean_puuid and by_norm["puuid"] and by_norm["puuid"] != clean_puuid:
                by_norm = None

        if by_puuid and by_norm and by_puuid["id"] != by_norm["id"]:
            if not by_norm["puuid"]:
                self._merge_rows_in_table(conn, table=table, target_id=by_puuid["id"], source_id=by_norm["id"])
                by_puuid = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (by_puuid["id"],)).fetchone()

        target = by_puuid or by_norm
        if target is None:
            if table == "rep.reported_players":
                cur = conn.execute(
                    """
                    INSERT INTO rep.reported_players (
                        puuid, riot_id, riot_id_norm, summoner_name, previous_names,
                        watch_status, notes, is_demo, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, '[]', ?, '', ?, ?, ?)
                    """,
                    (clean_puuid, clean_riot_id, norm, summoner_name or "", default_watch_status or "reported", int(is_demo), ts, ts),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO players (
                        puuid, riot_id, riot_id_norm, summoner_name, previous_names,
                        is_demo, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, '[]', ?, ?, ?)
                    """,
                    (clean_puuid, clean_riot_id, norm, summoner_name or "", int(is_demo), ts, ts),
                )
            return int(cur.lastrowid)

        player_id = int(target["id"])
        prev_names: list[str] = [
            n for n in json.loads(target["previous_names"] or "[]")
            if not is_placeholder_riot_id(n)
        ]
        old_riot_id = target["riot_id"]
        old_is_placeholder = is_placeholder_riot_id(old_riot_id)

        if is_placeholder and not old_is_placeholder:
            final_riot_id = old_riot_id
            final_norm = target["riot_id_norm"]
        else:
            final_riot_id = clean_riot_id
            final_norm = norm
            if (
                final_norm
                and not old_is_placeholder
                and normalize_riot_id(old_riot_id) != final_norm
                and old_riot_id not in prev_names
            ):
                other_owner = conn.execute(
                    f"SELECT id FROM {table} WHERE riot_id_norm = ? AND id != ?",
                    (normalize_riot_id(old_riot_id), player_id),
                ).fetchone()
                if not other_owner:
                    prev_names.append(old_riot_id)

        prev_names = [
            n for n in prev_names if normalize_riot_id(n) != normalize_riot_id(final_riot_id)
        ]
        new_puuid = target["puuid"] or clean_puuid
        new_summ = summoner_name or target["summoner_name"]
        conn.execute(
            f"""
            UPDATE {table}
            SET puuid = ?, riot_id = ?, riot_id_norm = ?, summoner_name = ?,
                previous_names = ?, updated_at = ?
            WHERE id = ?
            """,
            (
                new_puuid,
                final_riot_id,
                final_norm,
                new_summ,
                json.dumps(prev_names, ensure_ascii=False),
                ts,
                player_id,
            ),
        )
        return player_id

    def _merge_rows_in_table(self, conn: sqlite3.Connection, table: str, target_id: int, source_id: int) -> None:
        src = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (source_id,)).fetchone()
        tgt = conn.execute(f"SELECT * FROM {table} WHERE id = ?", (target_id,)).fetchone()
        if not src or not tgt:
            return
        prev = json.loads(tgt["previous_names"] or "[]")
        for extra in json.loads(src["previous_names"] or "[]"):
            if extra not in prev and extra != tgt["riot_id"]:
                prev.append(extra)
        if src["riot_id"] != tgt["riot_id"] and src["riot_id"] not in prev:
            prev.append(src["riot_id"])

        if table == "rep.reported_players":
            merged_notes = "\n".join(filter(None, [tgt["notes"].strip(), src["notes"].strip()]))
            merged_sanctioned = int(bool(tgt["riot_sanctioned"]) or bool(src["riot_sanctioned"]))
            merged_s_reason = tgt["riot_sanction_reason"] or src["riot_sanction_reason"]
            merged_s_at = tgt["riot_sanctioned_at"] or src["riot_sanctioned_at"]
            merged_muted = int(bool(tgt["alert_muted"]) or bool(src["alert_muted"]))
            conn.execute("UPDATE rep.incidents SET player_id = ? WHERE player_id = ?", (target_id, source_id))
            conn.execute("UPDATE OR IGNORE rep.riot_sanctions SET player_id = ? WHERE player_id = ?", (target_id, source_id))
            conn.execute("DELETE FROM rep.riot_sanctions WHERE player_id = ?", (source_id,))
            conn.execute(
                """
                UPDATE rep.reported_players
                SET previous_names = ?, notes = ?, riot_sanctioned = ?,
                    riot_sanction_reason = ?, riot_sanctioned_at = ?, alert_muted = ?
                WHERE id = ?
                """,
                (
                    json.dumps(prev, ensure_ascii=False),
                    merged_notes,
                    merged_sanctioned,
                    merged_s_reason,
                    merged_s_at,
                    merged_muted,
                    target_id,
                ),
            )
        else:
            conn.execute(
                "UPDATE OR IGNORE match_players SET player_id = ? WHERE player_id = ?",
                (target_id, source_id),
            )
            conn.execute("DELETE FROM match_players WHERE player_id = ?", (source_id,))
            conn.execute(
                "UPDATE players SET previous_names = ? WHERE id = ?",
                (json.dumps(prev, ensure_ascii=False), target_id),
            )
        conn.execute(f"DELETE FROM {table} WHERE id = ?", (source_id,))

    def _find_rep_player_conn(
        self,
        conn: sqlite3.Connection,
        puuid: str | None = None,
        riot_id: str | None = None,
    ) -> sqlite3.Row | None:
        clean_puuid = puuid.strip() if puuid and puuid.strip() else None
        if clean_puuid:
            row = conn.execute("SELECT * FROM rep.reported_players WHERE puuid = ?", (clean_puuid,)).fetchone()
            if row:
                return row
        norm = normalize_riot_id(riot_id)
        if norm and not is_placeholder_riot_id(riot_id):
            row = conn.execute(
                "SELECT * FROM rep.reported_players WHERE riot_id_norm = ? ORDER BY id ASC LIMIT 1",
                (norm,),
            ).fetchone()
            if row and (not clean_puuid or not row["puuid"] or row["puuid"] == clean_puuid):
                return row
        return None

    def _find_user_player_ids_conn(
        self,
        conn: sqlite3.Connection,
        puuid: str | None = None,
        riot_id: str | None = None,
    ) -> list[int]:
        ids: list[int] = []
        clean_puuid = puuid.strip() if puuid and puuid.strip() else None
        if clean_puuid:
            for r in conn.execute("SELECT id FROM players WHERE puuid = ?", (clean_puuid,)).fetchall():
                ids.append(int(r["id"]))
        norm = normalize_riot_id(riot_id)
        if norm and not is_placeholder_riot_id(riot_id):
            for r in conn.execute("SELECT id, puuid FROM players WHERE riot_id_norm = ?", (norm,)).fetchall():
                if not clean_puuid or not r["puuid"] or r["puuid"] == clean_puuid:
                    if int(r["id"]) not in ids:
                        ids.append(int(r["id"]))
        return ids

    # -------------------- PLAYERS (API PÚBLICA) --------------------

    def upsert_player(
        self,
        riot_id: str,
        puuid: str | None = None,
        summoner_name: str = "",
        is_demo: bool = False,
    ) -> dict[str, Any]:
        """Inserta o actualiza un jugador en `user.db` (y si ya existe en `reports.db`, mantiene su alias sincronizado)."""
        with self._lock, self._connect() as conn:
            user_pid = self._upsert_table_player_conn(
                conn,
                table="players",
                riot_id=riot_id,
                puuid=puuid,
                summoner_name=summoner_name,
                is_demo=is_demo,
            )
            # Si ya existe en reports.db (por PUUID o Riot ID), mantener su nombre/alias actualizado también en reports.db
            existing_rep = self._find_rep_player_conn(conn, puuid=puuid, riot_id=riot_id)
            if existing_rep is not None:
                self._upsert_table_player_conn(
                    conn,
                    table="rep.reported_players",
                    riot_id=riot_id,
                    puuid=puuid or existing_rep["puuid"],
                    summoner_name=summoner_name,
                    is_demo=is_demo,
                )
            return self._get_user_player_enriched_conn(conn, user_pid)

    def _enrich_with_encounters_conn(
        self,
        conn: sqlite3.Connection,
        user_pids: list[int],
        parsed_incidents: list[dict[str, Any]],
    ) -> dict[str, Any]:
        if not user_pids:
            return {
                "encounter_count": 0,
                "ally_encounters": 0,
                "enemy_encounters": 0,
                "clean_encounters_after_last_report": 0,
                "last_clean_encounter": None,
            }

        ph = ",".join("?" for _ in user_pids)
        encounters = conn.execute(
            f"""
            SELECT COUNT(*) AS cnt,
                   SUM(CASE WHEN mp.team = 'ALLY' AND mp.is_me = 0 THEN 1 ELSE 0 END) AS ally_cnt,
                   SUM(CASE WHEN mp.team = 'ENEMY' THEN 1 ELSE 0 END) AS enemy_cnt
            FROM match_players mp
            WHERE mp.player_id IN ({ph}) AND mp.is_me = 0
            """,
            tuple(user_pids),
        ).fetchone()

        reported_match_ids = {int(inc["match_id"]) for inc in parsed_incidents if inc.get("match_id") is not None}
        reported_game_ids = {str(inc["game_id"]) for inc in parsed_incidents if inc.get("game_id")}
        match_history = conn.execute(
            f"""
            SELECT m.id AS match_id, m.game_id, m.started_at, m.phase_recorded, m.duration_sec,
                   mp.team, mp.champion, mp.kills, mp.deaths, mp.assists
            FROM match_players mp
            JOIN matches m ON m.id = mp.match_id
            WHERE mp.player_id IN ({ph}) AND mp.is_me = 0
            ORDER BY m.id DESC
            """,
            tuple(user_pids),
        ).fetchall()

        clean_after_last_report = 0
        last_clean_encounter: dict[str, Any] | None = None
        for mh in match_history:
            mid_val = int(mh["match_id"])
            if mid_val in reported_match_ids or str(mh["game_id"]) in reported_game_ids:
                break
            dur_val = int(mh["duration_sec"] or 0)
            if mh["phase_recorded"] == "EndOfGame" and 0 < dur_val < 240:
                continue
            has_played_stats = (
                mh["phase_recorded"] == "EndOfGame"
                or int(mh["kills"] or 0) > 0
                or int(mh["deaths"] or 0) > 0
                or int(mh["assists"] or 0) > 0
            )
            if not has_played_stats:
                continue
            clean_after_last_report += 1
            if last_clean_encounter is None:
                last_clean_encounter = {
                    "match_id": mid_val,
                    "game_id": mh["game_id"],
                    "started_at": mh["started_at"],
                    "team": mh["team"],
                    "champion": mh["champion"] or "",
                    "kda_text": f"{int(mh['kills'] or 0)}/{int(mh['deaths'] or 0)}/{int(mh['assists'] or 0)}",
                }

        return {
            "encounter_count": int(encounters["cnt"] or 0) if encounters else 0,
            "ally_encounters": int(encounters["ally_cnt"] or 0) if encounters else 0,
            "enemy_encounters": int(encounters["enemy_cnt"] or 0) if encounters else 0,
            "clean_encounters_after_last_report": clean_after_last_report,
            "last_clean_encounter": last_clean_encounter,
        }

    def _compute_prior_playstyle_conn(
        self,
        conn: sqlite3.Connection,
        user_pids: list[int],
        exclude_match_id: int,
        exclude_game_id: str = "",
    ) -> dict[str, Any]:
        """Calcula promedios y etiquetas de desempeño de un jugador en partidas ANTERIORES contigo (user.db)."""
        empty = {
            "prior_match_count": 0,
            "ally_prior_count": 0,
            "enemy_prior_count": 0,
            "avg_kills": 0.0,
            "avg_deaths": 0.0,
            "avg_assists": 0.0,
            "avg_cs": 0.0,
            "avg_damage": 0,
            "kda_summary": "",
            "tags": [],
            "last_match": None,
        }
        if not user_pids:
            return empty

        ph = ",".join("?" for _ in user_pids)
        rows = conn.execute(
            f"""
            SELECT m.id AS match_id, m.game_id, m.started_at, m.phase_recorded, m.duration_sec,
                   mp.team, mp.champion, mp.kills, mp.deaths, mp.assists, mp.cs, mp.damage_dealt
            FROM match_players mp
            JOIN matches m ON m.id = mp.match_id
            WHERE mp.player_id IN ({ph}) AND mp.is_me = 0
            ORDER BY m.id DESC
            """,
            tuple(user_pids),
        ).fetchall()

        valid_rows = []
        for r in rows:
            if int(r["match_id"]) == int(exclude_match_id):
                continue
            if exclude_game_id and str(r["game_id"] or "") == str(exclude_game_id):
                continue
            dur = int(r["duration_sec"] or 0)
            if r["phase_recorded"] == "EndOfGame" and 0 < dur < 240:
                continue  # Ignorar remakes
            valid_rows.append(r)

        if not valid_rows:
            return empty

        stats_rows = [
            r
            for r in valid_rows
            if r["phase_recorded"] == "EndOfGame"
            or int(r["kills"] or 0) > 0
            or int(r["deaths"] or 0) > 0
            or int(r["assists"] or 0) > 0
        ]
        ally_cnt = sum(1 for r in valid_rows if r["team"] == "ALLY")
        enemy_cnt = sum(1 for r in valid_rows if r["team"] != "ALLY")

        last_r = stats_rows[0] if stats_rows else valid_rows[0]
        last_match = {
            "date": str(last_r["started_at"] or "")[:10],
            "team": str(last_r["team"] or "ALLY"),
            "champion": str(last_r["champion"] or ""),
            "kda_text": f"{int(last_r['kills'] or 0)}/{int(last_r['deaths'] or 0)}/{int(last_r['assists'] or 0)}",
        }

        if not stats_rows:
            return {
                **empty,
                "prior_match_count": len(valid_rows),
                "ally_prior_count": ally_cnt,
                "enemy_prior_count": enemy_cnt,
                "tags": [{"label": "👋 Jugador conocido", "tone": "neutral"}],
                "last_match": last_match,
            }

        n = len(stats_rows)
        avg_k = round(sum(int(r["kills"] or 0) for r in stats_rows) / n, 1)
        avg_d = round(sum(int(r["deaths"] or 0) for r in stats_rows) / n, 1)
        avg_a = round(sum(int(r["assists"] or 0) for r in stats_rows) / n, 1)
        avg_cs = round(sum(int(r["cs"] or 0) for r in stats_rows) / n, 1)
        avg_dmg = int(round(sum(int(r["damage_dealt"] or 0) for r in stats_rows) / n))

        tags: list[dict[str, str]] = []
        if avg_k >= 8.0 or (avg_k >= 6.5 and avg_k >= max(1.0, avg_d) * 1.4):
            tags.append({"label": "🗡️ Asesino / Carry", "tone": "good"})
        if avg_a >= 11.0:
            tags.append({"label": "🤝 Ayuda mucho", "tone": "info"})
        if avg_d <= 3.5 and (avg_k + avg_a) >= 5.0:
            tags.append({"label": "🛡️ Seguro / Muere poco", "tone": "good"})
        if avg_d >= 8.5:
            tags.append({"label": "💀 Muere mucho", "tone": "warn"})
        if avg_dmg >= 28000:
            tags.append({"label": "🔥 Alto daño", "tone": "good"})
        if avg_cs >= 190:
            tags.append({"label": "🌾 Buen farmeo", "tone": "info"})
        if not tags:
            tags.append({"label": "⚖️ Desempeño equilibrado", "tone": "neutral"})

        return {
            "prior_match_count": len(valid_rows),
            "ally_prior_count": ally_cnt,
            "enemy_prior_count": enemy_cnt,
            "avg_kills": avg_k,
            "avg_deaths": avg_d,
            "avg_assists": avg_a,
            "avg_cs": avg_cs,
            "avg_damage": avg_dmg,
            "kda_summary": f"{avg_k:g}/{avg_d:g}/{avg_a:g}",
            "tags": tags[:3],
            "last_match": last_match,
        }

    def _get_rep_player_enriched_conn(self, conn: sqlite3.Connection, rep_player_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM rep.reported_players WHERE id = ?", (rep_player_id,)).fetchone()
        if not row:
            return {}
        incidents = conn.execute(
            """
            SELECT i.*, m.queue_name, m.started_at AS match_started_at
            FROM rep.incidents i
            LEFT JOIN matches m ON m.id = i.match_id
            WHERE i.player_id = ?
            ORDER BY i.created_at DESC, i.id DESC
            """,
            (rep_player_id,),
        ).fetchall()

        parsed_incidents = []
        for inc in incidents:
            d = dict(inc)
            d["categories"] = json.loads(d["categories"] or "[]")
            parsed_incidents.append(d)

        sanction_rows = conn.execute(
            """
            SELECT transgression_id, reason, raw_category, did_report_offender, sanctioned_at, detected_at
            FROM rep.riot_sanctions
            WHERE player_id = ?
            ORDER BY sanctioned_at DESC, id DESC
            """,
            (rep_player_id,),
        ).fetchall()
        sanctions = [
            {
                "transgression_id": str(sr["transgression_id"]),
                "reason": str(sr["reason"] or ""),
                "raw_category": str(sr["raw_category"] or ""),
                "did_report_offender": bool(sr["did_report_offender"]),
                "sanctioned_at": str(sr["sanctioned_at"] or ""),
                "detected_at": str(sr["detected_at"] or ""),
            }
            for sr in sanction_rows
        ]

        user_pids = self._find_user_player_ids_conn(conn, puuid=row["puuid"], riot_id=row["riot_id"])
        enc_info = self._enrich_with_encounters_conn(conn, user_pids, parsed_incidents)

        player_dict = dict(row)
        player_dict["previous_names"] = json.loads(player_dict["previous_names"] or "[]")
        player_dict["incident_count"] = len(parsed_incidents)
        player_dict["incidents"] = parsed_incidents
        player_dict.update(enc_info)
        player_dict["is_reported"] = len(parsed_incidents) > 0 or player_dict["watch_status"] == "reported"
        is_sanctioned = bool(player_dict.get("riot_sanctioned", 0)) or len(sanctions) > 0
        player_dict["riot_sanctioned"] = is_sanctioned
        player_dict["riot_sanction_count"] = max(len(sanctions), 1 if is_sanctioned else 0)
        player_dict["riot_sanctions"] = sanctions
        player_dict["riot_sanction_reason"] = str(player_dict.get("riot_sanction_reason") or "")
        player_dict["riot_sanctioned_at"] = str(player_dict.get("riot_sanctioned_at") or "")
        player_dict["alert_muted"] = bool(player_dict.get("alert_muted", 0))
        return player_dict

    def _get_user_player_enriched_conn(self, conn: sqlite3.Connection, user_player_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM players WHERE id = ?", (user_player_id,)).fetchone()
        if not row:
            return {}
        rep_row = self._find_rep_player_conn(conn, puuid=row["puuid"], riot_id=row["riot_id"])
        if rep_row is not None:
            enriched = self._get_rep_player_enriched_conn(conn, int(rep_row["id"]))
            # Preservar el id de user.db cuando se consulta por user_player_id si no hay conflicto,
            # pero exponer rep_player_id claramente
            enriched["user_player_id"] = int(row["id"])
            enriched["rep_player_id"] = int(rep_row["id"])
            enriched["id"] = int(row["id"])
            return enriched

        enc_info = self._enrich_with_encounters_conn(conn, [user_player_id], [])
        player_dict = dict(row)
        player_dict["previous_names"] = json.loads(player_dict["previous_names"] or "[]")
        player_dict["watch_status"] = "neutral"
        player_dict["notes"] = ""
        player_dict["incident_count"] = 0
        player_dict["incidents"] = []
        player_dict.update(enc_info)
        player_dict["is_reported"] = False
        player_dict["riot_sanctioned"] = False
        player_dict["riot_sanction_count"] = 0
        player_dict["riot_sanctions"] = []
        player_dict["riot_sanction_reason"] = ""
        player_dict["riot_sanctioned_at"] = ""
        player_dict["alert_muted"] = False
        player_dict["user_player_id"] = int(row["id"])
        player_dict["rep_player_id"] = None
        return player_dict

    def get_player(self, player_id: int) -> dict[str, Any]:
        """Obtiene un jugador buscando primero en `reports.db` y luego en `user.db`."""
        with self._lock, self._connect() as conn:
            rep = conn.execute("SELECT id FROM rep.reported_players WHERE id = ?", (int(player_id),)).fetchone()
            if rep:
                return self._get_rep_player_enriched_conn(conn, int(player_id))
            return self._get_user_player_enriched_conn(conn, int(player_id))

    def find_reported_player(self, puuid: str | None = None, riot_id: str = "") -> dict[str, Any] | None:
        """Busca un jugador en `reports.db` por PUUID o `riot_id_norm` (100% Unicode-safe)."""
        with self._lock, self._connect() as conn:
            row = self._find_rep_player_conn(conn, puuid=puuid, riot_id=riot_id)
            if row is None:
                return None
            return self._get_rep_player_enriched_conn(conn, int(row["id"]))

    def deduplicate_same_match_incidents(self) -> int:
        """Elimina incidentes duplicados del mismo jugador en el mismo `game_id`, conservando el original."""
        with self._lock, self._connect() as conn:
            cur = conn.execute(
                """
                DELETE FROM rep.incidents
                WHERE game_id != ''
                  AND id NOT IN (
                      SELECT MIN(id)
                      FROM rep.incidents
                      WHERE game_id != ''
                      GROUP BY player_id, game_id
                  )
                """
            )
            return int(cur.rowcount or 0)

    def list_reported_players(self, search: str = "") -> list[dict[str, Any]]:
        """Lista todos los jugadores reportados / sancionados desde `reports.db`."""
        q = f"%{search.strip().lower()}%" if search.strip() else "%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT p.id
                FROM rep.reported_players p
                LEFT JOIN rep.incidents i ON i.player_id = p.id
                WHERE (i.id IS NOT NULL OR p.watch_status IN ('reported', 'watch') OR p.riot_sanctioned = 1)
                  AND (
                      p.riot_id_norm LIKE ?
                      OR LOWER(p.riot_id) LIKE ?
                      OR LOWER(p.previous_names) LIKE ?
                      OR LOWER(p.notes) LIKE ?
                      OR LOWER(COALESCE(i.details, '')) LIKE ?
                      OR LOWER(COALESCE(i.champion, '')) LIKE ?
                  )
                ORDER BY p.updated_at DESC
                """,
                (q, q, q, q, q, q),
            ).fetchall()
            result = [self._get_rep_player_enriched_conn(conn, int(r["id"])) for r in rows]
        result.sort(
            key=lambda p: (
                p.get("incidents", [{}])[0].get("created_at", p.get("updated_at", ""))
                if p.get("incidents")
                else p.get("updated_at", "")
            ),
            reverse=True,
        )
        return result

    def search_unreported_players(self, search: str, limit: int = 25) -> list[dict[str, Any]]:
        """Busca en `user.db` jugadores de partidas pasadas que NO existen aún en `reports.db`."""
        term = search.strip().lower()
        if not term:
            return []
        q = f"%{term}%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT p.id, p.puuid, p.riot_id
                FROM players p
                JOIN match_players mp ON mp.player_id = p.id AND mp.is_me = 0
                WHERE (
                      LOWER(p.riot_id) LIKE ?
                      OR LOWER(p.previous_names) LIKE ?
                      OR LOWER(p.summoner_name) LIKE ?
                  )
                ORDER BY p.updated_at DESC
                LIMIT ?
                """,
                (q, q, q, int(limit) * 2),
            ).fetchall()

            results = []
            for r in rows:
                if len(results) >= limit:
                    break
                if self._find_rep_player_conn(conn, puuid=r["puuid"], riot_id=r["riot_id"]) is not None:
                    continue
                pid = int(r["id"])
                p_data = self._get_user_player_enriched_conn(conn, pid)
                m_rows = conn.execute(
                    """
                    SELECT m.id AS match_id, m.game_id, m.started_at, m.queue_name,
                           mp.team, mp.champion, mp.kills, mp.deaths, mp.assists
                    FROM match_players mp
                    JOIN matches m ON m.id = mp.match_id
                    WHERE mp.player_id = ? AND mp.is_me = 0
                    ORDER BY m.id DESC
                    LIMIT 3
                    """,
                    (pid,),
                ).fetchall()
                p_data["recent_matches"] = [
                    {
                        "match_id": int(mr["match_id"]),
                        "game_id": mr["game_id"],
                        "started_at": mr["started_at"],
                        "queue_name": mr["queue_name"],
                        "team": mr["team"],
                        "champion": mr["champion"] or "",
                        "kda_text": f"{int(mr['kills'] or 0)}/{int(mr['deaths'] or 0)}/{int(mr['assists'] or 0)}",
                    }
                    for mr in m_rows
                ]
                results.append(p_data)
            return results

    def _ensure_rep_player_for_id_conn(self, conn: sqlite3.Connection, player_id: int) -> int | None:
        """Si `player_id` ya existe en `reports.db`, lo devuelve; si viene de `user.db` (no reportado), lo promociona a `reports.db`."""
        rep = conn.execute("SELECT id FROM rep.reported_players WHERE id = ?", (int(player_id),)).fetchone()
        if rep:
            return int(rep["id"])
        usr = conn.execute("SELECT * FROM players WHERE id = ?", (int(player_id),)).fetchone()
        if not usr:
            return None
        existing = self._find_rep_player_conn(conn, puuid=usr["puuid"], riot_id=usr["riot_id"])
        if existing:
            return int(existing["id"])
        return self._upsert_table_player_conn(
            conn,
            table="rep.reported_players",
            riot_id=usr["riot_id"],
            puuid=usr["puuid"],
            summoner_name=usr["summoner_name"] or "",
            is_demo=bool(usr["is_demo"]),
            default_watch_status="neutral",
        )

    def set_player_riot_sanction(self, player_id: int, sanctioned: bool, reason: str = "") -> dict[str, Any]:
        """Marca o desmarca sanción de Riot exclusivamente en `reports.db`."""
        ts = now_iso()
        clean_reason = reason.strip() if sanctioned else ""
        sanctioned_at = ts if sanctioned else ""
        with self._lock, self._connect() as conn:
            rep_id = self._ensure_rep_player_for_id_conn(conn, int(player_id))
            if rep_id is None:
                return {}
            if not sanctioned:
                conn.execute("DELETE FROM rep.riot_sanctions WHERE player_id = ?", (rep_id,))
            conn.execute(
                """
                UPDATE rep.reported_players
                SET riot_sanctioned = ?, riot_sanction_reason = ?, riot_sanctioned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (int(bool(sanctioned)), clean_reason, sanctioned_at, ts, rep_id),
            )
            return self._get_rep_player_enriched_conn(conn, rep_id)

    def apply_riot_sanction_feedback(
        self,
        riot_id: str = "",
        puuid: str | None = None,
        reason: str = "Sanción confirmada por Riot",
        transgression_id: str = "",
        raw_category: str = "",
        did_report_offender: bool = True,
        sanctioned_at: str = "",
    ) -> dict[str, Any]:
        """
        Registra automáticamente una sanción detectada de Riot deduplicando por `transgression_id` único
        y acumulando motivos distintos sin sobrescribir sanciones previas.
        """
        clean_puuid = puuid.strip() if puuid and puuid.strip() else None
        clean_riot = (riot_id or "").strip()
        if not clean_puuid and is_placeholder_riot_id(clean_riot):
            return {"applied": False, "anonymous": True}

        ts = now_iso()
        clean_reason = (reason or "Sanción confirmada por Riot").strip()
        clean_tid = (transgression_id or "").strip()
        eff_sanctioned_at = (sanctioned_at or ts).strip()

        with self._lock, self._connect() as conn:
            existing_rep = self._find_rep_player_conn(conn, puuid=clean_puuid, riot_id=clean_riot)
            was_already_reported = existing_rep is not None
            if existing_rep is not None:
                rep_id = int(existing_rep["id"])
            else:
                user_ids = self._find_user_player_ids_conn(conn, puuid=clean_puuid, riot_id=clean_riot)
                if user_ids:
                    rep_id = self._ensure_rep_player_for_id_conn(conn, user_ids[0])
                else:
                    rep_id = self._upsert_table_player_conn(
                        conn,
                        table="rep.reported_players",
                        riot_id=clean_riot or "Jugador",
                        puuid=clean_puuid,
                        default_watch_status="neutral",
                    )

            if rep_id is None:
                return {"applied": False, "anonymous": True}

            dedup_key = clean_tid or f"legacy:{rep_id}:{clean_reason.lower()}"
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO rep.riot_sanctions (
                    player_id, transgression_id, reason, raw_category,
                    did_report_offender, sanctioned_at, detected_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rep_id,
                    dedup_key,
                    clean_reason,
                    (raw_category or "").strip(),
                    int(bool(did_report_offender)),
                    eff_sanctioned_at,
                    ts,
                ),
            )
            if cur.rowcount == 0:
                return {
                    "applied": False,
                    "already_marked": True,
                    "was_already_reported": was_already_reported,
                    "player": self._get_rep_player_enriched_conn(conn, rep_id),
                }

            # Acumular motivos distintos sin perder sanciones anteriores
            row_now = conn.execute(
                "SELECT riot_sanction_reason, riot_sanctioned_at FROM rep.reported_players WHERE id = ?",
                (rep_id,),
            ).fetchone()
            existing_reasons: list[str] = []
            if row_now and row_now["riot_sanction_reason"]:
                for part in str(row_now["riot_sanction_reason"]).split(" + "):
                    p_clean = part.strip()
                    if p_clean and p_clean not in existing_reasons:
                        existing_reasons.append(p_clean)
            for srow in conn.execute(
                "SELECT reason FROM rep.riot_sanctions WHERE player_id = ? ORDER BY id ASC",
                (rep_id,),
            ).fetchall():
                r_clean = str(srow["reason"] or "").strip()
                if r_clean and r_clean not in existing_reasons:
                    existing_reasons.append(r_clean)
            if clean_reason and clean_reason not in existing_reasons:
                existing_reasons.append(clean_reason)
            combined_reason = " + ".join(existing_reasons) if existing_reasons else clean_reason

            conn.execute(
                """
                UPDATE rep.reported_players
                SET riot_sanctioned = 1,
                    riot_sanction_reason = ?,
                    riot_sanctioned_at = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (combined_reason, eff_sanctioned_at, ts, rep_id),
            )
            player = self._get_rep_player_enriched_conn(conn, rep_id)
            return {
                "applied": True,
                "already_marked": False,
                "was_already_reported": was_already_reported,
                "player": player,
            }

    def set_player_alert_muted(self, player_id: int, muted: bool) -> dict[str, Any]:
        """Activa o desactiva el silencio de alerta exclusivamente en `reports.db`."""
        with self._lock, self._connect() as conn:
            rep_id = self._ensure_rep_player_for_id_conn(conn, int(player_id))
            if rep_id is None:
                return {}
            conn.execute(
                "UPDATE rep.reported_players SET alert_muted = ?, updated_at = ? WHERE id = ?",
                (int(bool(muted)), now_iso(), rep_id),
            )
            return self._get_rep_player_enriched_conn(conn, rep_id)

    def sanitize_placeholder_corruption(self, my_riot_ids: set[str] | None = None) -> dict[str, int]:
        """Limpia placeholders o alias falsos en ambas bases (`user.db` y `reports.db`)."""
        my_norms = {normalize_riot_id(x) for x in (my_riot_ids or set()) if x}
        cleaned_aliases = 0
        deleted_placeholders = 0

        with self._lock, self._connect() as conn:
            for r in conn.execute("SELECT DISTINCT my_riot_id FROM matches WHERE my_riot_id != ''").fetchall():
                if not is_placeholder_riot_id(r["my_riot_id"]):
                    my_norms.add(normalize_riot_id(r["my_riot_id"]))

            for table in ("players", "rep.reported_players"):
                rows = conn.execute(f"SELECT id, puuid, riot_id, previous_names FROM {table}").fetchall()
                active_owner_by_norm: dict[str, int] = {}
                for r in rows:
                    rn = normalize_riot_id(r["riot_id"])
                    if rn and not is_placeholder_riot_id(r["riot_id"]):
                        active_owner_by_norm[rn] = int(r["id"])

                for row in rows:
                    rid = row["riot_id"]
                    if "#" in rid:
                        left, right = rid.split("#", 1)
                        fixed_rid = f"{left.strip()}#{right.strip()}"
                    else:
                        fixed_rid = rid.strip()
                    rid_norm = normalize_riot_id(fixed_rid)
                    prev = json.loads(row["previous_names"] or "[]")
                    new_prev = []
                    for alias in prev:
                        a_norm = normalize_riot_id(alias)
                        if is_placeholder_riot_id(alias) or a_norm == rid_norm:
                            continue
                        if a_norm in my_norms and rid_norm not in my_norms:
                            continue
                        owner_id = active_owner_by_norm.get(a_norm)
                        if owner_id is not None and owner_id != int(row["id"]):
                            continue
                        if alias not in new_prev:
                            new_prev.append(alias)
                    if new_prev != prev or fixed_rid != rid:
                        conn.execute(
                            f"UPDATE {table} SET riot_id = ?, riot_id_norm = ?, previous_names = ? WHERE id = ?",
                            (fixed_rid, rid_norm, json.dumps(new_prev, ensure_ascii=False), row["id"]),
                        )
                        cleaned_aliases += 1

            orphan_rows = conn.execute(
                "SELECT id FROM players WHERE LOWER(riot_id) = 'jugador' OR riot_id_norm IN ('jugador', '#')"
            ).fetchall()
            for o in orphan_rows:
                conn.execute("DELETE FROM players WHERE id = ?", (o["id"],))
                deleted_placeholders += 1

            conn.execute(
                """
                DELETE FROM matches
                WHERE phase_recorded != 'EndOfGame'
                  AND id NOT IN (SELECT DISTINCT match_id FROM match_players)
                """
            )

        return {"cleaned_aliases": cleaned_aliases, "deleted_placeholders": deleted_placeholders}

    # -------------------- MATCHES (user.db) --------------------

    def save_or_update_match(
        self,
        game_id: str,
        players_payload: list[dict[str, Any]],
        queue_name: str = "League of Legends",
        game_mode: str = "CLASSIC",
        phase_recorded: str = "InProgress",
        duration_sec: int = 0,
        win: bool | None = None,
        loading_screenshot: str = "",
        postgame_screenshot: str = "",
        temp_game_id_to_upgrade: str | None = None,
        is_demo: bool = False,
        ally_bans: list[str] | None = None,
        enemy_bans: list[str] | None = None,
        enemy_role_bans: dict[str, str] | None = None,
        my_rank: str = "",
        lp_before: int | None = None,
        lp_after: int | None = None,
        lp_delta: int | None = None,
    ) -> dict[str, Any]:
        """Guarda la partida y sus participantes en `user.db`, cruzando alertas contra `reports.db`."""
        ts = now_iso()
        my_riot_id = ""
        my_champion = ""
        for p in players_payload:
            if p.get("is_me"):
                my_riot_id = p.get("riot_id", "")
                my_champion = p.get("champion", "")
                break

        with self._lock, self._connect() as conn:
            if temp_game_id_to_upgrade and temp_game_id_to_upgrade != game_id:
                existing_real = conn.execute("SELECT id FROM matches WHERE game_id = ?", (game_id,)).fetchone()
                if not existing_real:
                    conn.execute(
                        "UPDATE matches SET game_id = ? WHERE game_id = ?",
                        (game_id, temp_game_id_to_upgrade),
                    )

            existing = conn.execute("SELECT * FROM matches WHERE game_id = ?", (game_id,)).fetchone()
            win_int = None if win is None else (1 if win else 0)
            ended_at = ts if phase_recorded == "EndOfGame" else (existing["ended_at"] if existing else None)
            ally_bans_json = json.dumps(ally_bans, ensure_ascii=False) if ally_bans else "[]"
            enemy_bans_json = json.dumps(enemy_bans, ensure_ascii=False) if enemy_bans else "[]"
            enemy_role_bans_json = json.dumps(enemy_role_bans, ensure_ascii=False) if enemy_role_bans else "{}"
            clean_rank = (my_rank or "").strip()
            inferred_lp = parse_rank_to_total_lp(clean_rank)
            final_lp_before = lp_before if lp_before is not None else (inferred_lp if phase_recorded != "EndOfGame" else None)
            final_lp_after = lp_after if lp_after is not None else (inferred_lp if phase_recorded == "EndOfGame" else None)

            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO matches (
                        game_id, queue_name, game_mode, phase_recorded, started_at, ended_at,
                        duration_sec, my_riot_id, my_champion, win, loading_screenshot,
                        postgame_screenshot, is_demo, ally_bans, enemy_bans, enemy_role_bans,
                        my_rank, lp_before, lp_after, lp_delta
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        game_id, queue_name or "League of Legends", game_mode or "CLASSIC",
                        phase_recorded, ts, ended_at, duration_sec, my_riot_id, my_champion,
                        win_int, loading_screenshot, postgame_screenshot, int(is_demo),
                        ally_bans_json, enemy_bans_json, enemy_role_bans_json, clean_rank,
                        final_lp_before, final_lp_after, lp_delta,
                    ),
                )
                match_id = int(cur.lastrowid)
            else:
                match_id = int(existing["id"])
                eff_before = existing["lp_before"] if existing["lp_before"] is not None else final_lp_before
                eff_after = final_lp_after if final_lp_after is not None else existing["lp_after"]
                eff_delta = lp_delta
                if eff_delta is None and eff_before is not None and eff_after is not None:
                    diff = int(eff_after) - int(eff_before)
                    if -65 <= diff <= 65 and diff != 0:
                        eff_delta = diff
                if eff_delta is None:
                    eff_delta = existing["lp_delta"]

                conn.execute(
                    """
                    UPDATE matches
                    SET queue_name = ?,
                        game_mode = ?,
                        phase_recorded = CASE WHEN phase_recorded = 'EndOfGame' THEN 'EndOfGame' ELSE ? END,
                        ended_at = COALESCE(?, ended_at),
                        duration_sec = CASE WHEN ? > 0 THEN ? ELSE duration_sec END,
                        my_riot_id = CASE WHEN ? != '' THEN ? ELSE my_riot_id END,
                        my_champion = CASE WHEN ? != '' THEN ? ELSE my_champion END,
                        win = COALESCE(?, win),
                        loading_screenshot = CASE WHEN ? != '' THEN ? ELSE loading_screenshot END,
                        postgame_screenshot = CASE WHEN ? != '' THEN ? ELSE postgame_screenshot END,
                        ally_bans = CASE WHEN ? != '[]' THEN ? ELSE ally_bans END,
                        enemy_bans = CASE WHEN ? != '[]' THEN ? ELSE enemy_bans END,
                        enemy_role_bans = CASE WHEN ? != '{}' THEN ? ELSE enemy_role_bans END,
                        my_rank = CASE WHEN ? != '' THEN ? ELSE my_rank END,
                        lp_before = COALESCE(?, lp_before),
                        lp_after = COALESCE(?, lp_after),
                        lp_delta = COALESCE(?, lp_delta)
                    WHERE id = ?
                    """,
                    (
                        queue_name or existing["queue_name"], game_mode or existing["game_mode"],
                        phase_recorded, ended_at, duration_sec, duration_sec,
                        my_riot_id, my_riot_id, my_champion, my_champion, win_int,
                        loading_screenshot, loading_screenshot, postgame_screenshot, postgame_screenshot,
                        ally_bans_json, ally_bans_json, enemy_bans_json, enemy_bans_json,
                        enemy_role_bans_json, enemy_role_bans_json, clean_rank, clean_rank,
                        eff_before, eff_after, eff_delta, match_id,
                    ),
                )

            enriched_participants = []
            for p in players_payload:
                raw_rid = (p.get("riot_id") or p.get("summoner_name") or "").strip()
                p_puuid = (p.get("puuid") or "").strip() or None
                if is_placeholder_riot_id(raw_rid):
                    if not p_puuid:
                        continue
                    # Modo Streamer: si ya conocemos este PUUID en reports.db o user.db,
                    # resolvemos su Riot ID real para disparar la alerta desde pantalla de carga.
                    known_rep = self._find_rep_player_conn(conn, puuid=p_puuid, riot_id="")
                    known_usr = conn.execute("SELECT riot_id FROM players WHERE puuid = ?", (p_puuid,)).fetchone()
                    resolved_known = ""
                    if known_rep is not None and not is_placeholder_riot_id(known_rep["riot_id"]):
                        resolved_known = str(known_rep["riot_id"])
                    elif known_usr is not None and not is_placeholder_riot_id(known_usr["riot_id"]):
                        resolved_known = str(known_usr["riot_id"])
                    if resolved_known:
                        raw_rid = resolved_known
                    elif phase_recorded != "EndOfGame":
                        # Jugador nuevo en Modo Streamer sin historial previo: esperar a EndOfGame
                        continue
                user_pid = self._upsert_table_player_conn(
                    conn,
                    table="players",
                    riot_id=raw_rid,
                    puuid=p_puuid,
                    summoner_name=p.get("summoner_name", ""),
                    is_demo=is_demo,
                )
                # Si este jugador ya está en reports.db, actualizar su Riot ID / alias si cambió de nombre
                existing_rep = self._find_rep_player_conn(conn, puuid=p_puuid, riot_id=raw_rid)
                if existing_rep is not None:
                    self._upsert_table_player_conn(
                        conn,
                        table="rep.reported_players",
                        riot_id=raw_rid,
                        puuid=p_puuid or existing_rep["puuid"],
                        summoner_name=p.get("summoner_name", ""),
                        is_demo=is_demo,
                    )

                conn.execute(
                    """
                    INSERT INTO match_players (
                        match_id, player_id, team, is_me, champion, position,
                        kills, deaths, assists, cs, gold, damage_dealt
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(match_id, player_id) DO UPDATE SET
                        team = excluded.team,
                        is_me = excluded.is_me,
                        champion = CASE WHEN excluded.champion != '' AND excluded.champion != 'Desconocido'
                                        THEN excluded.champion ELSE match_players.champion END,
                        position = CASE WHEN excluded.position != '' THEN excluded.position ELSE match_players.position END,
                        kills = CASE WHEN excluded.kills > 0 OR excluded.deaths > 0 OR excluded.assists > 0
                                     THEN excluded.kills ELSE match_players.kills END,
                        deaths = CASE WHEN excluded.kills > 0 OR excluded.deaths > 0 OR excluded.assists > 0
                                      THEN excluded.deaths ELSE match_players.deaths END,
                        assists = CASE WHEN excluded.kills > 0 OR excluded.deaths > 0 OR excluded.assists > 0
                                       THEN excluded.assists ELSE match_players.assists END,
                        cs = CASE WHEN excluded.cs > 0 THEN excluded.cs ELSE match_players.cs END,
                        gold = CASE WHEN excluded.gold > 0 THEN excluded.gold ELSE match_players.gold END,
                        damage_dealt = CASE WHEN excluded.damage_dealt > 0 THEN excluded.damage_dealt ELSE match_players.damage_dealt END
                    """,
                    (
                        match_id, user_pid, p.get("team", "ALLY"), int(bool(p.get("is_me", False))),
                        p.get("champion", ""), p.get("position", ""),
                        int(p.get("kills", 0)), int(p.get("deaths", 0)), int(p.get("assists", 0)),
                        int(p.get("cs", 0)), int(p.get("gold", 0)), int(p.get("damage_dealt", 0)),
                    ),
                )
                enriched_participants.append(user_pid)

            if phase_recorded == "EndOfGame" and enriched_participants:
                placeholders = ",".join("?" for _ in enriched_participants)
                conn.execute(
                    f"""
                    DELETE FROM match_players
                    WHERE match_id = ?
                      AND player_id NOT IN ({placeholders})
                      AND player_id IN (SELECT id FROM players WHERE puuid IS NULL)
                    """,
                    (match_id, *enriched_participants),
                )

        return self.get_match(match_id)

    def get_match(self, match_id: int) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            m = conn.execute("SELECT * FROM matches WHERE id = ?", (match_id,)).fetchone()
            if not m:
                return {}
            mp_rows = conn.execute(
                """
                SELECT mp.*
                FROM match_players mp
                WHERE mp.match_id = ?
                ORDER BY CASE WHEN mp.team = 'ALLY' THEN 0 ELSE 1 END, mp.is_me DESC, mp.id ASC
                """,
                (match_id,),
            ).fetchall()

            match_dict = dict(m)
            dur = int(match_dict.get("duration_sec") or 0)
            match_dict["is_remake"] = bool(
                match_dict.get("phase_recorded") == "EndOfGame" and 0 < dur < 240
            )
            participants = []
            ally_alerts = []
            enemy_alerts = []
            familiar_players = []
            for mp in mp_rows:
                p_info = self._get_user_player_enriched_conn(conn, int(mp["player_id"]))
                reported_in_this_match = any(
                    inc.get("match_id") == match_id or (match_dict.get("game_id") and inc.get("game_id") == match_dict["game_id"])
                    for inc in p_info.get("incidents", [])
                )
                prior_incidents = [
                    inc for inc in p_info.get("incidents", [])
                    if inc.get("match_id") != match_id and not (match_dict.get("game_id") and inc.get("game_id") == match_dict["game_id"])
                ]
                if mp["is_me"]:
                    prior_playstyle = {
                        "prior_match_count": 0,
                        "ally_prior_count": 0,
                        "enemy_prior_count": 0,
                        "avg_kills": 0.0,
                        "avg_deaths": 0.0,
                        "avg_assists": 0.0,
                        "avg_cs": 0.0,
                        "avg_damage": 0,
                        "kda_summary": "",
                        "tags": [],
                        "last_match": None,
                    }
                else:
                    user_pids = self._find_user_player_ids_conn(
                        conn,
                        puuid=p_info.get("puuid"),
                        riot_id=p_info.get("riot_id"),
                    )
                    if int(mp["player_id"]) not in user_pids:
                        user_pids.append(int(mp["player_id"]))
                    prior_playstyle = self._compute_prior_playstyle_conn(
                        conn,
                        user_pids=user_pids,
                        exclude_match_id=match_id,
                        exclude_game_id=str(match_dict.get("game_id") or ""),
                    )

                merged = {
                    **dict(mp),
                    "riot_id": p_info.get("riot_id", ""),
                    "puuid": p_info.get("puuid"),
                    "previous_names": p_info.get("previous_names", []),
                    "watch_status": p_info.get("watch_status", "neutral"),
                    "player_notes": p_info.get("notes", ""),
                    "incident_count": p_info.get("incident_count", 0),
                    "prior_incident_count": len(prior_incidents),
                    "prior_incidents": prior_incidents,
                    "all_incidents": p_info.get("incidents", []),
                    "encounter_count": p_info.get("encounter_count", 0),
                    "reported_in_this_match": reported_in_this_match,
                    "is_repeat_offender": len(prior_incidents) > 0,
                    "riot_sanctioned": p_info.get("riot_sanctioned", False),
                    "riot_sanction_count": p_info.get("riot_sanction_count", 0),
                    "riot_sanction_reason": p_info.get("riot_sanction_reason", ""),
                    "riot_sanctioned_at": p_info.get("riot_sanctioned_at", ""),
                    "alert_muted": p_info.get("alert_muted", False),
                    "clean_encounters_after_last_report": p_info.get("clean_encounters_after_last_report", 0),
                    "last_clean_encounter": p_info.get("last_clean_encounter"),
                    "prior_playstyle": prior_playstyle,
                }
                participants.append(merged)
                if not mp["is_me"] and len(prior_incidents) > 0:
                    if mp["team"] == "ALLY":
                        ally_alerts.append(merged)
                    else:
                        enemy_alerts.append(merged)
                elif not mp["is_me"] and prior_playstyle["prior_match_count"] > 0:
                    familiar_players.append(merged)

            match_dict["participants"] = participants
            match_dict["ally_alerts"] = ally_alerts
            match_dict["enemy_alerts"] = enemy_alerts
            match_dict["familiar_players"] = familiar_players
            return match_dict

    def list_matches(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT id FROM matches ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self.get_match(int(r["id"])) for r in rows]

    # -------------------- INCIDENTS / REPORTS (reports.db) --------------------

    def add_incident(
        self,
        riot_id: str,
        categories: list[str],
        details: str = "",
        minute_ref: str = "",
        severity: int = 2,
        player_id: int | None = None,
        puuid: str | None = None,
        match_id: int | None = None,
        game_id: str = "",
        team: str = "ALLY",
        champion: str = "",
        kda_text: str = "",
        screenshot_path: str = "",
        is_demo: bool = False,
    ) -> dict[str, Any]:
        """Registra un reporte exclusivamente en `reports.db`."""
        ts = now_iso()
        clean_cats = [c.strip() for c in categories if c and c.strip()] or ["Conducta antideportiva / Griefing"]

        with self._lock, self._connect() as conn:
            resolved_puuid = puuid
            resolved_riot = riot_id
            if player_id and (not resolved_puuid or not resolved_riot):
                usr = conn.execute("SELECT puuid, riot_id FROM players WHERE id = ?", (int(player_id),)).fetchone()
                if usr:
                    resolved_puuid = resolved_puuid or usr["puuid"]
                    resolved_riot = resolved_riot or usr["riot_id"]

            rep_pid = self._upsert_table_player_conn(
                conn,
                table="rep.reported_players",
                riot_id=resolved_riot,
                puuid=resolved_puuid,
                is_demo=is_demo,
                default_watch_status="reported",
            )

            existing_same_match = None
            if match_id is not None:
                existing_same_match = conn.execute(
                    "SELECT id FROM rep.incidents WHERE player_id = ? AND match_id = ?",
                    (rep_pid, int(match_id)),
                ).fetchone()

            if existing_same_match:
                inc_id = int(existing_same_match["id"])
                conn.execute(
                    """
                    UPDATE rep.incidents
                    SET categories = ?, severity = ?, minute_ref = ?, details = ?,
                        champion = CASE WHEN ? != '' THEN ? ELSE champion END,
                        kda_text = CASE WHEN ? != '' THEN ? ELSE kda_text END,
                        screenshot_path = CASE WHEN ? != '' THEN ? ELSE screenshot_path END
                    WHERE id = ?
                    """,
                    (
                        json.dumps(clean_cats, ensure_ascii=False), int(severity),
                        minute_ref.strip(), details.strip(),
                        champion, champion, kda_text, kda_text,
                        screenshot_path, screenshot_path, inc_id,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO rep.incidents (
                        player_id, match_id, game_id, created_at, team, champion, kda_text,
                        categories, severity, minute_ref, details, screenshot_path, is_demo
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        rep_pid, match_id, str(game_id or ""), ts, team or "ALLY",
                        champion or "", kda_text or "",
                        json.dumps(clean_cats, ensure_ascii=False), int(severity),
                        minute_ref.strip(), details.strip(), screenshot_path or "", int(is_demo),
                    ),
                )
                inc_id = int(cur.lastrowid)

            conn.execute(
                "UPDATE rep.reported_players SET watch_status = 'reported', updated_at = ? WHERE id = ?",
                (ts, rep_pid),
            )
            updated_player = self._get_rep_player_enriched_conn(conn, rep_pid)

        return {"incident_id": inc_id, "player": updated_player}

    def delete_incident(self, incident_id: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT player_id FROM rep.incidents WHERE id = ?", (int(incident_id),)).fetchone()
            if not row:
                return False
            pid = int(row["player_id"])
            conn.execute("DELETE FROM rep.incidents WHERE id = ?", (int(incident_id),))
            rem = conn.execute("SELECT COUNT(*) AS c FROM rep.incidents WHERE player_id = ?", (pid,)).fetchone()
            if rem and int(rem["c"]) == 0:
                p_row = conn.execute("SELECT riot_sanctioned FROM rep.reported_players WHERE id = ?", (pid,)).fetchone()
                if p_row and not p_row["riot_sanctioned"]:
                    conn.execute("DELETE FROM rep.reported_players WHERE id = ?", (pid,))
                else:
                    conn.execute("UPDATE rep.reported_players SET watch_status = 'neutral' WHERE id = ?", (pid,))
            return True

    # -------------------- BACKUPS & ESTADÍSTICAS --------------------

    def create_backup(self, backups_dir: Path) -> list[Path]:
        """Crea copias de seguridad atómicas de `reports.db` y `user.db` usando SQLite backup()."""
        backups_dir = Path(backups_dir)
        backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_paths: list[Path] = []
        with self._lock:
            for src_path, prefix in ((self.reports_db_path, "reports"), (self.user_db_path, "user")):
                dest_path = backups_dir / f"{prefix}_backup_{stamp}.db"
                src = sqlite3.connect(str(src_path), timeout=15.0)
                dst = sqlite3.connect(str(dest_path))
                try:
                    src.backup(dst)
                finally:
                    dst.close()
                    src.close()
                out_paths.append(dest_path)
        return out_paths

    def get_dashboard_stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            total_reported = conn.execute("SELECT COUNT(DISTINCT player_id) AS c FROM rep.incidents").fetchone()["c"]
            total_incidents = conn.execute("SELECT COUNT(*) AS c FROM rep.incidents").fetchone()["c"]
            repeat_offenders = conn.execute(
                "SELECT COUNT(*) AS c FROM (SELECT player_id FROM rep.incidents GROUP BY player_id HAVING COUNT(*) >= 2)"
            ).fetchone()["c"]
            total_matches = conn.execute("SELECT COUNT(*) AS c FROM matches").fetchone()["c"]
        return {
            "reported_players": int(total_reported or 0),
            "total_incidents": int(total_incidents or 0),
            "repeat_offenders": int(repeat_offenders or 0),
            "tracked_matches": int(total_matches or 0),
        }

    def get_reason_stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT categories, severity FROM rep.incidents").fetchall()

        reason_counts: dict[str, int] = {}
        severity_counts: dict[int, int] = {1: 0, 2: 0, 3: 0}
        total_mentions = 0

        for r in rows:
            sev = int(r["severity"] or 2)
            severity_counts[sev] = severity_counts.get(sev, 0) + 1
            for c in json.loads(r["categories"] or "[]"):
                name = str(c).strip()
                if name:
                    reason_counts[name] = reason_counts.get(name, 0) + 1
                    total_mentions += 1

        reasons_sorted = [
            {
                "reason": name,
                "count": count,
                "percent": round((count / total_mentions) * 100, 1) if total_mentions > 0 else 0.0,
            }
            for name, count in sorted(reason_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        return {
            "total_incidents": len(rows),
            "total_mentions": total_mentions,
            "reasons": reasons_sorted,
            "severity": {
                "moderado": severity_counts.get(1, 0),
                "grave": severity_counts.get(2, 0),
                "extremo": severity_counts.get(3, 0),
            },
        }

    def get_toxicity_schedule_stats(self) -> dict[str, Any]:
        day_names = ["Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo"]
        day_short = ["Lun", "Mar", "Mié", "Jue", "Vie", "Sáb", "Dom"]
        block_defs = [
            ("Madrugada (00:00 – 05:59)", 0, 5),
            ("Mañana (06:00 – 11:59)", 6, 11),
            ("Tarde (12:00 – 17:59)", 12, 17),
            ("Noche (18:00 – 23:59)", 18, 23),
        ]

        grid_inc = [[0 for _ in range(24)] for _ in range(7)]
        grid_mat = [[0 for _ in range(24)] for _ in range(7)]
        day_inc = [0] * 7
        day_mat = [0] * 7
        hour_inc = [0] * 24
        hour_mat = [0] * 24

        def _parse_dt(ts: str | None) -> datetime | None:
            if not ts:
                return None
            clean = str(ts).strip()[:19]
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    return datetime.strptime(clean, fmt)
                except ValueError:
                    continue
            return None

        with self._lock, self._connect() as conn:
            inc_rows = conn.execute(
                """
                SELECT COALESCE(m.started_at, i.created_at) AS event_ts
                FROM rep.incidents i
                LEFT JOIN matches m ON m.id = i.match_id
                """
            ).fetchall()
            match_rows = conn.execute("SELECT started_at, duration_sec, phase_recorded FROM matches").fetchall()

        total_incidents = 0
        for r in inc_rows:
            dt = _parse_dt(r["event_ts"])
            if not dt:
                continue
            d, h = dt.weekday(), dt.hour
            grid_inc[d][h] += 1
            day_inc[d] += 1
            hour_inc[h] += 1
            total_incidents += 1

        total_matches = 0
        for m in match_rows:
            dur = int(m["duration_sec"] or 0)
            if m["phase_recorded"] == "EndOfGame" and 0 < dur < 240:
                continue
            dt = _parse_dt(m["started_at"])
            if not dt:
                continue
            d, h = dt.weekday(), dt.hour
            grid_mat[d][h] += 1
            day_mat[d] += 1
            hour_mat[h] += 1
            total_matches += 1

        grid = [
            [
                {
                    "incidents": grid_inc[d][h],
                    "matches": grid_mat[d][h],
                    "rate": round(grid_inc[d][h] / grid_mat[d][h], 2)
                    if grid_mat[d][h] > 0
                    else (float(grid_inc[d][h]) if grid_inc[d][h] > 0 else 0.0),
                }
                for h in range(24)
            ]
            for d in range(7)
        ]
        by_day = [
            {
                "day_idx": d,
                "label": day_names[d],
                "short": day_short[d],
                "incidents": day_inc[d],
                "matches": day_mat[d],
                "rate": round(day_inc[d] / day_mat[d], 2) if day_mat[d] > 0 else (float(day_inc[d]) if day_inc[d] > 0 else 0.0),
            }
            for d in range(7)
        ]
        by_hour = [
            {
                "hour": h,
                "incidents": hour_inc[h],
                "matches": hour_mat[h],
                "rate": round(hour_inc[h] / hour_mat[h], 2) if hour_mat[h] > 0 else (float(hour_inc[h]) if hour_inc[h] > 0 else 0.0),
            }
            for h in range(24)
        ]
        by_block = []
        for label, h_start, h_end in block_defs:
            inc_c = sum(hour_inc[h] for h in range(h_start, h_end + 1))
            mat_c = sum(hour_mat[h] for h in range(h_start, h_end + 1))
            rate = round(inc_c / mat_c, 2) if mat_c > 0 else (float(inc_c) if inc_c > 0 else 0.0)
            by_block.append({"label": label, "incidents": inc_c, "matches": mat_c, "rate": rate})

        active_hours = [x for x in by_hour if x["incidents"] > 0]
        worst_hour = max(active_hours, key=lambda x: (x["incidents"], x["rate"])) if active_hours else None
        active_days = [x for x in by_day if x["incidents"] > 0]
        worst_day = max(active_days, key=lambda x: (x["incidents"], x["rate"])) if active_days else None
        played_blocks = [x for x in by_block if x["matches"] > 0]
        calmest_block = min(played_blocks, key=lambda x: (x["rate"], x["incidents"])) if played_blocks else None

        return {
            "total_incidents": total_incidents,
            "total_matches": total_matches,
            "grid": grid,
            "by_day": by_day,
            "by_hour": by_hour,
            "by_block": by_block,
            "worst_hour": worst_hour,
            "worst_day": worst_day,
            "calmest_block": calmest_block,
        }

    def get_matchup_and_ban_stats(self, role_filter: str = "") -> dict[str, Any]:
        role_f = role_filter.strip().upper()
        with self._lock, self._connect() as conn:
            match_rows = conn.execute(
                """
                SELECT m.id, m.win, m.duration_sec, m.phase_recorded, m.ally_bans, m.enemy_bans,
                       me.position AS my_pos, me.champion AS my_champ,
                       me.kills AS my_k, me.deaths AS my_d, me.assists AS my_a,
                       en.champion AS enemy_champ,
                       en.kills AS en_k, en.deaths AS en_d, en.assists AS en_a
                FROM matches m
                JOIN match_players me ON me.match_id = m.id AND me.is_me = 1
                JOIN match_players en ON en.match_id = m.id AND en.team = 'ENEMY'
                     AND UPPER(COALESCE(en.position, '')) = UPPER(COALESCE(me.position, ''))
                WHERE m.phase_recorded = 'EndOfGame'
                  AND COALESCE(me.position, '') != ''
                  AND UPPER(COALESCE(me.position, '')) != 'NONE'
                  AND NOT (m.duration_sec > 0 AND m.duration_sec < 240)
                """
            ).fetchall()

            ban_rows = conn.execute(
                """
                SELECT m.ally_bans, m.enemy_bans, m.enemy_role_bans,
                       COALESCE(me.position, '') AS my_pos
                FROM matches m
                LEFT JOIN match_players me ON me.match_id = m.id AND me.is_me = 1
                WHERE m.ally_bans != '[]' OR m.enemy_bans != '[]' OR m.enemy_role_bans != '{}'
                """
            ).fetchall()

        available_roles: set[str] = set()
        agg: dict[str, dict[str, Any]] = {}
        total_matchup_games = 0

        for r in match_rows:
            pos = str(r["my_pos"] or "").upper()
            if pos:
                available_roles.add(pos)
            if role_f and pos != role_f:
                continue
            echamp = str(r["enemy_champ"] or "").strip()
            if not echamp or echamp == "Desconocido":
                continue

            total_matchup_games += 1
            entry = agg.setdefault(
                echamp,
                {
                    "champion": echamp, "games": 0, "wins": 0, "losses": 0,
                    "my_k": 0, "my_d": 0, "my_a": 0, "en_k": 0, "en_d": 0, "en_a": 0,
                    "roles": set(),
                },
            )
            entry["games"] += 1
            if r["win"] == 1:
                entry["wins"] += 1
            elif r["win"] == 0:
                entry["losses"] += 1
            entry["my_k"] += int(r["my_k"] or 0)
            entry["my_d"] += int(r["my_d"] or 0)
            entry["my_a"] += int(r["my_a"] or 0)
            entry["en_k"] += int(r["en_k"] or 0)
            entry["en_d"] += int(r["en_d"] or 0)
            entry["en_a"] += int(r["en_a"] or 0)
            if pos:
                entry["roles"].add(pos)

        matchups = []
        for e in agg.values():
            g = e["games"]
            my_ratio = round((e["my_k"] + e["my_a"]) / max(1, e["my_d"]), 2)
            en_ratio = round((e["en_k"] + e["en_a"]) / max(1, e["en_d"]), 2)
            matchups.append(
                {
                    "champion": e["champion"],
                    "games": g,
                    "my_kda_ratio": my_ratio,
                    "enemy_kda_ratio": en_ratio,
                    "my_avg_kda": f"{e['my_k']/g:.1f}/{e['my_d']/g:.1f}/{e['my_a']/g:.1f}",
                    "enemy_avg_kda": f"{e['en_k']/g:.1f}/{e['en_d']/g:.1f}/{e['en_a']/g:.1f}",
                    "roles": sorted(e["roles"]),
                }
            )
        matchups.sort(key=lambda x: (-x["games"], x["my_kda_ratio"], x["champion"]))

        most_faced = matchups[0] if matchups else None
        multi = [m for m in matchups if m["games"] >= 2]
        pool = multi if multi else matchups
        worst_matchup = min(pool, key=lambda x: (x["my_kda_ratio"], -x["games"])) if pool else None
        best_matchup = max(pool, key=lambda x: (x["my_kda_ratio"], x["games"])) if pool else None

        enemy_ban_counts: dict[str, int] = {}
        ally_ban_counts: dict[str, int] = {}
        matches_with_bans = 0
        role_specific_bans_only = False

        for br in ban_rows:
            role_map: dict[str, str] = json.loads(br["enemy_role_bans"] or "{}")
            ab = json.loads(br["ally_bans"] or "[]")
            my_pos = str(br["my_pos"] or "").upper()
            target_role = role_f or my_pos

            if role_map and target_role and target_role in role_map:
                role_specific_bans_only = True
                ban_c = str(role_map[target_role]).strip()
                if ban_c and ban_c not in ("Desconocido", "Sin campeón"):
                    enemy_ban_counts[ban_c] = enemy_ban_counts.get(ban_c, 0) + 1
                    matches_with_bans += 1
            elif not role_f and role_map:
                role_specific_bans_only = True
                counted = False
                for ban_c in role_map.values():
                    if ban_c and ban_c not in ("Desconocido", "Sin campeón"):
                        enemy_ban_counts[ban_c] = enemy_ban_counts.get(ban_c, 0) + 1
                        counted = True
                if counted:
                    matches_with_bans += 1

            for c in ab:
                if c and c not in ("Desconocido", "Sin campeón"):
                    ally_ban_counts[c] = ally_ban_counts.get(c, 0) + 1

        enemy_bans_list = [
            {"champion": c, "count": cnt}
            for c, cnt in sorted(enemy_ban_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        ]
        ally_bans_list = [
            {"champion": c, "count": cnt}
            for c, cnt in sorted(ally_ban_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:15]
        ]

        return {
            "total_matchup_games": total_matchup_games,
            "available_roles": sorted(available_roles),
            "matchups": matchups,
            "most_faced": most_faced,
            "worst_matchup": worst_matchup,
            "best_matchup": best_matchup,
            "matches_with_bans": matches_with_bans,
            "role_specific_bans": role_specific_bans_only,
            "enemy_bans": enemy_bans_list,
            "ally_bans": ally_bans_list,
        }

    def update_match_lp_after(self, match_id: int, rank_label: str) -> None:
        after_lp = parse_rank_to_total_lp(rank_label)
        if after_lp is None:
            return
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT lp_before FROM matches WHERE id = ?", (int(match_id),)).fetchone()
            if not row:
                return
            before_lp = row["lp_before"]
            delta = None
            if before_lp is not None:
                diff = int(after_lp) - int(before_lp)
                if -65 <= diff <= 65 and diff != 0:
                    delta = diff
            conn.execute(
                "UPDATE matches SET my_rank = ?, lp_after = ?, lp_delta = COALESCE(?, lp_delta) WHERE id = ?",
                (rank_label.strip(), int(after_lp), delta, int(match_id)),
            )

    def get_lp_progression_stats(self, limit: int = 30) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, game_id, started_at, win, duration_sec, phase_recorded,
                       my_rank, lp_before, lp_after, lp_delta
                FROM matches
                WHERE phase_recorded = 'EndOfGame'
                  AND NOT (duration_sec > 0 AND duration_sec < 240)
                ORDER BY id DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()

        rows = list(reversed(rows))
        points: list[dict[str, Any]] = []
        win_deltas: list[int] = []
        loss_deltas: list[int] = []

        prev_lp: int | None = None
        for r in rows:
            total_lp = r["lp_after"]
            if total_lp is None:
                total_lp = parse_rank_to_total_lp(r["my_rank"])
            if total_lp is None:
                continue
            total_lp = int(total_lp)

            delta = r["lp_delta"]
            if delta is None and r["lp_before"] is not None:
                diff = total_lp - int(r["lp_before"])
                if -65 <= diff <= 65 and diff != 0:
                    delta = diff
            if delta is None and prev_lp is not None:
                diff = total_lp - prev_lp
                if -65 <= diff <= 65 and diff != 0:
                    delta = diff

            if delta is not None:
                if r["win"] == 1 and delta > 0:
                    win_deltas.append(int(delta))
                elif r["win"] == 0 and delta < 0:
                    loss_deltas.append(int(delta))

            points.append(
                {
                    "match_id": int(r["id"]),
                    "game_id": r["game_id"],
                    "date": (r["started_at"] or "")[:16],
                    "win": r["win"],
                    "total_lp": total_lp,
                    "rank_label": format_total_lp_to_rank(total_lp),
                    "lp_delta": int(delta) if delta is not None else None,
                }
            )
            prev_lp = total_lp

        avg_win_lp = round(sum(win_deltas) / len(win_deltas), 1) if win_deltas else None
        avg_loss_lp = round(sum(loss_deltas) / len(loss_deltas), 1) if loss_deltas else None
        net_lp = (points[-1]["total_lp"] - points[0]["total_lp"]) if len(points) >= 2 else 0

        trend_line: list[dict[str, Any]] = []
        projected_delta_5 = 0
        projected_rank_5 = points[-1]["rank_label"] if points else ""
        trend_direction = "flat"

        if len(points) >= 2:
            window = points[-15:]
            n = len(window)
            xs = list(range(n))
            ys = [p["total_lp"] for p in window]
            mean_x = sum(xs) / n
            mean_y = sum(ys) / n
            denom = sum((x - mean_x) ** 2 for x in xs)
            slope = (sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denom) if denom > 0 else 0.0
            slope = max(-35.0, min(35.0, slope))

            last_lp = points[-1]["total_lp"]
            projected_delta_5 = int(round(slope * 5))
            projected_end_lp = max(0, last_lp + projected_delta_5)
            projected_rank_5 = format_total_lp_to_rank(projected_end_lp)
            trend_direction = "up" if projected_delta_5 >= 8 else ("down" if projected_delta_5 <= -8 else "flat")

            for step in range(1, 6):
                est_lp = max(0, int(round(last_lp + slope * step)))
                trend_line.append(
                    {
                        "step": step,
                        "total_lp": est_lp,
                        "rank_label": format_total_lp_to_rank(est_lp),
                    }
                )

        return {
            "points": points,
            "trend_line": trend_line,
            "avg_win_lp": avg_win_lp,
            "avg_loss_lp": avg_loss_lp,
            "net_lp": net_lp,
            "projected_delta_5": projected_delta_5,
            "projected_rank_5": projected_rank_5,
            "trend_direction": trend_direction,
            "current_rank": points[-1]["rank_label"] if points else "",
        }
