"""Pruebas integrales de BanNoobs (SQLite, fusión PUUID, detección de reincidentes y sanciones)."""

from __future__ import annotations

from pathlib import Path

from bannoobs.db import BanNoobsDB
from bannoobs.engine import AppEngine, DesktopAPI


def test_puuid_rename_tracking_and_merge(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test.db")

    # 1. Usuario agrega manualmente por Riot ID sin PUUID
    p1 = db.upsert_player(riot_id="TrollAntiguo#LAN")
    assert p1["puuid"] is None
    db.add_incident(
        riot_id="TrollAntiguo#LAN",
        game_id="LA1-1001",
        champion="Yasuo",
        kda_text="0/14/0",
        categories=["Muerte intencional (Inting)"],
        details="Se tiró bajo torre central.",
    )

    # 2. Más adelante aparece en partida con el mismo nombre y LCU aporta el PUUID
    p2 = db.upsert_player(riot_id="trollantiguo#lan", puuid="puuid-xyz-777")
    assert p2["id"] == p1["id"]
    assert p2["puuid"] == "puuid-xyz-777"
    assert p2["incident_count"] == 1

    # 3. Semanas después el jugador cambia su Riot ID a 'NuevoNombre#LAN', pero conserva el PUUID
    p3 = db.upsert_player(riot_id="NuevoNombre#LAN", puuid="puuid-xyz-777")
    assert p3["id"] == p1["id"]
    assert p3["riot_id"] == "NuevoNombre#LAN"
    assert "trollantiguo#lan" in [n.lower() for n in p3["previous_names"]]
    assert p3["incident_count"] == 1


def test_match_repeat_offender_detection_and_riot_report_limit(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test2.db")
    db.add_incident(
        riot_id="Fedeador#LAN",
        puuid="p-bad-1",
        game_id="LA1-50001",
        champion="Nunu & Willump",
        kda_text="0/16/1",
        categories=["Muerte intencional (Inting)"],
        details="Bola de nieve directo a fuente enemiga desde minuto 4.",
    )

    match = db.save_or_update_match(
        game_id="live-999",
        players_payload=[
            {"puuid": "p-me", "riot_id": "YoMismo#LAN", "team": "ALLY", "is_me": True, "champion": "Ahri"},
            {"puuid": "p-bad-1", "riot_id": "Camuflado#LAN", "team": "ALLY", "is_me": False, "champion": "Master Yi"},
            {"puuid": "p-en-1", "riot_id": "RivalLimpio#LAN", "team": "ENEMY", "is_me": False, "champion": "Zed"},
        ],
    )
    assert len(match["ally_alerts"]) == 1
    alert_p = match["ally_alerts"][0]
    assert alert_p["riot_id"] == "Camuflado#LAN"
    assert alert_p["prior_incident_count"] == 1
    assert "Fedeador#LAN" in alert_p["previous_names"]

    # Actualizar ID temporal 'live-999' al ID real de Riot en EndOfGame
    eog_match = db.save_or_update_match(
        game_id="LA1-50099",
        temp_game_id_to_upgrade="live-999",
        phase_recorded="EndOfGame",
        win=False,
        duration_sec=1500,
        players_payload=[
            {"puuid": "p-me", "riot_id": "YoMismo#LAN", "team": "ALLY", "is_me": True, "champion": "Ahri", "kills": 8, "deaths": 3, "assists": 5},
            {"puuid": "p-bad-1", "riot_id": "Camuflado#LAN", "team": "ALLY", "is_me": False, "champion": "Master Yi", "kills": 0, "deaths": 12, "assists": 0},
            {"puuid": "p-en-1", "riot_id": "RivalLimpio#LAN", "team": "ENEMY", "is_me": False, "champion": "Zed", "kills": 10, "deaths": 2, "assists": 4},
        ],
    )
    assert eog_match["id"] == match["id"]
    assert eog_match["game_id"] == "LA1-50099"

    res = db.add_incident(
        riot_id="Camuflado#LAN",
        puuid="p-bad-1",
        match_id=eog_match["id"],
        game_id="LA1-50099",
        champion="Master Yi",
        kda_text="0/12/0",
        categories=["AFK / Se queda farmeando sin ayudar", "Muerte intencional (Inting)"],
        severity=3,
    )
    assert res["player"]["incident_count"] == 2
    assert "Fedeador#LAN" in res["player"]["previous_names"]


def test_desktop_api_submit_and_stats(tmp_path: Path) -> None:
    engine = AppEngine(base_dir=tmp_path)
    engine.db.update_settings({"sound_alert": False, "flash_window": False})
    api = DesktopAPI(engine)

    sub = api.submit_report(
        {
            "riot_id": "TrollTest#NA1",
            "puuid": "puuid-test-1",
            "game_id": "NA1-1234",
            "team": "ALLY",
            "champion": "Yasuo",
            "kda_text": "0/11/0",
            "categories": ["Muerte intencional (Inting)"],
            "severity": 3,
        }
    )
    assert sub["ok"] is True
    assert sub["player"]["incident_count"] == 1
    state = api.get_live_state()
    assert state["stats"]["reported_players"] == 1
    stats = api.get_reason_stats()
    assert stats["total_incidents"] == 1


def test_placeholder_jugador_never_corrupts_real_player_or_enemy(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_guard.db")

    # El usuario ya existe con su Riot ID real y PUUID
    me = db.upsert_player(riot_id="Vyperr#5829", puuid="puuid-me-1")
    assert me["riot_id"] == "Vyperr#5829"

    # Si llega una actualización temprana con 'Jugador' y el mismo PUUID, NO debe sobrescribir Vyperr#5829
    me_again = db.upsert_player(riot_id="Jugador", puuid="puuid-me-1")
    assert me_again["id"] == me["id"]
    assert me_again["riot_id"] == "Vyperr#5829"
    assert me_again["previous_names"] == []

    # Si llega un enemigo con otro PUUID y nombre vacío/'Jugador', NO debe heredar Vyperr#5829 ni colisionar
    enemy = db.upsert_player(riot_id="Jugador", puuid="puuid-enemy-mf")
    assert enemy["id"] != me["id"]
    assert enemy["previous_names"] == []

    # Y cuando luego llega el nombre real de ese enemigo, NO debe guardar 'Jugador' como alias previo
    enemy_real = db.upsert_player(riot_id="MissFortuneMain#NA1", puuid="puuid-enemy-mf")
    assert enemy_real["id"] == enemy["id"]
    assert enemy_real["riot_id"] == "MissFortuneMain#NA1"
    assert enemy_real["previous_names"] == []


def test_neeko_disguise_alias_sanitization_and_space_normalization(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_neeko.db")

    neeko = db.upsert_player(riot_id="Sazuu2#5555", puuid="puuid-neeko")
    ezreal = db.upsert_player(riot_id="Sazuu2#5555", puuid="puuid-ezreal")
    # Al llegar el nombre real de Ezreal en EndOfGame, NO debe dejar a Sazuu2#5555 (PUUID activo de Neeko) como alias
    ezreal_eog = db.upsert_player(riot_id="adams#bams", puuid="puuid-ezreal")
    assert ezreal_eog["id"] == ezreal["id"]
    assert ezreal_eog["previous_names"] == []
    assert neeko["riot_id"] == "Sazuu2#5555"

    # Espacios alrededor de '#' no deben generar falsos cambios de nombre
    p_sp = db.upsert_player(riot_id="SamwiseGamchief#NA1", puuid="puuid-sam")
    p_sp2 = db.upsert_player(riot_id="SamwiseGamchief #NA1", puuid="puuid-sam")
    assert p_sp2["id"] == p_sp["id"]
    assert p_sp2["previous_names"] == []


def test_reason_stats_aggregation(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_stats.db")
    db.add_incident(
        riot_id="P1#NA1",
        categories=["Muerte intencional (Inting)", "AFK / Se queda farmeando sin ayudar"],
        severity=3,
    )
    db.add_incident(
        riot_id="P2#NA1",
        categories=["Muerte intencional (Inting)"],
        severity=2,
    )
    stats = db.get_reason_stats()
    assert stats["total_incidents"] == 2
    assert stats["total_mentions"] == 3
    assert stats["reasons"][0]["reason"] == "Muerte intencional (Inting)"
    assert stats["reasons"][0]["count"] == 2
    assert stats["severity"]["extremo"] == 1
    assert stats["severity"]["grave"] == 1


def test_riot_sanction_flag_persists_and_surfaces_in_match(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_sanction.db")
    res = db.add_incident(
        riot_id="IntPlayer#NA1",
        puuid="puuid-int-1",
        categories=["Muerte intencional (Inting)"],
        severity=3,
    )
    pid = res["player"]["id"]
    updated = db.set_player_riot_sanction(pid, True, "AFK / Inactividad")
    assert updated["riot_sanctioned"] is True
    assert updated["riot_sanction_reason"] == "AFK / Inactividad"

    match = db.save_or_update_match(
        game_id="NA1-777",
        players_payload=[
            {"puuid": "puuid-me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "puuid-int-1", "riot_id": "IntPlayer#NA1", "team": "ALLY", "is_me": False, "champion": "Yasuo"},
        ],
    )
    assert len(match["ally_alerts"]) == 1
    assert match["ally_alerts"][0]["riot_sanctioned"] is True
    assert match["ally_alerts"][0]["riot_sanction_reason"] == "AFK / Inactividad"

    cleared = db.set_player_riot_sanction(pid, False, "")
    assert cleared["riot_sanctioned"] is False
    assert cleared["riot_sanction_reason"] == ""


def test_export_player_ticket_creates_txt(tmp_path: Path) -> None:
    engine = AppEngine(base_dir=tmp_path)
    api = DesktopAPI(engine)
    sub = api.submit_report(
        {
            "riot_id": "Griefer#NA1",
            "puuid": "puuid-griefer-9",
            "game_id": "5689999999",
            "team": "ALLY",
            "champion": "Yasuo",
            "kda_text": "0/14/1",
            "categories": ["Muerte intencional (Inting)"],
            "severity": 3,
        }
    )
    pid = sub["player"]["id"]
    api.set_player_riot_sanction(pid, True, "AFK / Inactividad")

    exp = api.export_player_ticket(pid, open_in_explorer=False)
    assert exp["ok"] is True
    out_file = Path(exp["path"])
    assert out_file.is_file()
    content = out_file.read_text(encoding="utf-8")
    assert "Griefer#NA1" in content
    assert "5689999999" in content
    assert "AFK / Inactividad" in content
    assert "Muerte intencional (Inting)" in content


def test_clean_encounters_after_report_and_alert_mute(tmp_path: Path) -> None:
    engine = AppEngine(base_dir=tmp_path)
    engine.db.update_settings({"sound_alert": False, "flash_window": False})
    db = engine.db

    # Partida 1: reportado
    m1 = db.save_or_update_match(
        game_id="NA1-101",
        phase_recorded="EndOfGame",
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-galio", "riot_id": "jiayuzhuang#1111", "team": "ALLY", "is_me": False, "champion": "Galio", "kills": 4, "deaths": 14, "assists": 11},
        ],
    )
    galio_id = [p["player_id"] for p in m1["participants"] if not p["is_me"]][0]
    db.add_incident(
        riot_id="jiayuzhuang#1111",
        player_id=galio_id,
        puuid="p-galio",
        match_id=m1["id"],
        game_id="NA1-101",
        champion="Galio",
        kda_text="4/14/11",
        categories=["Muerte intencional (Inting)"],
    )

    # Partida 2: jugó bien (sin reporte)
    m2 = db.save_or_update_match(
        game_id="NA1-102",
        phase_recorded="EndOfGame",
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-galio", "riot_id": "jiayuzhuang#1111", "team": "ALLY", "is_me": False, "champion": "Malzahar", "kills": 8, "deaths": 0, "assists": 6},
        ],
    )
    p_info = db.get_player(galio_id)
    assert p_info["clean_encounters_after_last_report"] == 1
    assert p_info["last_clean_encounter"]["champion"] == "Malzahar"
    assert p_info["last_clean_encounter"]["kda_text"] == "8/0/6"

    # Silenciar alerta y comprobar que no dispara banner en una partida futura
    db.set_player_alert_muted(galio_id, True)
    m3 = db.save_or_update_match(
        game_id="NA1-103",
        phase_recorded="InProgress",
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-galio", "riot_id": "jiayuzhuang#1111", "team": "ALLY", "is_me": False, "champion": "Ahri"},
        ],
    )
    engine._evaluate_alerts(m3)
    assert engine.get_live_state()["alert_banner"] is None


def test_loading_screen_resolves_all_five_enemies_when_lcu_puuid_uncached() -> None:
    from bannoobs.lcu import LocalLoLConnector

    conn = LocalLoLConnector()
    conn._current_summoner = {"puuid": "p-me", "riot_id": "Vyperr#5829"}
    conn._dynamic_champions = {43: "Karma", 106: "Volibear", 53: "Blitzcrank"}

    # Simula LCU session donde el 5to enemigo (Volibear) tiene PUUID pero LCU aún no devuelve su nombre
    session_mock = {
        "gameData": {
            "gameId": 5693297555,
            "gameMode": "CLASSIC",
            "queue": {"description": "Clasificatoria Solo/Dúo"},
            "teamOne": [{"puuid": "p-me", "championId": 43}],
            "teamTwo": [
                {"puuid": "p-en-1", "championId": 53, "riotIdGameName": "themehran", "riotIdTagLine": "night"},
                {"puuid": "p-en-5", "championId": 106},  # Sin nombre en session ni en caché de LCU
            ],
        }
    }
    live_mock = {
        "activePlayer": {"riotId": "Vyperr#5829"},
        "gameData": {"gameTime": 5, "gameMode": "CLASSIC"},
        "allPlayers": [
            {"riotId": "Vyperr#5829", "championName": "Karma", "team": "ORDER", "position": "TOP", "scores": {}},
            {"riotId": "themehran#night", "championName": "Blitzcrank", "team": "CHAOS", "position": "UTILITY", "scores": {}},
            {"riotId": "MajinBrolyy#NA1", "championName": "Volibear", "team": "CHAOS", "position": "JUNGLE", "scores": {}},
        ],
    }

    conn._lcu_get = lambda ep, timeout=1.8: session_mock if ep == "/lol-gameflow/v1/session" else None  # type: ignore[method-assign]
    conn._live_get = lambda ep, timeout=1.2: live_mock if ep == "/liveclientdata/allgamedata" else None  # type: ignore[method-assign]

    active = conn.fetch_active_match()
    assert active is not None
    enemies = [p for p in active["players"] if p["team"] == "ENEMY"]
    assert len(enemies) == 2
    assert {e["riot_id"] for e in enemies} == {"themehran#night", "MajinBrolyy#NA1"}


def test_remake_detection_adaptive_polling_and_backup(tmp_path: Path) -> None:
    engine = AppEngine(base_dir=tmp_path)
    api = DesktopAPI(engine)
    db = engine.db

    # Polling adaptativo según fase
    engine.current_phase = "Disconnected"
    assert engine._compute_poll_interval() == 6.0
    engine.current_phase = "ChampSelect"
    assert engine._compute_poll_interval() == 1.8
    engine.current_phase = "InProgress"
    engine.loading_waiting = False
    assert engine._compute_poll_interval() == 8.0

    # Partida 1 normal con reporte
    m1 = db.save_or_update_match(
        game_id="NA1-501",
        phase_recorded="EndOfGame",
        duration_sec=1800,
        win=False,
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-troll", "riot_id": "Troll#NA1", "team": "ALLY", "is_me": False, "champion": "Yasuo", "kills": 0, "deaths": 12, "assists": 1},
        ],
    )
    troll_id = [p["player_id"] for p in m1["participants"] if not p["is_me"]][0]
    db.add_incident(
        riot_id="Troll#NA1",
        player_id=troll_id,
        puuid="p-troll",
        match_id=m1["id"],
        game_id="NA1-501",
        champion="Yasuo",
        kda_text="0/12/1",
        categories=["Muerte intencional (Inting)"],
    )

    # Partida 2 es un REMAKE (71 segundos): debe marcar is_remake=True y NO contar como partida limpia
    m2 = db.save_or_update_match(
        game_id="NA1-502",
        phase_recorded="EndOfGame",
        duration_sec=71,
        win=False,
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-troll", "riot_id": "Troll#NA1", "team": "ALLY", "is_me": False, "champion": "Yone", "kills": 0, "deaths": 0, "assists": 0},
        ],
    )
    assert m2["is_remake"] is True
    p_after = db.get_player(troll_id)
    assert p_after["clean_encounters_after_last_report"] == 0

    # Backup atómico
    bkp = api.create_backup(open_in_explorer=False)
    assert bkp["ok"] is True
    assert Path(bkp["path"]).is_file()


def test_streamer_mode_hash_riot_id_is_rejected() -> None:
    from bannoobs.db import is_placeholder_riot_id
    from bannoobs.lcu import LocalLoLConnector

    assert is_placeholder_riot_id("#") is True
    assert is_placeholder_riot_id(" #NA1 ") is True
    assert LocalLoLConnector._compose_riot_id({"riotId": "#", "summonerName": "Yasuo", "championName": "Yasuo"}) == ""
    assert LocalLoLConnector._compose_riot_id({"riotId": "G01dM4n9#7137"}) == "G01dM4n9#7137"


def test_search_unreported_players_returns_match_history(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_unrep.db")
    db.save_or_update_match(
        game_id="NA1-888",
        phase_recorded="EndOfGame",
        duration_sec=1600,
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-unrep", "riot_id": "QuietTroll#NA1", "team": "ALLY", "is_me": False, "champion": "Teemo", "kills": 1, "deaths": 9, "assists": 2},
        ],
    )
    assert db.search_unreported_players("") == []
    found = db.search_unreported_players("quiet")
    assert len(found) == 1
    assert found[0]["riot_id"] == "QuietTroll#NA1"
    assert len(found[0]["recent_matches"]) == 1
    assert found[0]["recent_matches"][0]["game_id"] == "NA1-888"
    assert found[0]["recent_matches"][0]["kda_text"] == "1/9/2"


def test_toxicity_schedule_stats_heatmap(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_sched.db")
    db.add_incident(
        riot_id="Toxic1#NA1",
        categories=["Muerte intencional (Inting)"],
    )
    db.add_incident(
        riot_id="Toxic2#NA1",
        categories=["AFK / Se queda farmeando sin ayudar"],
    )
    sched = db.get_toxicity_schedule_stats()
    assert sched["total_incidents"] == 2
    assert len(sched["grid"]) == 7
    assert len(sched["grid"][0]) == 24
    assert sched["worst_hour"] is not None
    assert sched["worst_day"] is not None
    assert len(sched["by_block"]) == 4


def test_matchup_and_ban_stats_aggregation(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "test_matchups.db")
    db.save_or_update_match(
        game_id="NA1-901",
        phase_recorded="EndOfGame",
        duration_sec=1800,
        win=True,
        ally_bans=["Darius", "Zed"],
        enemy_bans=["Karma", "Yasuo"],
        enemy_role_bans={"TOP": "Karma", "MIDDLE": "Yasuo"},
        my_rank="Oro II · 64 LP",
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma", "position": "TOP", "kills": 8, "deaths": 2, "assists": 10},
            {"puuid": "en1", "riot_id": "MordeMain#NA1", "team": "ENEMY", "is_me": False, "champion": "Mordekaiser", "position": "TOP", "kills": 2, "deaths": 7, "assists": 3},
        ],
    )
    db.save_or_update_match(
        game_id="NA1-902",
        phase_recorded="EndOfGame",
        duration_sec=1900,
        win=False,
        ally_bans=["Darius"],
        enemy_bans=["Karma", "Twitch"],
        enemy_role_bans={"TOP": "Karma", "BOTTOM": "Twitch"},
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma", "position": "TOP", "kills": 4, "deaths": 4, "assists": 6},
            {"puuid": "en2", "riot_id": "Morde2#NA1", "team": "ENEMY", "is_me": False, "champion": "Mordekaiser", "position": "TOP", "kills": 6, "deaths": 3, "assists": 5},
        ],
    )
    st = db.get_matchup_and_ban_stats("TOP")
    assert st["total_matchup_games"] == 2
    assert st["most_faced"]["champion"] == "Mordekaiser"
    assert st["most_faced"]["my_kda_ratio"] == 4.67
    assert "winrate" not in st["most_faced"]
    # Solo el ban del TOP enemigo (Karma), NO el de BOTTOM (Twitch) ni MIDDLE (Yasuo)
    assert st["enemy_bans"] == [{"champion": "Karma", "count": 2}]
    assert st["ally_bans"][0] == {"champion": "Darius", "count": 2}


def test_champ_select_enemy_pick_to_ban_fallback_without_actor_cell() -> None:
    from bannoobs.lcu import LocalLoLConnector

    conn = LocalLoLConnector()
    conn._dynamic_champions = {86: "Garen", 122: "Darius", 43: "Karma", 29: "Twitch"}
    cs_mock = {
        "localPlayerCellId": 0,
        "timer": {"phase": "FINALIZATION"},
        "myTeam": [{"cellId": 0, "championId": 43, "assignedPosition": "top"}],
        "theirTeam": [
            {"cellId": 5, "championId": 86},  # Garen (TOP)
            {"cellId": 6, "championId": 29},  # Twitch (BOTTOM)
        ],
        "bans": {"myTeamBans": [122], "theirTeamBans": [43, 122]},
        "actions": [],  # Sin actorCellId para bans enemigos
    }
    conn._lcu_get = lambda ep, timeout=1.8: cs_mock if ep == "/lol-champ-select/v1/session" else None  # type: ignore[method-assign]
    res = conn.fetch_champ_select()
    assert res is not None
    assert res["enemy_pick_to_ban"]["Garen"] == "Karma"
    assert res["enemy_pick_to_ban"]["Twitch"] == "Darius"


def test_updater_version_comparison() -> None:
    from bannoobs.updater import is_newer_version, parse_version

    assert parse_version("v1.2.0") == (1, 2, 0)
    assert is_newer_version("v1.1.0", "1.0.0") is True
    assert is_newer_version("v1.0.0", "1.0.0") is False
    assert is_newer_version("v0.9.9", "1.0.0") is False


def test_lp_parsing_progression_and_trend_projection(tmp_path: Path) -> None:
    from bannoobs.db import format_total_lp_to_rank, parse_rank_to_total_lp

    assert parse_rank_to_total_lp("Bronce III · 6 LP") == 506
    assert parse_rank_to_total_lp("Bronce IV · 85 LP") == 485
    assert format_total_lp_to_rank(506) == "Bronce III · 6 LP"

    db = BanNoobsDB(tmp_path / "test_lp.db")
    db.save_or_update_match(
        game_id="LP-1",
        phase_recorded="EndOfGame",
        duration_sec=1600,
        win=True,
        my_rank="Bronce IV · 70 LP",
        lp_before=446,
        lp_after=470,
        lp_delta=24,
        players_payload=[{"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"}],
    )
    db.save_or_update_match(
        game_id="LP-2",
        phase_recorded="EndOfGame",
        duration_sec=1700,
        win=True,
        my_rank="Bronce IV · 95 LP",
        lp_before=470,
        lp_after=495,
        lp_delta=25,
        players_payload=[{"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"}],
    )
    stats = db.get_lp_progression_stats()
    assert len(stats["points"]) == 2
    assert stats["avg_win_lp"] == 24.5
    assert stats["trend_direction"] == "up"
    assert len(stats["trend_line"]) == 5
    assert stats["projected_delta_5"] > 0


def test_split_databases_reports_db_independent_from_user_db(tmp_path: Path) -> None:
    db = BanNoobsDB(tmp_path / "data")
    assert (tmp_path / "data" / "reports.db").is_file()
    assert (tmp_path / "data" / "user.db").is_file()

    db.save_or_update_match(
        game_id="SPLIT-1",
        phase_recorded="EndOfGame",
        duration_sec=1500,
        win=False,
        my_rank="Bronce IV · 80 LP",
        players_payload=[
            {"puuid": "me", "riot_id": "Vyperr#5829", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-bad", "riot_id": "SplitTroll#NA1", "team": "ALLY", "is_me": False, "champion": "Yasuo", "kills": 0, "deaths": 14, "assists": 0},
        ],
    )
    db.add_incident(
        riot_id="SplitTroll#NA1",
        puuid="p-bad",
        game_id="SPLIT-1",
        champion="Yasuo",
        kda_text="0/14/0",
        categories=["Muerte intencional (Inting)"],
        severity=3,
    )

    # Borrar user.db por completo y verificar que reports.db conserva intacto el jugador reportado
    (tmp_path / "data" / "user.db").unlink()
    db_reopened = BanNoobsDB(tmp_path / "data")
    reported = db_reopened.list_reported_players()
    assert len(reported) == 1
    assert reported[0]["riot_id"] == "SplitTroll#NA1"
    assert reported[0]["incident_count"] == 1
    assert db_reopened.list_matches() == []


def test_multi_server_isolation_na1_and_la1(tmp_path: Path) -> None:
    engine = AppEngine(base_dir=tmp_path, default_region="NA1")
    api = DesktopAPI(engine)

    # Reportar un jugador en NA1
    api.submit_report(
        {
            "riot_id": "NATroll#NA1",
            "puuid": "p-na-1",
            "game_id": "NA1-1",
            "team": "ALLY",
            "champion": "Yasuo",
            "kda_text": "0/10/0",
            "categories": ["Muerte intencional (Inting)"],
            "severity": 3,
        }
    )
    assert len(api.list_reported_players()) == 1
    assert (tmp_path / "data" / "NA1" / "reports.db").is_file()

    # Cambiar a LAN (LA1): debe estar completamente vacío e independiente de NA1
    st_lan = api.switch_region("LA1")
    assert st_lan["region"] == "LA1"
    assert len(api.list_reported_players()) == 0
    assert (tmp_path / "data" / "LA1" / "reports.db").is_file()

    # Reportar un jugador en LA1 y volver a NA1
    api.submit_report(
        {
            "riot_id": "LANTroll#LAN",
            "puuid": "p-lan-1",
            "game_id": "LA1-1",
            "team": "ALLY",
            "champion": "Teemo",
            "kda_text": "0/12/0",
            "categories": ["AFK / Se queda farmeando sin ayudar"],
            "severity": 2,
        }
    )
    assert len(api.list_reported_players()) == 1
    assert api.list_reported_players()[0]["riot_id"] == "LANTroll#LAN"

    api.switch_region("NA1")
    na_list = api.list_reported_players()
    assert len(na_list) == 1
    assert na_list[0]["riot_id"] == "NATroll#NA1"


def test_apply_riot_sanction_feedback_and_category_mapping(tmp_path):
    """La detección automática de sanciones marca jugadores en reports.db (reportados o no) y omite anónimos."""
    from bannoobs.lcu import LocalLoLConnector

    db = BanNoobsDB(tmp_path)
    # 1) Jugador ya presente solo en user.db (no reportado aún)
    db.upsert_player(riot_id="SilentAfk#NA1", puuid="p-afk-1")
    res = db.apply_riot_sanction_feedback(
        riot_id="SilentAfk#NA1",
        puuid="p-afk-1",
        reason=LocalLoLConnector._normalize_feedback_category("LEAVING_AFK"),
        transgression_id="tid-afk-1",
    )
    assert res["applied"] is True
    assert res["was_already_reported"] is False
    assert res["player"]["riot_sanctioned"] is True
    assert res["player"]["riot_sanction_count"] == 1
    assert res["player"]["riot_sanction_reason"] == "AFK / Inactividad"

    # 2) Repetir el mismo transgression_id no vuelve a aplicarlo
    res_dup = db.apply_riot_sanction_feedback(
        riot_id="SilentAfk#NA1",
        puuid="p-afk-1",
        reason="AFK / Inactividad",
        transgression_id="tid-afk-1",
    )
    assert res_dup["applied"] is False
    assert res_dup["already_marked"] is True
    assert res_dup["player"]["riot_sanction_count"] == 1

    # 3) Un transgression_id distinto (otro motivo) incrementa el contador y acumula motivos
    res_second = db.apply_riot_sanction_feedback(
        riot_id="SilentAfk#NA1",
        puuid="p-afk-1",
        reason="Sabotaje / Conducta antideportiva",
        transgression_id="tid-grief-2",
    )
    assert res_second["applied"] is True
    assert res_second["player"]["riot_sanction_count"] == 2
    assert res_second["player"]["riot_sanction_reason"] == "AFK / Inactividad + Sabotaje / Conducta antideportiva"

    # 4) Un tercer transgression_id distinto (mismo motivo AFK) suma 3 sin duplicar el texto
    res_third = db.apply_riot_sanction_feedback(
        riot_id="SilentAfk#NA1",
        puuid="p-afk-1",
        reason="AFK / Inactividad",
        transgression_id="tid-afk-3",
    )
    assert res_third["applied"] is True
    assert res_third["player"]["riot_sanction_count"] == 3
    assert res_third["player"]["riot_sanction_reason"] == "AFK / Inactividad + Sabotaje / Conducta antideportiva"

    # 3) Notificación anónima sin PUUID ni Riot ID real no crea basura
    res_anon = db.apply_riot_sanction_feedback(riot_id="", puuid=None, reason="AFK / Inactividad")
    assert res_anon["applied"] is False
    assert res_anon["anonymous"] is True


def test_fetch_reporter_feedback_parsing(monkeypatch):
    """El lector LCU normaliza el payload de /lol-player-behavior/v1/reporter-feedback."""
    from bannoobs.lcu import LocalLoLConnector

    conn = LocalLoLConnector()
    conn._creds = object()  # type: ignore[assignment]
    monkeypatch.setattr(
        conn,
        "_lcu_get",
        lambda path, timeout=1.5: [
            {
                "id": "fb-99",
                "offenderPuuid": "puuid-off-99",
                "gameName": "ToxicGuy",
                "tagLine": "NA1",
                "category": "INTENTIONAL_FEEDING",
                "gameId": 56999888,
            }
        ]
        if path == "/lol-player-behavior/v1/reporter-feedback"
        else None,
    )
    items = conn.fetch_reporter_feedback()
    assert len(items) == 1
    assert items[0]["feedback_id"] == "fb-99"
    assert items[0]["puuid"] == "puuid-off-99"
    assert items[0]["riot_id"] == "ToxicGuy#NA1"
    assert items[0]["reason"] == "Muerte intencional (Inting)"
    assert items[0]["game_id"] == "56999888"

    # También debe parsear un dict singular de /lol-player-messaging/v1/notification con texto en español
    monkeypatch.setattr(
        conn,
        "_lcu_get",
        lambda path, timeout=1.5: {
            "id": "msg-55",
            "type": "REPORTER_FEEDBACK",
            "body": "Gracias a tu reporte, sancionamos a PlayerOne #NA1, que participó en una de tus partidas recientes, por sabotear al equipo.",
        }
        if path == "/lol-player-messaging/v1/notification"
        else None,
    )
    items2 = conn.fetch_reporter_feedback()
    assert len(items2) == 1
    assert items2[0]["riot_id"] == "PlayerOne#NA1"
    assert items2[0]["reason"] == "Sabotaje / Conducta antideportiva"

    # Formato oficial /lol-remedy/v1/remedy-notifications (JSON string dentro de message + offenderPuuid)
    monkeypatch.setattr(conn, "_lookup_riot_id_by_puuid", lambda p: "PlayerTwo#NA1" if p == "puuid-zen" else "")
    monkeypatch.setattr(
        conn,
        "_lcu_get",
        lambda path, timeout=1.5: [
            {
                "mailId": "mail-remedy-1",
                "state": "NEW",
                "createdAt": 1797873342000,
                "message": '{"offenderPuuid":"puuid-zen","transgressionType":"AWAY_FROM_KEYBOARD","transgressionId":"tr-1","didReportOffender":true}',
            },
            {
                "mailId": "mail-remedy-2",
                "state": "NEW",
                "createdAt": 1797873343000,
                "message": '{"offenderPuuid":"puuid-zen","transgressionType":"GAMEPLAY_VIOLATION","transgressionId":"tr-2","didReportOffender":true}',
            },
        ]
        if path == "/lol-remedy/v1/remedy-notifications"
        else None,
    )
    items3 = conn.fetch_reporter_feedback()
    assert len(items3) == 2
    assert items3[0]["feedback_id"] == "tr-1"
    assert items3[0]["transgression_id"] == "tr-1"
    assert items3[0]["puuid"] == "puuid-zen"
    assert items3[0]["riot_id"] == "PlayerTwo#NA1"
    assert items3[0]["reason"] == "AFK / Inactividad"
    assert items3[1]["reason"] == "Sabotaje / Conducta antideportiva"


def test_autostart_command_and_mutex():
    """El módulo de inicio automático genera el comando --watch-lol y el mutex impide duplicados."""
    import ctypes
    from bannoobs.autostart import WATCHER_FLAG, acquire_mutex, build_watcher_registry_cmd, is_mutex_active

    cmd = build_watcher_registry_cmd()
    assert WATCHER_FLAG in cmd

    test_mutex = "Local\\BanNoobsUnitTestMutex_9911"
    h1, ok1 = acquire_mutex(test_mutex)
    assert ok1 is True
    assert is_mutex_active(test_mutex) is True
    h2, ok2 = acquire_mutex(test_mutex)
    assert ok2 is False
    assert h2 is None
    if h1:
        ctypes.windll.kernel32.CloseHandle(h1)
    assert is_mutex_active(test_mutex) is False


def test_optional_local_extension_loader(tmp_path):
    """Sin extensión local el cargador devuelve None; si existe data/local_ext/ext.py la carga."""
    eng_clean = AppEngine(base_dir=tmp_path / "clean")
    assert eng_clean.get_local_extension_bundle() is None
    assert eng_clean.call_local_extension("ping", {}) is None

    ext_dir = tmp_path / "with_ext" / "data" / "local_ext"
    ext_dir.mkdir(parents=True, exist_ok=True)
    (ext_dir / "ext.py").write_text(
        "def get_ui_bundle(engine): return {'tab_id': 'demo', 'tab_label': 'Demo', 'panel_html': '', 'script_js': ''}\n"
        "def handle_action(engine, action, payload): return {'ok': True, 'action': action}\n",
        encoding="utf-8",
    )
    eng_ext = AppEngine(base_dir=tmp_path / "with_ext")
    bundle = eng_ext.get_local_extension_bundle()
    assert bundle is not None and bundle["tab_id"] == "demo"
    assert eng_ext.call_local_extension("ping", {}) == {"ok": True, "action": "ping"}


def test_streamer_mode_repeat_offender_detected_by_puuid_on_loading_screen(tmp_path):
    """Un reincidente en Modo Streamer (sin Riot ID en carga, pero con PUUID) dispara alerta desde pantalla de carga."""
    from bannoobs.lcu import LocalLoLConnector

    db = BanNoobsDB(tmp_path)
    # 1) Reportar previamente a StreamerPlayer#7137 con su PUUID
    db.add_incident(
        riot_id="StreamerPlayer#7137",
        puuid="puuid-streamer-7137",
        game_id="OLD-GAME-1",
        team="ENEMY",
        champion="Yasuo",
        kda_text="1/10/2",
        categories=["AFK / Se queda farmeando sin ayudar"],
        severity=2,
    )

    # 2) Simular LCU session en pantalla de carga con Modo Streamer (sin nombre, solo PUUID)
    conn = LocalLoLConnector()
    conn._creds = object()  # type: ignore[assignment]
    conn._current_summoner = {"puuid": "puuid-me", "riot_id": "TestUser#NA1"}
    conn._dynamic_champions = {43: "Karma", 145: "Kai'Sa", 157: "Yasuo"}
    conn.ensure_champion_map = lambda: None  # type: ignore[method-assign]
    conn._lookup_riot_id_by_puuid = lambda puuid: ""  # type: ignore[method-assign]
    conn._lcu_get = lambda path, timeout=1.5: (  # type: ignore[method-assign]
        {
            "gameData": {
                "gameId": 5700190990,
                "gameMode": "CLASSIC",
                "queue": {"description": "Clasificatoria Solo/Dúo"},
                "teamOne": [{"puuid": "puuid-me", "championId": 43, "riotId": "TestUser#NA1"}],
                "teamTwo": [
                    {"puuid": "puuid-streamer-7137", "championId": 145, "riotId": ""},
                    {"puuid": "puuid-unknown-streamer", "championId": 157, "riotId": ""},
                ],
            }
        }
        if path == "/lol-gameflow/v1/session"
        else None
    )
    conn._live_get = lambda path, timeout=1.5: (  # type: ignore[method-assign]
        [
            {"riotId": "TestUser#NA1", "summonerName": "TestUser", "team": "ORDER", "championName": "Karma"},
            {"riotId": "#", "summonerName": "Kai'Sa", "team": "CHAOS", "championName": "Kai'Sa"},
            {"riotId": "#", "summonerName": "Yasuo", "team": "CHAOS", "championName": "Yasuo"},
        ]
        if path == "/liveclientdata/playerlist"
        else None
    )

    active = conn.fetch_active_match()
    assert active is not None
    match = db.save_or_update_match(
        game_id=active["game_id"],
        players_payload=active["players"],
        phase_recorded="InProgress",
    )

    # Debe alertar al reincidente en Modo Streamer con su Riot ID real y NO crear 'Jugador' para el desconocido
    assert len(match["enemy_alerts"]) == 1
    assert match["enemy_alerts"][0]["riot_id"] == "StreamerPlayer#7137"
    rids = [p["riot_id"] for p in match["participants"]]
    assert "StreamerPlayer#7137" in rids
    assert "Jugador" not in rids


def test_firebase_sync_offline_default_and_value_codec(tmp_path):
    """Por defecto viene listo para iniciar sesión pero sin sesión activa (100% local hasta login); el codec preserva tipos."""
    from bannoobs.firebase_sync import FirebaseSyncClient, _from_fs_value, _to_fs_value

    client = FirebaseSyncClient(tmp_path)
    st = client.get_status()
    assert st["configured"] is True
    assert st["signed_in"] is False

    sample = {
        "riot_id": "Test#NA1",
        "severity": 3,
        "sanctioned": True,
        "tags": ["Inting", "AFK"],
    }
    encoded = _to_fs_value(sample)
    decoded = _from_fs_value(encoded)
    assert decoded == sample


def test_familiar_unreported_players_and_playstyle_tags(tmp_path):
    """Jugadores no reportados de partidas previas aparecen en familiar_players con etiquetas según sus estadísticas."""
    db = BanNoobsDB(tmp_path)
    # Partida 1 (pasada): 3 jugadores con estilos muy distintos, ninguno reportado
    db.save_or_update_match(
        game_id="HIST-1",
        phase_recorded="EndOfGame",
        duration_sec=1900,
        players_payload=[
            {"puuid": "p-me", "riot_id": "Me#NA1", "team": "ALLY", "is_me": True, "champion": "Karma", "kills": 5, "deaths": 2, "assists": 10},
            {"puuid": "p-carry", "riot_id": "KillerCarry#NA1", "team": "ALLY", "is_me": False, "champion": "Jinx", "kills": 14, "deaths": 2, "assists": 7, "cs": 230, "damage_dealt": 38000},
            {"puuid": "p-sup", "riot_id": "HelperSup#NA1", "team": "ALLY", "is_me": False, "champion": "Nami", "kills": 1, "deaths": 3, "assists": 21, "cs": 25, "damage_dealt": 9000},
            {"puuid": "p-feeder", "riot_id": "DiesALot#NA1", "team": "ENEMY", "is_me": False, "champion": "Yasuo", "kills": 3, "deaths": 12, "assists": 2, "cs": 140, "damage_dealt": 12000},
        ],
    )

    # Partida 2 (nueva, en pantalla de carga): volvemos a cruzarnos con los 3
    m2 = db.save_or_update_match(
        game_id="LIVE-2",
        phase_recorded="InProgress",
        players_payload=[
            {"puuid": "p-me", "riot_id": "Me#NA1", "team": "ALLY", "is_me": True, "champion": "Karma"},
            {"puuid": "p-carry", "riot_id": "KillerCarry#NA1", "team": "ENEMY", "is_me": False, "champion": "Caitlyn"},
            {"puuid": "p-sup", "riot_id": "HelperSup#NA1", "team": "ALLY", "is_me": False, "champion": "Lulu"},
            {"puuid": "p-feeder", "riot_id": "DiesALot#NA1", "team": "ALLY", "is_me": False, "champion": "Yone"},
        ],
    )

    assert len(m2["ally_alerts"]) == 0
    assert len(m2["enemy_alerts"]) == 0
    fams = {p["riot_id"]: p["prior_playstyle"] for p in m2["familiar_players"]}
    assert set(fams.keys()) == {"KillerCarry#NA1", "HelperSup#NA1", "DiesALot#NA1"}

    carry_labels = [t["label"] for t in fams["KillerCarry#NA1"]["tags"]]
    sup_labels = [t["label"] for t in fams["HelperSup#NA1"]["tags"]]
    feeder_labels = [t["label"] for t in fams["DiesALot#NA1"]["tags"]]

    assert any("Asesino" in lbl for lbl in carry_labels)
    assert any("Ayuda" in lbl for lbl in sup_labels)
    assert any("Muere mucho" in lbl for lbl in feeder_labels)


def test_unicode_riot_id_lookup_and_incident_dedup(tmp_path):
    """Nombres con caracteres no-ASCII (ej. griego) se encuentran por riot_id_norm y no duplican incidentes por game_id."""
    db = BanNoobsDB(tmp_path)
    rid = "Κόψτε τους όλους#H20"
    db.add_incident(riot_id=rid, puuid="p-greek-1", game_id="5699989187", categories=["Muerte intencional (Inting)"])
    db.add_incident(riot_id=rid, puuid="p-greek-1", game_id="5699989187", categories=["Muerte intencional (Inting)"])

    found = db.find_reported_player(puuid="p-greek-1", riot_id=rid)
    assert found is not None
    assert found["riot_id"] == rid
    assert len(db.list_reported_players(search=rid)) == 1

    removed = db.deduplicate_same_match_incidents()
    assert removed == 1
    after = db.find_reported_player(puuid="p-greek-1")
    assert after is not None and after["incident_count"] == 1























