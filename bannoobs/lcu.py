"""Conector 100% local (127.0.0.1) para LCU API y Live Client Data API de League of Legends."""

from __future__ import annotations

import base64
import json
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psutil

from .champions import get_champion_name


@dataclass
class LCUCredentials:
    port: int
    token: str
    install_dir: str = ""


class LocalLoLConnector:
    """
    Lee únicamente endpoints locales en 127.0.0.1 expuestos por League of Legends:
    - LCU (`https://127.0.0.1:<port>`) para estado de partida, PUUIDs, equipos y pantalla EndOfGame.
    - Live Client Data API (`https://127.0.0.1:2999`) para pantalla de carga y KDA en vivo.
    """

    def __init__(self) -> None:
        self._ssl_ctx = ssl.create_default_context()
        self._ssl_ctx.check_hostname = False
        self._ssl_ctx.verify_mode = ssl.CERT_NONE
        self._creds: LCUCredentials | None = None
        self._dynamic_champions: dict[int, str] = {}
        self._current_summoner: dict[str, Any] | None = None
        self._puuid_name_cache: dict[str, str] = {}

    def discover_lcu(self) -> LCUCredentials | None:
        """Descubre el puerto y token del cliente local LeagueClientUx.exe sin abrir consolas."""
        for proc in psutil.process_iter(["name", "cmdline", "exe"]):
            try:
                name = (proc.info.get("name") or "").lower()
                if name != "leagueclientux.exe":
                    continue
                cmdline = proc.info.get("cmdline") or []
                port = None
                token = None
                install_dir = ""
                for arg in cmdline:
                    if arg.startswith("--app-port="):
                        port = int(arg.split("=", 1)[1])
                    elif arg.startswith("--remoting-auth-token="):
                        token = arg.split("=", 1)[1]
                    elif arg.startswith("--install-directory="):
                        install_dir = arg.split("=", 1)[1]

                if port and token:
                    self._creds = LCUCredentials(port=port, token=token, install_dir=install_dir)
                    return self._creds

                # Respaldo: leer archivo lockfile en la carpeta del cliente
                exe_path = proc.info.get("exe") or install_dir
                if exe_path:
                    lockfile = Path(exe_path).parent / "lockfile"
                    if lockfile.is_file():
                        parts = lockfile.read_text(encoding="utf-8", errors="ignore").strip().split(":")
                        if len(parts) >= 4:
                            self._creds = LCUCredentials(port=int(parts[2]), token=parts[3])
                            return self._creds
            except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError):
                continue

        self._creds = None
        self._current_summoner = None
        return None

    def _lcu_get(self, endpoint: str, timeout: float = 1.8) -> Any:
        creds = self._creds or self.discover_lcu()
        if not creds:
            return None
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        url = f"https://127.0.0.1:{creds.port}{endpoint}"
        auth_raw = f"riot:{creds.token}".encode("utf-8")
        auth_b64 = base64.b64encode(auth_raw).decode("ascii")
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Basic {auth_b64}",
                "Accept": "application/json",
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_ctx) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return json.loads(body) if body else None
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                self._creds = None
            return None
        except Exception:
            self._creds = None
            return None

    def fetch_champion_icon_bytes(self, champ_id: int) -> bytes | None:
        """Descarga localmente (127.0.0.1) el ícono cuadrado PNG oficial de un campeón desde el cliente LoL."""
        if champ_id <= 0:
            return None
        creds = self._creds or self.discover_lcu()
        if not creds:
            return None
        url = f"https://127.0.0.1:{creds.port}/lol-game-data/assets/v1/champion-icons/{champ_id}.png"
        auth_b64 = base64.b64encode(f"riot:{creds.token}".encode("utf-8")).decode("ascii")
        req = urllib.request.Request(url, headers={"Authorization": f"Basic {auth_b64}"}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=1.5, context=self._ssl_ctx) as resp:
                data = resp.read()
                return data if data and len(data) > 100 else None
        except Exception:
            return None

    def _live_get(self, endpoint: str, timeout: float = 1.2) -> Any:
        if not endpoint.startswith("/"):
            endpoint = "/" + endpoint
        url = f"https://127.0.0.1:2999{endpoint}"
        req = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=timeout, context=self._ssl_ctx) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return json.loads(body) if body else None
        except Exception:
            return None

    def ensure_champion_map(self) -> dict[int, str]:
        if self._dynamic_champions:
            return self._dynamic_champions
        data = self._lcu_get("/lol-game-data/assets/v1/champion-summary.json", timeout=2.0)
        if isinstance(data, list):
            for item in data:
                cid = item.get("id")
                cname = item.get("name")
                if isinstance(cid, int) and cid > 0 and cname:
                    self._dynamic_champions[cid] = str(cname)
        return self._dynamic_champions

    def get_current_summoner(self) -> dict[str, Any]:
        if self._current_summoner and self._current_summoner.get("puuid"):
            return self._current_summoner
        data = self._lcu_get("/lol-summoner/v1/current-summoner")
        if isinstance(data, dict):
            gname = data.get("gameName") or data.get("displayName") or ""
            tag = data.get("tagLine") or ""
            riot_id = f"{gname}#{tag}" if gname and tag else gname
            self._current_summoner = {
                "puuid": data.get("puuid") or "",
                "summoner_id": data.get("summonerId"),
                "riot_id": riot_id,
                "game_name": gname,
                "tag_line": tag,
            }
            return self._current_summoner
        return {}

    def get_phase(self) -> tuple[bool, str]:
        """Devuelve `(client_connected, phase)`. Si el cliente no está abierto, revisa Live API."""
        creds = self._creds or self.discover_lcu()
        if creds:
            phase = self._lcu_get("/lol-gameflow/v1/gameflow-phase")
            if isinstance(phase, str) and phase:
                return True, phase
            if self.discover_lcu():
                phase = self._lcu_get("/lol-gameflow/v1/gameflow-phase")
                if isinstance(phase, str) and phase:
                    return True, phase
        # Si cerraron el cliente durante partida, verificar si el juego sigue en 2999
        live_players = self._live_get("/liveclientdata/playerlist")
        if isinstance(live_players, list) and len(live_players) > 0:
            return True, "InProgress"
        return bool(self._creds), "Disconnected" if not self._creds else "None"

    @staticmethod
    def _compose_riot_id(obj: dict[str, Any]) -> str:
        raw_rid = str(obj.get("riotId") or "").strip()
        if raw_rid and "#" in raw_rid:
            left, right = raw_rid.split("#", 1)
            if left.strip():
                return f"{left.strip()}#{right.strip()}" if right.strip() else left.strip()
        gname = (
            obj.get("riotIdGameName")
            or obj.get("gameName")
            or ""
        ).strip()
        tag = (obj.get("riotIdTagLine") or obj.get("tagLine") or "").strip()
        if gname and tag:
            return f"{gname}#{tag}"
        if gname:
            return gname
        # Evitar modo streamer de Live Client API donde riotId='#' y summonerName es el nombre del campeón
        if raw_rid == "#":
            return ""
        fallback = (obj.get("summonerName") or obj.get("rawPlayerName") or "").strip()
        champ = str(obj.get("championName") or "").strip()
        if fallback and champ and fallback.lower() == champ.lower():
            return ""
        return fallback

    def _lookup_riot_id_by_puuid(self, puuid: str) -> str:
        """Resuelve un PUUID real a RiotID#TAG usando el caché local del cliente LCU."""
        if not puuid:
            return ""
        if puuid in self._puuid_name_cache:
            return self._puuid_name_cache[puuid]
        data = self._lcu_get(f"/lol-summoner/v2/summoners/puuid/{puuid}", timeout=1.2)
        if isinstance(data, dict):
            rid = self._compose_riot_id(data)
            if rid:
                self._puuid_name_cache[puuid] = rid
                return rid
        return ""

    def fetch_champ_select(self) -> dict[str, Any] | None:
        """
        Lee la fase de bloqueo y selección de campeones (`/lol-champ-select/v1/session`)
        mostrando ÚNICAMENTE los alias anónimos que usa Riot (o 'Tú'), roles y campeones elegidos.
        """
        self.ensure_champion_map()
        cs = self._lcu_get("/lol-champ-select/v1/session")
        if not isinstance(cs, dict):
            return None

        local_cell = cs.get("localPlayerCellId")
        timer = cs.get("timer") or {}
        phase_raw = str(timer.get("phase") or "PLANNING")
        phase_es = {
            "PLANNING": "Declaración de campeones",
            "BAN_PICK": "Fase de bloqueo y selección",
            "FINALIZATION": "Preparación final (runas y hechizos)",
            "GAME_STARTING": "Iniciando pantalla de carga...",
        }.get(phase_raw, "Selección de campeones")

        # Mapear acciones actuales para saber si un jugador está bloqueando o eligiendo y capturar bans
        hover_by_cell: dict[int, int] = {}
        my_team_cells = {int(m.get("cellId", -1)) for m in (cs.get("myTeam") or [])}
        ally_ban_ids: list[int] = []
        enemy_ban_ids: list[int] = []
        enemy_ban_by_cell: dict[int, int] = {}

        bans_obj = cs.get("bans") or {}
        for cid in bans_obj.get("myTeamBans") or []:
            if isinstance(cid, int) and cid > 0 and cid not in ally_ban_ids:
                ally_ban_ids.append(cid)
        for cid in bans_obj.get("theirTeamBans") or []:
            if isinstance(cid, int) and cid > 0 and cid not in enemy_ban_ids:
                enemy_ban_ids.append(cid)

        for group in cs.get("actions") or []:
            if not isinstance(group, list):
                continue
            for act in group:
                cid = int(act.get("championId") or 0)
                if cid <= 0:
                    continue
                act_type = act.get("type")
                actor_cell = int(act.get("actorCellId", -1))
                if act_type == "pick":
                    hover_by_cell[actor_cell] = cid
                elif act_type == "ban" and act.get("completed"):
                    if actor_cell in my_team_cells:
                        if cid not in ally_ban_ids:
                            ally_ban_ids.append(cid)
                    else:
                        enemy_ban_by_cell[actor_cell] = cid
                        if cid not in enemy_ban_ids:
                            enemy_ban_ids.append(cid)

        ally_bans = [get_champion_name(cid, self._dynamic_champions) for cid in ally_ban_ids]
        enemy_bans = [get_champion_name(cid, self._dynamic_champions) for cid in enemy_ban_ids]
        # Mapear campeón elegido por cada enemigo -> campeón que ese mismo enemigo baneó.
        # Prioridad 1: actorCellId desde actions; Respaldo: índice i en bans.theirTeamBans
        raw_their_bans = [
            int(cid) for cid in (bans_obj.get("theirTeamBans") or [])
            if isinstance(cid, int) and cid > 0
        ]
        enemy_pick_to_ban: dict[str, str] = {}
        for idx, member in enumerate(cs.get("theirTeam") or []):
            cell_id = int(member.get("cellId", -1))
            pick_cid = int(member.get("championId") or hover_by_cell.get(cell_id, 0) or 0)
            ban_cid = enemy_ban_by_cell.get(cell_id, 0)
            if ban_cid <= 0 and idx < len(raw_their_bans):
                ban_cid = raw_their_bans[idx]
            if pick_cid > 0 and ban_cid > 0:
                pick_name = get_champion_name(pick_cid, self._dynamic_champions)
                ban_name = get_champion_name(ban_cid, self._dynamic_champions)
                if pick_name and ban_name:
                    enemy_pick_to_ban[pick_name] = ban_name

        riot_alias_names = ["Gromp", "Krug", "Lobregón", "Picuchillo", "Escurridizo"]

        my_team = []
        for idx, member in enumerate(cs.get("myTeam") or []):
            cell_id = member.get("cellId")
            is_me = cell_id == local_cell
            cid = int(member.get("championId") or hover_by_cell.get(int(cell_id or -1), 0) or member.get("championPickIntent") or 0)
            champ = get_champion_name(cid, self._dynamic_champions) if cid > 0 else "Eligiendo..."
            pos = str(member.get("assignedPosition") or "").upper()
            vis = str(member.get("nameVisibilityType") or "")
            if is_me:
                me = self.get_current_summoner()
                display = me.get("riot_id") or "Tú"
            elif vis == "HIDDEN" or not member.get("summonerId"):
                display = f"Aliado {idx + 1} ({riot_alias_names[idx % len(riot_alias_names)]})"
            else:
                puuid = member.get("puuid") or ""
                display = self._lookup_riot_id_by_puuid(puuid) or f"Aliado {idx + 1}"

            my_team.append(
                {
                    "display_name": display,
                    "is_me": is_me,
                    "position": pos,
                    "champion": champ,
                    "locked": int(member.get("championId") or 0) > 0,
                }
            )

        their_team = []
        for idx, member in enumerate(cs.get("theirTeam") or []):
            cid = int(member.get("championId") or 0)
            champ = get_champion_name(cid, self._dynamic_champions) if cid > 0 else "Por elegir..."
            their_team.append(
                {
                    "display_name": f"Enemigo {idx + 1}",
                    "position": str(member.get("assignedPosition") or "").upper(),
                    "champion": champ,
                    "locked": cid > 0,
                }
            )

        return {
            "phase_detail": phase_es,
            "my_team": my_team,
            "their_team": their_team,
            "ally_bans": ally_bans,
            "enemy_bans": enemy_bans,
            "enemy_pick_to_ban": enemy_pick_to_ban,
        }

    def get_ranked_solo_label(self) -> str:
        """Lee localmente tu liga, división y PL actuales de Clasificatoria Solo/Dúo."""
        data = self._lcu_get("/lol-ranked/v1/current-ranked-stats", timeout=1.5)
        if not isinstance(data, dict):
            return ""
        qmap = data.get("queueMap") or {}
        solo = qmap.get("RANKED_SOLO_5x5") or {}
        tier_raw = str(solo.get("tier") or "").upper()
        if not tier_raw or tier_raw == "NONE":
            return ""
        tier_es = {
            "IRON": "Hierro",
            "BRONZE": "Bronce",
            "SILVER": "Plata",
            "GOLD": "Oro",
            "PLATINUM": "Platino",
            "EMERALD": "Esmeralda",
            "DIAMOND": "Diamante",
            "MASTER": "Maestro",
            "GRANDMASTER": "Gran Maestro",
            "CHALLENGER": "Retador",
        }.get(tier_raw, tier_raw.title())
        div = str(solo.get("division") or "").upper()
        lp = int(solo.get("leaguePoints") or 0)
        if tier_raw in ("MASTER", "GRANDMASTER", "CHALLENGER") or not div or div == "NA":
            return f"{tier_es} · {lp} LP"
        return f"{tier_es} {div} · {lp} LP"

    def get_region_code(self) -> str:
        """Detecta localmente en qué servidor de LoL iniciaste sesión (NA1, LA1, LA2, EUW1, etc.)."""
        data = self._lcu_get("/riotclient/region-locale", timeout=1.5)
        raw = ""
        if isinstance(data, dict):
            raw = str(data.get("region") or "").strip().upper()
        if not raw:
            return ""
        normalize_map = {
            "NA": "NA1",
            "NA1": "NA1",
            "LAN": "LA1",
            "LA1": "LA1",
            "LAS": "LA2",
            "LA2": "LA2",
            "EUW": "EUW1",
            "EUW1": "EUW1",
            "EUNE": "EUN1",
            "EUN1": "EUN1",
            "BR": "BR1",
            "BR1": "BR1",
            "OCE": "OC1",
            "OC1": "OC1",
            "JP": "JP1",
            "JP1": "JP1",
            "KR": "KR",
            "TR": "TR1",
            "TR1": "TR1",
            "RU": "RU",
        }
        return normalize_map.get(raw, raw)

    def fetch_active_match(self) -> dict[str, Any] | None:
        """
        Obtiene los 10 jugadores de una partida activa (pantalla de carga o en juego)
        combinando LCU `/lol-gameflow/v1/session` (PUUIDs + gameId) y Live Client API (`:2999`).
        Si todavía no están disponibles los Riot IDs reales (primeros segundos de carga),
        devuelve None en lugar de contaminar la base con placeholders 'Jugador'.
        """
        self.ensure_champion_map()
        me = self.get_current_summoner()
        my_puuid = me.get("puuid", "")
        my_riot_id = me.get("riot_id", "")
        my_riot_norm = my_riot_id.strip().lower()

        session = self._lcu_get("/lol-gameflow/v1/session")
        live_all = self._live_get("/liveclientdata/allgamedata")
        live_players = (
            live_all.get("allPlayers")
            if isinstance(live_all, dict) and isinstance(live_all.get("allPlayers"), list)
            else self._live_get("/liveclientdata/playerlist")
        )
        active_live = live_all.get("activePlayer") if isinstance(live_all, dict) else None
        game_data_live = live_all.get("gameData") if isinstance(live_all, dict) else None

        if not isinstance(session, dict) and not isinstance(live_players, list):
            return None

        game_id = ""
        queue_name = "Partida de LoL"
        game_mode = "CLASSIC"
        duration_sec = 0

        if isinstance(game_data_live, dict):
            duration_sec = int(float(game_data_live.get("gameTime") or 0))
            game_mode = str(game_data_live.get("gameMode") or game_mode)

        # Indexar datos en vivo (:2999) por RiotID, nombre y (solo si es único en el equipo) por (equipo, campeón)
        live_by_name: dict[str, dict[str, Any]] = {}
        live_by_team_champ: dict[tuple[str, str], dict[str, Any] | None] = {}
        my_live_team = None
        active_riot_id = ""
        if isinstance(active_live, dict):
            active_riot_id = self._compose_riot_id(active_live).lower()

        if isinstance(live_players, list):
            for lp in live_players:
                rid = self._compose_riot_id(lp)
                key = rid.lower()
                if key:
                    live_by_name[key] = lp
                gname_only = (lp.get("riotIdGameName") or lp.get("summonerName") or "").strip().lower()
                if gname_only and gname_only not in live_by_name:
                    live_by_name[gname_only] = lp
                if (active_riot_id and key == active_riot_id) or (my_riot_norm and key == my_riot_norm):
                    my_live_team = lp.get("team")

            if my_live_team:
                for lp in live_players:
                    rel_team = "ALLY" if lp.get("team") == my_live_team else "ENEMY"
                    cname_key = str(lp.get("championName") or "").strip().lower()
                    if cname_key:
                        tc_key = (rel_team, cname_key)
                        # Si hay dos jugadores con el mismo campeón en el equipo (ej. Neeko disfrazada de aliado),
                        # marcarlo como ambiguo (None) para JAMÁS asignar la identidad de Neeko a su compañero.
                        if tc_key in live_by_team_champ:
                            live_by_team_champ[tc_key] = None
                        else:
                            live_by_team_champ[tc_key] = lp

        participants: list[dict[str, Any]] = []

        if isinstance(session, dict) and isinstance(session.get("gameData"), dict):
            gd = session["gameData"]
            raw_gid = gd.get("gameId")
            if raw_gid:
                game_id = str(raw_gid)
            q_info = gd.get("queue") or {}
            queue_name = str(q_info.get("description") or q_info.get("name") or queue_name)
            game_mode = str(gd.get("gameMode") or q_info.get("gameMode") or game_mode)

            champ_selections: dict[Any, int] = {}
            for sel in gd.get("playerChampionSelections") or []:
                if sel.get("puuid"):
                    champ_selections[sel["puuid"]] = int(sel.get("championId") or 0)
                if sel.get("summonerInternalName"):
                    champ_selections[sel["summonerInternalName"]] = int(sel.get("championId") or 0)

            team_one = gd.get("teamOne") or []
            team_two = gd.get("teamTwo") or []

            in_team_one = any(
                (my_puuid and p.get("puuid") == my_puuid)
                or (my_riot_norm and self._compose_riot_id(p).lower() == my_riot_norm)
                for p in team_one
            )
            in_team_two = any(
                (my_puuid and p.get("puuid") == my_puuid)
                or (my_riot_norm and self._compose_riot_id(p).lower() == my_riot_norm)
                for p in team_two
            )

            def _parse_session_team(raw_team: list[dict[str, Any]], team_label: str) -> None:
                # Si Neeko está en este equipo, nunca inferir identidades por (equipo, campeón) durante partida
                team_has_neeko = any(
                    get_champion_name(
                        int(m.get("championId") or champ_selections.get(m.get("puuid") or "") or 0),
                        self._dynamic_champions,
                    ).lower() == "neeko"
                    for m in raw_team
                )
                claimed_rids_in_team: set[str] = set()

                for p in raw_team:
                    puuid = (p.get("puuid") or "").strip()
                    cid = int(p.get("championId") or champ_selections.get(puuid) or 0)
                    champ_name = get_champion_name(cid, self._dynamic_champions)

                    rid = self._compose_riot_id(p)
                    is_me = bool(
                        (my_puuid and puuid == my_puuid)
                        or (my_riot_norm and rid.lower() == my_riot_norm)
                        or (active_riot_id and rid.lower() == active_riot_id)
                    )
                    if is_me and my_riot_id and (not rid or "#" not in rid):
                        rid = my_riot_id

                    # 1. Prioridad máxima para identidad: resolver por PUUID en LCU (100% inmune a disfraces de Neeko)
                    if (not rid or "#" not in rid) and puuid:
                        resolved = self._lookup_riot_id_by_puuid(puuid)
                        if resolved:
                            rid = resolved

                    # 2. Cruzar con Live Client API (:2999) primero por nombre exacto
                    lp = None
                    matched_by_name = False
                    if rid:
                        lp = live_by_name.get(rid.lower())
                        if lp:
                            matched_by_name = True
                    if not lp:
                        sname_k = (p.get("gameName") or p.get("summonerName") or "").strip().lower()
                        if sname_k:
                            lp = live_by_name.get(sname_k)
                            if lp:
                                matched_by_name = True
                    # Fallback seguro por (equipo, campeón) si es único en el equipo (y sin Neeko disfrazada)
                    if not lp and not team_has_neeko and champ_name and champ_name != "Desconocido":
                        lp = live_by_team_champ.get((team_label, champ_name.strip().lower()))

                    kills = deaths = assists = cs = 0
                    pos = str(p.get("selectedPosition") or p.get("teamPosition") or "")
                    if lp:
                        lp_rid = self._compose_riot_id(lp)
                        # Usar el Riot ID de Live API si coincidió por nombre, o si LCU aún no tenía caché de ese PUUID
                        # (siempre que no esté Neeko en ese equipo ni ya esté asignado a otro jugador).
                        if lp_rid and (not rid or "#" not in rid):
                            if matched_by_name or (not team_has_neeko and lp_rid.lower() not in claimed_rids_in_team):
                                rid = lp_rid
                        if lp.get("championName") and matched_by_name and champ_name in ("", "Desconocido", "Sin campeón"):
                            champ_name = str(lp["championName"])
                        pos = str(lp.get("position") or pos)
                        scores = lp.get("scores") or {}
                        kills = int(scores.get("kills") or 0)
                        deaths = int(scores.get("deaths") or 0)
                        assists = int(scores.get("assists") or 0)
                        cs = int(scores.get("creepScore") or 0)

                    # Nunca emitir un jugador sin Riot ID real (evita filas 'Jugador')
                    if not rid:
                        continue

                    claimed_rids_in_team.add(rid.lower())
                    if not is_me and my_riot_norm and rid.lower() == my_riot_norm:
                        is_me = True

                    participants.append(
                        {
                            "puuid": puuid or None,
                            "riot_id": rid,
                            "summoner_name": p.get("summonerName") or "",
                            "team": team_label,
                            "is_me": is_me,
                            "champion": champ_name,
                            "position": pos if pos != "NONE" else "",
                            "kills": kills,
                            "deaths": deaths,
                            "assists": assists,
                            "cs": cs,
                            "gold": 0,
                            "damage_dealt": 0,
                        }
                    )

            if in_team_two and not in_team_one:
                _parse_session_team(team_two, "ALLY")
                _parse_session_team(team_one, "ENEMY")
            else:
                _parse_session_team(team_one, "ALLY")
                _parse_session_team(team_two, "ENEMY")

            # Completar cualquier jugador que Live Client API (:2999) sí tenga pero LCU session no resolvió aún
            if isinstance(live_players, list) and my_live_team:
                present_rids = {p["riot_id"].strip().lower() for p in participants}
                for lp in live_players:
                    lp_rid = self._compose_riot_id(lp)
                    if not lp_rid or lp_rid.lower() in present_rids:
                        continue
                    scores = lp.get("scores") or {}
                    rel_team = "ALLY" if lp.get("team") == my_live_team else "ENEMY"
                    is_me = bool(
                        (active_riot_id and lp_rid.lower() == active_riot_id)
                        or (my_riot_norm and lp_rid.lower() == my_riot_norm)
                    )
                    participants.append(
                        {
                            "puuid": my_puuid if (is_me and my_puuid) else None,
                            "riot_id": lp_rid,
                            "summoner_name": lp.get("summonerName") or "",
                            "team": rel_team,
                            "is_me": is_me,
                            "champion": str(lp.get("championName") or "Desconocido"),
                            "position": str(lp.get("position") or "").replace("NONE", ""),
                            "kills": int(scores.get("kills") or 0),
                            "deaths": int(scores.get("deaths") or 0),
                            "assists": int(scores.get("assists") or 0),
                            "cs": int(scores.get("creepScore") or 0),
                            "gold": 0,
                            "damage_dealt": 0,
                        }
                    )
                    present_rids.add(lp_rid.lower())

        # Si session no logró resolver todos los jugadores pero Live Client API (:2999) sí los tiene completos:
        if (len(participants) < 2) and isinstance(live_players, list) and len(live_players) > 0:
            participants = []
            ally_team_code = my_live_team or live_players[0].get("team", "ORDER")
            for lp in live_players:
                rid = self._compose_riot_id(lp)
                if not rid:
                    continue
                scores = lp.get("scores") or {}
                is_me = bool(
                    (active_riot_id and rid.lower() == active_riot_id)
                    or (my_riot_norm and rid.lower() == my_riot_norm)
                )
                participants.append(
                    {
                        "puuid": my_puuid if (is_me and my_puuid) else None,
                        "riot_id": rid,
                        "summoner_name": lp.get("summonerName") or "",
                        "team": "ALLY" if lp.get("team") == ally_team_code else "ENEMY",
                        "is_me": is_me,
                        "champion": str(lp.get("championName") or "Desconocido"),
                        "position": str(lp.get("position") or "").replace("NONE", ""),
                        "kills": int(scores.get("kills") or 0),
                        "deaths": int(scores.get("deaths") or 0),
                        "assists": int(scores.get("assists") or 0),
                        "cs": int(scores.get("creepScore") or 0),
                        "gold": 0,
                        "damage_dealt": 0,
                    }
                )

        if not participants:
            return None

        return {
            "game_id": game_id,
            "queue_name": queue_name,
            "game_mode": game_mode,
            "duration_sec": duration_sec,
            "win": None,
            "players": participants,
        }

    def fetch_eog_stats(self) -> dict[str, Any] | None:
        """Extrae el bloque completo post-partida desde `/lol-end-of-game/v1/eog-stats-block`."""
        self.ensure_champion_map()
        eog = self._lcu_get("/lol-end-of-game/v1/eog-stats-block")
        if not isinstance(eog, dict):
            return None

        me = self.get_current_summoner()
        my_puuid = me.get("puuid", "")
        my_riot_norm = (me.get("riot_id") or "").strip().lower()
        local_player = eog.get("localPlayer") or {}
        if not my_puuid and local_player.get("puuid"):
            my_puuid = str(local_player["puuid"])

        raw_gid = eog.get("gameId")
        game_id = str(raw_gid) if raw_gid else ""
        duration_sec = int(eog.get("gameLength") or 0)
        queue_name = str(eog.get("queueType") or eog.get("gameMode") or "Partida Finalizada")
        game_mode = str(eog.get("gameMode") or "CLASSIC")

        teams = eog.get("teams") or []
        participants: list[dict[str, Any]] = []
        my_win: bool | None = None

        for t in teams:
            t_players = t.get("players") or []
            is_player_team = bool(t.get("isPlayerTeam"))
            if not is_player_team and my_puuid:
                is_player_team = any(p.get("puuid") == my_puuid for p in t_players)

            if is_player_team and "isWinningTeam" in t:
                my_win = bool(t.get("isWinningTeam"))

            team_label = "ALLY" if is_player_team else "ENEMY"
            for p in t_players:
                puuid = p.get("puuid") or ""
                rid = self._compose_riot_id(p)
                cid = p.get("championId")
                champ_name = p.get("championName") or get_champion_name(cid, self._dynamic_champions)
                stats = p.get("stats") or {}
                kills = int(stats.get("CHAMPIONS_KILLED", stats.get("kills", 0)) or 0)
                deaths = int(stats.get("NUM_DEATHS", stats.get("deaths", 0)) or 0)
                assists = int(stats.get("ASSISTS", stats.get("assists", 0)) or 0)
                cs = int(stats.get("MINIONS_KILLED", 0) or 0) + int(
                    stats.get("NEUTRAL_MINIONS_KILLED", 0) or 0
                )
                gold = int(stats.get("GOLD_EARNED", 0) or 0)
                dmg = int(stats.get("TOTAL_DAMAGE_DEALT_TO_CHAMPIONS", 0) or 0)

                is_me = bool(
                    p.get("isLocalPlayer")
                    or (my_puuid and puuid == my_puuid)
                    or (my_riot_norm and rid.lower() == my_riot_norm)
                )
                participants.append(
                    {
                        "puuid": puuid or None,
                        "riot_id": rid,
                        "summoner_name": p.get("summonerName") or "",
                        "team": team_label,
                        "is_me": is_me,
                        "champion": str(champ_name),
                        "position": str(p.get("selectedPosition") or p.get("detectedTeamPosition") or "").replace("NONE", ""),
                        "kills": kills,
                        "deaths": deaths,
                        "assists": assists,
                        "cs": cs,
                        "gold": gold,
                        "damage_dealt": dmg,
                    }
                )

        if not participants:
            return None

        return {
            "game_id": game_id,
            "queue_name": queue_name,
            "game_mode": game_mode,
            "duration_sec": duration_sec,
            "win": my_win,
            "players": participants,
        }
