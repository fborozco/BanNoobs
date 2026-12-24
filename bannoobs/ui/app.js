/* Lógica de interfaz para BanNoobs (conectada al motor Python local vía pywebview.api) */

const REASON_PRESETS = [
  "Muerte intencional (Inting)",
  "AFK / Se queda farmeando sin ayudar",
  "No hace nada / Ausente en peleas",
  "Sabotaje / Trolleo deliberado",
  "Abuso verbal / Toxicidad",
  "Venta de ítems / Rendición hostil",
];

const REASON_COLORS = {
  "Muerte intencional (Inting)": "#e84057",
  "AFK / Se queda farmeando sin ayudar": "#f59e0b",
  "No hace nada / Ausente en peleas": "#a855f7",
  "Sabotaje / Trolleo deliberado": "#f97316",
  "Abuso verbal / Toxicidad": "#38bdf8",
  "Venta de ítems / Rendición hostil": "#ec4899",
};

const SANCTION_REASON_PRESETS = [
  "AFK / Inactividad",
  "Muerte intencional (Inting)",
  "Sabotaje / Conducta antideportiva",
  "Abuso verbal / Chat",
  "Sanción sin motivo específico",
];

const FALLBACK_COLORS = ["#0ac8b9", "#84cc16", "#eab308", "#6366f1"];

let appReady = false;
let liveState = null;
let lastKnownPhase = null;
let lastKnownRegion = null;
let lastAutoSanctionSeq = 0;
let lastTopSig = "";
let lastLiveSig = "";
let updateBannerDismissed = false;
let activeTab = "reported";
let activeReasonFilter = "";
let unreportedSearchCache = new Map();
let analyticsMetric = "incidents";
let cachedScheduleStats = null;
let matchupRoleFilter = "TOP";
let csIntelCacheRole = null;
let csIntelCacheData = null;
let championIconCache = {};
let modalContext = null;
let selectedReasons = new Set(["Muerte intencional (Inting)"]);
let selectedSeverity = 2;
let sanctionModalContext = null;
let selectedSanctionReason = "AFK / Inactividad";

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 3200);
}

function formatDuration(sec) {
  const s = Number(sec || 0);
  if (s <= 0) return "";
  const m = Math.floor(s / 60);
  const rem = s % 60;
  return `${m}m ${String(rem).padStart(2, "0")}s`;
}

function champInitials(name) {
  const clean = (name || "?").trim();
  return clean.slice(0, 3).toUpperCase();
}

/* -------------------- POLLING DEL MOTOR PYTHON -------------------- */

async function refreshLiveState(forceRender = false) {
  if (!window.pywebview || !window.pywebview.api) return;
  try {
    const state = await window.pywebview.api.get_live_state();
    const prevPhase = lastKnownPhase;
    const prevRegion = lastKnownRegion;
    lastKnownPhase = state.phase;
    lastKnownRegion = state.region;
    liveState = state;

    // Si cambió de servidor automáticamente (ej. NA1 -> LA1), recargar la pestaña activa
    if (prevRegion !== null && state.region && state.region !== prevRegion) {
      csIntelCacheRole = null;
      csIntelCacheData = null;
      showToast(`🌎 Servidor detectado: ${state.region_label || state.region}`);
      if (activeTab === "reported") loadReportedPlayersTab();
      if (activeTab === "matches") loadMatchesHistoryTab();
      if (activeTab === "analytics") loadAnalyticsTab();
      if (activeTab === "matchups") loadMatchupsTab();
    }

    // Notificar automáticamente si BanNoobs leyó un popup de sanción de Riot
    if (state.auto_sanction_notice && state.auto_sanction_notice.seq > lastAutoSanctionSeq) {
      lastAutoSanctionSeq = state.auto_sanction_notice.seq;
      showToast(
        `⚖️ Sanción Riot detectada automáticamente: ${state.auto_sanction_notice.riot_id} (${state.auto_sanction_notice.reason})`
      );
      if (activeTab === "reported") loadReportedPlayersTab();
      if (typeof window.__onLocalExtEvent === "function") window.__onLocalExtEvent("sanction_detected", state);
    }

    // Cambiar automáticamente a 'Partida Actual / Post-Partida' al entrar en ChampSelect, Pantalla de Carga o Fin de Partida
    const autoLivePhases = new Set(["ChampSelect", "GameStart", "InProgress", "EndOfGame"]);
    if (prevPhase !== null && state.phase !== prevPhase && autoLivePhases.has(state.phase) && activeTab !== "live") {
      switchTab("live");
    }

    // Evitar redibujar el DOM si nada cambió respecto al último ciclo
    const topSig = JSON.stringify([
      state.client_connected,
      state.phase,
      state.region,
      state.my_rank,
      state.version,
      state.update_info ? [state.update_info.available, state.update_info.latest] : null,
      state.stats,
      state.alert_banner ? state.alert_banner.id : null,
    ]);
    if (forceRender || topSig !== lastTopSig) {
      lastTopSig = topSig;
      renderTopStatus(state);
    }

    const liveSig = JSON.stringify([
      state.phase,
      state.loading_waiting,
      state.manual_match_view,
      state.champ_select,
      state.current_match,
    ]);
    if (forceRender || liveSig !== lastLiveSig) {
      lastLiveSig = liveSig;
      renderLiveMatchTab(state);
    }
  } catch (err) {
    console.error("Error consultando estado:", err);
  }
}

function renderTopStatus(state) {
  const pill = document.getElementById("phaseStatusPill");
  const txt = document.getElementById("phaseStatusText");
  pill.className = "phase-pill";
  if (state.phase === "InProgress" || state.phase === "GameStart") {
    pill.classList.add("active-game");
  } else if (state.phase === "EndOfGame" || state.phase === "WaitingForStats" || state.phase === "PreEndOfGame") {
    pill.classList.add("postgame");
  } else if (state.client_connected) {
    pill.classList.add("connected");
  }
  txt.textContent = state.phase_label;

  const regSel = document.getElementById("regionSelect");
  if (regSel && state.region) {
    if (!Array.from(regSel.options).some((o) => o.value === state.region)) {
      const opt = document.createElement("option");
      opt.value = state.region;
      opt.textContent = `🌎 ${state.region_label || state.region}`;
      regSel.appendChild(opt);
    }
    regSel.value = state.region;
  }

  const rankPill = document.getElementById("rankBadgePill");
  if (rankPill) {
    if (state.my_rank) {
      rankPill.textContent = `🏆 ${state.my_rank}`;
      rankPill.classList.remove("hidden");
    } else {
      rankPill.classList.add("hidden");
    }
  }

  document.getElementById("badgeReportedCount").textContent = state.stats.reported_players;
  document.getElementById("badgeMatchesCount").textContent = state.stats.tracked_matches;

  const verLabel = document.getElementById("appVersionLabel");
  if (verLabel && state.version) {
    verLabel.textContent = `v${state.version}`;
  }

  const updBanner = document.getElementById("updateBanner");
  if (updBanner) {
    const upd = state.update_info || {};
    if (upd.available && !updateBannerDismissed) {
      document.getElementById("updateBannerText").textContent = `✨ Nueva versión v${upd.latest} disponible (tienes v${upd.current})`;
      updBanner.classList.remove("hidden");
    } else {
      updBanner.classList.add("hidden");
    }
  }

  const banner = document.getElementById("alertBanner");
  if (state.alert_banner) {
    banner.classList.remove("hidden");
    banner.classList.toggle("warning", state.alert_banner.level === "warning");
    document.getElementById("alertTitle").textContent = state.alert_banner.title;
    document.getElementById("alertMessage").textContent = state.alert_banner.message;
  } else {
    banner.classList.add("hidden");
  }
}

function renderLiveMatchTab(state) {
  const csNotice = document.getElementById("champSelectNotice");
  const loadingWait = document.getElementById("loadingWaitingNotice");
  const emptyBox = document.getElementById("emptyLiveState");
  const workspace = document.getElementById("matchWorkspace");

  const inChampSelect = state.phase === "ChampSelect" && !state.manual_match_view;
  const inLoadingWait =
    Boolean(state.loading_waiting) &&
    (state.phase === "GameStart" || state.phase === "InProgress" || state.phase === "Reconnect") &&
    !state.manual_match_view;

  // 1. Selección y Baneo: mostrar únicamente Matchups del rol y Campeones más baneados
  if (inChampSelect) {
    csNotice.classList.remove("hidden");
    loadingWait.classList.add("hidden");
    emptyBox.classList.add("hidden");
    workspace.classList.add("hidden");

    const cs = state.champ_select;
    const titleEl = document.getElementById("champSelectPhaseTitle");
    titleEl.textContent =
      cs && cs.phase_detail
        ? `🛡️ Selección de Campeones — ${cs.phase_detail}`
        : "🛡️ Fase de Bloqueo y Selección de Campeones";
    renderChampSelectIntel(cs);
    return;
  }

  csNotice.classList.add("hidden");

  // 2. Si acaba de iniciar la pantalla de carga y aún no llegan los 10 Riot IDs reales, esperar limpiamente
  if (inLoadingWait) {
    loadingWait.classList.remove("hidden");
    emptyBox.classList.add("hidden");
    workspace.classList.add("hidden");
    return;
  }
  loadingWait.classList.add("hidden");

  const match = state.current_match;
  if (!match || !match.participants || match.participants.length === 0) {
    emptyBox.classList.remove("hidden");
    workspace.classList.add("hidden");
    return;
  }

  emptyBox.classList.add("hidden");
  workspace.classList.remove("hidden");

  const histBanner = document.getElementById("historicalViewBanner");
  if (histBanner) {
    histBanner.classList.toggle("hidden", !state.manual_match_view);
  }

  document.getElementById("matchQueueBadge").textContent = match.queue_name || "League of Legends";
  const isEog =
    match.phase_recorded === "EndOfGame" ||
    state.phase === "EndOfGame" ||
    Boolean(state.manual_match_view);
  document.getElementById("matchPhaseBadge").textContent = isEog
    ? `Partida Finalizada ${formatDuration(match.duration_sec) ? "· " + formatDuration(match.duration_sec) : ""}`
    : "Pantalla de Carga / En Partida";

  const resBadge = document.getElementById("matchResultBadge");
  if (match.is_remake) {
    resBadge.className = "tag tag-remake";
    resBadge.textContent = "REMAKE";
  } else if (match.win === 1) {
    resBadge.className = "tag tag-win";
    resBadge.textContent = "VICTORIA";
  } else if (match.win === 0) {
    resBadge.className = "tag tag-loss";
    resBadge.textContent = "DERROTA";
  } else {
    resBadge.className = "tag hidden";
  }

  document.getElementById("matchGameIdText").textContent = match.game_id ? `Match ID: ${match.game_id}` : "";
  document.getElementById("matchHeadline").textContent = isEog
    ? "Resumen Post-Partida — Marca con 1 clic quién dañó tu partida"
    : "Verificación de Reincidentes en Pantalla de Carga";

  const spotContainer = document.getElementById("repeatOffendersDetailBox");
  const loadingCleanNotice = document.getElementById("loadingCleanNotice");
  const teamsGrid = document.getElementById("matchTeamsGrid");

  const spots = [
    ...(match.ally_alerts || []).map((p) => ({ ...p, spotKind: "ALLY" })),
    ...(match.enemy_alerts || []).map((p) => ({ ...p, spotKind: "ENEMY" })),
  ];
  const familiars = (match.familiar_players || []).slice();

  function renderPlaystyleTagsHtml(ps) {
    if (!ps || !ps.tags || ps.tags.length === 0) return "";
    return ps.tags
      .map((t) => `<span class="playstyle-pill tone-${escapeHtml(t.tone || "neutral")}">${escapeHtml(t.label)}</span>`)
      .join(" ");
  }

  // FASE 2 (Pantalla de Carga / En Partida): mostrar reincidentes + jugadores conocidos de partidas anteriores
  if (!isEog) {
    teamsGrid.classList.add("hidden");
    if (spots.length === 0 && familiars.length === 0) {
      spotContainer.classList.add("hidden");
      spotContainer.innerHTML = "";
      loadingCleanNotice.classList.remove("hidden");
    } else {
      loadingCleanNotice.classList.add("hidden");
      spotContainer.classList.remove("hidden");
      const partsHtml = [];

      if (spots.length === 0) {
        partsHtml.push(`
          <div class="clean-mini-strip">
            ✅ <strong>Sin jugadores reportados en esta partida</strong> — pero ya has jugado antes con ${familiars.length} jugador(es) abajo:
          </div>
        `);
      }

      if (spots.length > 0) {
        partsHtml.push(
          spots
            .map((p) => {
              const lastInc = (p.prior_incidents || [])[0] || {};
              const cats = (lastInc.categories || []).join(", ");
              const aliasTxt =
                p.previous_names && p.previous_names.length > 0
                  ? ` · <strong>¡Se cambió el nombre!</strong> Antes era: <code>${escapeHtml(p.previous_names.join(", "))}</code>`
                  : "";
              const sCnt = Number(p.riot_sanction_count || 0) > 1 ? ` ×${p.riot_sanction_count}` : "";
              const sanctionTxt = p.riot_sanctioned
                ? ` · <span class="badge-sanctioned">⚖️ SANCIONADO POR RIOT${sCnt}${p.riot_sanction_reason ? " (" + escapeHtml(p.riot_sanction_reason) + ")" : ""}</span>`
                : "";
              const cleanTxt =
                p.clean_encounters_after_last_report > 0 && p.last_clean_encounter
                  ? ` · <span class="badge-clean">🟢 Último encuentro limpio: ${escapeHtml(p.last_clean_encounter.champion)} ${escapeHtml(p.last_clean_encounter.kda_text)}</span>`
                  : "";
              const mutedTxt = p.alert_muted
                ? ` · <span class="badge-muted">👁️ En observación</span>`
                : "";
              const ps = p.prior_playstyle;
              const psTags = ps && ps.prior_match_count > 0 ? `<div class="playstyle-row">${renderPlaystyleTagsHtml(ps)} <span class="muted-small">Prom. previo: <strong>${escapeHtml(ps.kda_summary || "—")}</strong></span></div>` : "";
              return `
                <div class="spotlight-card ${p.spotKind === "ENEMY" ? "enemy-spot" : ""}">
                  <div>
                    <div class="spotlight-title">
                      ${p.spotKind === "ALLY" ? "🚨 ¡CUIDADO EN TU EQUIPO!" : "⚠️ En equipo rival:"}
                      ${escapeHtml(p.riot_id)} (${escapeHtml(p.champion)}) — ${p.prior_incident_count} reporte(s) previo(s)
                    </div>
                    <div class="spotlight-sub">
                      Último antecedente (${escapeHtml((lastInc.created_at || "").slice(0, 10))}, ${escapeHtml(lastInc.champion || "Campeón")} ${escapeHtml(lastInc.kda_text || "")}):
                      <strong>${escapeHtml(cats)}</strong>${lastInc.details ? " — “" + escapeHtml(lastInc.details) + "”" : ""}
                      ${aliasTxt}${sanctionTxt}${cleanTxt}${mutedTxt}
                    </div>
                    ${psTags}
                  </div>
                </div>
              `;
            })
            .join("")
        );
      }

      if (familiars.length > 0) {
        partsHtml.push(`<div class="familiar-section-title">👋 Jugadores conocidos de partidas anteriores (${familiars.length})</div>`);
        partsHtml.push(
          familiars
            .map((p) => {
              const ps = p.prior_playstyle || {};
              const lm = ps.last_match;
              const isAlly = p.team === "ALLY";
              const teamBadge = isAlly
                ? `<span class="tag tag-blue">🟦 En tu equipo</span>`
                : `<span class="tag tag-loss">🟥 En equipo rival</span>`;
              const lastTxt = lm
                ? `Última vez (${escapeHtml(lm.date)}): <strong>${escapeHtml(lm.champion)}</strong> (${escapeHtml(lm.kda_text)})`
                : "";
              return `
                <div class="spotlight-card familiar-spot ${isAlly ? "familiar-ally" : "familiar-enemy"}">
                  <div style="width:100%;">
                    <div class="spotlight-title" style="display:flex; align-items:center; gap:8px; flex-wrap:wrap;">
                      ${teamBadge}
                      <span>${escapeHtml(p.riot_id)} (${escapeHtml(p.champion)})</span>
                      <span class="tag tag-outline">${ps.prior_match_count || 1} partida(s) previa(s)</span>
                    </div>
                    <div class="playstyle-row" style="margin-top:6px;">
                      ${renderPlaystyleTagsHtml(ps)}
                      ${ps.kda_summary ? `<span class="muted-small">Prom. K/D/A: <strong>${escapeHtml(ps.kda_summary)}</strong></span>` : ""}
                      ${ps.avg_damage ? `<span class="muted-small">· Daño prom: <strong>${(ps.avg_damage / 1000).toFixed(1)}k</strong></span>` : ""}
                    </div>
                    ${lastTxt ? `<div class="spotlight-sub" style="margin-top:4px;">${lastTxt}</div>` : ""}
                  </div>
                </div>
              `;
            })
            .join("")
        );
      }

      spotContainer.innerHTML = partsHtml.join("");
    }
    return;
  }

  // FASE 3 (Fin de Partida / Revisión de Historial): mostrar SOLAMENTE Equipo Aliado y Equipo Enemigo
  spotContainer.classList.add("hidden");
  spotContainer.innerHTML = "";
  loadingCleanNotice.classList.add("hidden");
  teamsGrid.classList.remove("hidden");

  const allies = match.participants.filter((p) => p.team === "ALLY");
  const enemies = match.participants.filter((p) => p.team !== "ALLY");

  document.getElementById("allyTeamList").innerHTML = allies
    .map((p) => renderParticipantRow(match, p))
    .join("");
  document.getElementById("enemyTeamList").innerHTML = enemies
    .map((p) => renderParticipantRow(match, p))
    .join("");
}

function renderParticipantRow(match, p) {
  const hasStats = p.kills > 0 || p.deaths > 0 || p.assists > 0 || match.phase_recorded === "EndOfGame";
  const kdaStr = `${p.kills}/${p.deaths}/${p.assists}`;
  const isBadKda = p.deaths >= 8 && p.kills <= 2;

  const badges = [];
  if (p.is_me) badges.push(`<span class="badge-me">TÚ</span>`);
  if (p.is_repeat_offender) {
    badges.push(`<span class="badge-offender">REINCIDENTE (${p.prior_incident_count})</span>`);
  }
  if (p.reported_in_this_match) {
    badges.push(`<span class="badge-reported-now">REPORTADO AQUÍ</span>`);
  }
  if (p.riot_sanctioned) {
    const sCnt = Number(p.riot_sanction_count || 0) > 1 ? ` (${p.riot_sanction_count})` : "";
    const rTxt = p.riot_sanction_reason ? `: ${escapeHtml(p.riot_sanction_reason)}` : "";
    badges.push(`<span class="badge-sanctioned">⚖️ SANCIONADO RIOT${sCnt}${rTxt}</span>`);
  }
  if (p.alert_muted && p.prior_incident_count > 0) {
    badges.push(`<span class="badge-muted">👁️ En observación</span>`);
  } else if (p.prior_incident_count > 0 && p.clean_encounters_after_last_report > 0 && p.last_clean_encounter) {
    badges.push(`<span class="badge-clean">🟢 Última limpia (${escapeHtml(p.last_clean_encounter.kda_text)})</span>`);
  }
  if (p.previous_names && p.previous_names.length > 0) {
    badges.push(`<span class="badge-alias" title="Nombres anteriores: ${escapeHtml(p.previous_names.join(", "))}">Alias previo: ${escapeHtml(p.previous_names[p.previous_names.length - 1])}</span>`);
  }
  const ps = p.prior_playstyle;
  if (!p.is_me && ps && ps.prior_match_count > 0) {
    const titleTip = ps.kda_summary
      ? `Partidas previas contigo: ${ps.prior_match_count} · Prom. K/D/A: ${ps.kda_summary}`
      : `Partidas previas contigo: ${ps.prior_match_count}`;
    badges.push(`<span class="badge-familiar" title="${escapeHtml(titleTip)}">👋 Conocido (${ps.prior_match_count}p)</span>`);
    (ps.tags || []).slice(0, 2).forEach((t) => {
      badges.push(`<span class="playstyle-pill tone-${escapeHtml(t.tone || "neutral")}" title="${escapeHtml(titleTip)}">${escapeHtml(t.label)}</span>`);
    });
  }

  const actionBtn = p.is_me
    ? ""
    : `<button class="btn-danger-sm" onclick="openReportModalFromParticipant(${match.id}, ${p.player_id})">
         ${p.reported_in_this_match ? "✏️ Editar registro" : "🚩 Reportar"}
       </button>`;

  return `
    <div class="player-row ${p.is_me ? "is-me" : ""} ${p.is_repeat_offender && !p.is_me ? "is-offender" : ""}">
      <div class="p-left">
        <div class="champ-avatar" title="${escapeHtml(p.champion)}">${escapeHtml(champInitials(p.champion))}</div>
        <div class="p-info">
          <div class="p-name-line">
            <span class="p-riotid">${escapeHtml(p.riot_id)}</span>
            ${badges.join("")}
          </div>
          <div class="p-subline">
            <span>${escapeHtml(p.champion || "Sin campeón")}${p.position ? " · " + escapeHtml(p.position) : ""}</span>
            ${hasStats ? `<span class="p-kda ${isBadKda ? "bad-kda" : ""}">KDA ${kdaStr}</span>` : ""}
            ${p.cs > 0 ? `<span>${p.cs} CS</span>` : ""}
            ${p.damage_dealt > 0 ? `<span>${(p.damage_dealt / 1000).toFixed(1)}k daño</span>` : ""}
          </div>
        </div>
      </div>
      <div>${actionBtn}</div>
    </div>
  `;
}

/* -------------------- MODAL DE REPORTE EN 1 CLIC -------------------- */

function renderReasonChips() {
  const wrap = document.getElementById("reasonChipsContainer");
  wrap.innerHTML = REASON_PRESETS.map((r) => {
    const sel = selectedReasons.has(r) ? "selected" : "";
    return `<button type="button" class="reason-chip ${sel}" data-reason="${escapeHtml(r)}">${escapeHtml(r)}</button>`;
  }).join("");

  wrap.querySelectorAll(".reason-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const reason = btn.getAttribute("data-reason");
      if (selectedReasons.has(reason)) {
        if (selectedReasons.size > 1) selectedReasons.delete(reason);
      } else {
        selectedReasons.add(reason);
      }
      renderReasonChips();
    });
  });
}

window.openReportModalFromParticipant = function (matchId, playerId) {
  const match = liveState && liveState.current_match && liveState.current_match.id === matchId
    ? liveState.current_match
    : null;
  if (!match) return;
  const p = match.participants.find((x) => x.player_id === playerId);
  if (!p) return;

  const hasKda = p.kills > 0 || p.deaths > 0 || p.assists > 0 || match.phase_recorded === "EndOfGame";
  const kdaText = hasKda ? `${p.kills}/${p.deaths}/${p.assists}` : "";

  // Si ya fue reportado en esta partida, precargar datos de ese incidente
  const existingInc = (p.all_incidents || []).find((inc) => inc.match_id === match.id);
  selectedReasons = new Set(
    existingInc && existingInc.categories && existingInc.categories.length
      ? existingInc.categories
      : p.deaths >= 10
      ? ["Muerte intencional (Inting)"]
      : ["AFK / Se queda farmeando sin ayudar"]
  );
  selectedSeverity = existingInc ? existingInc.severity : p.is_repeat_offender ? 3 : 2;

  modalContext = {
    manual: false,
    match_id: match.id,
    game_id: match.game_id || "",
    player_id: p.player_id,
    puuid: p.puuid || null,
    riot_id: p.riot_id,
    team: p.team,
    champion: p.champion,
    kda_text: kdaText,
    is_demo: Boolean(match.is_demo),
  };

  document.getElementById("modalTitle").textContent = `Reportar a ${p.riot_id}`;
  document.getElementById("modalSubtitle").textContent = `${p.champion}${kdaText ? " · KDA " + kdaText : ""}${match.game_id ? " · Match ID " + match.game_id : ""}`;
  document.getElementById("modalManualFields").classList.add("hidden");

  const priorWarn = document.getElementById("modalPriorWarning");
  if (p.prior_incident_count > 0) {
    priorWarn.classList.remove("hidden");
    priorWarn.innerHTML = `🔥 <strong>¡Reincidente confirmado!</strong> Ya tienes <strong>${p.prior_incident_count} registro(s) previo(s)</strong> guardados contra este jugador.`;
  } else {
    priorWarn.classList.add("hidden");
  }

  syncSeverityButtons();
  renderReasonChips();
  document.getElementById("reportModal").classList.remove("hidden");
};

function openManualReportModal() {
  modalContext = { manual: true };
  selectedReasons = new Set(["Muerte intencional (Inting)"]);
  selectedSeverity = 2;

  document.getElementById("modalTitle").textContent = "Registrar jugador manualmente";
  document.getElementById("modalSubtitle").textContent = "Útil si quieres agregar a alguien de una partida anterior a tu lista local";
  document.getElementById("modalManualFields").classList.remove("hidden");
  document.getElementById("modalPriorWarning").classList.add("hidden");
  document.getElementById("inputManualRiotId").value = "";
  document.getElementById("inputManualChampion").value = "";
  document.getElementById("inputManualKda").value = "";

  syncSeverityButtons();
  renderReasonChips();
  document.getElementById("reportModal").classList.remove("hidden");
}

function syncSeverityButtons() {
  document.querySelectorAll("#severitySelector .sev-btn").forEach((b) => {
    b.classList.toggle("active", Number(b.getAttribute("data-sev")) === selectedSeverity);
  });
}

async function handleSaveAndCopyReport() {
  let payload;
  if (modalContext && modalContext.manual) {
    const rid = document.getElementById("inputManualRiotId").value.trim();
    if (!rid) {
      showToast("⚠️ Escribe el Riot ID del jugador (ej: Nombre#LAN)");
      return;
    }
    payload = {
      riot_id: rid,
      champion: document.getElementById("inputManualChampion").value.trim(),
      kda_text: document.getElementById("inputManualKda").value.trim(),
      team: "ALLY",
      categories: Array.from(selectedReasons),
      severity: selectedSeverity,
      minute_ref: "",
      details: "",
    };
  } else if (modalContext) {
    payload = {
      ...modalContext,
      categories: Array.from(selectedReasons),
      severity: selectedSeverity,
      minute_ref: "",
      details: "",
    };
  } else {
    return;
  }

  const res = await window.pywebview.api.submit_report(payload);
  document.getElementById("reportModal").classList.add("hidden");
  if (res && res.player && res.player.incident_count >= 3 && !res.player.riot_sanctioned) {
    showToast("🔥 ¡3+ reportes sin sanción! Ya puedes enviarlo a Soporte desde Inicio");
  } else {
    showToast("✅ Registro guardado en BanNoobs");
  }
  await refreshLiveState();
  if (activeTab === "reported") await loadReportedPlayersTab();
}

/* -------------------- PESTAÑA HOME: JUGADORES REPORTADOS + GRÁFICA -------------------- */

const REASON_SHORT_LABELS = {
  "Muerte intencional (Inting)": "Inting",
  "AFK / Se queda farmeando sin ayudar": "AFK farmeando",
  "No hace nada / Ausente en peleas": "Ausente peleas",
  "Sabotaje / Trolleo deliberado": "Sabotaje",
  "Abuso verbal / Toxicidad": "Toxicidad",
  "Venta de ítems / Rendición hostil": "Venta ítems",
};

function getReasonColor(reason, index) {
  return REASON_COLORS[reason] || FALLBACK_COLORS[index % FALLBACK_COLORS.length];
}

function getReasonShortLabel(reason) {
  return REASON_SHORT_LABELS[reason] || (reason.length > 16 ? reason.slice(0, 15) + "…" : reason);
}

function polarToCartesian(cx, cy, r, angleDeg) {
  const rad = ((angleDeg - 90) * Math.PI) / 180.0;
  return { x: cx + r * Math.cos(rad), y: cy + r * Math.sin(rad) };
}

function describeDonutArc(cx, cy, outerR, innerR, startAngle, endAngle) {
  const sweep = Math.min(endAngle - startAngle, 359.95);
  const actualEnd = startAngle + sweep;
  const p1 = polarToCartesian(cx, cy, outerR, startAngle);
  const p2 = polarToCartesian(cx, cy, outerR, actualEnd);
  const p3 = polarToCartesian(cx, cy, innerR, actualEnd);
  const p4 = polarToCartesian(cx, cy, innerR, startAngle);
  const largeArc = sweep > 180 ? 1 : 0;
  return [
    `M ${p1.x.toFixed(2)} ${p1.y.toFixed(2)}`,
    `A ${outerR} ${outerR} 0 ${largeArc} 1 ${p2.x.toFixed(2)} ${p2.y.toFixed(2)}`,
    `L ${p3.x.toFixed(2)} ${p3.y.toFixed(2)}`,
    `A ${innerR} ${innerR} 0 ${largeArc} 0 ${p4.x.toFixed(2)} ${p4.y.toFixed(2)}`,
    "Z",
  ].join(" ");
}

function renderReasonsChart(stats) {
  const emptyEl = document.getElementById("reasonChartEmpty");
  const contentEl = document.getElementById("reasonChartContent");
  const totalBadge = document.getElementById("chartTotalBadge");

  totalBadge.textContent = `${stats.total_incidents} reporte(s)`;

  if (!stats || !stats.reasons || stats.reasons.length === 0) {
    emptyEl.classList.remove("hidden");
    contentEl.classList.add("hidden");
    return;
  }

  emptyEl.classList.add("hidden");
  contentEl.classList.remove("hidden");

  const cx = 190;
  const cy = 122;
  const outerR = 68;
  const innerR = 42;
  let currentAngle = 0;

  const slicesHtml = [];
  const leftLabels = [];
  const rightLabels = [];

  stats.reasons.forEach((item, idx) => {
    const fraction = stats.total_mentions > 0 ? item.count / stats.total_mentions : 0;
    const angleSpan = fraction * 360;
    const startAngle = currentAngle;
    const endAngle = currentAngle + angleSpan;
    const midAngle = startAngle + angleSpan / 2;
    currentAngle = endAngle;

    const color = getReasonColor(item.reason, idx);
    const isSelected = activeReasonFilter === item.reason;
    const safeReason = escapeHtml(item.reason).replace(/'/g, "\\'");
    const shortName = getReasonShortLabel(item.reason);
    const pathD = describeDonutArc(cx, cy, isSelected ? outerR + 4 : outerR, innerR, startAngle, endAngle);

    slicesHtml.push(`
      <path
        class="pie-slice"
        d="${pathD}"
        fill="${color}"
        stroke="${isSelected ? "#f0e6d2" : "#0e1422"}"
        stroke-width="${isSelected ? 2.5 : 1.5}"
        onclick="toggleReasonFilter('${safeReason}')"
      >
        <title>${escapeHtml(item.reason)}: ${item.count} (${item.percent}%)</title>
      </path>
    `);

    const pEdge = polarToCartesian(cx, cy, outerR + 3, midAngle);
    const pElbow = polarToCartesian(cx, cy, outerR + 16, midAngle);
    const isRight = pElbow.x >= cx;
    const entry = {
      item,
      color,
      isSelected,
      safeReason,
      shortName,
      pEdge,
      pElbow,
      isRight,
      y: pElbow.y,
    };
    if (isRight) rightLabels.push(entry);
    else leftLabels.push(entry);
  });

  // Algoritmo anti-colisión vertical por lado (garantiza separación mínima de 30px entre etiquetas)
  function distributeVertical(list) {
    if (list.length === 0) return;
    list.sort((a, b) => a.y - b.y);
    const minY = 20;
    const maxY = 222;
    const minGap = 30;
    for (let i = 0; i < list.length; i++) {
      list[i].y = Math.max(minY, Math.min(maxY, list[i].y));
      if (i > 0 && list[i].y - list[i - 1].y < minGap) {
        list[i].y = list[i - 1].y + minGap;
      }
    }
    // Si la última etiqueta se pasó de maxY, empujar hacia arriba sin superponer
    if (list[list.length - 1].y > maxY) {
      list[list.length - 1].y = maxY;
      for (let i = list.length - 2; i >= 0; i--) {
        if (list[i + 1].y - list[i].y < minGap) {
          list[i].y = Math.max(minY, list[i + 1].y - minGap);
        }
      }
    }
  }

  distributeVertical(leftLabels);
  distributeVertical(rightLabels);

  const labelsHtml = [...leftLabels, ...rightLabels].map((e) => {
    const labelX = e.isRight ? 282 : 98;
    const anchor = e.isRight ? "start" : "end";
    const textX = e.isRight ? labelX + 5 : labelX - 5;
    const elbowX = e.isRight ? Math.min(e.pElbow.x, labelX - 8) : Math.max(e.pElbow.x, labelX + 8);
    return `
      <g class="pie-label-group" onclick="toggleReasonFilter('${e.safeReason}')">
        <title>${escapeHtml(e.item.reason)}: ${e.item.count} (${e.item.percent}%)</title>
        <polyline
          points="${e.pEdge.x.toFixed(1)},${e.pEdge.y.toFixed(1)} ${elbowX.toFixed(1)},${e.y.toFixed(1)} ${labelX.toFixed(1)},${e.y.toFixed(1)}"
          fill="none"
          stroke="${e.color}"
          stroke-width="1.4"
          opacity="0.9"
        />
        <circle cx="${e.pEdge.x.toFixed(1)}" cy="${e.pEdge.y.toFixed(1)}" r="2.4" fill="${e.color}" />
        <text x="${textX.toFixed(1)}" y="${(e.y - 3).toFixed(1)}" text-anchor="${anchor}" fill="${e.isSelected ? "#f0e6d2" : "#e5ebf5"}" font-size="10.8" font-weight="700">
          ${escapeHtml(e.shortName)}
        </text>
        <text x="${textX.toFixed(1)}" y="${(e.y + 10).toFixed(1)}" text-anchor="${anchor}" fill="${e.color}" font-size="10.2" font-weight="700" font-family="Consolas, monospace">
          ${e.item.percent}% (${e.item.count})
        </text>
      </g>
    `;
  });

  document.getElementById("reasonsDonutSvg").innerHTML = `
    ${slicesHtml.join("")}
    <text x="${cx}" y="${cy - 2}" text-anchor="middle" fill="#f0e6d2" font-size="22" font-weight="800">${stats.total_mentions}</text>
    <text x="${cx}" y="${cy + 14}" text-anchor="middle" fill="#8b9bb4" font-size="9.5" font-weight="700" letter-spacing="0.6">MOTIVOS</text>
    ${labelsHtml.join("")}
  `;
}

function renderSanctionContrast(allReportedPlayers) {
  const list = allReportedPlayers || [];
  const total = list.length;
  const sanctioned = list.filter((p) => Boolean(p.riot_sanctioned)).length;
  const pct = total > 0 ? Math.round((sanctioned / total) * 1000) / 10 : 0;

  document.getElementById("sanctionedPlayersCount").textContent = String(sanctioned);
  document.getElementById("totalReportedContrast").textContent = String(total);
  document.getElementById("sanctionRatioPct").textContent = `${pct}%`;
  document.getElementById("sanctionBarFill").style.width = `${pct}%`;
}

function renderRepeatOffendersCard(allReportedPlayers) {
  const repeats = (allReportedPlayers || [])
    .filter((p) => Number(p.incident_count || 0) >= 2)
    .sort((a, b) => Number(b.incident_count || 0) - Number(a.incident_count || 0));

  document.getElementById("repeatCardCountBadge").textContent = String(repeats.length);
  const wrap = document.getElementById("repeatOffendersHomeList");

  if (repeats.length === 0) {
    wrap.innerHTML = `
      <div class="repeat-home-empty">
        Aún no hay reincidentes detectados (2+ reportes). Aparecerán aquí automáticamente cuando te vuelva a tocar alguien ya reportado.
      </div>
    `;
    return;
  }

  wrap.innerHTML = repeats
    .map((p) => {
      const topReasons = Array.from(
        new Set((p.incidents || []).flatMap((inc) => inc.categories || []))
      )
        .slice(0, 2)
        .map((r) => getReasonShortLabel(r))
        .join(" · ");
      const safeName = escapeHtml(p.riot_id).replace(/'/g, "\\'");
      const needsEscalation = Number(p.incident_count || 0) >= 3 && !p.riot_sanctioned;
      const sCntMini = Number(p.riot_sanction_count || 0) > 1 ? ` ×${p.riot_sanction_count}` : "";
      const sanctionMini = p.riot_sanctioned
        ? `<span class="badge-sanctioned" style="margin-top:4px; display:inline-block;">⚖️ Sancionado por Riot${sCntMini}${p.riot_sanction_reason ? " · " + escapeHtml(p.riot_sanction_reason) : ""}</span>`
        : needsEscalation
        ? `<div style="margin-top:6px; display:flex; align-items:center; justify-content:space-between; gap:6px; flex-wrap:wrap;">
             <span class="badge-escalate">🔥 Sin sanción · Listo para Soporte</span>
             <button class="btn-escalate" style="padding:3px 8px; font-size:11px;" onclick="event.stopPropagation(); exportPlayerTicket(${p.id}, true)">🚀 Enviar a Soporte</button>
           </div>`
        : "";
      return `
        <div class="repeat-home-item ${needsEscalation ? "escalate-ready" : ""}" onclick="focusPlayerInHome('${safeName}')" title="Clic para filtrar este jugador en la lista">
          <div class="repeat-home-top">
            <span class="repeat-home-name">${escapeHtml(p.riot_id)}</span>
            <span class="badge-offender">${p.incident_count} reportes</span>
          </div>
          <div class="repeat-home-meta">${escapeHtml(topReasons || "Conducta antideportiva")}</div>
          ${sanctionMini}
        </div>
      `;
    })
    .join("");
}

window.focusPlayerInHome = function (riotId) {
  activeReasonFilter = "";
  const input = document.getElementById("searchReportedInput");
  input.value = riotId;
  loadReportedPlayersTab();
};

window.toggleReasonFilter = function (reason) {
  activeReasonFilter = activeReasonFilter === reason ? "" : reason;
  loadReportedPlayersTab();
};

async function loadReportedPlayersTab() {
  const q = document.getElementById("searchReportedInput").value;
  const hasQuery = q.trim().length > 0;
  const [players, allPlayers, unreportedMatches, reasonStats] = await Promise.all([
    window.pywebview.api.list_reported_players(q),
    hasQuery ? window.pywebview.api.list_reported_players("") : Promise.resolve(null),
    hasQuery && !activeReasonFilter ? window.pywebview.api.search_unreported_players(q) : Promise.resolve([]),
    window.pywebview.api.get_reason_stats(),
  ]);

  const fullList = allPlayers || players;
  renderReasonsChart(reasonStats);
  renderSanctionContrast(fullList);
  renderRepeatOffendersCard(fullList);

  const filterBar = document.getElementById("activeReasonFilterBar");
  if (activeReasonFilter) {
    filterBar.classList.remove("hidden");
    document.getElementById("activeReasonFilterName").textContent = activeReasonFilter;
  } else {
    filterBar.classList.add("hidden");
  }

  const filteredPlayers = activeReasonFilter
    ? (players || []).filter((p) =>
        (p.incidents || []).some((inc) => (inc.categories || []).includes(activeReasonFilter))
      )
    : players || [];

  // En vista principal (sin búsqueda ni filtro activo), mostrar solo los 5 más recientes
  const isDefaultHomeList = !hasQuery && !activeReasonFilter;
  const visiblePlayers = isDefaultHomeList ? filteredPlayers.slice(0, 5) : filteredPlayers;
  const hiddenCount = isDefaultHomeList ? Math.max(0, filteredPlayers.length - visiblePlayers.length) : 0;

  const unreportedList = unreportedMatches || [];
  unreportedSearchCache = new Map(unreportedList.map((u) => [u.id, u]));

  const wrap = document.getElementById("reportedPlayersContainer");

  if (visiblePlayers.length === 0 && unreportedList.length === 0) {
    wrap.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">📋</div>
        <h2>${
          activeReasonFilter
            ? "Sin jugadores con este motivo"
            : hasQuery
            ? "No se encontró ese jugador en tus partidas"
            : "Aún no hay jugadores reportados"
        }</h2>
        <p>${
          activeReasonFilter
            ? "Haz clic en 'Quitar filtro' para ver de nuevo toda tu lista."
            : hasQuery
            ? "No coincide con ningún jugador reportado ni con jugadores de tus partidas guardadas. Puedes registrarlo con '+ Agregar manual'."
            : "Cuando marques a alguien al final de una partida (o agregues uno manualmente), aparecerá aquí junto con las estadísticas de motivos."
        }</p>
      </div>
    `;
    return;
  }

  const sevLabels = { 1: "Moderado", 2: "Grave", 3: "Extremo" };

  const reportedHtml = visiblePlayers
    .map((p) => {
      const aliasHtml =
        p.previous_names && p.previous_names.length
          ? `<span class="badge-alias">Nombres previos: ${escapeHtml(p.previous_names.join(", "))}</span>`
          : "";
      const repeatBadge =
        p.incident_count >= 2
          ? `<span class="badge-offender">REINCIDENTE · ${p.incident_count} REPORTES</span>`
          : p.incident_count === 1
          ? `<span class="tag tag-outline">1 reporte</span>`
          : `<span class="badge-unreported">⚪ Sin reporte tuyo</span>`;
      const needsEscalation = Number(p.incident_count || 0) >= 3 && !p.riot_sanctioned;
      const escalateBadge = needsEscalation
        ? `<span class="badge-escalate">🔥 3+ REPORTES SIN SANCIÓN — ENVIAR A SOPORTE</span>`
        : "";
      const sCntCard = Number(p.riot_sanction_count || 0) > 1 ? ` (${p.riot_sanction_count})` : "";
      const sanctionBadge = p.riot_sanctioned
        ? `<span class="badge-sanctioned">⚖️ SANCIONADO POR RIOT${sCntCard}${p.riot_sanction_reason ? " (" + escapeHtml(p.riot_sanction_reason) + ")" : ""}</span>`
        : "";
      const mutedBadge = p.alert_muted
        ? `<span class="badge-muted">🔇 En observación (alerta silenciada)</span>`
        : "";
      const cleanLine =
        p.incident_count > 0 && p.clean_encounters_after_last_report > 0 && p.last_clean_encounter
          ? `<div class="clean-summary-line">🟢 Último encuentro limpio (${escapeHtml((p.last_clean_encounter.started_at || "").slice(0, 10))}): <strong>${escapeHtml(p.last_clean_encounter.champion)} ${escapeHtml(p.last_clean_encounter.kda_text)}</strong> · ${p.incident_count} reporte(s) en ${p.encounter_count} partidas</div>`
          : "";
      const safeRiotId = escapeHtml(p.riot_id).replace(/'/g, "\\'");
      const safeReason = escapeHtml(p.riot_sanction_reason || "").replace(/'/g, "\\'");

      const incRows = (p.incidents || [])
        .map((inc) => {
          const sev = Number(inc.severity || 2);
          const pills = (inc.categories || [])
            .map((c) => `<span class="inc-reason-pill">${escapeHtml(c)}</span>`)
            .join("");
          return `
          <div class="inc-item">
            <div>
              <div>
                <strong>${escapeHtml((inc.created_at || "").slice(0, 16))}</strong>
                ${inc.game_id ? `<span class="mono-muted">[Match #${escapeHtml(inc.game_id)}]</span>` : ""}
                · <strong>${escapeHtml(inc.champion || "Campeón")}</strong> ${inc.kda_text ? `(${escapeHtml(inc.kda_text)})` : ""}
                <span class="sev-badge-mini sev-${sev}">${sevLabels[sev] || "Grave"}</span>
              </div>
              <div class="inc-reasons-wrap">${pills}</div>
            </div>
            <button class="btn-icon" title="Eliminar este registro" onclick="removeIncident(${inc.id})">🗑️</button>
          </div>
        `;
        })
        .join("");

      return `
        <div class="reported-card ${p.incident_count >= 2 ? "repeat-high" : ""}">
          <div class="rc-top">
            <div>
              <div class="p-name-line">
                <strong style="font-size:16px">${escapeHtml(p.riot_id)}</strong>
                ${repeatBadge}
                ${escalateBadge}
                ${sanctionBadge}
                ${mutedBadge}
                ${aliasHtml}
              </div>
              <div class="muted-small">
                Partidas cruzadas contigo: ${p.encounter_count} (Aliado: ${p.ally_encounters} · Rival: ${p.enemy_encounters})
              </div>
              ${cleanLine}
            </div>
            <div class="rc-actions">
              <button
                class="btn-sanction ${p.riot_sanctioned ? "is-active" : ""}"
                onclick="openSanctionModal(${p.id}, '${safeRiotId}', ${p.riot_sanctioned ? "true" : "false"}, '${safeReason}')"
              >
                ${p.riot_sanctioned ? "⚖️ Sanción Riot (Editar)" : "⚖️ Marcar sanción Riot"}
              </button>
              <button
                class="btn-mute ${p.alert_muted ? "is-muted" : ""}"
                onclick="toggleMutePlayerAlert(${p.id}, ${p.alert_muted ? "false" : "true"})"
                title="Conserva el historial pero evita que suene la alerta roja si te vuelve a tocar"
              >
                ${p.alert_muted ? "🔔 Reactivar alerta" : "🔇 Silenciar alerta"}
              </button>
              ${
                needsEscalation
                  ? `<button
                       class="btn-escalate"
                       onclick="exportPlayerTicket(${p.id}, true)"
                       title="Exporta el archivo .txt con todos los Match IDs y abre la página oficial de Soporte de Riot"
                     >
                       🚀 Exportar y abrir Soporte Riot
                     </button>`
                  : `<button
                       class="btn-export"
                       onclick="exportPlayerTicket(${p.id}, false)"
                       title="Exporta un archivo .txt con Match IDs, fechas, motivos y sanciones para adjuntar a Soporte de Riot"
                     >
                       📄 Exportar ticket
                     </button>`
              }
            </div>
          </div>
          ${incRows ? `<div class="rc-incidents">${incRows}</div>` : ""}
        </div>
      `;
    })
    .join("");

  let unreportedHtml = "";
  if (unreportedList.length > 0) {
    const cards = unreportedList
      .map((u) => {
        const safeRiotId = escapeHtml(u.riot_id).replace(/'/g, "\\'");
        const matchRows = (u.recent_matches || [])
          .map(
            (m) => `
            <div class="inc-item">
              <div>
                <strong>${escapeHtml((m.started_at || "").slice(0, 16))}</strong>
                <span class="mono-muted">[Match #${escapeHtml(m.game_id)}]</span>
                · <strong>${escapeHtml(m.champion || "Campeón")}</strong> (${escapeHtml(m.kda_text)})
                · <span class="muted-small">${m.team === "ALLY" ? "Aliado" : "Enemigo"}</span>
              </div>
              <button class="btn btn-secondary" style="padding:4px 9px; font-size:11.5px;" onclick="inspectMatch(${m.match_id})">🔍 Ver partida</button>
            </div>
          `
          )
          .join("");

        return `
          <div class="reported-card unreported-card">
            <div class="rc-top">
              <div>
                <div class="p-name-line">
                  <strong style="font-size:16px">${escapeHtml(u.riot_id)}</strong>
                  <span class="badge-unreported">⚪ No reportado por ti</span>
                </div>
                <div class="muted-small">
                  Encontrado en tu historial local · Partidas cruzadas: ${u.encounter_count} (Aliado: ${u.ally_encounters} · Rival: ${u.enemy_encounters})
                </div>
              </div>
              <div class="rc-actions">
                <button class="btn-danger-sm" onclick="openReportModalFromUnreported(${u.id})">
                  🚩 Reportar ahora
                </button>
                <button class="btn-sanction" onclick="openSanctionModal(${u.id}, '${safeRiotId}', false, '')">
                  ⚖️ Marcar sanción Riot
                </button>
              </div>
            </div>
            ${matchRows ? `<div class="rc-incidents">${matchRows}</div>` : ""}
          </div>
        `;
      })
      .join("");

    unreportedHtml = `
      <div class="unreported-section-header">
        🔎 Jugadores encontrados en tus partidas pasadas que aún NO habías reportado (${unreportedList.length})
      </div>
      ${cards}
    `;
  }

  const limitNoteHtml =
    hiddenCount > 0
      ? `<div class="recent-limit-note">Mostrando los 5 reportados más recientes (de ${filteredPlayers.length} en total). Usa el buscador para consultar cualquier otro jugador.</div>`
      : "";

  wrap.innerHTML = reportedHtml + limitNoteHtml + unreportedHtml;
}

window.openReportModalFromUnreported = function (playerId) {
  const u = unreportedSearchCache.get(playerId);
  if (!u) return;
  const latest = (u.recent_matches || [])[0] || {};
  selectedReasons = new Set(["Muerte intencional (Inting)"]);
  selectedSeverity = 2;

  modalContext = {
    manual: false,
    match_id: latest.match_id || null,
    game_id: latest.game_id || "",
    player_id: u.id,
    puuid: u.puuid || null,
    riot_id: u.riot_id,
    team: latest.team || "ALLY",
    champion: latest.champion || "",
    kda_text: latest.kda_text || "",
    is_demo: false,
  };

  document.getElementById("modalTitle").textContent = `Reportar a ${u.riot_id}`;
  document.getElementById("modalSubtitle").textContent = [
    latest.champion || "",
    latest.kda_text ? "KDA " + latest.kda_text : "",
    latest.game_id ? "Match ID " + latest.game_id : "",
  ]
    .filter(Boolean)
    .join(" · ");
  document.getElementById("modalManualFields").classList.add("hidden");
  document.getElementById("modalPriorWarning").classList.add("hidden");

  syncSeverityButtons();
  renderReasonChips();
  document.getElementById("reportModal").classList.remove("hidden");
};

window.copyAccumulatedReport = async function (playerId) {
  const res = await window.pywebview.api.generate_player_report(playerId, null);
  await copyTextToClipboard(res.reports.client_text);
  showToast(`📋 Copiado reporte de ${res.player.riot_id} (${res.reports.client_text.length} car.)`);
};

window.removeIncident = async function (incidentId) {
  await window.pywebview.api.delete_incident(incidentId);
  showToast("Incidente eliminado");
  await loadReportedPlayersTab();
  await refreshLiveState();
};

window.exportPlayerTicket = async function (playerId, openSupportPage = false) {
  const res = await window.pywebview.api.export_player_ticket(playerId, true, Boolean(openSupportPage));
  if (res && res.ok) {
    showToast(
      openSupportPage
        ? `🚀 Expediente ${res.filename} listo y Soporte de Riot abierto`
        : `📄 Exportado: ${res.filename}`
    );
  } else {
    showToast("⚠️ No se pudo exportar el archivo");
  }
};

window.toggleMutePlayerAlert = async function (playerId, muted) {
  await window.pywebview.api.set_player_alert_muted(playerId, muted);
  showToast(muted ? "🔇 Alerta silenciada (En observación)" : "🔔 Alerta reactivada");
  await loadReportedPlayersTab();
  await refreshLiveState();
};

function renderSanctionReasonChips() {
  const wrap = document.getElementById("sanctionReasonChips");
  wrap.innerHTML = SANCTION_REASON_PRESETS.map((r) => {
    const sel = selectedSanctionReason === r ? "selected" : "";
    return `<button type="button" class="reason-chip ${sel}" data-sreason="${escapeHtml(r)}">${escapeHtml(r)}</button>`;
  }).join("");

  wrap.querySelectorAll(".reason-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedSanctionReason = btn.getAttribute("data-sreason");
      renderSanctionReasonChips();
    });
  });
}

window.openSanctionModal = function (playerId, riotId, isSanctioned, currentReason) {
  sanctionModalContext = { playerId, riotId, isSanctioned };
  selectedSanctionReason = currentReason || "AFK / Inactividad";
  document.getElementById("sanctionModalTitle").textContent = `Sanción de Riot — ${riotId}`;
  document.getElementById("btnRemoveSanction").classList.toggle("hidden", !isSanctioned);
  renderSanctionReasonChips();
  document.getElementById("sanctionModal").classList.remove("hidden");
};

/* -------------------- PESTAÑA HISTORIAL DE PARTIDAS + GRÁFICA LP -------------------- */

function renderLpChart(lpData) {
  const emptyEl = document.getElementById("lpChartEmpty");
  const contentEl = document.getElementById("lpChartContent");
  const rankBadge = document.getElementById("lpCurrentRankBadge");

  rankBadge.textContent = (lpData && lpData.current_rank) || "Sin datos LP";

  if (!lpData || !lpData.points || lpData.points.length < 2) {
    emptyEl.classList.remove("hidden");
    contentEl.classList.add("hidden");
    return;
  }

  emptyEl.classList.add("hidden");
  contentEl.classList.remove("hidden");

  const pts = lpData.points;
  const trend = lpData.trend_line || [];
  const allVals = [...pts.map((p) => p.total_lp), ...trend.map((t) => t.total_lp)];
  const minVal = Math.min(...allVals) - 18;
  const maxVal = Math.max(...allVals) + 18;
  const valRange = Math.max(maxVal - minVal, 40);

  const padL = 42;
  const padR = 16;
  const padT = 18;
  const padB = 26;
  const w = 460;
  const h = 250;
  const plotW = w - padL - padR;
  const plotH = h - padT - padB;
  const totalSlots = pts.length + trend.length - 1;

  const xAt = (idx) => padL + (totalSlots > 0 ? (idx / totalSlots) * plotW : 0);
  const yAt = (val) => padT + ((maxVal - val) / valRange) * plotH;

  // Líneas guía horizontales (4 niveles)
  const gridLines = [];
  for (let i = 0; i <= 3; i++) {
    const gv = minVal + (valRange * i) / 3;
    const gy = yAt(gv);
    const shortLbl = `${Math.round(gv % 100)} LP`;
    gridLines.push(`
      <line x1="${padL}" y1="${gy.toFixed(1)}" x2="${w - padR}" y2="${gy.toFixed(1)}" stroke="#1e293b" stroke-width="1" stroke-dasharray="3 3" />
      <text x="${padL - 6}" y="${(gy + 3.5).toFixed(1)}" text-anchor="end" fill="#64748b" font-size="9.5" font-family="Consolas, monospace">${shortLbl}</text>
    `);
  }

  // Línea histórica real
  const histCoords = pts.map((p, i) => `${xAt(i).toFixed(1)},${yAt(p.total_lp).toFixed(1)}`).join(" ");
  const areaCoords = `${xAt(0).toFixed(1)},${(padT + plotH).toFixed(1)} ${histCoords} ${xAt(pts.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;

  // Línea punteada de tendencia futura (+5 partidas)
  const trendColor =
    lpData.trend_direction === "up"
      ? "#10b981"
      : lpData.trend_direction === "down"
      ? "#ef4444"
      : "#f59e0b";
  let trendSvg = "";
  if (trend.length > 0) {
    const startIdx = pts.length - 1;
    const trendCoords = [
      `${xAt(startIdx).toFixed(1)},${yAt(pts[startIdx].total_lp).toFixed(1)}`,
      ...trend.map((t, k) => `${xAt(startIdx + k + 1).toFixed(1)},${yAt(t.total_lp).toFixed(1)}`),
    ].join(" ");
    const endX = xAt(startIdx + trend.length);
    const endY = yAt(trend[trend.length - 1].total_lp);
    trendSvg = `
      <polyline points="${trendCoords}" fill="none" stroke="${trendColor}" stroke-width="2" stroke-dasharray="5 4" opacity="0.95" />
      <circle cx="${endX.toFixed(1)}" cy="${endY.toFixed(1)}" r="4" fill="${trendColor}" stroke="#090d16" stroke-width="1.5">
        <title>Proyección +5 partidas: ${escapeHtml(trend[trend.length - 1].rank_label)}</title>
      </circle>
    `;
  }

  // Puntos de cada partida
  const dotsSvg = pts
    .map((p, i) => {
      const cx = xAt(i);
      const cy = yAt(p.total_lp);
      const fill = p.win === 1 ? "#10b981" : p.win === 0 ? "#ef4444" : "#c8aa6e";
      const dStr = p.lp_delta !== null ? ` (${p.lp_delta > 0 ? "+" : ""}${p.lp_delta} LP)` : "";
      return `
        <circle cx="${cx.toFixed(1)}" cy="${cy.toFixed(1)}" r="4" fill="${fill}" stroke="#090d16" stroke-width="1.5">
          <title>${escapeHtml(p.date)} · ${escapeHtml(p.rank_label)}${escapeHtml(dStr)}</title>
        </circle>
      `;
    })
    .join("");

  document.getElementById("lpTrendSvg").innerHTML = `
    <defs>
      <linearGradient id="lpAreaGrad" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="#c89b3c" stop-opacity="0.28" />
        <stop offset="100%" stop-color="#c89b3c" stop-opacity="0.0" />
      </linearGradient>
    </defs>
    ${gridLines.join("")}
    <polygon points="${areaCoords}" fill="url(#lpAreaGrad)" />
    <polyline points="${histCoords}" fill="none" stroke="#c89b3c" stroke-width="2.4" />
    ${trendSvg}
    ${dotsSvg}
    <text x="${padL}" y="${h - 6}" fill="#64748b" font-size="9.5">Inicio (${pts.length}p)</text>
    <text x="${xAt(pts.length - 1).toFixed(1)}" y="${h - 6}" text-anchor="middle" fill="#cbd5e1" font-size="9.5" font-weight="700">Hoy</text>
    <text x="${w - padR}" y="${h - 6}" text-anchor="end" fill="${trendColor}" font-size="9.5" font-weight="700">+5 partidas</text>
  `;

  document.getElementById("lpAvgWin").textContent =
    lpData.avg_win_lp !== null ? `+${lpData.avg_win_lp} LP` : "—";
  document.getElementById("lpAvgLoss").textContent =
    lpData.avg_loss_lp !== null ? `${lpData.avg_loss_lp} LP` : "—";
  const net = Number(lpData.net_lp || 0);
  document.getElementById("lpNetDelta").textContent = `${net > 0 ? "+" : ""}${net} LP`;

  const fCard = document.getElementById("lpForecastCard");
  fCard.className = `lp-forecast-card ${lpData.trend_direction}`;
  document.getElementById("lpProjectedRank").textContent = lpData.projected_rank_5 || "—";
  const pDelta = Number(lpData.projected_delta_5 || 0);
  const arrow = lpData.trend_direction === "up" ? "↗ Tendencia alcista" : lpData.trend_direction === "down" ? "↘ Tendencia a la baja" : "→ Tendencia estable";
  document.getElementById("lpProjectedDelta").textContent = `${arrow} (${pDelta > 0 ? "+" : ""}${pDelta} LP estimados)`;
}

async function loadMatchesHistoryTab() {
  const [matches, lpData] = await Promise.all([
    window.pywebview.api.list_matches(),
    window.pywebview.api.get_lp_progression_stats(),
  ]);
  renderLpChart(lpData);

  const wrap = document.getElementById("matchesHistoryContainer");

  if (!matches || matches.length === 0) {
    wrap.innerHTML = `
      <div class="empty-state">
        <div class="empty-icon">🕹️</div>
        <h2>Sin partidas registradas todavía</h2>
        <p>Las partidas que juegues con BanNoobs abierto se guardarán aquí automáticamente con sus equipos.</p>
      </div>
    `;
    return;
  }

  wrap.innerHTML = matches
    .map((m) => {
      const resTag = m.is_remake
        ? `<span class="tag tag-remake">REMAKE</span>`
        : m.win === 1
        ? `<span class="tag tag-win">VICTORIA</span>`
        : m.win === 0
        ? `<span class="tag tag-loss">DERROTA</span>`
        : `<span class="tag tag-outline">${escapeHtml(m.phase_recorded)}</span>`;
      const lpTag =
        m.lp_delta !== null && m.lp_delta !== undefined
          ? `<span class="tag ${m.lp_delta > 0 ? "tag-lp-pos" : "tag-lp-neg"}">${m.lp_delta > 0 ? "+" : ""}${m.lp_delta} LP</span>`
          : "";
      const alertsCount = (m.ally_alerts || []).length;
      return `
        <div class="reported-card">
          <div class="rc-top" style="margin-bottom:0">
            <div>
              <div class="match-meta-top">
                <span class="tag tag-blue">${escapeHtml(m.queue_name)}</span>
                ${resTag}
                ${lpTag}
                ${alertsCount > 0 ? `<span class="badge-offender">${alertsCount} reincidente(s)</span>` : ""}
                <span class="mono-muted">Match ID: ${escapeHtml(m.game_id)}</span>
              </div>
              <div>
                <strong>${escapeHtml(m.started_at)}</strong>
                ${m.my_champion ? ` · <strong>${escapeHtml(m.my_champion)}</strong>` : ""}
                ${m.duration_sec ? ` · ${formatDuration(m.duration_sec)}` : ""}
              </div>
            </div>
            <button class="btn btn-secondary" onclick="inspectMatch(${m.id})">🔍 Abrir en panel</button>
          </div>
        </div>
      `;
    })
    .join("");
}

window.inspectMatch = async function (matchId) {
  const state = await window.pywebview.api.select_match(matchId);
  liveState = state;
  switchTab("live", { fromHistory: true });
  renderLiveMatchTab(state);
};

async function returnToLiveView() {
  if (!window.pywebview || !window.pywebview.api) return;
  const state = await window.pywebview.api.return_to_live();
  liveState = state;
  renderTopStatus(state);
  renderLiveMatchTab(state);
}

/* -------------------- PESTAÑA HORARIOS TÓXICOS -------------------- */

function formatHourRange(h) {
  const hh = String(h).padStart(2, "0");
  return `${hh}:00 – ${hh}:59`;
}

function heatLevel(val, maxVal) {
  if (!val || val <= 0 || maxVal <= 0) return 0;
  const ratio = val / maxVal;
  if (ratio >= 0.78) return 4;
  if (ratio >= 0.5) return 3;
  if (ratio >= 0.25) return 2;
  return 1;
}

function renderAnalyticsTab(stats) {
  const emptyEl = document.getElementById("analyticsEmptyState");
  const contentEl = document.getElementById("analyticsContent");
  if (!stats || stats.total_incidents === 0) {
    emptyEl.classList.remove("hidden");
    contentEl.classList.add("hidden");
    return;
  }
  emptyEl.classList.add("hidden");
  contentEl.classList.remove("hidden");

  const useRate = analyticsMetric === "rate";

  // KPIs rápidos
  if (stats.worst_hour) {
    const wh = stats.worst_hour;
    document.getElementById("kpiWorstHour").textContent = formatHourRange(wh.hour);
    document.getElementById("kpiWorstHourSub").textContent = `${wh.incidents} reportado(s) en ${wh.matches} partida(s) (${wh.rate}/partida)`;
  }
  if (stats.worst_day) {
    const wd = stats.worst_day;
    document.getElementById("kpiWorstDay").textContent = wd.label;
    document.getElementById("kpiWorstDaySub").textContent = `${wd.incidents} reportado(s) en ${wd.matches} partida(s) (${wd.rate}/partida)`;
  }
  if (stats.calmest_block) {
    const cb = stats.calmest_block;
    document.getElementById("kpiCalmestBlock").textContent = cb.label;
    document.getElementById("kpiCalmestBlockSub").textContent = `${cb.incidents} reportado(s) en ${cb.matches} partida(s) (${cb.rate}/partida)`;
  } else {
    document.getElementById("kpiCalmestBlock").textContent = "Sin datos suficientes";
    document.getElementById("kpiCalmestBlockSub").textContent = "";
  }

  // Heatmap 7 x 24
  let maxCell = 0;
  for (let d = 0; d < 7; d++) {
    for (let h = 0; h < 24; h++) {
      const v = useRate ? stats.grid[d][h].rate : stats.grid[d][h].incidents;
      if (v > maxCell) maxCell = v;
    }
  }

  const headerCells = Array.from({ length: 24 }, (_, h) => `<th>${String(h).padStart(2, "0")}h</th>`).join("");
  const bodyRows = stats.by_day
    .map((dayObj, d) => {
      const cells = stats.grid[d]
        .map((cell, h) => {
          const val = useRate ? cell.rate : cell.incidents;
          const lvl = heatLevel(val, maxCell);
          const display = val > 0 ? (useRate ? val.toFixed(1) : String(val)) : "";
          const tip = `${dayObj.label} ${formatHourRange(h)}: ${cell.incidents} reportado(s) en ${cell.matches} partida(s) (${cell.rate}/partida)`;
          return `<td class="heat-cell lvl-${lvl}" title="${escapeHtml(tip)}">${display}</td>`;
        })
        .join("");
      return `<tr><td class="day-col">${escapeHtml(dayObj.short)}</td>${cells}</tr>`;
    })
    .join("");

  document.getElementById("toxicityHeatmapWrap").innerHTML = `
    <table class="heatmap-table">
      <thead><tr><th></th>${headerCells}</tr></thead>
      <tbody>${bodyRows}</tbody>
    </table>
  `;

  // Barras por Día
  const maxDay = Math.max(...stats.by_day.map((x) => (useRate ? x.rate : x.incidents)), 0.01);
  document.getElementById("dayBarsContainer").innerHTML = stats.by_day
    .map((d) => {
      const val = useRate ? d.rate : d.incidents;
      const pct = val > 0 ? Math.max((val / maxDay) * 100, 4) : 0;
      const valLabel = useRate
        ? `${d.rate}/partida (${d.incidents} en ${d.matches}p)`
        : `${d.incidents} reportado(s) · ${d.matches} partida(s)`;
      return `
        <div class="sched-bar-row">
          <div class="sched-bar-head">
            <strong>${escapeHtml(d.label)}</strong>
            <span class="mono-muted">${escapeHtml(valLabel)}</span>
          </div>
          <div class="sched-bar-track">
            <div class="sched-bar-fill" style="width:${pct.toFixed(1)}%"></div>
          </div>
        </div>
      `;
    })
    .join("");

  // Barras por Franja Horaria
  const maxBlock = Math.max(...stats.by_block.map((x) => (useRate ? x.rate : x.incidents)), 0.01);
  document.getElementById("blockBarsContainer").innerHTML = stats.by_block
    .map((b) => {
      const val = useRate ? b.rate : b.incidents;
      const pct = val > 0 ? Math.max((val / maxBlock) * 100, 4) : 0;
      const valLabel = useRate
        ? `${b.rate}/partida (${b.incidents} en ${b.matches}p)`
        : `${b.incidents} reportado(s) · ${b.matches} partida(s)`;
      return `
        <div class="sched-bar-row">
          <div class="sched-bar-head">
            <strong>${escapeHtml(b.label)}</strong>
            <span class="mono-muted">${escapeHtml(valLabel)}</span>
          </div>
          <div class="sched-bar-track">
            <div class="sched-bar-fill" style="width:${pct.toFixed(1)}%"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

async function loadAnalyticsTab() {
  cachedScheduleStats = await window.pywebview.api.get_toxicity_schedule_stats();
  renderAnalyticsTab(cachedScheduleStats);
}

async function ensureChampionIcons(names) {
  if (!window.pywebview || !window.pywebview.api) return;
  const missing = Array.from(new Set((names || []).filter((n) => n && !(n in championIconCache))));
  if (missing.length === 0) return;
  try {
    const fetched = await window.pywebview.api.get_champion_icons(missing);
    if (fetched && typeof fetched === "object") {
      Object.assign(championIconCache, fetched);
    }
  } catch (err) {
    console.error("Error cargando íconos de campeones:", err);
  }
}

function renderMatchupGridHtml(matchups) {
  return matchups
    .map((m) => {
      const iconUrl = championIconCache[m.champion] || "";
      const imgHtml = iconUrl
        ? `<img src="${iconUrl}" alt="${escapeHtml(m.champion)}" />`
        : `<span class="champ-tile-fallback">${escapeHtml(champInitials(m.champion))}</span>`;
      return `
        <div class="champ-tile" title="${escapeHtml(m.champion)} — ${m.games} partida(s)">
          <div class="champ-tile-img-wrap">
            ${imgHtml}
            <span class="champ-tile-count">${m.games}</span>
          </div>
          <div class="champ-tile-name">${escapeHtml(m.champion)}</div>
        </div>
      `;
    })
    .join("");
}

/* -------------------- INTEL DE MATCHUPS Y BANS EN CHAMP SELECT -------------------- */

async function renderChampSelectIntel(cs) {
  const section = document.getElementById("csIntelSection");
  if (!section || !window.pywebview || !window.pywebview.api) return;

  const meSlot = cs && Array.isArray(cs.my_team) ? cs.my_team.find((m) => m.is_me) : null;
  const assignedRole = meSlot && meSlot.position && meSlot.position !== "NONE" ? meSlot.position.toUpperCase() : "";

  if (csIntelCacheRole !== assignedRole || !csIntelCacheData) {
    csIntelCacheRole = assignedRole;
    csIntelCacheData = await window.pywebview.api.get_matchup_and_ban_stats(assignedRole);
    // Si para ese rol específico aún no hay partidas, cargar todos los roles como respaldo
    if (assignedRole && (!csIntelCacheData.matchups || csIntelCacheData.matchups.length === 0)) {
      csIntelCacheData = await window.pywebview.api.get_matchup_and_ban_stats("");
    }
  }

  const data = csIntelCacheData;
  if (!data || ((!data.matchups || data.matchups.length === 0) && data.matches_with_bans === 0)) {
    section.classList.add("hidden");
    return;
  }

  section.classList.remove("hidden");
  document.getElementById("csIntelRoleBadge").textContent = assignedRole || "Todos los roles";
  document.getElementById("csIntelMatchupTitle").textContent = assignedRole
    ? `⚔️ Tus Matchups en ${assignedRole}`
    : "⚔️ Tus Matchups más frecuentes";

  // Si el equipo enemigo ya eligió campeones, cruzar contra tu historial de matchups al instante
  const enemyPickedNames = (cs && Array.isArray(cs.their_team) ? cs.their_team : [])
    .map((m) => (m.champion || "").trim())
    .filter((c) => c && c !== "Por elegir..." && c !== "Desconocido");

  const liveMatchupAlertsWrap = document.getElementById("csLiveEnemyMatchups");
  const matchedLive = (data.matchups || []).filter((m) =>
    enemyPickedNames.some((ec) => ec.toLowerCase() === m.champion.toLowerCase())
  );

  if (matchedLive.length > 0) {
    liveMatchupAlertsWrap.classList.remove("hidden");
    liveMatchupAlertsWrap.innerHTML = matchedLive
      .map((m) => `
          <div class="cs-pick-banner">
            <div>
              <strong>⚔️ Enemigo elegido con historial: ${escapeHtml(m.champion)}</strong>
              <div class="muted-small">Ya te has enfrentado contra ${escapeHtml(m.champion)} en ${m.games} partida(s) previa(s).</div>
            </div>
            <div class="matchup-wr">
              <div class="wr-val">${m.games} partida(s)</div>
            </div>
          </div>
        `)
      .join("");
  } else {
    liveMatchupAlertsWrap.classList.add("hidden");
    liveMatchupAlertsWrap.innerHTML = "";
  }

  // Mostrar cuadrícula compacta de matchups del rol (hasta 18 campeones sin ocupar espacio vertical)
  const topMatchups = (data.matchups || []).slice(0, 18);
  const listWrap = document.getElementById("csIntelMatchupsList");
  if (topMatchups.length === 0) {
    listWrap.innerHTML = `<div class="repeat-home-empty" style="grid-column:1/-1;">Aún sin matchups registrados para este rol.</div>`;
  } else {
    await ensureChampionIcons(topMatchups.map((m) => m.champion));
    listWrap.innerHTML = renderMatchupGridHtml(topMatchups);
  }

  // Mostrar únicamente los bans hechos por tu rival del rol asignado (ej. TOP enemigo)
  const roleBans = (data.enemy_bans || []).slice(0, 8);
  const csBansTitle = document.getElementById("csIntelBansTitle");
  if (csBansTitle) {
    csBansTitle.textContent = assignedRole
      ? `🚫 Bans del rival en ${assignedRole}`
      : "🚫 Bans de tu rival de línea";
  }
  document.getElementById("csIntelBansBadge").textContent = `${data.matches_with_bans} partida(s)`;
  renderBansList("csIntelBansList", roleBans, false);
}

/* -------------------- PESTAÑA MATCHUPS Y BANS -------------------- */

function renderBansList(containerId, bansList, isAlly = false) {
  const wrap = document.getElementById(containerId);
  if (!bansList || bansList.length === 0) {
    wrap.innerHTML = `<div class="repeat-home-empty">Aún sin bans registrados para este rol. Se guardarán automáticamente desde tu próxima partida.</div>`;
    return;
  }
  const maxBan = Math.max(...bansList.map((b) => b.count), 1);
  wrap.innerHTML = bansList
    .map((b) => {
      const pct = Math.max((b.count / maxBan) * 100, 8);
      return `
        <div class="sched-bar-row">
          <div class="sched-bar-head">
            <strong>${escapeHtml(b.champion)}</strong>
            <span class="mono-muted">${b.count} ban(s)</span>
          </div>
          <div class="sched-bar-track">
            <div class="sched-bar-fill ${isAlly ? "ban-fill-ally" : ""}" style="width:${pct.toFixed(1)}%"></div>
          </div>
        </div>
      `;
    })
    .join("");
}

async function loadMatchupsTab() {
  const selEl = document.getElementById("matchupRoleSelect");
  if (selEl) {
    selEl.value = matchupRoleFilter;
  }
  const data = await window.pywebview.api.get_matchup_and_ban_stats(matchupRoleFilter);
  const emptyEl = document.getElementById("matchupsEmptyState");
  const contentEl = document.getElementById("matchupsContent");

  emptyEl.classList.add("hidden");
  contentEl.classList.remove("hidden");

  document.getElementById("matchupGamesCountBadge").textContent = `${data.total_matchup_games} partida(s)`;
  document.getElementById("bansMatchesBadge").textContent = `${data.matches_with_bans} partida(s)`;
  const bansTitle = document.getElementById("matchupsBansTitle");
  if (bansTitle) {
    bansTitle.textContent = `🚫 Baneados por el rival en ${matchupRoleFilter}`;
  }

  const listWrap = document.getElementById("matchupsListContainer");
  if (!data.matchups || data.matchups.length === 0) {
    listWrap.innerHTML = `<div class="repeat-home-empty" style="grid-column:1/-1;">Sin enfrentamientos registrados en ${escapeHtml(matchupRoleFilter)}.</div>`;
  } else {
    await ensureChampionIcons(data.matchups.map((m) => m.champion));
    listWrap.innerHTML = renderMatchupGridHtml(data.matchups);
  }

  renderBansList("enemyBansContainer", data.enemy_bans, false);
}

/* -------------------- AJUSTES -------------------- */

async function loadFirebaseSettingsUi() {
  const card = document.getElementById("firebaseSyncCard");
  if (!card || !window.pywebview || !window.pywebview.api || !window.pywebview.api.get_firebase_status) return;
  const st = await window.pywebview.api.get_firebase_status();
  if (!st || !st.configured) {
    card.classList.add("hidden");
    return;
  }
  card.classList.remove("hidden");
  const outBox = document.getElementById("fbSignedOutBox");
  const inBox = document.getElementById("fbSignedInBox");
  if (st.signed_in) {
    outBox.classList.add("hidden");
    inBox.classList.remove("hidden");
    document.getElementById("fbUserEmailBadge").textContent = `👤 ${st.email}`;
    document.getElementById("fbUserRoleBadge").textContent = st.role || "member";
    document.getElementById("fbLastSyncLabel").textContent = st.last_sync_at
      ? `Última sincronización: ${st.last_sync_at}`
      : st.last_sync_error
        ? `⚠️ ${st.last_sync_error}`
        : "Conectado";
  } else {
    outBox.classList.remove("hidden");
    inBox.classList.add("hidden");
  }
}

async function loadSettingsTab() {
  const s = await window.pywebview.api.get_settings();
  document.getElementById("chkSoundAlert").checked = Boolean(s.sound_alert);
  document.getElementById("chkFlashWindow").checked = Boolean(s.flash_window);
  document.getElementById("chkAlertEnemy").checked = Boolean(s.alert_enemy_reported);
  const autoChk = document.getElementById("chkAutoLaunchLoL");
  if (autoChk) autoChk.checked = Boolean(s.auto_launch_with_lol);
  await loadFirebaseSettingsUi();
}

async function saveSettingsFromChecks() {
  const autoChk = document.getElementById("chkAutoLaunchLoL");
  const updated = await window.pywebview.api.update_settings({
    sound_alert: document.getElementById("chkSoundAlert").checked,
    flash_window: document.getElementById("chkFlashWindow").checked,
    alert_enemy_reported: document.getElementById("chkAlertEnemy").checked,
    auto_launch_with_lol: autoChk ? autoChk.checked : false,
  });
  if (autoChk && updated) {
    autoChk.checked = Boolean(updated.auto_launch_with_lol);
  }
  showToast("⚙️ Ajustes guardados");
}

async function initLocalExtension() {
  if (!window.pywebview || !window.pywebview.api || !window.pywebview.api.get_local_extension_bundle) return;
  try {
    const bundle = await window.pywebview.api.get_local_extension_bundle();
    if (!bundle || !bundle.tab_id) return;
    const nav = document.querySelector(".tabs");
    const main = document.querySelector(".content-area");
    if (!nav || !main) return;

    const btn = document.createElement("button");
    btn.className = "tab";
    btn.setAttribute("data-tab", bundle.tab_id);
    btn.textContent = bundle.tab_label || bundle.tab_id;
    btn.addEventListener("click", () => switchTab(bundle.tab_id));
    nav.appendChild(btn);

    const sec = document.createElement("section");
    sec.id = `tab-${bundle.tab_id}`;
    sec.className = "tab-panel";
    sec.innerHTML = bundle.panel_html || "";
    main.appendChild(sec);

    if (bundle.script_js) {
      const fn = new Function(bundle.script_js);
      fn();
    }
  } catch (err) {
    console.error("Local ext init error:", err);
  }
}

function switchTab(tabName, opts = {}) {
  activeTab = tabName;
  document.querySelectorAll(".tab").forEach((t) => {
    t.classList.toggle("active", t.getAttribute("data-tab") === tabName);
  });
  document.querySelectorAll(".tab-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `tab-${tabName}`);
  });
  if (tabName === "live" && !opts.fromHistory && liveState && liveState.manual_match_view) {
    returnToLiveView();
  }
  if (tabName === "reported") loadReportedPlayersTab();
  if (tabName === "matches") loadMatchesHistoryTab();
  if (tabName === "analytics") loadAnalyticsTab();
  if (tabName === "matchups") loadMatchupsTab();
  if (tabName === "settings") loadSettingsTab();
  if (typeof window.__onLocalExtTab === "function") window.__onLocalExtTab(tabName);
}

/* -------------------- INICIALIZACIÓN DE EVENTOS -------------------- */

function bindEvents() {
  document.querySelectorAll(".tab").forEach((btn) => {
    btn.addEventListener("click", () => switchTab(btn.getAttribute("data-tab")));
  });

  const regSel = document.getElementById("regionSelect");
  if (regSel) {
    regSel.addEventListener("change", async () => {
      const targetReg = regSel.value;
      const state = await window.pywebview.api.switch_region(targetReg);
      liveState = state;
      lastKnownRegion = state.region;
      csIntelCacheRole = null;
      csIntelCacheData = null;
      lastTopSig = "";
      lastLiveSig = "";
      renderTopStatus(state);
      renderLiveMatchTab(state);
      if (activeTab === "reported") loadReportedPlayersTab();
      if (activeTab === "matches") loadMatchesHistoryTab();
      if (activeTab === "analytics") loadAnalyticsTab();
      if (activeTab === "matchups") loadMatchupsTab();
      showToast(`🌎 Mostrando datos de ${state.region_label || targetReg}`);
    });
  }

  document.getElementById("btnDismissAlert").addEventListener("click", async () => {
    await window.pywebview.api.dismiss_alert();
    document.getElementById("alertBanner").classList.add("hidden");
  });

  document.getElementById("btnQuickManualReport").addEventListener("click", openManualReportModal);
  document.getElementById("btnAddManualPlayer").addEventListener("click", openManualReportModal);
  document.getElementById("btnCloseReportModal").addEventListener("click", () => {
    document.getElementById("reportModal").classList.add("hidden");
  });

  document.querySelectorAll("#severitySelector .sev-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      selectedSeverity = Number(btn.getAttribute("data-sev"));
      syncSeverityButtons();
    });
  });

  document.getElementById("btnSaveAndCopyReport").addEventListener("click", handleSaveAndCopyReport);

  document.getElementById("searchReportedInput").addEventListener("input", () => {
    loadReportedPlayersTab();
  });

  document.getElementById("btnClearReasonFilter").addEventListener("click", () => {
    activeReasonFilter = "";
    loadReportedPlayersTab();
  });

  const btnReturnLive = document.getElementById("btnReturnToLive");
  if (btnReturnLive) {
    btnReturnLive.addEventListener("click", returnToLiveView);
  }

  document.getElementById("btnCloseSanctionModal").addEventListener("click", () => {
    document.getElementById("sanctionModal").classList.add("hidden");
  });

  document.getElementById("btnSaveSanction").addEventListener("click", async () => {
    if (!sanctionModalContext) return;
    await window.pywebview.api.set_player_riot_sanction(
      sanctionModalContext.playerId,
      true,
      selectedSanctionReason
    );
    document.getElementById("sanctionModal").classList.add("hidden");
    showToast(`⚖️ Sanción de Riot guardada para ${sanctionModalContext.riotId}`);
    await loadReportedPlayersTab();
    await refreshLiveState();
  });

  document.getElementById("btnRemoveSanction").addEventListener("click", async () => {
    if (!sanctionModalContext) return;
    await window.pywebview.api.set_player_riot_sanction(
      sanctionModalContext.playerId,
      false,
      ""
    );
    document.getElementById("sanctionModal").classList.add("hidden");
    showToast("Marca de sanción removida");
    await loadReportedPlayersTab();
    await refreshLiveState();
  });

  ["chkSoundAlert", "chkFlashWindow", "chkAlertEnemy", "chkAutoLaunchLoL"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.addEventListener("change", saveSettingsFromChecks);
  });

  document.querySelectorAll("#analyticsMetricToggle .metric-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      analyticsMetric = btn.getAttribute("data-metric");
      document.querySelectorAll("#analyticsMetricToggle .metric-btn").forEach((b) => {
        b.classList.toggle("active", b.getAttribute("data-metric") === analyticsMetric);
      });
      if (cachedScheduleStats) renderAnalyticsTab(cachedScheduleStats);
    });
  });

  const roleSel = document.getElementById("matchupRoleSelect");
  if (roleSel) {
    roleSel.addEventListener("change", () => {
      matchupRoleFilter = roleSel.value || "TOP";
      loadMatchupsTab();
    });
  }

  document.getElementById("btnDismissUpdate").addEventListener("click", () => {
    updateBannerDismissed = true;
    document.getElementById("updateBanner").classList.add("hidden");
  });

  document.getElementById("btnApplyUpdate").addEventListener("click", async () => {
    const btn = document.getElementById("btnApplyUpdate");
    btn.disabled = true;
    btn.textContent = "⏳ Descargando...";
    const res = await window.pywebview.api.apply_update();
    if (res && res.ok) {
      showToast("✅ Actualización descargada. Reiniciando BanNoobs...");
    } else {
      btn.disabled = false;
      btn.textContent = "⬇️ Actualizar ahora";
      showToast((res && res.message) || "⚠️ No se pudo actualizar automáticamente");
    }
  });

  document.getElementById("btnCheckUpdates").addEventListener("click", async () => {
    showToast("🔄 Buscando actualizaciones en GitHub...");
    const info = await window.pywebview.api.check_updates();
    if (info && info.available) {
      updateBannerDismissed = false;
      await refreshLiveState(true);
      showToast(`✨ Nueva versión v${info.latest} disponible`);
    } else if (info && info.checked) {
      showToast(`✅ Ya tienes la última versión (v${info.current})`);
    } else {
      showToast("⚠️ No se pudo conectar con GitHub (modo offline)");
    }
  });

  document.getElementById("btnCreateBackup").addEventListener("click", async () => {
    const res = await window.pywebview.api.create_backup(true);
    if (res && res.ok) {
      showToast(`💾 Copia de seguridad creada: ${res.filename}`);
    } else {
      showToast("⚠️ No se pudo crear la copia de seguridad");
    }
  });

  document.getElementById("btnOpenDataFolder").addEventListener("click", () => {
    window.pywebview.api.open_data_folder();
  });

  const btnFbIn = document.getElementById("btnFbSignIn");
  if (btnFbIn) {
    btnFbIn.addEventListener("click", async () => {
      const email = (document.getElementById("inputFbEmail")?.value || "").trim();
      const pass = document.getElementById("inputFbPassword")?.value || "";
      if (!email || !pass) {
        showToast("⚠️ Ingresa tu correo y contraseña");
        return;
      }
      btnFbIn.disabled = true;
      btnFbIn.textContent = "⏳ Conectando...";
      const res = await window.pywebview.api.firebase_sign_in(email, pass);
      btnFbIn.disabled = false;
      btnFbIn.textContent = "🔐 Iniciar sesión y sincronizar";
      if (res && res.ok) {
        document.getElementById("inputFbPassword").value = "";
        showToast("☁️ Sesión iniciada en Firebase");
        await loadFirebaseSettingsUi();
        await loadReportedPlayersTab();
      } else {
        showToast(`⚠️ ${(res && res.error) || "No se pudo iniciar sesión"}`);
      }
    });
  }

  const btnFbOut = document.getElementById("btnFbSignOut");
  if (btnFbOut) {
    btnFbOut.addEventListener("click", async () => {
      await window.pywebview.api.firebase_sign_out();
      showToast("🚪 Sesión cerrada (modo 100% local)");
      await loadFirebaseSettingsUi();
    });
  }

  const btnFbSync = document.getElementById("btnFbSyncNow");
  if (btnFbSync) {
    btnFbSync.addEventListener("click", async () => {
      btnFbSync.disabled = true;
      const res = await window.pywebview.api.firebase_sync_now();
      btnFbSync.disabled = false;
      if (res && res.ok) {
        showToast(`☁️ Sincronizado ${res.region}: +${res.new_incidents} incidentes, +${res.new_sanctions} sanciones`);
        await loadFirebaseSettingsUi();
        await loadReportedPlayersTab();
      } else {
        showToast(`⚠️ ${(res && res.error) || "Error al sincronizar"}`);
      }
    });
  }

  const btnFbPush = document.getElementById("btnFbPushAll");
  if (btnFbPush) {
    btnFbPush.addEventListener("click", async () => {
      btnFbPush.disabled = true;
      btnFbPush.textContent = "⏳ Subiendo...";
      const res = await window.pywebview.api.firebase_push_all_local();
      btnFbPush.disabled = false;
      btnFbPush.textContent = "⬆️ Subir mis reportes locales";
      if (res && res.ok) {
        showToast(`⬆️ ${res.pushed_players} jugador(es) de ${res.region} subidos a Firebase`);
        await loadFirebaseSettingsUi();
      } else {
        showToast(`⚠️ ${(res && res.error) || "Error al subir reportes"}`);
      }
    });
  }
}

function bootApp() {
  if (appReady) return;
  appReady = true;
  bindEvents();
  initLocalExtension();
  loadReportedPlayersTab();
  refreshLiveState(true);
  setInterval(() => {
    if (!document.hidden) refreshLiveState(false);
  }, 2500);
}

window.addEventListener("pywebviewready", bootApp);
document.addEventListener("DOMContentLoaded", () => {
  if (window.pywebview && window.pywebview.api) bootApp();
});
