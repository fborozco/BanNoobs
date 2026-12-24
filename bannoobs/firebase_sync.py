"""
Sincronización opcional con Firebase (Auth + Cloud Firestore vía REST API).
- 100% sin dependencias externas (solo stdlib `urllib.request`).
- Si no existe `data/firebase/firebase_config.json`, la app funciona 100% local offline.
- Nunca almacena credenciales ni parámetros privados dentro del código fuente.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

AUTH_SIGNIN_URL = "https://identitytoolkit.googleapis.com/v1/accounts:signInWithPassword?key={api_key}"
AUTH_REFRESH_URL = "https://securetoken.googleapis.com/v1/token?key={api_key}"
FIRESTORE_BASE_URL = "https://firestore.googleapis.com/v1/projects/{project_id}/databases/(default)/documents"

# Configuración Web pública del proyecto Firebase (no es un secreto: el acceso está
# protegido en el servidor por Firebase Auth + Firestore Security Rules /members/{uid}).
DEFAULT_FIREBASE_WEB_CONFIG: dict[str, str] = {
    "projectId": "bannoobs-lol",
    "appId": "1:330362000193:web:2a942ee71e35fad784c7c0",
    "storageBucket": "bannoobs-lol.firebasestorage.app",
    "apiKey": "AIzaSyAB7OhBWOM8P4x42ff5Jk9w9FJzWmJcgcc",
    "authDomain": "bannoobs-lol.firebaseapp.com",
    "messagingSenderId": "330362000193",
    "projectNumber": "330362000193",
}


def _to_fs_value(val: Any) -> dict[str, Any]:
    """Convierte un valor Python a formato Firestore REST Value."""
    if val is None:
        return {"nullValue": None}
    if isinstance(val, bool):
        return {"booleanValue": val}
    if isinstance(val, int):
        return {"integerValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, str):
        return {"stringValue": val}
    if isinstance(val, (list, tuple)):
        return {"arrayValue": {"values": [_to_fs_value(x) for x in val]}}
    if isinstance(val, dict):
        return {"mapValue": {"fields": {str(k): _to_fs_value(v) for k, v in val.items()}}}
    return {"stringValue": str(val)}


def _from_fs_value(obj: dict[str, Any]) -> Any:
    """Convierte un Firestore REST Value a valor Python nativo."""
    if not isinstance(obj, dict):
        return None
    if "nullValue" in obj:
        return None
    if "booleanValue" in obj:
        return bool(obj["booleanValue"])
    if "integerValue" in obj:
        try:
            return int(obj["integerValue"])
        except Exception:
            return 0
    if "doubleValue" in obj:
        try:
            return float(obj["doubleValue"])
        except Exception:
            return 0.0
    if "stringValue" in obj:
        return str(obj["stringValue"])
    if "timestampValue" in obj:
        return str(obj["timestampValue"])
    if "arrayValue" in obj:
        vals = (obj.get("arrayValue") or {}).get("values") or []
        return [_from_fs_value(v) for v in vals]
    if "mapValue" in obj:
        fields = (obj.get("mapValue") or {}).get("fields") or {}
        return {k: _from_fs_value(v) for k, v in fields.items()}
    return None


def _doc_to_dict(doc: dict[str, Any]) -> dict[str, Any]:
    fields = doc.get("fields") or {}
    out = {k: _from_fs_value(v) for k, v in fields.items()}
    name = str(doc.get("name") or "")
    if name:
        out["_doc_id"] = name.rsplit("/", 1)[-1]
    return out


def _safe_doc_id(raw: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._\-]", "_", (raw or "").strip())
    clean = clean.strip("._")
    if len(clean) < 3:
        clean = "p_" + hashlib.sha1((raw or "unknown").encode("utf-8")).hexdigest()[:16]
    return clean[:120]


def _now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


class FirebaseSyncClient:
    """Cliente ligero de Auth + Firestore REST para sincronización privada por servidor."""

    def __init__(self, data_dir: Path) -> None:
        self.data_dir = Path(data_dir)
        self.fb_dir = self.data_dir / "firebase"
        self.config_path = self.fb_dir / "firebase_config.json"
        self.session_path = self.fb_dir / "session.json"
        self._lock = threading.RLock()

        self.config: dict[str, Any] = self._load_config()
        self.session: dict[str, Any] = self._load_json(self.session_path)
        self.last_sync_at: str = ""
        self.last_sync_error: str = ""

    def _load_config(self) -> dict[str, Any]:
        local_cfg = self._load_json(self.config_path)
        if local_cfg:
            return local_cfg
        return dict(DEFAULT_FIREBASE_WEB_CONFIG)

    @staticmethod
    def _load_json(path: Path) -> dict[str, Any]:
        if not path.is_file():
            return {}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except Exception:
            return {}

    def _save_session(self) -> None:
        self.fb_dir.mkdir(parents=True, exist_ok=True)
        self.session_path.write_text(json.dumps(self.session, ensure_ascii=False, indent=2), encoding="utf-8")

    def reload_config(self) -> None:
        with self._lock:
            self.config = self._load_config()

    def is_configured(self) -> bool:
        return bool(self.config.get("projectId") and self.config.get("apiKey"))

    def is_signed_in(self) -> bool:
        return bool(self.is_configured() and self.session.get("uid") and self.session.get("refresh_token"))

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "configured": self.is_configured(),
                "project_id": str(self.config.get("projectId") or ""),
                "signed_in": self.is_signed_in(),
                "email": str(self.session.get("email") or ""),
                "uid": str(self.session.get("uid") or ""),
                "role": str(self.session.get("role") or ""),
                "last_sync_at": self.last_sync_at,
                "last_sync_error": self.last_sync_error,
            }

    # -------------------- HTTP & AUTH --------------------

    @staticmethod
    def _http_json(
        url: str,
        method: str = "GET",
        payload: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float = 8.0,
    ) -> tuple[int, dict[str, Any]]:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
        req_headers = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(url, data=body, headers=req_headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                return int(resp.status), (json.loads(raw) if raw.strip() else {})
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw.strip() else {}
            except Exception:
                parsed = {"error": {"message": raw[:200]}}
            return int(exc.code), parsed
        except Exception as exc:
            return 0, {"error": {"message": str(exc)}}

    def _ensure_token(self) -> str:
        with self._lock:
            if not self.is_signed_in():
                return ""
            now = time.time()
            if self.session.get("id_token") and float(self.session.get("expires_at") or 0) - 60 > now:
                return str(self.session["id_token"])

            api_key = str(self.config.get("apiKey") or "")
            url = AUTH_REFRESH_URL.format(api_key=urllib.parse.quote(api_key))
            form_data = urllib.parse.urlencode(
                {
                    "grant_type": "refresh_token",
                    "refresh_token": str(self.session.get("refresh_token") or ""),
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                url,
                data=form_data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=8.0) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                self.session["id_token"] = str(data.get("id_token") or "")
                self.session["refresh_token"] = str(data.get("refresh_token") or self.session.get("refresh_token") or "")
                self.session["expires_at"] = time.time() + int(data.get("expires_in") or 3600)
                self._save_session()
                return str(self.session["id_token"])
            except Exception as exc:
                self.last_sync_error = f"Error renovando sesión: {exc}"
                return ""

    def sign_in(self, email: str, password: str) -> dict[str, Any]:
        if not self.is_configured():
            return {"ok": False, "error": "Firebase no está configurado en esta PC."}
        api_key = str(self.config.get("apiKey") or "")
        url = AUTH_SIGNIN_URL.format(api_key=urllib.parse.quote(api_key))
        code, data = self._http_json(
            url,
            method="POST",
            payload={"email": email.strip(), "password": password, "returnSecureToken": True},
        )
        if code != 200 or not data.get("idToken"):
            msg = ((data.get("error") or {}).get("message") or "Credenciales inválidas").strip()
            return {"ok": False, "error": msg}

        with self._lock:
            self.session = {
                "uid": str(data.get("localId") or ""),
                "email": str(data.get("email") or email.strip()),
                "id_token": str(data.get("idToken") or ""),
                "refresh_token": str(data.get("refreshToken") or ""),
                "expires_at": time.time() + int(data.get("expiresIn") or 3600),
                "role": "",
            }
            self._save_session()

        role_info = self.fetch_member_role()
        if not role_info.get("enabled"):
            self.sign_out()
            return {
                "ok": False,
                "error": "Tu cuenta no está autorizada en /members/{uid} del grupo privado.",
            }
        with self._lock:
            self.session["role"] = str(role_info.get("role") or "member")
            self._save_session()
        return {"ok": True, "status": self.get_status()}

    def sign_out(self) -> dict[str, Any]:
        with self._lock:
            self.session = {}
            self.last_sync_error = ""
            if self.session_path.is_file():
                try:
                    self.session_path.unlink()
                except Exception:
                    pass
        return {"ok": True, "status": self.get_status()}

    # -------------------- FIRESTORE REST HELPERS --------------------

    def _fs_url(self, doc_path: str) -> str:
        project_id = str(self.config.get("projectId") or "")
        base = FIRESTORE_BASE_URL.format(project_id=urllib.parse.quote(project_id))
        clean = doc_path.lstrip("/")
        return f"{base}/{clean}"

    def _fs_get(self, doc_path: str, page_size: int | None = None) -> tuple[int, dict[str, Any]]:
        token = self._ensure_token()
        if not token:
            return 401, {"error": {"message": "No autenticado"}}
        url = self._fs_url(doc_path)
        if page_size:
            url += f"?pageSize={int(page_size)}"
        return self._http_json(url, method="GET", headers={"Authorization": f"Bearer {token}"})

    def _fs_patch(self, doc_path: str, fields_dict: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        token = self._ensure_token()
        if not token:
            return 401, {"error": {"message": "No autenticado"}}
        url = self._fs_url(doc_path)
        payload = {"fields": {k: _to_fs_value(v) for k, v in fields_dict.items()}}
        return self._http_json(url, method="PATCH", payload=payload, headers={"Authorization": f"Bearer {token}"})

    # -------------------- MEMBERS & PRIVATE SCORING CONFIG --------------------

    def fetch_member_role(self) -> dict[str, Any]:
        uid = str(self.session.get("uid") or "")
        if not uid:
            return {"enabled": False, "role": ""}
        code, doc = self._fs_get(f"members/{uid}")
        if code != 200:
            return {"enabled": False, "role": ""}
        d = _doc_to_dict(doc)
        return {"enabled": bool(d.get("enabled", False)), "role": str(d.get("role") or "member")}

    def fetch_private_scoring_config(self) -> dict[str, Any] | None:
        """Lee `/private_config/scoring` (solo permitido por Firestore Rules si el usuario es admin)."""
        if not self.is_signed_in():
            return None
        code, doc = self._fs_get("private_config/scoring")
        if code != 200:
            return None
        d = _doc_to_dict(doc)
        d.pop("_doc_id", None)
        return d

    def save_private_scoring_config(self, config_values: dict[str, Any]) -> dict[str, Any]:
        """Actualiza `/private_config/scoring` en Firestore (solo admin)."""
        if not self.is_signed_in():
            return {"ok": False, "error": "No autenticado"}
        payload = {**config_values, "updated_at": _now_iso(), "updated_by": str(self.session.get("uid") or "")}
        code, res = self._fs_patch("private_config/scoring", payload)
        if code != 200:
            return {"ok": False, "error": ((res.get("error") or {}).get("message") or f"HTTP {code}")}
        return {"ok": True, "config": payload}

    # -------------------- SINCRONIZACIÓN DE REPORTES POR SERVIDOR --------------------

    def push_player(self, region: str, player: dict[str, Any]) -> bool:
        if not self.is_signed_in():
            return False
        reg = (region or "NA1").strip().upper()
        puuid = str(player.get("puuid") or "").strip()
        riot_id = str(player.get("riot_id") or "").strip()
        if not riot_id or riot_id.lower() == "jugador":
            return False

        doc_id = _safe_doc_id(puuid or riot_id.lower())
        uid = str(self.session.get("uid") or "")
        prev_names = [str(x)[:80] for x in (player.get("previous_names") or [])][:20]

        player_fields = {
            "puuid": doc_id,
            "riot_id": riot_id[:80],
            "previous_names": prev_names,
            "incident_count": min(200, max(0, int(player.get("incident_count") or len(player.get("incidents") or [])))),
            "riot_sanctioned": bool(player.get("riot_sanctioned")),
            "riot_sanction_count": min(100, max(0, int(player.get("riot_sanction_count") or 0))),
            "riot_sanction_reason": str(player.get("riot_sanction_reason") or "")[:300],
            "updated_at": str(player.get("updated_at") or _now_iso())[:40],
            "updated_by": uid,
        }
        code, _ = self._fs_patch(f"servers/{reg}/reported_players/{doc_id}", player_fields)
        if code != 200:
            return False

        # Subir incidentes del jugador
        for inc in player.get("incidents") or []:
            gid = str(inc.get("game_id") or inc.get("match_id") or inc.get("id") or "manual")
            inc_id = _safe_doc_id(f"{gid}_{uid}")
            team_val = str(inc.get("team") or "ALLY").upper()
            if team_val not in ("ALLY", "ENEMY"):
                team_val = "ALLY"
            cats = [str(c)[:80] for c in (inc.get("categories") or ["Conducta antideportiva"])][:10]
            if not cats:
                cats = ["Conducta antideportiva"]
            inc_fields = {
                "game_id": str(inc.get("game_id") or "")[:64],
                "team": team_val,
                "champion": str(inc.get("champion") or "")[:40],
                "kda_text": str(inc.get("kda_text") or "")[:24],
                "categories": cats,
                "severity": min(3, max(1, int(inc.get("severity") or 2))),
                "created_at": str(inc.get("created_at") or _now_iso())[:40],
                "reporter_uid": uid,
                "reporter_label": str(self.session.get("email") or "").split("@")[0][:40],
            }
            self._fs_patch(f"servers/{reg}/reported_players/{doc_id}/incidents/{inc_id}", inc_fields)

        # Subir sanciones únicas de Riot deduplicadas por transgression_id
        for sanc in player.get("riot_sanctions") or []:
            tid = _safe_doc_id(str(sanc.get("transgression_id") or ""))
            if not tid:
                continue
            sanc_fields = {
                "transgression_id": tid,
                "reason": str(sanc.get("reason") or "Sanción confirmada por Riot")[:160],
                "raw_category": str(sanc.get("raw_category") or "")[:80],
                "did_report_offender": bool(sanc.get("did_report_offender", True)),
                "sanctioned_at": str(sanc.get("sanctioned_at") or _now_iso())[:40],
                "reported_by": uid,
            }
            self._fs_patch(f"servers/{reg}/reported_players/{doc_id}/riot_sanctions/{tid}", sanc_fields)

        return True

    def pull_region_to_local(self, region: str, db: Any) -> dict[str, Any]:
        """Descarga reportes y sanciones de Firestore para `region` y los fusiona en `reports.db` local."""
        if not self.is_signed_in():
            return {"ok": False, "error": "No autenticado"}
        reg = (region or "NA1").strip().upper()
        code, data = self._fs_get(f"servers/{reg}/reported_players", page_size=300)
        if code != 200:
            err = ((data.get("error") or {}).get("message") or f"HTTP {code}")
            self.last_sync_error = err
            return {"ok": False, "error": err}

        docs = data.get("documents") or []
        synced_players = 0
        synced_incidents = 0
        synced_sanctions = 0

        for doc in docs:
            p = _doc_to_dict(doc)
            doc_id = str(p.get("_doc_id") or "")
            riot_id = str(p.get("riot_id") or "").strip()
            puuid = str(p.get("puuid") or "").strip() or None
            if not riot_id or not doc_id:
                continue
            synced_players += 1

            # 1) Descargar incidentes y fusionar solo los que no existan localmente (búsqueda Unicode-safe por PUUID/riot_id_norm)
            ic_code, ic_data = self._fs_get(f"servers/{reg}/reported_players/{doc_id}/incidents", page_size=50)
            if ic_code == 200:
                existing_player = db.find_reported_player(puuid=puuid, riot_id=riot_id)
                existing_gids: set[str] = set()
                existing_manual_sigs: set[tuple[str, str, str]] = set()
                if existing_player:
                    for inc in existing_player.get("incidents") or []:
                        if inc.get("game_id"):
                            existing_gids.add(str(inc["game_id"]))
                        else:
                            existing_manual_sigs.add(
                                (
                                    str(inc.get("champion") or "").lower(),
                                    str(inc.get("kda_text") or "").lower(),
                                    ",".join(sorted(inc.get("categories") or [])),
                                )
                            )
                for idoc in ic_data.get("documents") or []:
                    inc = _doc_to_dict(idoc)
                    gid = str(inc.get("game_id") or "")
                    if gid and gid in existing_gids:
                        continue
                    cats = list(inc.get("categories") or ["Conducta antideportiva"])
                    manual_sig = (
                        str(inc.get("champion") or "").lower(),
                        str(inc.get("kda_text") or "").lower(),
                        ",".join(sorted(cats)),
                    )
                    if not gid and manual_sig in existing_manual_sigs:
                        continue
                    try:
                        db.add_incident(
                            riot_id=riot_id,
                            puuid=puuid,
                            game_id=gid,
                            team=str(inc.get("team") or "ALLY"),
                            champion=str(inc.get("champion") or ""),
                            kda_text=str(inc.get("kda_text") or ""),
                            categories=cats,
                            severity=int(inc.get("severity") or 2),
                        )
                        if gid:
                            existing_gids.add(gid)
                        else:
                            existing_manual_sigs.add(manual_sig)
                        synced_incidents += 1
                    except Exception:
                        pass

            # 2) Descargar sanciones de Riot deduplicadas por transgression_id
            sc_code, sc_data = self._fs_get(f"servers/{reg}/reported_players/{doc_id}/riot_sanctions", page_size=50)
            if sc_code == 200:
                for sdoc in sc_data.get("documents") or []:
                    s = _doc_to_dict(sdoc)
                    tid = str(s.get("transgression_id") or s.get("_doc_id") or "")
                    res = db.apply_riot_sanction_feedback(
                        riot_id=riot_id,
                        puuid=puuid,
                        reason=str(s.get("reason") or "Sanción confirmada por Riot"),
                        transgression_id=tid,
                        raw_category=str(s.get("raw_category") or ""),
                        did_report_offender=bool(s.get("did_report_offender", True)),
                        sanctioned_at=str(s.get("sanctioned_at") or ""),
                    )
                    if res.get("applied"):
                        synced_sanctions += 1

        self.last_sync_at = _now_iso()
        self.last_sync_error = ""
        return {
            "ok": True,
            "region": reg,
            "players_checked": synced_players,
            "new_incidents": synced_incidents,
            "new_sanctions": synced_sanctions,
            "last_sync_at": self.last_sync_at,
        }

    def push_all_local_to_cloud(self, region: str, db: Any) -> dict[str, Any]:
        """Sube todos los jugadores reportados/sancionados locales de `region` a Firestore."""
        if not self.is_signed_in():
            return {"ok": False, "error": "No autenticado"}
        players = db.list_reported_players()
        pushed = 0
        for p in players:
            if self.push_player(region, p):
                pushed += 1
        self.last_sync_at = _now_iso()
        self.last_sync_error = ""
        return {"ok": True, "region": region, "pushed_players": pushed, "last_sync_at": self.last_sync_at}
