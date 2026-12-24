"""Motor central en segundo plano y puente API para la ventana nativa de escritorio."""

from __future__ import annotations

import base64
from datetime import datetime
import json
import os
import shutil
import subprocess
import threading
import time
import webbrowser
from pathlib import Path
from typing import Any

from . import __version__
from .alerts import (
    flash_window_by_title,
    play_repeat_offender_alert,
)
from .autostart import is_auto_launch_enabled, set_auto_launch_with_lol
from .champions import get_champion_id_by_name
from .db import BanNoobsDB, parse_rank_to_total_lp
from .firebase_sync import FirebaseSyncClient
from .lcu import LocalLoLConnector
from .updater import check_for_updates, download_and_schedule_replace

WINDOW_TITLE = "BanNoobs — Detector Local de Reincidentes LoL"
RIOT_SUPPORT_TICKET_URL = "https://support-leagueoflegends.riotgames.com/hc/es-419/requests/new"

REGION_LABELS: dict[str, str] = {
    "NA1": "NA (NA1)",
    "LA1": "LAN (LA1)",
    "LA2": "LAS (LA2)",
    "EUW1": "EUW (EUW1)",
    "EUN1": "EUNE (EUN1)",
    "BR1": "BR (BR1)",
    "OC1": "OCE (OC1)",
    "JP1": "JP (JP1)",
    "KR": "KR",
}

PHASE_LABELS: dict[str, str] = {
    "Disconnected": "Cliente LoL cerrado — Esperando",
    "None": "Cliente LoL conectado — En menú",
    "Lobby": "En sala (Lobby)",
    "Matchmaking": "Buscando partida...",
    "CheckedIntoTournament": "En torneo (Clash)",
    "ReadyCheck": "¡Partida encontrada!",
    "ChampSelect": "Selección de Campeones (Apodos ocultos — esperando pantalla de carga)",
    "GameStart": "Iniciando pantalla de carga...",
    "InProgress": "En Pantalla de Carga / Partida Activa",
    "Reconnect": "Reconectando a partida...",
    "WaitingForStats": "Partida terminada — Cargando estadísticas...",
    "PreEndOfGame": "Fin de partida (Honor)...",
    "EndOfGame": "Fin de Partida — Lista para reportar",
}


class AppEngine:
    """Coordina el monitoreo local de LoL y las alertas de reincidentes."""

    def __init__(self, base_dir: Path, default_region: str = "NA1") -> None:
        self.base_dir = Path(base_dir)
        self.data_dir = self.base_dir / "data"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._local_ext = self._load_local_extension()
        self._migrate_root_dbs_to_default_region(default_region)

        self._lock = threading.RLock()
        self._dbs: dict[str, BanNoobsDB] = {}
        self.active_region: str = default_region
        self.db: BanNoobsDB = self._get_or_open_db(default_region)
        self.firebase = FirebaseSyncClient(self.data_dir)
        self.lcu = LocalLoLConnector()

        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None

        self.client_connected: bool = False
        self.current_phase: str = "Disconnected"
        self.my_rank: str = ""
        self._last_rank_check: float = 0.0
        self._last_region_check: float = 0.0
        self._last_feedback_check: float = 0.0
        self._last_cloud_pull_ts: float = 0.0
        self._cloud_pull_in_flight: bool = False
        self._seen_feedback_ids: set[str] = set()
        self._auto_sanction_seq: int = 0
        self._auto_sanction_notice: dict[str, Any] | None = None
        self._match_start_lp: int | None = None
        self._pending_ally_bans: list[str] = []
        self._pending_enemy_bans: list[str] = []
        self._pending_enemy_pick_to_ban: dict[str, str] = {}
        self.current_match_id: int | None = None
        self.live_match_id: int | None = None
        self.manual_match_view: bool = False
        self.champ_select_data: dict[str, Any] | None = None
        self.loading_waiting: bool = False
        self._active_temp_game_id: str | None = None
        self._alerted_match_ids: set[int] = set()
        self._pending_alert_banner: dict[str, Any] | None = None
        self.update_info: dict[str, Any] = {"available": False, "current": __version__, "latest": __version__}

    def _migrate_root_dbs_to_default_region(self, default_region: str) -> None:
        """Mueve `data/reports.db` y `data/user.db` previos hacia `data/NA1/` para separarlos por servidor."""
        target_dir = self.data_dir / default_region
        root_reports = self.data_dir / "reports.db"
        root_user = self.data_dir / "user.db"
        root_legacy = self.data_dir / "bannoobs.db"

        if (root_reports.is_file() or root_user.is_file() or root_legacy.is_file()) and not (target_dir / "reports.db").exists():
            target_dir.mkdir(parents=True, exist_ok=True)
            for fname in ("reports.db", "reports.db-wal", "reports.db-shm", "user.db", "user.db-wal", "user.db-shm", "bannoobs.db"):
                src = self.data_dir / fname
                if src.is_file():
                    try:
                        shutil.move(str(src), str(target_dir / fname))
                    except Exception:
                        pass

    def _get_or_open_db(self, region: str) -> BanNoobsDB:
        reg = (region or "NA1").strip().upper()
        if reg not in self._dbs:
            reg_dir = self.data_dir / reg
            db = BanNoobsDB(reg_dir)
            db.sanitize_placeholder_corruption()
            self._dbs[reg] = db
        return self._dbs[reg]

    def switch_region(self, region: str) -> dict[str, Any]:
        """Cambia la base activa (`reports.db` + `user.db`) al servidor especificado."""
        reg = (region or "NA1").strip().upper()
        with self._lock:
            if reg != self.active_region:
                self.active_region = reg
                self.db = self._get_or_open_db(reg)
                self.current_match_id = None
                self.live_match_id = None
                self.manual_match_view = False
                self._pending_alert_banner = None
                self._alerted_match_ids.clear()
                self._match_start_lp = None
                self._last_rank_check = 0.0
                if not self.client_connected:
                    self.my_rank = ""
        self._trigger_async_cloud_pull(min_interval_sec=0.0)
        return self.get_live_state()

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(target=self._poll_loop, name="BanNoobsMonitor", daemon=True)
        self._thread.start()
        threading.Thread(target=self._background_update_check, name="BanNoobsUpdater", daemon=True).start()
        self._trigger_async_cloud_pull(min_interval_sec=0.0)

    def _trigger_async_cloud_pull(self, min_interval_sec: float = 0.0) -> None:
        if not self.firebase.is_signed_in():
            return
        now = time.time()
        with self._lock:
            if self._cloud_pull_in_flight:
                return
            if min_interval_sec > 0 and (now - self._last_cloud_pull_ts) < min_interval_sec:
                return
            self._cloud_pull_in_flight = True
            self._last_cloud_pull_ts = now
            reg = self.active_region
            db = self.db

        def _worker() -> None:
            try:
                self.firebase.pull_region_to_local(reg, db)
            finally:
                with self._lock:
                    self._cloud_pull_in_flight = False

        threading.Thread(target=_worker, name=f"BanNoobsCloudPull-{reg}", daemon=True).start()

    def _trigger_async_cloud_push_player(self, player: dict[str, Any] | None) -> None:
        if not player or not self.firebase.is_signed_in():
            return
        reg = self.active_region
        snap = dict(player)
        threading.Thread(
            target=lambda: self.firebase.push_player(reg, snap),
            name=f"BanNoobsCloudPush-{reg}",
            daemon=True,
        ).start()

    def _background_update_check(self) -> None:
        info = check_for_updates(__version__)
        with self._lock:
            self.update_info = info

    def stop(self) -> None:
        self._stop_event.set()

    def _compute_poll_interval(self) -> float:
        """Intervalo adaptativo para minimizar CPU mientras juegas o con el cliente cerrado."""
        with self._lock:
            phase = self.current_phase
            loading_wait = self.loading_waiting
        if phase == "Disconnected":
            return 6.0
        if phase in ("ChampSelect", "ReadyCheck", "GameStart", "WaitingForStats", "PreEndOfGame"):
            return 1.8
        if phase in ("InProgress", "Reconnect"):
            return 1.8 if loading_wait else 8.0
        if phase == "EndOfGame":
            return 4.0
        return 3.5

    def _poll_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self._poll_once()
            except Exception:
                pass
            self._stop_event.wait(self._compute_poll_interval())

    def _poll_once(self) -> None:
        connected, phase = self.lcu.get_phase()
        with self._lock:
            prev_phase = self.current_phase
            self.client_connected = connected
            self.current_phase = phase
            if phase != prev_phase and phase in ("ChampSelect", "GameStart", "InProgress", "EndOfGame"):
                self.manual_match_view = False

        if connected and (time.time() - self._last_region_check > 15.0):
            detected_reg = self.lcu.get_region_code()
            self._last_region_check = time.time()
            if detected_reg and detected_reg != self.active_region:
                self.switch_region(detected_reg)

        if connected and (time.time() - self._last_rank_check > 60.0 or not self.my_rank):
            rank_label = self.lcu.get_ranked_solo_label()
            self._last_rank_check = time.time()
            if rank_label:
                with self._lock:
                    self.my_rank = rank_label

        fb_interval = 2.5 if phase in ("None", "Lobby", "EndOfGame", "PreEndOfGame", "WaitingForStats") else 10.0
        if connected and (time.time() - self._last_feedback_check > fb_interval):
            self._last_feedback_check = time.time()
            self._check_riot_feedback()

        # Sincronización automática en segundo plano con Firebase:
        # - Al entrar en Selección de Campeones (máx. cada 2 min) para tener reportes frescos antes de la pantalla de carga
        # - Periódicamente cada 10 min mientras estás en menú/lobby
        if self.firebase.is_signed_in():
            if phase == "ChampSelect" and prev_phase != "ChampSelect":
                self._trigger_async_cloud_pull(min_interval_sec=120.0)
            elif phase in ("None", "Lobby", "Matchmaking", "EndOfGame"):
                self._trigger_async_cloud_pull(min_interval_sec=600.0)

        if phase == "ChampSelect":
            cs_data = self.lcu.fetch_champ_select()
            with self._lock:
                self.champ_select_data = cs_data
                if self.my_rank:
                    self._match_start_lp = parse_rank_to_total_lp(self.my_rank)
                if cs_data:
                    if cs_data.get("ally_bans"):
                        self._pending_ally_bans = list(cs_data["ally_bans"])
                    if cs_data.get("enemy_bans"):
                        self._pending_enemy_bans = list(cs_data["enemy_bans"])
                    if cs_data.get("enemy_pick_to_ban"):
                        self._pending_enemy_pick_to_ban.update(cs_data["enemy_pick_to_ban"])
                self.loading_waiting = False
                self._active_temp_game_id = None
            return

        with self._lock:
            self.champ_select_data = None

        if phase in ("GameStart", "InProgress", "Reconnect"):
            payload = self.lcu.fetch_active_match()
            if payload and payload.get("players"):
                gid = payload.get("game_id") or ""
                if not gid:
                    if not self._active_temp_game_id:
                        self._active_temp_game_id = f"live-{int(time.time())}"
                    gid = self._active_temp_game_id

                enemy_role_bans = self._resolve_enemy_role_bans(payload["players"])
                if self._match_start_lp is None and self.my_rank:
                    self._match_start_lp = parse_rank_to_total_lp(self.my_rank)
                match = self.db.save_or_update_match(
                    game_id=gid,
                    players_payload=payload["players"],
                    queue_name=payload.get("queue_name", "Partida de LoL"),
                    game_mode=payload.get("game_mode", "CLASSIC"),
                    phase_recorded="InProgress",
                    duration_sec=payload.get("duration_sec", 0),
                    temp_game_id_to_upgrade=self._active_temp_game_id if gid != self._active_temp_game_id else None,
                    ally_bans=self._pending_ally_bans or None,
                    enemy_bans=self._pending_enemy_bans or None,
                    enemy_role_bans=enemy_role_bans or None,
                    my_rank=self.my_rank,
                    lp_before=self._match_start_lp,
                )
                if gid != self._active_temp_game_id:
                    self._active_temp_game_id = None

                mid = int(match["id"])
                with self._lock:
                    self.live_match_id = mid
                    if not self.manual_match_view:
                        self.current_match_id = mid
                    self.loading_waiting = False

                self._evaluate_alerts(match)
            else:
                with self._lock:
                    self.loading_waiting = True

        elif phase in ("WaitingForStats", "PreEndOfGame", "EndOfGame"):
            with self._lock:
                self.loading_waiting = False
            eog = self.lcu.fetch_eog_stats()
            if eog and eog.get("players"):
                gid = eog.get("game_id") or self._active_temp_game_id or f"eog-{int(time.time())}"
                fresh_rank = self.lcu.get_ranked_solo_label() or self.my_rank
                if fresh_rank:
                    with self._lock:
                        self.my_rank = fresh_rank
                after_lp = parse_rank_to_total_lp(fresh_rank)
                delta_lp = None
                if self._match_start_lp is not None and after_lp is not None:
                    diff = after_lp - self._match_start_lp
                    if -65 <= diff <= 65 and diff != 0:
                        delta_lp = diff

                enemy_role_bans = self._resolve_enemy_role_bans(eog["players"])
                match = self.db.save_or_update_match(
                    game_id=gid,
                    players_payload=eog["players"],
                    queue_name=eog.get("queue_name", "Partida Finalizada"),
                    game_mode=eog.get("game_mode", "CLASSIC"),
                    phase_recorded="EndOfGame",
                    duration_sec=eog.get("duration_sec", 0),
                    win=eog.get("win"),
                    temp_game_id_to_upgrade=self._active_temp_game_id,
                    ally_bans=self._pending_ally_bans or None,
                    enemy_bans=self._pending_enemy_bans or None,
                    enemy_role_bans=enemy_role_bans or None,
                    my_rank=fresh_rank,
                    lp_before=self._match_start_lp,
                    lp_after=after_lp,
                    lp_delta=delta_lp,
                )
                mid = int(match["id"])
                # Si Riot aún no actualizó el LP en el primer segundo de EndOfGame, reintentar tras 3.5s
                if delta_lp is None and self._match_start_lp is not None:
                    def _delayed_lp_refresh(target_mid: int) -> None:
                        time.sleep(3.5)
                        try:
                            rk = self.lcu.get_ranked_solo_label()
                            if rk:
                                with self._lock:
                                    self.my_rank = rk
                                self.db.update_match_lp_after(target_mid, rk)
                        except Exception:
                            pass
                    threading.Thread(target=_delayed_lp_refresh, args=(mid,), daemon=True).start()

                self._active_temp_game_id = None
                self._match_start_lp = None
                self._pending_ally_bans = []
                self._pending_enemy_bans = []
                self._pending_enemy_pick_to_ban = {}
                self._last_rank_check = 0.0  # Refrescar LP tras terminar partida
                mid = int(match["id"])
                with self._lock:
                    self.live_match_id = mid
                    if not self.manual_match_view:
                        self.current_match_id = mid
        elif phase in ("Lobby", "Matchmaking", "ReadyCheck", "None"):
            with self._lock:
                self.loading_waiting = False
            self._active_temp_game_id = None

    def _resolve_enemy_role_bans(self, players_payload: list[dict[str, Any]]) -> dict[str, str]:
        """Cruza `{campeón_elegido -> campeón_baneado}` de ChampSelect con el rol real de cada enemigo."""
        if not self._pending_enemy_pick_to_ban:
            return {}
        pick_map_lower = {k.strip().lower(): v for k, v in self._pending_enemy_pick_to_ban.items()}
        role_bans: dict[str, str] = {}
        for p in players_payload:
            if p.get("team") != "ENEMY":
                continue
            pos = str(p.get("position") or "").strip().upper()
            champ = str(p.get("champion") or "").strip().lower()
            if pos and pos != "NONE" and champ in pick_map_lower:
                role_bans[pos] = pick_map_lower[champ]
        return role_bans

    def _evaluate_alerts(self, match: dict[str, Any]) -> None:
        mid = int(match["id"])
        if mid in self._alerted_match_ids:
            return
        settings = self.db.get_settings()
        ally_alerts = [p for p in (match.get("ally_alerts") or []) if not p.get("alert_muted")]
        enemy_alerts = (
            [p for p in (match.get("enemy_alerts") or []) if not p.get("alert_muted")]
            if settings.get("alert_enemy_reported", True)
            else []
        )

        if not ally_alerts and not enemy_alerts:
            return

        self._alerted_match_ids.add(mid)
        if ally_alerts:
            def _fmt_ally(p: dict[str, Any]) -> str:
                extras = [f"{p['champion']}", f"{p['prior_incident_count']} reporte(s)"]
                if p.get("riot_sanctioned"):
                    extras.append(f"YA SANCIONADO POR RIOT: {p['riot_sanction_reason'] or 'confirmado'}")
                lc = p.get("last_clean_encounter")
                if lc and int(p.get("clean_encounters_after_last_report") or 0) > 0:
                    extras.append(f"último encuentro limpio: {lc['champion']} {lc['kda_text']}")
                return f"{p['riot_id']} ({', '.join(extras)})"

            names = ", ".join(_fmt_ally(p) for p in ally_alerts)
            banner = {
                "id": f"alert-{mid}-{int(time.time())}",
                "level": "danger",
                "title": f"¡ALERTA! {len(ally_alerts)} reincidente(s) detectado(s) EN TU EQUIPO",
                "message": f"Ya habías reportado antes a: {names}. Revisa sus antecedentes abajo para documentar si vuelve a arruinar la partida.",
                "match_id": mid,
            }
        else:
            names = ", ".join(f"{p['riot_id']} ({p['champion']})" for p in enemy_alerts)
            banner = {
                "id": f"alert-{mid}-{int(time.time())}",
                "level": "warning",
                "title": "Jugador previamente reportado en el equipo enemigo",
                "message": f"Detectado en el equipo rival: {names}.",
                "match_id": mid,
            }

        with self._lock:
            self._pending_alert_banner = banner

        if settings.get("sound_alert", True) and ally_alerts:
            play_repeat_offender_alert()
        if settings.get("flash_window", True) and ally_alerts:
            flash_window_by_title(WINDOW_TITLE)

    # -------------------- ESTADO CONSOLIDADO PARA LA UI --------------------

    def get_live_state(self) -> dict[str, Any]:
        with self._lock:
            phase = self.current_phase
            connected = self.client_connected
            my_rank = self.my_rank
            region = self.active_region
            mid = self.current_match_id
            alert_banner = self._pending_alert_banner
            cs_data = self.champ_select_data
            loading_waiting = self.loading_waiting
            manual_view = self.manual_match_view
            update_info = dict(self.update_info)
            auto_sanction_notice = dict(self._auto_sanction_notice) if self._auto_sanction_notice else None

        current_match = self.db.get_match(mid) if mid else None
        stats = self.db.get_dashboard_stats()
        return {
            "client_connected": connected,
            "phase": phase,
            "phase_label": PHASE_LABELS.get(phase, phase),
            "region": region,
            "region_label": REGION_LABELS.get(region, region),
            "my_rank": my_rank,
            "version": __version__,
            "update_info": update_info,
            "current_match": current_match,
            "champ_select": cs_data,
            "loading_waiting": loading_waiting,
            "manual_match_view": manual_view,
            "alert_banner": alert_banner,
            "auto_sanction_notice": auto_sanction_notice,
            "stats": stats,
        }

    def _load_local_extension(self) -> Any:
        """Carga una extensión local opcional desde `data/local_ext/ext.py` si existe (ignorada por Git)."""
        ext_path = self.data_dir / "local_ext" / "ext.py"
        if not ext_path.is_file():
            return None
        try:
            import importlib.util

            spec = importlib.util.spec_from_file_location("bannoobs_local_ext", str(ext_path))
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
        except Exception:
            return None
        return None

    def get_local_extension_bundle(self) -> dict[str, Any] | None:
        if self._local_ext and hasattr(self._local_ext, "get_ui_bundle"):
            try:
                return self._local_ext.get_ui_bundle(self)
            except Exception:
                return None
        return None

    def call_local_extension(self, action: str, payload: dict[str, Any] | None = None) -> Any:
        if self._local_ext and hasattr(self._local_ext, "handle_action"):
            try:
                return self._local_ext.handle_action(self, str(action or ""), payload or {})
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
        return None

    def _check_riot_feedback(self) -> None:
        """Detecta popups de sanción de Riot (`/lol-player-behavior/v1/reporter-feedback`) y los registra."""
        items = self.lcu.fetch_reporter_feedback()
        if not items:
            return
        for fb in items:
            fb_id = str(fb.get("feedback_id") or "")
            if not fb_id or fb_id in self._seen_feedback_ids:
                continue
            self._seen_feedback_ids.add(fb_id)

            res = self.db.apply_riot_sanction_feedback(
                riot_id=str(fb.get("riot_id") or ""),
                puuid=fb.get("puuid"),
                reason=str(fb.get("reason") or "Sanción confirmada por Riot"),
                transgression_id=str(fb.get("transgression_id") or fb_id),
                raw_category=str(fb.get("raw_category") or ""),
                did_report_offender=bool(fb.get("did_report_offender", True)),
                sanctioned_at=str(fb.get("sanctioned_at") or ""),
            )

            if self._local_ext and hasattr(self._local_ext, "on_riot_feedback"):
                try:
                    self._local_ext.on_riot_feedback(
                        self,
                        {
                            "detected_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            "region": self.active_region,
                            "feedback_id": fb_id,
                            "riot_id": (res.get("player") or {}).get("riot_id") or fb.get("riot_id") or "",
                            "puuid": fb.get("puuid") or "",
                            "reason": fb.get("reason") or "",
                            "raw_category": fb.get("raw_category") or "",
                            "game_id": fb.get("game_id") or "",
                            "applied": bool(res.get("applied")),
                            "already_marked": bool(res.get("already_marked")),
                            "anonymous": bool(res.get("anonymous")),
                            "raw": fb.get("raw") or {},
                        },
                    )
                except Exception:
                    pass

            if res.get("applied") and res.get("player"):
                player = res["player"]
                self._trigger_async_cloud_push_player(player)
                with self._lock:
                    self._auto_sanction_seq += 1
                    self._auto_sanction_notice = {
                        "seq": self._auto_sanction_seq,
                        "riot_id": player.get("riot_id") or str(fb.get("riot_id") or "Jugador"),
                        "reason": str(fb.get("reason") or "Sanción confirmada por Riot"),
                        "was_already_reported": bool(res.get("was_already_reported")),
                    }

    def dismiss_alert_banner(self) -> bool:
        with self._lock:
            self._pending_alert_banner = None
        return True


class DesktopAPI:
    """Métodos expuestos a `window.pywebview.api` dentro de la ventana nativa de escritorio."""

    def __init__(self, engine: AppEngine) -> None:
        self._engine = engine

    def get_live_state(self) -> dict[str, Any]:
        return self._engine.get_live_state()

    def switch_region(self, region: str) -> dict[str, Any]:
        return self._engine.switch_region(region)

    def dismiss_alert(self) -> bool:
        return self._engine.dismiss_alert_banner()

    def list_reported_players(self, search: str = "") -> list[dict[str, Any]]:
        return self._engine.db.list_reported_players(search=search)

    def search_unreported_players(self, search: str = "") -> list[dict[str, Any]]:
        return self._engine.db.search_unreported_players(search=search)

    def get_reason_stats(self) -> dict[str, Any]:
        return self._engine.db.get_reason_stats()

    def get_toxicity_schedule_stats(self) -> dict[str, Any]:
        return self._engine.db.get_toxicity_schedule_stats()

    def get_matchup_and_ban_stats(self, role_filter: str = "") -> dict[str, Any]:
        return self._engine.db.get_matchup_and_ban_stats(role_filter=role_filter)

    def get_lp_progression_stats(self) -> dict[str, Any]:
        return self._engine.db.get_lp_progression_stats(limit=30)

    def get_local_extension_bundle(self) -> dict[str, Any] | None:
        return self._engine.get_local_extension_bundle()

    def call_local_extension(self, action: str, payload: dict[str, Any] | None = None) -> Any:
        return self._engine.call_local_extension(action, payload)

    def get_champion_icons(self, names: list[str]) -> dict[str, str]:
        """Devuelve un mapa {nombre_campeon: data_url_png} usando caché local en data/champ_icons/ (100% offline)."""
        icons_dir = self._engine.data_dir / "champ_icons"
        icons_dir.mkdir(parents=True, exist_ok=True)
        dyn_map = self._engine.lcu._dynamic_champions
        if not dyn_map and self._engine.client_connected:
            dyn_map = self._engine.lcu.ensure_champion_map()

        result: dict[str, str] = {}
        for name in names or []:
            clean = str(name or "").strip()
            if not clean or clean in result:
                continue
            cid = get_champion_id_by_name(clean, dyn_map)
            if not cid:
                continue
            cache_file = icons_dir / f"{cid}.png"
            raw: bytes | None = None
            if cache_file.is_file():
                try:
                    raw = cache_file.read_bytes()
                except Exception:
                    raw = None
            elif self._engine.client_connected or self._engine.lcu._creds:
                raw = self._engine.lcu.fetch_champion_icon_bytes(cid)
                if raw:
                    try:
                        cache_file.write_bytes(raw)
                    except Exception:
                        pass
            if raw:
                b64 = base64.b64encode(raw).decode("ascii")
                result[clean] = f"data:image/png;base64,{b64}"
        return result

    def list_matches(self) -> list[dict[str, Any]]:
        return self._engine.db.list_matches(limit=50)

    def select_match(self, match_id: int) -> dict[str, Any]:
        with self._engine._lock:
            self._engine.current_match_id = int(match_id)
            self._engine.manual_match_view = True
        return self._engine.get_live_state()

    def return_to_live(self) -> dict[str, Any]:
        with self._engine._lock:
            self._engine.manual_match_view = False
            self._engine.current_match_id = self._engine.live_match_id
        return self._engine.get_live_state()

    def submit_report(self, payload: dict[str, Any]) -> dict[str, Any]:
        match_id = payload.get("match_id")
        res = self._engine.db.add_incident(
            riot_id=str(payload.get("riot_id") or "").strip(),
            player_id=payload.get("player_id"),
            puuid=payload.get("puuid"),
            match_id=int(match_id) if match_id else None,
            game_id=str(payload.get("game_id") or ""),
            team=str(payload.get("team") or "ALLY"),
            champion=str(payload.get("champion") or ""),
            kda_text=str(payload.get("kda_text") or ""),
            categories=list(payload.get("categories") or []),
            severity=int(payload.get("severity") or 2),
        )
        self._engine._trigger_async_cloud_push_player(res["player"])
        return {
            "ok": True,
            "incident_id": res["incident_id"],
            "player": res["player"],
        }

    def set_player_riot_sanction(self, player_id: int, sanctioned: bool, reason: str = "") -> dict[str, Any]:
        player = self._engine.db.set_player_riot_sanction(int(player_id), bool(sanctioned), str(reason or ""))
        if sanctioned and player:
            self._engine._trigger_async_cloud_push_player(player)
        return player

    def get_firebase_status(self) -> dict[str, Any]:
        return self._engine.firebase.get_status()

    def firebase_sign_in(self, email: str, password: str) -> dict[str, Any]:
        res = self._engine.firebase.sign_in(str(email or ""), str(password or ""))
        if res.get("ok"):
            self._engine._trigger_async_cloud_pull()
        return res

    def firebase_sign_out(self) -> dict[str, Any]:
        return self._engine.firebase.sign_out()

    def firebase_sync_now(self) -> dict[str, Any]:
        if not self._engine.firebase.is_signed_in():
            return {"ok": False, "error": "Inicia sesión primero en Firebase."}
        reg = self._engine.active_region
        db = self._engine.db
        pull_res = self._engine.firebase.pull_region_to_local(reg, db)
        if not pull_res.get("ok"):
            return pull_res
        return pull_res

    def firebase_push_all_local(self) -> dict[str, Any]:
        if not self._engine.firebase.is_signed_in():
            return {"ok": False, "error": "Inicia sesión primero en Firebase."}
        return self._engine.firebase.push_all_local_to_cloud(self._engine.active_region, self._engine.db)

    def set_player_alert_muted(self, player_id: int, muted: bool) -> dict[str, Any]:
        return self._engine.db.set_player_alert_muted(int(player_id), bool(muted))

    def export_player_ticket(
        self,
        player_id: int,
        open_in_explorer: bool = True,
        open_support_page: bool = False,
    ) -> dict[str, Any]:
        """Exporta el expediente completo de un jugador a un archivo .txt listo para adjuntar a Soporte de Riot."""
        player = self._engine.db.get_player(int(player_id))
        if not player:
            return {"ok": False, "error": "Jugador no encontrado"}

        exports_dir = self._engine.data_dir / "exports"
        exports_dir.mkdir(parents=True, exist_ok=True)

        riot_id = str(player.get("riot_id") or "Jugador")
        safe_name = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in riot_id).strip("_") or "jugador"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_path = exports_dir / f"ticket_{safe_name}_{stamp}.txt"

        sev_map = {1: "Moderado", 2: "Grave", 3: "Extremo / Intencional"}
        incidents = player.get("incidents") or []
        prev_names = player.get("previous_names") or []

        lines = [
            "======================================================================",
            "REPORTE DE JUGADOR PARA SOPORTE DE RIOT GAMES (BANNOOBS - REGISTRO LOCAL)",
            "======================================================================",
            f"Fecha de exportación : {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
            f"Riot ID              : {riot_id}",
        ]
        if player.get("puuid"):
            lines.append(f"PUUID                : {player['puuid']}")
        if prev_names:
            lines.append(f"Alias anteriores     : {', '.join(prev_names)}")
        lines.append(f"Total de incidentes  : {len(incidents)}")
        lines.append(
            f"Partidas cruzadas    : {player.get('encounter_count', 0)} "
            f"(Aliado: {player.get('ally_encounters', 0)} | Rival: {player.get('enemy_encounters', 0)})"
        )
        if player.get("riot_sanctioned"):
            s_reason = player.get("riot_sanction_reason") or "Sin motivo específico"
            s_date = (player.get("riot_sanctioned_at") or "")[:16]
            lines.append(f"Sanción previa Riot  : SÍ ({s_reason}){f' — registrada el {s_date}' if s_date else ''}")
        else:
            lines.append("Sanción previa Riot  : No registrada")

        lines.append("")
        lines.append("----------------------------------------------------------------------")
        lines.append("HISTORIAL DE PARTIDAS REPORTADAS")
        lines.append("----------------------------------------------------------------------")

        for idx, inc in enumerate(incidents, start=1):
            gid = inc.get("game_id") or "No disponible"
            date_str = inc.get("created_at") or ""
            champ = inc.get("champion") or "N/A"
            kda = inc.get("kda_text") or "N/A"
            team = "Aliado" if inc.get("team") == "ALLY" else "Enemigo"
            sev = sev_map.get(int(inc.get("severity") or 2), "Grave")
            cats = ", ".join(inc.get("categories") or ["Conducta antideportiva"])
            lines.append(f"{idx}. Fecha       : {date_str}")
            lines.append(f"   Match ID    : {gid}")
            lines.append(f"   Campeón/KDA : {champ} ({kda}) | Equipo: {team}")
            lines.append(f"   Gravedad    : {sev}")
            lines.append(f"   Motivos     : {cats}")
            lines.append("")

        lines.append("----------------------------------------------------------------------")
        lines.append(
            "Nota: Se solicita revisión manual de las partidas listadas por Match ID debido a "
            "conducta reiterada o grave que afecta negativamente la experiencia de juego."
        )

        out_path.write_text("\n".join(lines), encoding="utf-8")

        if open_in_explorer:
            try:
                subprocess.Popen(["explorer", "/select,", str(out_path)])
            except Exception:
                pass

        if open_support_page:
            try:
                webbrowser.open(RIOT_SUPPORT_TICKET_URL)
            except Exception:
                pass

        return {
            "ok": True,
            "path": str(out_path),
            "filename": out_path.name,
            "support_opened": bool(open_support_page),
        }

    def delete_incident(self, incident_id: int) -> bool:
        return self._engine.db.delete_incident(int(incident_id))

    def get_settings(self) -> dict[str, Any]:
        settings = self._engine.db.get_settings()
        settings["auto_launch_with_lol"] = is_auto_launch_enabled()
        return settings

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        clean_updates = dict(updates or {})
        if "auto_launch_with_lol" in clean_updates:
            res = set_auto_launch_with_lol(bool(clean_updates["auto_launch_with_lol"]))
            clean_updates["auto_launch_with_lol"] = bool(res.get("enabled", False))
        settings = self._engine.db.update_settings(clean_updates)
        settings["auto_launch_with_lol"] = is_auto_launch_enabled()
        return settings

    def open_data_folder(self) -> bool:
        folder = self._engine.data_dir
        folder.mkdir(parents=True, exist_ok=True)
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
            return True
        except Exception:
            subprocess.Popen(["explorer", str(folder)])
            return True

    def create_backup(self, open_in_explorer: bool = True) -> dict[str, Any]:
        """Genera copias de seguridad seguras de reports.db y user.db del servidor activo."""
        bkp_dir = self._engine.data_dir / "backups" / self._engine.active_region
        out_paths = self._engine.db.create_backup(bkp_dir)
        first = out_paths[0] if out_paths else None
        if open_in_explorer and first:
            try:
                subprocess.Popen(["explorer", "/select,", str(first)])
            except Exception:
                pass
        return {
            "ok": bool(out_paths),
            "path": str(first) if first else "",
            "paths": [str(p) for p in out_paths],
            "filename": " + ".join(p.name for p in out_paths),
        }

    def check_updates(self) -> dict[str, Any]:
        info = check_for_updates(__version__)
        with self._engine._lock:
            self._engine.update_info = info
        return info

    def apply_update(self) -> dict[str, Any]:
        with self._engine._lock:
            info = dict(self._engine.update_info)
        if not info.get("available"):
            info = self.check_updates()
        if not info.get("available"):
            return {"ok": False, "message": "Ya tienes la última versión instalada."}
        download_url = str(info.get("download_url") or "")
        if not download_url or not info.get("is_frozen"):
            release_url = str(info.get("release_url") or "")
            if release_url:
                try:
                    webbrowser.open(release_url)
                except Exception:
                    pass
            return {
                "ok": False,
                "opened_browser": True,
                "message": "Se abrió GitHub Releases en tu navegador para descargar la nueva versión.",
            }
        res = download_and_schedule_replace(download_url)
        if res.get("ok"):
            self._engine.stop()
            threading.Timer(0.4, lambda: os._exit(0)).start()
        return res
