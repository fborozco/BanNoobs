"""Capa de persistencia SQLite 100% local para BanNoobs."""

from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any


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
}


class BanNoobsDB:
    """Base de datos SQLite local para jugadores, partidas, capturas y reportes."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _init_schema(self) -> None:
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
                    watch_status TEXT NOT NULL DEFAULT 'neutral',
                    notes TEXT NOT NULL DEFAULT '',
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
                    is_demo INTEGER NOT NULL DEFAULT 0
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

                CREATE TABLE IF NOT EXISTS incidents (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    player_id INTEGER NOT NULL REFERENCES players(id) ON DELETE CASCADE,
                    match_id INTEGER REFERENCES matches(id) ON DELETE SET NULL,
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
                CREATE INDEX IF NOT EXISTS idx_incidents_player ON incidents(player_id);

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

            # Migración segura para seguimiento de sanciones de Riot y silencio de alertas
            p_cols = {r["name"] for r in conn.execute("PRAGMA table_info(players)").fetchall()}
            if "riot_sanctioned" not in p_cols:
                conn.execute("ALTER TABLE players ADD COLUMN riot_sanctioned INTEGER NOT NULL DEFAULT 0")
            if "riot_sanction_reason" not in p_cols:
                conn.execute("ALTER TABLE players ADD COLUMN riot_sanction_reason TEXT NOT NULL DEFAULT ''")
            if "riot_sanctioned_at" not in p_cols:
                conn.execute("ALTER TABLE players ADD COLUMN riot_sanctioned_at TEXT NOT NULL DEFAULT ''")
            if "alert_muted" not in p_cols:
                conn.execute("ALTER TABLE players ADD COLUMN alert_muted INTEGER NOT NULL DEFAULT 0")

            # Migración segura para bans y liga en matches
            m_cols = {r["name"] for r in conn.execute("PRAGMA table_info(matches)").fetchall()}
            if "ally_bans" not in m_cols:
                conn.execute("ALTER TABLE matches ADD COLUMN ally_bans TEXT NOT NULL DEFAULT '[]'")
            if "enemy_bans" not in m_cols:
                conn.execute("ALTER TABLE matches ADD COLUMN enemy_bans TEXT NOT NULL DEFAULT '[]'")
            if "my_rank" not in m_cols:
                conn.execute("ALTER TABLE matches ADD COLUMN my_rank TEXT NOT NULL DEFAULT ''")
            if "enemy_role_bans" not in m_cols:
                conn.execute("ALTER TABLE matches ADD COLUMN enemy_role_bans TEXT NOT NULL DEFAULT '{}'")

    # -------------------- SETTINGS --------------------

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

    # -------------------- PLAYERS --------------------

    def upsert_player(
        self,
        riot_id: str,
        puuid: str | None = None,
        summoner_name: str = "",
        is_demo: bool = False,
    ) -> dict[str, Any]:
        """Inserta o actualiza un jugador, fusionando por PUUID y rastreando cambios de Riot ID reales."""
        raw_riot = (riot_id or summoner_name or "").strip()
        is_placeholder = is_placeholder_riot_id(raw_riot)
        clean_riot_id = "Jugador" if is_placeholder else raw_riot
        norm = "" if is_placeholder else normalize_riot_id(clean_riot_id)
        clean_puuid = puuid.strip() if puuid and puuid.strip() else None
        ts = now_iso()

        if not clean_puuid and is_placeholder:
            raise ValueError("No se puede registrar un jugador sin PUUID ni Riot ID real.")

        with self._lock, self._connect() as conn:
            by_puuid = None
            by_norm = None
            if clean_puuid:
                by_puuid = conn.execute(
                    "SELECT * FROM players WHERE puuid = ?", (clean_puuid,)
                ).fetchone()
            # Nunca buscar por nombre genérico ('jugador'), ni enlazar contra otro PUUID distinto
            if norm:
                by_norm = conn.execute(
                    "SELECT * FROM players WHERE riot_id_norm = ? ORDER BY id ASC LIMIT 1",
                    (norm,),
                ).fetchone()
                if by_norm and clean_puuid and by_norm["puuid"] and by_norm["puuid"] != clean_puuid:
                    by_norm = None

            if by_puuid and by_norm and by_puuid["id"] != by_norm["id"]:
                # Si había un registro sin PUUID creado manualmente o por LiveAPI, fusionarlo al de PUUID
                if not by_norm["puuid"]:
                    self._merge_player_rows(conn, target_id=by_puuid["id"], source_id=by_norm["id"])
                    by_puuid = conn.execute(
                        "SELECT * FROM players WHERE id = ?", (by_puuid["id"],)
                    ).fetchone()

            target = by_puuid or by_norm
            if target is None:
                cur = conn.execute(
                    """
                    INSERT INTO players (
                        puuid, riot_id, riot_id_norm, summoner_name, previous_names,
                        watch_status, notes, is_demo, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, '[]', 'neutral', '', ?, ?, ?)
                    """,
                    (clean_puuid, clean_riot_id, norm, summoner_name or "", int(is_demo), ts, ts),
                )
                player_id = cur.lastrowid
            else:
                player_id = target["id"]
                prev_names: list[str] = [
                    n for n in json.loads(target["previous_names"] or "[]")
                    if not is_placeholder_riot_id(n)
                ]
                old_riot_id = target["riot_id"]
                old_is_placeholder = is_placeholder_riot_id(old_riot_id)

                # Jamás sobrescribir un Riot ID real con 'Jugador' ni guardar 'Jugador' como alias previo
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
                        # Solo registrar como alias previo si ese Riot ID NO pertenece activamente a otro PUUID distinto
                        other_owner = conn.execute(
                            "SELECT id FROM players WHERE riot_id_norm = ? AND id != ?",
                            (normalize_riot_id(old_riot_id), player_id),
                        ).fetchone()
                        if not other_owner:
                            prev_names.append(old_riot_id)

                # Eliminar si el nombre actual quedara listado dentro de previous_names
                prev_names = [
                    n for n in prev_names if normalize_riot_id(n) != normalize_riot_id(final_riot_id)
                ]

                new_puuid = target["puuid"] or clean_puuid
                new_summ = summoner_name or target["summoner_name"]
                conn.execute(
                    """
                    UPDATE players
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

            return self._get_player_enriched_conn(conn, int(player_id))

    def sanitize_placeholder_corruption(self, my_riot_ids: set[str] | None = None) -> dict[str, int]:
        """
        Repara registros contaminados por el antiguo fallback 'Jugador':
        - Quita 'Jugador' y duplicados del propio nombre en `previous_names`.
        - Si un alias coincide con tu propio Riot ID (ej. Vyperr#5829) en otro jugador, lo remueve.
        - Elimina filas huérfanas llamadas 'Jugador' sin incidentes reportados.
        """
        my_norms = {normalize_riot_id(x) for x in (my_riot_ids or set()) if x}
        cleaned_aliases = 0
        deleted_placeholders = 0

        with self._lock, self._connect() as conn:
            # Detectar automáticamente los Riot IDs usados por el usuario en partidas (is_me = 1)
            for r in conn.execute(
                "SELECT DISTINCT my_riot_id FROM matches WHERE my_riot_id != ''"
            ).fetchall():
                if not is_placeholder_riot_id(r["my_riot_id"]):
                    my_norms.add(normalize_riot_id(r["my_riot_id"]))

            rows = conn.execute("SELECT id, puuid, riot_id, previous_names, watch_status FROM players").fetchall()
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
                    if is_placeholder_riot_id(alias):
                        continue
                    if a_norm == rid_norm:
                        continue
                    if a_norm in my_norms and rid_norm not in my_norms:
                        continue
                    # Si ese alias es el Riot ID activo de OTRO jugador distinto (ej. disfraz de Neeko), limpiarlo
                    owner_id = active_owner_by_norm.get(a_norm)
                    if owner_id is not None and owner_id != int(row["id"]):
                        continue
                    if alias not in new_prev:
                        new_prev.append(alias)
                if new_prev != prev or fixed_rid != rid:
                    conn.execute(
                        "UPDATE players SET riot_id = ?, riot_id_norm = ?, previous_names = ? WHERE id = ?",
                        (fixed_rid, rid_norm, json.dumps(new_prev, ensure_ascii=False), row["id"]),
                    )
                    cleaned_aliases += 1

            # Borrar filas 'Jugador' que no tengan reportes
            orphan_rows = conn.execute(
                """
                SELECT p.id FROM players p
                LEFT JOIN incidents i ON i.player_id = p.id
                WHERE i.id IS NULL AND (LOWER(p.riot_id) = 'jugador' OR p.riot_id_norm = 'jugador')
                """
            ).fetchall()
            for o in orphan_rows:
                conn.execute("DELETE FROM players WHERE id = ?", (o["id"],))
                deleted_placeholders += 1

            # Borrar partidas InProgress viejas que solo tenían jugadores placeholder ('Jugador')
            conn.execute(
                """
                DELETE FROM matches
                WHERE phase_recorded != 'EndOfGame'
                  AND id NOT IN (SELECT DISTINCT match_id FROM match_players)
                  AND id NOT IN (SELECT DISTINCT match_id FROM incidents WHERE match_id IS NOT NULL)
                """
            )

        return {
            "cleaned_aliases": cleaned_aliases,
            "deleted_placeholders": deleted_placeholders,
        }

    def _merge_player_rows(self, conn: sqlite3.Connection, target_id: int, source_id: int) -> None:
        src = conn.execute("SELECT * FROM players WHERE id = ?", (source_id,)).fetchone()
        tgt = conn.execute("SELECT * FROM players WHERE id = ?", (target_id,)).fetchone()
        if not src or not tgt:
            return
        prev = json.loads(tgt["previous_names"] or "[]")
        for extra in json.loads(src["previous_names"] or "[]"):
            if extra not in prev and extra != tgt["riot_id"]:
                prev.append(extra)
        if src["riot_id"] != tgt["riot_id"] and src["riot_id"] not in prev:
            prev.append(src["riot_id"])
        merged_notes = "\n".join(filter(None, [tgt["notes"].strip(), src["notes"].strip()]))
        merged_status = "reported" if "reported" in (tgt["watch_status"], src["watch_status"]) else (
            "watch" if "watch" in (tgt["watch_status"], src["watch_status"]) else "neutral"
        )
        conn.execute("UPDATE incidents SET player_id = ? WHERE player_id = ?", (target_id, source_id))
        conn.execute(
            "UPDATE OR IGNORE match_players SET player_id = ? WHERE player_id = ?",
            (target_id, source_id),
        )
        conn.execute("DELETE FROM match_players WHERE player_id = ?", (source_id,))
        conn.execute(
            "UPDATE players SET previous_names = ?, notes = ?, watch_status = ? WHERE id = ?",
            (json.dumps(prev, ensure_ascii=False), merged_notes, merged_status, target_id),
        )
        conn.execute("DELETE FROM players WHERE id = ?", (source_id,))

    def _get_player_enriched_conn(self, conn: sqlite3.Connection, player_id: int) -> dict[str, Any]:
        row = conn.execute("SELECT * FROM players WHERE id = ?", (player_id,)).fetchone()
        if not row:
            return {}
        incidents = conn.execute(
            """
            SELECT i.*, m.queue_name, m.started_at AS match_started_at
            FROM incidents i
            LEFT JOIN matches m ON m.id = i.match_id
            WHERE i.player_id = ?
            ORDER BY i.created_at DESC, i.id DESC
            """,
            (player_id,),
        ).fetchall()
        encounters = conn.execute(
            """
            SELECT COUNT(*) AS cnt,
                   SUM(CASE WHEN mp.team = 'ALLY' AND mp.is_me = 0 THEN 1 ELSE 0 END) AS ally_cnt,
                   SUM(CASE WHEN mp.team = 'ENEMY' THEN 1 ELSE 0 END) AS enemy_cnt
            FROM match_players mp
            WHERE mp.player_id = ? AND mp.is_me = 0
            """,
            (player_id,),
        ).fetchone()

        parsed_incidents = []
        for inc in incidents:
            d = dict(inc)
            d["categories"] = json.loads(d["categories"] or "[]")
            parsed_incidents.append(d)

        # Calcular encuentros limpios posteriores al último reporte (para distinguir mal día vs. reincidente crónico)
        reported_match_ids = {int(inc["match_id"]) for inc in parsed_incidents if inc.get("match_id") is not None}
        match_history = conn.execute(
            """
            SELECT m.id AS match_id, m.game_id, m.started_at, m.phase_recorded, m.duration_sec,
                   mp.team, mp.champion, mp.kills, mp.deaths, mp.assists
            FROM match_players mp
            JOIN matches m ON m.id = mp.match_id
            WHERE mp.player_id = ? AND mp.is_me = 0
            ORDER BY m.id DESC
            """,
            (player_id,),
        ).fetchall()

        clean_after_last_report = 0
        last_clean_encounter: dict[str, Any] | None = None
        for mh in match_history:
            mid_val = int(mh["match_id"])
            if mid_val in reported_match_ids:
                break
            # No contar Remakes (< 4 min) como partida limpia
            dur_val = int(mh["duration_sec"] or 0)
            if mh["phase_recorded"] == "EndOfGame" and 0 < dur_val < 240:
                continue
            # Solo contar encuentros finalizados (o con KDA registrado) como partida limpia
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

        player_dict = dict(row)
        player_dict["previous_names"] = json.loads(player_dict["previous_names"] or "[]")
        player_dict["incident_count"] = len(parsed_incidents)
        player_dict["incidents"] = parsed_incidents
        player_dict["encounter_count"] = int(encounters["cnt"] or 0) if encounters else 0
        player_dict["ally_encounters"] = int(encounters["ally_cnt"] or 0) if encounters else 0
        player_dict["enemy_encounters"] = int(encounters["enemy_cnt"] or 0) if encounters else 0
        player_dict["clean_encounters_after_last_report"] = clean_after_last_report
        player_dict["last_clean_encounter"] = last_clean_encounter
        player_dict["is_reported"] = len(parsed_incidents) > 0 or player_dict["watch_status"] == "reported"
        player_dict["riot_sanctioned"] = bool(player_dict.get("riot_sanctioned", 0))
        player_dict["riot_sanction_reason"] = str(player_dict.get("riot_sanction_reason") or "")
        player_dict["riot_sanctioned_at"] = str(player_dict.get("riot_sanctioned_at") or "")
        player_dict["alert_muted"] = bool(player_dict.get("alert_muted", 0))
        return player_dict

    def set_player_alert_muted(self, player_id: int, muted: bool) -> dict[str, Any]:
        """Activa o desactiva el modo 'En observación / Alerta silenciada' conservando el historial."""
        with self._lock, self._connect() as conn:
            conn.execute(
                "UPDATE players SET alert_muted = ?, updated_at = ? WHERE id = ?",
                (int(bool(muted)), now_iso(), int(player_id)),
            )
            return self._get_player_enriched_conn(conn, int(player_id))

    def set_player_riot_sanction(
        self,
        player_id: int,
        sanctioned: bool,
        reason: str = "",
    ) -> dict[str, Any]:
        """Marca o desmarca si Riot ya sancionó a este jugador (y el motivo que indicó Riot)."""
        ts = now_iso()
        clean_reason = reason.strip() if sanctioned else ""
        sanctioned_at = ts if sanctioned else ""
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                UPDATE players
                SET riot_sanctioned = ?, riot_sanction_reason = ?, riot_sanctioned_at = ?, updated_at = ?
                WHERE id = ?
                """,
                (int(bool(sanctioned)), clean_reason, sanctioned_at, ts, int(player_id)),
            )
            return self._get_player_enriched_conn(conn, int(player_id))

    def get_player(self, player_id: int) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            return self._get_player_enriched_conn(conn, player_id)

    def list_reported_players(self, search: str = "") -> list[dict[str, Any]]:
        q = f"%{search.strip().lower()}%" if search.strip() else "%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT p.id
                FROM players p
                LEFT JOIN incidents i ON i.player_id = p.id
                WHERE (i.id IS NOT NULL OR p.watch_status IN ('reported', 'watch') OR p.riot_sanctioned = 1)
                  AND (
                      LOWER(p.riot_id) LIKE ?
                      OR LOWER(p.previous_names) LIKE ?
                      OR LOWER(p.notes) LIKE ?
                      OR LOWER(COALESCE(i.details, '')) LIKE ?
                      OR LOWER(COALESCE(i.champion, '')) LIKE ?
                  )
                ORDER BY p.updated_at DESC
                """,
                (q, q, q, q, q),
            ).fetchall()
            result = [self._get_player_enriched_conn(conn, r["id"]) for r in rows]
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
        """Busca jugadores de partidas pasadas que NO han sido reportados ni marcados todavía."""
        term = search.strip().lower()
        if not term:
            return []
        q = f"%{term}%"
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                """
                SELECT DISTINCT p.id
                FROM players p
                JOIN match_players mp ON mp.player_id = p.id AND mp.is_me = 0
                LEFT JOIN incidents i ON i.player_id = p.id
                WHERE i.id IS NULL
                  AND p.watch_status NOT IN ('reported', 'watch')
                  AND p.riot_sanctioned = 0
                  AND (
                      LOWER(p.riot_id) LIKE ?
                      OR LOWER(p.previous_names) LIKE ?
                      OR LOWER(p.summoner_name) LIKE ?
                  )
                ORDER BY p.updated_at DESC
                LIMIT ?
                """,
                (q, q, q, int(limit)),
            ).fetchall()

            results = []
            for r in rows:
                pid = int(r["id"])
                p_data = self._get_player_enriched_conn(conn, pid)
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

    def update_player_notes(self, player_id: int, notes: str, watch_status: str | None = None) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            if watch_status:
                conn.execute(
                    "UPDATE players SET notes = ?, watch_status = ?, updated_at = ? WHERE id = ?",
                    (notes.strip(), watch_status, now_iso(), player_id),
                )
            else:
                conn.execute(
                    "UPDATE players SET notes = ?, updated_at = ? WHERE id = ?",
                    (notes.strip(), now_iso(), player_id),
                )
            return self._get_player_enriched_conn(conn, player_id)

    # -------------------- MATCHES --------------------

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
    ) -> dict[str, Any]:
        """Guarda o actualiza una partida y todos sus participantes, devolviendo alertas de reincidentes."""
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
                existing_real = conn.execute(
                    "SELECT id FROM matches WHERE game_id = ?", (game_id,)
                ).fetchone()
                if not existing_real:
                    conn.execute(
                        "UPDATE matches SET game_id = ? WHERE game_id = ?",
                        (game_id, temp_game_id_to_upgrade),
                    )

            existing = conn.execute(
                "SELECT * FROM matches WHERE game_id = ?", (game_id,)
            ).fetchone()

            win_int = None if win is None else (1 if win else 0)
            ended_at = ts if phase_recorded == "EndOfGame" else (existing["ended_at"] if existing else None)
            ally_bans_json = json.dumps(ally_bans, ensure_ascii=False) if ally_bans else "[]"
            enemy_bans_json = json.dumps(enemy_bans, ensure_ascii=False) if enemy_bans else "[]"
            enemy_role_bans_json = json.dumps(enemy_role_bans, ensure_ascii=False) if enemy_role_bans else "{}"
            clean_rank = (my_rank or "").strip()

            if existing is None:
                cur = conn.execute(
                    """
                    INSERT INTO matches (
                        game_id, queue_name, game_mode, phase_recorded, started_at, ended_at,
                        duration_sec, my_riot_id, my_champion, win, loading_screenshot,
                        postgame_screenshot, is_demo, ally_bans, enemy_bans, enemy_role_bans, my_rank
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        game_id,
                        queue_name or "League of Legends",
                        game_mode or "CLASSIC",
                        phase_recorded,
                        ts,
                        ended_at,
                        duration_sec,
                        my_riot_id,
                        my_champion,
                        win_int,
                        loading_screenshot,
                        postgame_screenshot,
                        int(is_demo),
                        ally_bans_json,
                        enemy_bans_json,
                        enemy_role_bans_json,
                        clean_rank,
                    ),
                )
                match_id = int(cur.lastrowid)
            else:
                match_id = int(existing["id"])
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
                        my_rank = CASE WHEN ? != '' THEN ? ELSE my_rank END
                    WHERE id = ?
                    """,
                    (
                        queue_name or existing["queue_name"],
                        game_mode or existing["game_mode"],
                        phase_recorded,
                        ended_at,
                        duration_sec,
                        duration_sec,
                        my_riot_id,
                        my_riot_id,
                        my_champion,
                        my_champion,
                        win_int,
                        loading_screenshot,
                        loading_screenshot,
                        postgame_screenshot,
                        postgame_screenshot,
                        ally_bans_json,
                        ally_bans_json,
                        enemy_bans_json,
                        enemy_bans_json,
                        enemy_role_bans_json,
                        enemy_role_bans_json,
                        clean_rank,
                        clean_rank,
                        match_id,
                    ),
                )

        # Upsert de cada jugador fuera de transacción anidada (usa el mismo RLock)
        enriched_participants = []
        for p in players_payload:
            raw_rid = (p.get("riot_id") or p.get("summoner_name") or "").strip()
            if is_placeholder_riot_id(raw_rid) and not p.get("puuid"):
                continue
            p_record = self.upsert_player(
                riot_id=raw_rid,
                puuid=p.get("puuid"),
                summoner_name=p.get("summoner_name", ""),
                is_demo=is_demo,
            )
            with self._lock, self._connect() as conn:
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
                        match_id,
                        p_record["id"],
                        p.get("team", "ALLY"),
                        int(bool(p.get("is_me", False))),
                        p.get("champion", ""),
                        p.get("position", ""),
                        int(p.get("kills", 0)),
                        int(p.get("deaths", 0)),
                        int(p.get("assists", 0)),
                        int(p.get("cs", 0)),
                        int(p.get("gold", 0)),
                        int(p.get("damage_dealt", 0)),
                    ),
                )
            enriched_participants.append(p_record["id"])

        # En EndOfGame tenemos los 10 jugadores oficiales con PUUID: limpiar filas fantasma sin PUUID de esta partida
        if phase_recorded == "EndOfGame" and enriched_participants:
            placeholders = ",".join("?" for _ in enriched_participants)
            with self._lock, self._connect() as conn:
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

    def attach_match_screenshot(self, match_id: int, screenshot_path: str, kind: str = "loading") -> dict[str, Any]:
        col = "loading_screenshot" if kind == "loading" else "postgame_screenshot"
        with self._lock, self._connect() as conn:
            conn.execute(f"UPDATE matches SET {col} = ? WHERE id = ?", (screenshot_path, match_id))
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
            for mp in mp_rows:
                p_info = self._get_player_enriched_conn(conn, mp["player_id"])
                reported_in_this_match = any(
                    inc.get("match_id") == match_id for inc in p_info.get("incidents", [])
                )
                prior_incidents = [
                    inc for inc in p_info.get("incidents", []) if inc.get("match_id") != match_id
                ]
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
                    "riot_sanction_reason": p_info.get("riot_sanction_reason", ""),
                    "riot_sanctioned_at": p_info.get("riot_sanctioned_at", ""),
                    "alert_muted": p_info.get("alert_muted", False),
                    "clean_encounters_after_last_report": p_info.get("clean_encounters_after_last_report", 0),
                    "last_clean_encounter": p_info.get("last_clean_encounter"),
                }
                participants.append(merged)
                if not mp["is_me"] and len(prior_incidents) > 0:
                    if mp["team"] == "ALLY":
                        ally_alerts.append(merged)
                    else:
                        enemy_alerts.append(merged)

            match_dict["participants"] = participants
            match_dict["ally_alerts"] = ally_alerts
            match_dict["enemy_alerts"] = enemy_alerts
            return match_dict

    def list_matches(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT id FROM matches ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self.get_match(r["id"]) for r in rows]

    # -------------------- INCIDENTS / REPORTS --------------------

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
        """Registra un reporte contra un jugador y actualiza su estado a 'reported'."""
        if player_id:
            player = self.get_player(player_id)
            if not player:
                player = self.upsert_player(riot_id=riot_id, puuid=puuid, is_demo=is_demo)
        else:
            player = self.upsert_player(riot_id=riot_id, puuid=puuid, is_demo=is_demo)

        pid = int(player["id"])
        ts = now_iso()
        clean_cats = [c.strip() for c in categories if c and c.strip()] or ["Conducta antideportiva / Griefing"]

        with self._lock, self._connect() as conn:
            # Si ya reportó al mismo jugador en la misma partida, actualiza ese reporte en vez de duplicarlo
            existing_same_match = None
            if match_id is not None:
                existing_same_match = conn.execute(
                    "SELECT id FROM incidents WHERE player_id = ? AND match_id = ?",
                    (pid, match_id),
                ).fetchone()

            if existing_same_match:
                inc_id = int(existing_same_match["id"])
                conn.execute(
                    """
                    UPDATE incidents
                    SET categories = ?, severity = ?, minute_ref = ?, details = ?,
                        champion = CASE WHEN ? != '' THEN ? ELSE champion END,
                        kda_text = CASE WHEN ? != '' THEN ? ELSE kda_text END,
                        screenshot_path = CASE WHEN ? != '' THEN ? ELSE screenshot_path END
                    WHERE id = ?
                    """,
                    (
                        json.dumps(clean_cats, ensure_ascii=False),
                        int(severity),
                        minute_ref.strip(),
                        details.strip(),
                        champion,
                        champion,
                        kda_text,
                        kda_text,
                        screenshot_path,
                        screenshot_path,
                        inc_id,
                    ),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO incidents (
                        player_id, match_id, game_id, created_at, team, champion, kda_text,
                        categories, severity, minute_ref, details, screenshot_path, is_demo
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pid,
                        match_id,
                        str(game_id or ""),
                        ts,
                        team or "ALLY",
                        champion or "",
                        kda_text or "",
                        json.dumps(clean_cats, ensure_ascii=False),
                        int(severity),
                        minute_ref.strip(),
                        details.strip(),
                        screenshot_path or "",
                        int(is_demo),
                    ),
                )
                inc_id = int(cur.lastrowid)

            conn.execute(
                "UPDATE players SET watch_status = 'reported', updated_at = ? WHERE id = ?",
                (ts, pid),
            )

        updated_player = self.get_player(pid)
        return {"incident_id": inc_id, "player": updated_player}

    def delete_incident(self, incident_id: int) -> bool:
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT player_id FROM incidents WHERE id = ?", (incident_id,)).fetchone()
            if not row:
                return False
            pid = int(row["player_id"])
            conn.execute("DELETE FROM incidents WHERE id = ?", (incident_id,))
            rem = conn.execute("SELECT COUNT(*) AS c FROM incidents WHERE player_id = ?", (pid,)).fetchone()
            if rem and int(rem["c"]) == 0:
                conn.execute("UPDATE players SET watch_status = 'neutral' WHERE id = ?", (pid,))
            return True

    def create_backup(self, backups_dir: Path) -> Path:
        """Crea una copia de seguridad atómica de la base SQLite usando la API online backup()."""
        backups_dir = Path(backups_dir)
        backups_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest_path = backups_dir / f"bannoobs_backup_{stamp}.db"
        with self._lock, self._connect() as src:
            dst = sqlite3.connect(str(dest_path))
            try:
                src.backup(dst)
            finally:
                dst.close()
        return dest_path

    def get_dashboard_stats(self) -> dict[str, Any]:
        with self._lock, self._connect() as conn:
            total_reported = conn.execute(
                "SELECT COUNT(DISTINCT player_id) AS c FROM incidents"
            ).fetchone()["c"]
            total_incidents = conn.execute("SELECT COUNT(*) AS c FROM incidents").fetchone()["c"]
            repeat_offenders = conn.execute(
                "SELECT COUNT(*) AS c FROM (SELECT player_id FROM incidents GROUP BY player_id HAVING COUNT(*) >= 2)"
            ).fetchone()["c"]
            total_matches = conn.execute("SELECT COUNT(*) AS c FROM matches").fetchone()["c"]
        return {
            "reported_players": int(total_reported or 0),
            "total_incidents": int(total_incidents or 0),
            "repeat_offenders": int(repeat_offenders or 0),
            "tracked_matches": int(total_matches or 0),
        }

    def get_reason_stats(self) -> dict[str, Any]:
        """Calcula el desglose de motivos y niveles de gravedad de todos los incidentes guardados."""
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT categories, severity FROM incidents").fetchall()

        reason_counts: dict[str, int] = {}
        severity_counts: dict[int, int] = {1: 0, 2: 0, 3: 0}
        total_mentions = 0

        for r in rows:
            sev = int(r["severity"] or 2)
            severity_counts[sev] = severity_counts.get(sev, 0) + 1
            cats = json.loads(r["categories"] or "[]")
            for c in cats:
                name = str(c).strip()
                if not name:
                    continue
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
        """Analiza por día de la semana (0=Lun..6=Dom) y hora (0..23) cuándo ocurren más reportes."""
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
                FROM incidents i
                LEFT JOIN matches m ON m.id = i.match_id
                """
            ).fetchall()
            match_rows = conn.execute(
                """
                SELECT started_at, duration_sec, phase_recorded
                FROM matches
                """
            ).fetchall()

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

        grid = []
        for d in range(7):
            row_cells = []
            for h in range(24):
                inc_c = grid_inc[d][h]
                mat_c = grid_mat[d][h]
                rate = round(inc_c / mat_c, 2) if mat_c > 0 else (float(inc_c) if inc_c > 0 else 0.0)
                row_cells.append({"incidents": inc_c, "matches": mat_c, "rate": rate})
            grid.append(row_cells)

        by_day = []
        for d in range(7):
            inc_c, mat_c = day_inc[d], day_mat[d]
            rate = round(inc_c / mat_c, 2) if mat_c > 0 else (float(inc_c) if inc_c > 0 else 0.0)
            by_day.append(
                {
                    "day_idx": d,
                    "label": day_names[d],
                    "short": day_short[d],
                    "incidents": inc_c,
                    "matches": mat_c,
                    "rate": rate,
                }
            )

        by_hour = []
        for h in range(24):
            inc_c, mat_c = hour_inc[h], hour_mat[h]
            rate = round(inc_c / mat_c, 2) if mat_c > 0 else (float(inc_c) if inc_c > 0 else 0.0)
            by_hour.append({"hour": h, "incidents": inc_c, "matches": mat_c, "rate": rate})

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
        """Calcula enfrentamientos contra rivales de tu mismo rol (retroactivo) y bans más frecuentes."""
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
                    "champion": echamp,
                    "games": 0,
                    "wins": 0,
                    "losses": 0,
                    "my_k": 0,
                    "my_d": 0,
                    "my_a": 0,
                    "en_k": 0,
                    "en_d": 0,
                    "en_a": 0,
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
                # Ban exacto del rival de tu mismo rol (ej. lo que baneó el TOP enemigo)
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
