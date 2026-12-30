/* EVS GeoLogistics — Contrôleur Frontend WebSIG, Simulateur, Dashboard & CRUD */

const STATE = {
  meta: null,
  analytics: null,
  pointsRaw: [],
  layerCache: {},
  leafletLayers: {},
  basemaps: {},
  activeBasemap: "osm",
  map: null,
  simOverlayGroup: null,
  simLastTarget: null, // { lon, lat, point_id }
  simLastResult: null,
  ventes: [],
  users: [],
  pickModeForForm: false,
  polygonOpacity: 0.35,
  charts: {},
};

const SENEGAL_CENTER = [14.48, -14.6];
const SENEGAL_ZOOM = 7;
const SIM_EMPTY_HTML = `
  <div class="sim-empty">
    Sélectionnez une localité ou cliquez sur la carte du Sénégal pour obtenir un devis logistique et l'analyse territoriale complète.
  </div>
`;

// Palettes thématiques
const ZONE_COLORS = {
  "20 km": "#10b981",
  "50 km": "#34d399",
  "150 km": "#84cc16",
  "200 km": "#eab308",
  "250 km": "#f59e0b",
  "350 km": "#f97316",
  "400 km": "#ef4444",
  "550 km": "#dc2626",
  "650 km": "#991b1b",
  "Vélin-Kolda-Sédhiou": "#a855f7",
  "ZIG-Bignona-Oussouye": "#ec4899",
};

const CONC_COLORS = {
  "Trés élevée": "#b91c1c",
  "Elevée": "#ea580c",
  "Moyenne": "#f59e0b",
  "Faible": "#84cc16",
  "Trés faible": "#22c55e",
};

// ---------------- UTILITAIRES ----------------
function canWrite() {
  const role = window.CURRENT_USER?.role || "";
  return role === "super_admin" || role === "transport_manager";
}

function isSuperAdmin() {
  return (window.CURRENT_USER?.role || "") === "super_admin";
}

function fmtFCFA(n) {
  return `${Math.round(Number(n) || 0).toLocaleString("fr-FR")} FCFA`;
}

function escapeHtml(str) {
  return String(str ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function toast(msg, isError = false) {
  const box = document.getElementById("toast-container");
  const el = document.createElement("div");
  el.className = `toast${isError ? " error" : ""}`;
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(() => el.remove(), 3800);
}

async function apiJson(url, opts = {}) {
  const res = await fetch(url, opts);
  if (res.status === 401) {
    window.location.href = "/login";
    throw new Error("Session expirée, reconnexion requise.");
  }
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.error || `Erreur HTTP ${res.status}`);
  }
  return data;
}

function getPointColor(p, mode) {
  if (mode === "milieu") {
    return p.MILIEU === "URBAIN" ? "#38bdf8" : "#10b981";
  }
  if (mode === "concentration") {
    return CONC_COLORS[p.concentration] || "#94a3b8";
  }
  // mode === "tarif"
  const t = Number(p.tarif_mid || 0);
  if (t <= 5000) return "#10b981";
  if (t <= 8000) return "#84cc16";
  if (t <= 12000) return "#f59e0b";
  if (t <= 16000) return "#f97316";
  return "#ef4444";
}

// ---------------- INITIALISATION ----------------
const IDLE_TIMEOUT_MS = 30 * 60 * 1000;
const IDLE_STORAGE_KEY = "evs_tr_last_activity";

function initIdleAutoLogout() {
  let loggingOut = false;
  let lastTouch = 0;

  const markActivity = () => {
    const now = Date.now();
    if (now - lastTouch < 5000) return;
    lastTouch = now;
    try {
      localStorage.setItem(IDLE_STORAGE_KEY, String(now));
    } catch {}
  };

  try {
    if (!localStorage.getItem(IDLE_STORAGE_KEY)) {
      localStorage.setItem(IDLE_STORAGE_KEY, String(Date.now()));
    }
  } catch {}

  const checkIdle = async () => {
    if (loggingOut) return;
    let last = lastTouch || Date.now();
    try {
      const stored = Number(localStorage.getItem(IDLE_STORAGE_KEY) || "0");
      if (stored > 0) last = stored;
    } catch {}
    if (Date.now() - last >= IDLE_TIMEOUT_MS) {
      loggingOut = true;
      try {
        localStorage.removeItem(IDLE_STORAGE_KEY);
        await fetch("/api/auth/logout", { method: "POST", keepalive: true });
      } catch {}
      window.location.href = "/login?timeout=1";
    }
  };

  ["mousemove", "mousedown", "keydown", "scroll", "touchstart", "click"].forEach((evt) => {
    window.addEventListener(evt, markActivity, { passive: true });
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) checkIdle();
  });
  setInterval(checkIdle, 15000);
}

document.addEventListener("DOMContentLoaded", async () => {
  initIdleAutoLogout();
  initNavigation();
  initMap();
  bindUIEvents();

  try {
    STATE.meta = await apiJson("/api/meta");
    populateReferenceDropdowns();
    await loadPointsAndRender();
    await ensureLayerLoaded("zones_tarifaires", true);
    await ensureLayerLoaded("limites_regionales", true);
    await ensureLayerLoaded("site_evs", true);
    updateDynamicLegend();
    // Charger analytics et ventes en arrière-plan
    refreshAnalytics();
    loadVentes();
  } catch (err) {
    toast(`Erreur d'initialisation : ${err.message}`, true);
  }
});

function initNavigation() {
  document.querySelectorAll(".nav-tab").forEach((btn) => {
    btn.addEventListener("click", () => {
      const target = btn.dataset.view;
      document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
      document.getElementById("btn-open-audit")?.classList.remove("btn-audit-active");
      btn.classList.add("active");
      document.getElementById(`view-${target}`).classList.add("active");

      if (target === "map" && STATE.map) {
        setTimeout(() => STATE.map.invalidateSize(), 60);
      } else if (target === "dashboard") {
        refreshAnalytics();
      } else if (target === "table") {
        renderPointsTable();
      } else if (target === "ventes") {
        loadVentes();
      }
    });
  });
}

function initMap() {
  const map = L.map("map", {
    center: SENEGAL_CENTER,
    zoom: SENEGAL_ZOOM,
    zoomControl: true,
    preferCanvas: true,
  });

  // Panes pour ordre d'affichage propre
  map.createPane("polygonsPane");
  map.getPane("polygonsPane").style.zIndex = 310;
  map.createPane("adminPane");
  map.getPane("adminPane").style.zIndex = 330;
  map.createPane("routesPane");
  map.getPane("routesPane").style.zIndex = 360;
  map.createPane("pointsPane");
  map.getPane("pointsPane").style.zIndex = 420;
  map.createPane("labelsPane");
  map.getPane("labelsPane").style.zIndex = 425;
  map.getPane("labelsPane").style.pointerEvents = "none";
  map.createPane("simPane");
  map.getPane("simPane").style.zIndex = 470;

  STATE.basemaps = {
    positron: L.tileLayer("https://{s}.basemaps.cartocdn.com/light_all/{z}/{x}/{y}{r}.png", {
      attribution: "&copy; OpenStreetMap &copy; CARTO",
      maxZoom: 19,
    }),
    osm: L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: "&copy; OpenStreetMap",
      maxZoom: 19,
    }),
    dark: L.tileLayer("https://{s}.basemaps.cartocdn.com/dark_all/{z}/{x}/{y}{r}.png", {
      attribution: "&copy; OpenStreetMap &copy; CARTO",
      maxZoom: 19,
    }),
    satellite: L.tileLayer(
      "https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}",
      { attribution: "Tiles &copy; Esri", maxZoom: 18 }
    ),
  };

  STATE.basemaps.osm.addTo(map);
  STATE.simOverlayGroup = L.layerGroup().addTo(map);

  map.on("mousemove", (e) => {
    document.getElementById("coords-bar").textContent =
      `Lat: ${e.latlng.lat.toFixed(5)}° | Lon: ${e.latlng.lng.toFixed(5)}°`;
  });

  map.on("click", (e) => {
    const lon = Number(e.latlng.lng.toFixed(6));
    const lat = Number(e.latlng.lat.toFixed(6));
    if (STATE.pickModeForForm) {
      STATE.pickModeForForm = false;
      updateBannerMode(false);
      document.getElementById("f-lon").value = lon;
      document.getElementById("f-lat").value = lat;
      document.getElementById("point-modal").classList.remove("hidden");
      toast(`Coordonnées capturées : ${lat}, ${lon}`);
      return;
    }
    const sel = document.getElementById("sim-point-select");
    if (sel) sel.value = "";
    runSimulation({ lon, lat });
  });

  STATE.map = map;
}

function updateBannerMode(isPicking) {
  const banner = document.getElementById("map-mode-banner");
  const txt = document.getElementById("map-mode-text");
  const clearBtn = document.getElementById("btn-clear-sim");
  if (isPicking) {
    banner.classList.add("picking");
    txt.textContent = "Mode sélection : cliquez sur la carte pour placer le nouveau point de livraison";
    clearBtn?.classList.add("hidden");
  } else {
    banner.classList.remove("picking");
    txt.textContent = "Cliquez n'importe où sur la carte pour simuler un tarif de livraison depuis le Site EVS";
    clearBtn?.classList.toggle("hidden", !STATE.simLastTarget);
  }
}

function bindUIEvents() {
  // Panneaux latéraux (pliage + redimensionnement ajustable)
  initPanelResizers();
  document.getElementById("btn-toggle-left").addEventListener("click", () => {
    document.getElementById("panel-left").classList.add("collapsed");
    document.getElementById("resizer-left")?.classList.add("hidden");
    document.getElementById("btn-reopen-left").classList.remove("hidden");
    setTimeout(() => STATE.map.invalidateSize(), 60);
  });
  document.getElementById("btn-reopen-left").addEventListener("click", () => {
    document.getElementById("panel-left").classList.remove("collapsed");
    document.getElementById("resizer-left")?.classList.remove("hidden");
    document.getElementById("btn-reopen-left").classList.add("hidden");
    setTimeout(() => STATE.map.invalidateSize(), 60);
  });
  document.getElementById("btn-toggle-right").addEventListener("click", () => {
    document.getElementById("panel-right").classList.add("collapsed");
    document.getElementById("resizer-right")?.classList.add("hidden");
    document.getElementById("btn-reopen-right").classList.remove("hidden");
    setTimeout(() => STATE.map.invalidateSize(), 60);
  });
  document.getElementById("btn-reopen-right").addEventListener("click", () => {
    document.getElementById("panel-right").classList.remove("collapsed");
    document.getElementById("resizer-right")?.classList.remove("hidden");
    document.getElementById("btn-reopen-right").classList.add("hidden");
    setTimeout(() => STATE.map.invalidateSize(), 60);
  });

  // Topbar actions
  document.getElementById("btn-focus-evs").addEventListener("click", () => {
    switchToMapTab();
    if (STATE.meta?.site_evs) {
      STATE.map.flyTo([STATE.meta.site_evs.lat, STATE.meta.site_evs.lon], 11, { duration: 0.8 });
    }
  });
  document.getElementById("btn-fit-senegal").addEventListener("click", () => {
    switchToMapTab();
    STATE.map.flyTo(SENEGAL_CENTER, SENEGAL_ZOOM, { duration: 0.7 });
  });
  document.getElementById("btn-quick-add")?.addEventListener("click", () => openPointModal());
  const tblAddBtn = document.getElementById("btn-table-add");
  const resetBtn = document.getElementById("btn-reset-points");
  if (!canWrite()) {
    tblAddBtn?.classList.add("hidden");
    document.getElementById("btn-new-vente-from-tab")?.classList.add("hidden");
  }
  if (!isSuperAdmin()) {
    resetBtn?.classList.add("hidden");
  }
  tblAddBtn?.addEventListener("click", () => openPointModal());

  // Fond de carte
  document.getElementById("basemap-select").addEventListener("change", (e) => {
    const next = e.target.value;
    if (STATE.basemaps[STATE.activeBasemap]) {
      STATE.map.removeLayer(STATE.basemaps[STATE.activeBasemap]);
    }
    STATE.basemaps[next].addTo(STATE.map);
    STATE.activeBasemap = next;
  });

  // Couches checkboxes
  document.querySelectorAll('#layer-controls input[type="checkbox"]').forEach((cb) => {
    cb.addEventListener("change", async () => {
      const name = cb.dataset.layer;
      if (name === "heatmap") {
        document.getElementById("heatmap-options").classList.toggle("hidden", !cb.checked);
      }
      if (cb.checked) {
        await ensureLayerLoaded(name, true);
      } else if (STATE.leafletLayers[name]) {
        STATE.map.removeLayer(STATE.leafletLayers[name]);
      }
      updateDynamicLegend();
    });
  });

  // Presets thématiques
  document.querySelectorAll(".preset-pills .pill").forEach((btn) => {
    btn.addEventListener("click", async () => {
      document.querySelectorAll(".preset-pills .pill").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      const preset = btn.dataset.preset;
      const desired = {
        tarif: ["site_evs", "points", "zones_tarifaires", "limites_regionales"],
        heatmap: ["site_evs", "heatmap", "limites_regionales"],
        concentration: ["site_evs", "points", "concentration", "limites_regionales"],
        routes: ["site_evs", "points", "routes", "limites_regionales"],
        admin: ["site_evs", "points", "limites_regionales", "limites_departementales", "chefs_lieux"],
      }[preset];

      document.getElementById("heatmap-options").classList.toggle("hidden", !desired.includes("heatmap"));

      for (const cb of document.querySelectorAll('#layer-controls input[type="checkbox"]')) {
        const shouldOn = desired.includes(cb.dataset.layer);
        cb.checked = shouldOn;
        if (shouldOn) {
          await ensureLayerLoaded(cb.dataset.layer, true);
        } else if (STATE.leafletLayers[cb.dataset.layer]) {
          STATE.map.removeLayer(STATE.leafletLayers[cb.dataset.layer]);
        }
      }
      if (preset === "concentration") {
        document.getElementById("map-color-mode").value = "concentration";
        renderPointsLayer();
      } else if (preset === "tarif") {
        document.getElementById("map-color-mode").value = "tarif";
        renderPointsLayer();
      }
      updateDynamicLegend();
    });
  });

  // Options Carte de chaleur
  document.getElementById("heatmap-metric").addEventListener("change", () => {
    renderHeatmapLayer();
    updateDynamicLegend();
  });
  document.getElementById("heatmap-radius").addEventListener("input", (e) => {
    document.getElementById("heat-radius-val").textContent = `${e.target.value} px`;
    renderHeatmapLayer();
  });

  // Opacité polygones
  document.getElementById("polygon-opacity").addEventListener("input", (e) => {
    STATE.polygonOpacity = Number(e.target.value) / 100;
    document.getElementById("opacity-val").textContent = `${e.target.value}%`;
    ["zones_tarifaires", "concentration"].forEach((name) => {
      if (STATE.leafletLayers[name]) {
        STATE.leafletLayers[name].setStyle({ fillOpacity: STATE.polygonOpacity });
      }
    });
  });

  // Filtres carte
  ["map-search", "map-filter-region", "map-filter-milieu", "map-color-mode"].forEach((id) => {
    document.getElementById(id).addEventListener("input", () => {
      renderPointsLayer();
      renderHeatmapLayer();
      updateDynamicLegend();
    });
  });
  document.getElementById("toggle-point-labels")?.addEventListener("change", () => {
    renderPointsLayer();
  });

  // Simulateur
  document.getElementById("sim-point-select").addEventListener("change", (e) => {
    const pid = e.target.value;
    if (!pid) {
      clearSimulationSelection();
      return;
    }
    runSimulation({ point_id: Number(pid) });
  });

  document.getElementById("btn-clear-sim")?.addEventListener("click", (e) => {
    e.stopPropagation();
    clearSimulationSelection(true);
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (document.querySelector(".modal:not(.hidden)")) return;
    if (STATE.pickModeForForm) {
      STATE.pickModeForForm = false;
      updateBannerMode(false);
      toast("Placement du point annulé.");
      return;
    }
    if (STATE.simLastTarget) {
      clearSimulationSelection(true);
    }
  });

  document.getElementById("sim-tonnage").addEventListener("input", () => {
    if (STATE.simLastTarget) {
      runSimulation(STATE.simLastTarget, false);
    }
  });

  document.querySelectorAll(".tonnage-presets .mini-pill").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tonnage-presets .mini-pill").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById("sim-tonnage").value = btn.dataset.ton;
      if (STATE.simLastTarget) {
        runSimulation(STATE.simLastTarget, false);
      }
    });
  });

  // Tableau filtres & actions
  ["tbl-search", "tbl-region", "tbl-milieu", "tbl-zone"].forEach((id) => {
    document.getElementById(id).addEventListener("input", renderPointsTable);
  });

  document.getElementById("btn-reset-points").addEventListener("click", async () => {
    if (!confirm("Restaurer la liste initiale des 98 points de livraison d'origine ?")) return;
    try {
      await apiJson("/api/points/reset", { method: "POST" });
      await loadPointsAndRender();
      refreshAnalytics();
      toast("Les 98 points d'origine ont été restaurés.");
    } catch (err) {
      toast(err.message, true);
    }
  });

  document.getElementById("btn-refresh-analytics").addEventListener("click", () => refreshAnalytics(true));

  // Modal Point
  document.getElementById("btn-close-modal").addEventListener("click", closePointModal);
  document.getElementById("btn-cancel-modal").addEventListener("click", closePointModal);
  document.getElementById("btn-pick-on-map").addEventListener("click", () => {
    document.getElementById("point-modal").classList.add("hidden");
    switchToMapTab();
    STATE.pickModeForForm = true;
    updateBannerMode(true);
  });
  document.getElementById("point-form").addEventListener("submit", handleSavePoint);

  // Modal Vente & onglet Ventes
  document.getElementById("btn-close-vente-modal").addEventListener("click", closeVenteModal);
  document.getElementById("btn-cancel-vente-modal").addEventListener("click", closeVenteModal);
  document.getElementById("vente-form").addEventListener("submit", handleSaveVente);
  document.getElementById("btn-close-fiche-modal").addEventListener("click", closeFicheModal);
  document.getElementById("btn-close-fiche-modal-2").addEventListener("click", closeFicheModal);
  document.getElementById("btn-new-vente-from-tab").addEventListener("click", () => {
    switchToMapTab();
    toast("Cliquez sur la carte ou choisissez une localité dans le simulateur pour créer une vente.");
  });

  // Modal Utilisateurs
  const usersBtn = document.getElementById("btn-manage-users");
  if (usersBtn) {
    usersBtn.addEventListener("click", openUsersModal);
  }
  document.getElementById("btn-close-users-modal").addEventListener("click", () => {
    resetUserForm();
    document.getElementById("users-modal").classList.add("hidden");
  });
  document.getElementById("btn-cancel-user-edit")?.addEventListener("click", resetUserForm);
  document.getElementById("btn-toggle-u-password")?.addEventListener("click", () => {
    const pwd = document.getElementById("u-password");
    const btn = document.getElementById("btn-toggle-u-password");
    if (!pwd) return;
    const isHidden = pwd.type === "password";
    pwd.type = isHidden ? "text" : "password";
    if (btn) btn.textContent = isHidden ? "🙈" : "👁";
  });
  document.getElementById("user-create-form").addEventListener("submit", handleCreateUser);

  // Journal d'Audit Super Admin
  document.getElementById("btn-open-audit")?.addEventListener("click", () => {
    document.querySelectorAll(".nav-tab").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
    document.getElementById("view-audit")?.classList.add("active");
    document.getElementById("btn-open-audit")?.classList.add("btn-audit-active");
    loadAuditLogs();
  });
  document.getElementById("btn-refresh-audit")?.addEventListener("click", () => loadAuditLogs(true));
  ["audit-search", "audit-filter-action", "audit-filter-entity"].forEach((id) => {
    document.getElementById(id)?.addEventListener("input", () => loadAuditLogs());
  });
}

function initPanelResizers() {
  const workspace = document.querySelector(".map-workspace");
  const mapStage = document.querySelector(".map-stage");
  if (mapStage && typeof ResizeObserver !== "undefined") {
    const ro = new ResizeObserver(() => {
      STATE.map?.invalidateSize({ pan: false });
    });
    ro.observe(mapStage);
  }
  const setupResizer = ({ resizerId, panelId, side, minW, defaultW, storageKey }) => {
    const resizer = document.getElementById(resizerId);
    const panel = document.getElementById(panelId);
    if (!resizer || !panel || !workspace) return;

    const clampWidth = (raw) => {
      const wsW = workspace.clientWidth || window.innerWidth;
      const otherPanel = document.getElementById(side === "left" ? "panel-right" : "panel-left");
      const otherW = otherPanel && !otherPanel.classList.contains("collapsed") ? otherPanel.offsetWidth : 0;
      const maxW = Math.max(minW, Math.min(620, wsW - otherW - 240));
      return Math.round(Math.max(minW, Math.min(maxW, raw)));
    };

    try {
      const saved = Number(localStorage.getItem(storageKey));
      if (saved && Number.isFinite(saved)) {
        panel.style.width = `${clampWidth(saved)}px`;
      }
    } catch (_) {}

    resizer.addEventListener("dblclick", () => {
      panel.style.width = `${defaultW}px`;
      try {
        localStorage.removeItem(storageKey);
      } catch (_) {}
      STATE.map?.invalidateSize({ pan: false });
    });

    resizer.addEventListener("pointerdown", (ev) => {
      ev.preventDefault();
      const startX = ev.clientX;
      const startW = panel.getBoundingClientRect().width;
      resizer.classList.add("active");
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";

      const onMove = (moveEv) => {
        const dx = moveEv.clientX - startX;
        const nextW = side === "left" ? startW + dx : startW - dx;
        panel.style.width = `${clampWidth(nextW)}px`;
        STATE.map?.invalidateSize({ pan: false });
      };

      const onUp = () => {
        resizer.classList.remove("active");
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        window.removeEventListener("pointercancel", onUp);
        try {
          localStorage.setItem(storageKey, String(Math.round(panel.getBoundingClientRect().width)));
        } catch (_) {}
        STATE.map?.invalidateSize({ pan: false });
      };

      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
      window.addEventListener("pointercancel", onUp);
    });
  };

  setupResizer({
    resizerId: "resizer-left",
    panelId: "panel-left",
    side: "left",
    minW: 220,
    defaultW: 315,
    storageKey: "evs_panel_left_w",
  });
  setupResizer({
    resizerId: "resizer-right",
    panelId: "panel-right",
    side: "right",
    minW: 240,
    defaultW: 365,
    storageKey: "evs_panel_right_w",
  });
}

function switchToMapTab() {
  document.querySelector('.nav-tab[data-view="map"]').click();
}

function populateReferenceDropdowns() {
  const regSelects = [
    document.getElementById("map-filter-region"),
    document.getElementById("tbl-region"),
  ];
  for (const sel of regSelects) {
    sel.innerHTML = '<option value="">Toutes régions</option>';
    (STATE.meta.regions || []).forEach((r) => {
      const opt = document.createElement("option");
      opt.value = r;
      opt.textContent = r;
      sel.appendChild(opt);
    });
  }

  const tblZone = document.getElementById("tbl-zone");
  tblZone.innerHTML = '<option value="">Toutes tranches</option>';
  (STATE.meta.distances_points || []).forEach((d) => {
    const opt = document.createElement("option");
    opt.value = d;
    opt.textContent = d;
    tblZone.appendChild(opt);
  });
}

// ---------------- GESTION DES COUCHES CARTOGRAPHIQUES ----------------
async function ensureLayerLoaded(name, addToMap = false) {
  if (name === "points") {
    renderPointsLayer();
    if (addToMap && STATE.leafletLayers.points && !STATE.map.hasLayer(STATE.leafletLayers.points)) {
      STATE.leafletLayers.points.addTo(STATE.map);
    }
    return;
  }
  if (name === "heatmap") {
    renderHeatmapLayer(addToMap);
    return;
  }

  if (!STATE.layerCache[name]) {
    STATE.layerCache[name] = await apiJson(`/api/layers/${name}`);
  }
  if (!STATE.leafletLayers[name]) {
    STATE.leafletLayers[name] = buildLeafletLayer(name, STATE.layerCache[name]);
  }
  if (addToMap && !STATE.map.hasLayer(STATE.leafletLayers[name])) {
    STATE.leafletLayers[name].addTo(STATE.map);
  }
}

function buildLeafletLayer(name, geojson) {
  if (name === "site_evs") {
    return L.geoJSON(geojson, {
      pane: "simPane",
      pointToLayer: (_, latlng) =>
        L.marker(latlng, {
          icon: L.divIcon({
            className: "",
            html: '<div class="evs-marker-wrap"><div class="evs-pulse-ring"></div><div class="evs-core"></div></div>',
            iconSize: [34, 34],
            iconAnchor: [17, 17],
          }),
        }),
      onEachFeature: (ft, layer) => {
        const p = ft.properties;
        layer.bindPopup(
          `<div class="popup-card">
            <div class="popup-title">🏭 Usine Éléphant Vert Sénégal (EVS)</div>
            <div class="popup-meta">
              Point de départ des camions de livraison<br/>
              UTM 28N : <span class="mono">${p.X}, ${p.Y}</span>
            </div>
          </div>`
        );
      },
    });
  }

  if (name === "zones_tarifaires") {
    return L.geoJSON(geojson, {
      pane: "polygonsPane",
      style: (ft) => {
        const col = ZONE_COLORS[ft.properties.Zones] || "#64748b";
        return {
          color: col,
          weight: 1.5,
          opacity: 0.85,
          fillColor: col,
          fillOpacity: STATE.polygonOpacity,
        };
      },
      onEachFeature: (ft, layer) => {
        const p = ft.properties;
        layer.bindTooltip(`Zone ${p.Zones} • ${p.tarif_label}`, { sticky: true });
      },
    });
  }

  if (name === "concentration") {
    return L.geoJSON(geojson, {
      pane: "polygonsPane",
      style: (ft) => {
        const col = CONC_COLORS[ft.properties["Degré"]] || "#94a3b8";
        return {
          color: col,
          weight: 1,
          opacity: 0.75,
          fillColor: col,
          fillOpacity: STATE.polygonOpacity,
        };
      },
      onEachFeature: (ft, layer) => {
        layer.bindTooltip(`Concentration 20 km : ${ft.properties["Degré"]}`, { sticky: true });
      },
    });
  }

  if (name === "limites_regionales") {
    return L.geoJSON(geojson, {
      pane: "adminPane",
      interactive: false,
      style: {
        color: "#94a3b8",
        weight: 1.6,
        opacity: 0.8,
        fillOpacity: 0,
      },
    });
  }

  if (name === "limites_departementales") {
    return L.geoJSON(geojson, {
      pane: "adminPane",
      style: {
        color: "#64748b",
        weight: 1,
        dashArray: "4 4",
        opacity: 0.75,
        fillOpacity: 0,
      },
      onEachFeature: (ft, layer) => {
        const p = ft.properties;
        layer.bindTooltip(`Dépt : ${p.DEPT} (${p.REG})`, { sticky: true });
      },
    });
  }

  if (name === "routes") {
    return L.geoJSON(geojson, {
      pane: "routesPane",
      style: (ft) => {
        const p = ft.properties;
        const isBitume = p.REVET === "Bitumé";
        const cls = p.CLASS_DTGC;
        let color = "#fb923c";
        let weight = 1.6;
        if (cls === "Autoroute") {
          color = "#f43f5e";
          weight = 3.2;
        } else if (cls === "Nationale") {
          color = "#f59e0b";
          weight = 2.4;
        } else if (cls === "Régionale") {
          color = "#38bdf8";
          weight = 1.8;
        }
        return {
          color,
          weight,
          opacity: isBitume ? 0.9 : 0.65,
          dashArray: isBitume ? null : "5 4",
        };
      },
      onEachFeature: (ft, layer) => {
        const p = ft.properties;
        layer.bindTooltip(
          `${p.Nom || "Route"} • ${p.CLASS_DTGC} (${p.REVET}) • ${p.length_km || "?"} km`,
          { sticky: true }
        );
      },
    });
  }

  if (name === "chefs_lieux") {
    return L.geoJSON(geojson, {
      pane: "pointsPane",
      pointToLayer: (ft, latlng) =>
        L.circleMarker(latlng, {
          radius: 5.5,
          color: "#ffffff",
          weight: 1.5,
          fillColor: "#c084fc",
          fillOpacity: 0.95,
        }),
      onEachFeature: (ft, layer) => {
        const p = ft.properties;
        layer.bindTooltip(`Chef-lieu : ${p.REG}`, { direction: "top" });
      },
    });
  }

  return L.geoJSON(geojson);
}

// ---------------- POINTS DE LIVRAISON (CARTE + LISTE) ----------------
async function loadPointsAndRender() {
  const fc = await apiJson("/api/layers/points");
  STATE.layerCache.points = fc;
  STATE.pointsRaw = fc.features.map((f) => f.properties);

  document.getElementById("lc-points").textContent = STATE.pointsRaw.length;

  populateSimulatorPointsSelect();
  renderPointsLayer();
  renderHeatmapLayer();
  renderPointsTable();
}

function renderHeatmapLayer(forceAdd = false) {
  if (!STATE.map || typeof L.heatLayer !== "function") return;
  const cb = document.querySelector('#layer-controls input[data-layer="heatmap"]');
  const isEnabled = forceAdd || (cb && cb.checked);

  if (STATE.leafletLayers.heatmap) {
    STATE.map.removeLayer(STATE.leafletLayers.heatmap);
  }

  const metric = document.getElementById("heatmap-metric").value;
  const radius = Number(document.getElementById("heatmap-radius").value) || 28;
  let heatPoints = [];

  if (metric === "ventes") {
    const activeVentes = (STATE.ventes || []).filter((v) => v.statut !== "Annulée" && v.lat && v.lon);
    const maxTon = Math.max(1, ...activeVentes.map((v) => Number(v.tonnage || 1)));
    heatPoints = activeVentes.map((v) => [v.lat, v.lon, Math.max(0.25, Number(v.tonnage || 1) / maxTon)]);
    document.getElementById("lc-heat").textContent = activeVentes.length;
  } else {
    const filtered = getFilteredMapPoints();
    const maxTarif = Math.max(1, ...filtered.map((p) => Number(p.tarif_mid || 0)));
    heatPoints = filtered.map((p) => {
      const intensity = metric === "tarif" ? Math.max(0.15, Number(p.tarif_mid || 0) / maxTarif) : 0.75;
      return [p.lat, p.lon, intensity];
    });
    document.getElementById("lc-heat").textContent = filtered.length;
  }

  const heat = L.heatLayer(heatPoints, {
    radius,
    blur: Math.round(radius * 0.72),
    maxZoom: 11,
    minOpacity: 0.35,
    gradient: {
      0.15: "#22d3ee",
      0.4: "#4ade80",
      0.65: "#facc15",
      0.85: "#f97316",
      1.0: "#ef4444",
    },
  });

  STATE.leafletLayers.heatmap = heat;
  if (isEnabled) {
    heat.addTo(STATE.map);
  }
}

function populateSimulatorPointsSelect() {
  const sel = document.getElementById("sim-point-select");
  const cur = sel.value;
  sel.innerHTML = '<option value="">-- Ou choisir un point référencé --</option>';
  const sorted = [...STATE.pointsRaw].sort((a, b) => a.LOCALITE.localeCompare(b.LOCALITE));
  sorted.forEach((p) => {
    const opt = document.createElement("option");
    opt.value = p.id;
    opt.textContent = `${p.LOCALITE} (${p.REGION} • ${p.tarif_label})`;
    sel.appendChild(opt);
  });
  if (cur) sel.value = cur;
}

function getFilteredMapPoints() {
  const q = document.getElementById("map-search").value.trim().toLowerCase();
  const reg = document.getElementById("map-filter-region").value;
  const mil = document.getElementById("map-filter-milieu").value;
  return STATE.pointsRaw.filter((p) => {
    if (reg && p.REGION !== reg) return false;
    if (mil && p.MILIEU !== mil) return false;
    if (q) {
      const hay = `${p.LOCALITE} ${p.COMMUNE} ${p.DEPARTEMEN} ${p.REGION} ${p.Distance}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

function renderPointsLayer() {
  if (!STATE.map) return;
  if (STATE.leafletLayers.points) {
    STATE.map.removeLayer(STATE.leafletLayers.points);
  }

  const filtered = getFilteredMapPoints();
  const mode = document.getElementById("map-color-mode").value;
  document.getElementById("map-filter-status").textContent =
    `${filtered.length} / ${STATE.pointsRaw.length} points affichés`;

  const showLabels = document.getElementById("toggle-point-labels")?.checked !== false;
  const group = L.layerGroup();
  filtered.forEach((p) => {
    const col = getPointColor(p, mode);
    const marker = L.circleMarker([p.lat, p.lon], {
      pane: "pointsPane",
      radius: 6.5,
      color: "#ffffff",
      weight: 1.8,
      fillColor: col,
      fillOpacity: 0.95,
    });

    marker.bindTooltip(`${p.LOCALITE} • ${p.tarif_label}`, { direction: "top" });
    if (showLabels && p.LOCALITE) {
      L.marker([p.lat, p.lon], {
        pane: "labelsPane",
        interactive: false,
        keyboard: false,
        icon: L.divIcon({
          className: "point-label-icon",
          html: `<span class="point-label-tag">${escapeHtml(p.LOCALITE)}</span>`,
          iconSize: [0, 0],
          iconAnchor: [0, 0],
        }),
      }).addTo(group);
    }
    marker.on("click", (ev) => {
      L.DomEvent.stopPropagation(ev);
      if (STATE.pickModeForForm) return;
      document.getElementById("sim-point-select").value = String(p.id);
      runSimulation({ point_id: p.id });

      const popupHtml = `
        <div class="popup-card">
          <div class="popup-title">${escapeHtml(p.LOCALITE)}</div>
          <div class="popup-meta">
            <strong>Commune :</strong> ${escapeHtml(p.COMMUNE)}<br/>
            <strong>Dépt / Région :</strong> ${escapeHtml(p.DEPARTEMEN)} / ${escapeHtml(p.REGION)}<br/>
            <strong>Milieu :</strong> ${escapeHtml(p.MILIEU)}<br/>
            <strong>Zone :</strong> ${escapeHtml(p.Distance)}<br/>
            <strong>Tarif / T :</strong> <span class="mono">${escapeHtml(p.tarif_label)}</span><br/>
            <strong>Dist. Site EVS :</strong> ${p.dist_evs_km} km<br/>
            <strong>Concentration :</strong> ${escapeHtml(p.concentration)}
          </div>
          <div class="popup-actions">
            ${isSuperAdmin() ? `<button class="tbl-btn" onclick="openPointModal(${p.id})">Éditer</button>` : ""}
          </div>
        </div>
      `;
      marker.bindPopup(popupHtml).openPopup();
    });

    marker.addTo(group);
  });

  STATE.leafletLayers.points = group;
  const cb = document.querySelector('#layer-controls input[data-layer="points"]');
  if (!cb || cb.checked) {
    group.addTo(STATE.map);
  }
}

function updateDynamicLegend() {
  const box = document.getElementById("dynamic-legend");
  const mode = document.getElementById("map-color-mode").value;
  let html = "";

  if (mode === "tarif") {
    html += `<div class="legend-group-title">Points — Tarif / Tonne</div>
      <div class="legend-row"><span class="legend-color" style="background:#10b981"></span>≤ 5 000 FCFA</div>
      <div class="legend-row"><span class="legend-color" style="background:#84cc16"></span>5 001 – 8 000 FCFA</div>
      <div class="legend-row"><span class="legend-color" style="background:#f59e0b"></span>8 001 – 12 000 FCFA</div>
      <div class="legend-row"><span class="legend-color" style="background:#f97316"></span>12 001 – 16 000 FCFA</div>
      <div class="legend-row"><span class="legend-color" style="background:#ef4444"></span>&gt; 16 000 FCFA</div>`;
  } else if (mode === "milieu") {
    html += `<div class="legend-group-title">Points — Milieu</div>
      <div class="legend-row"><span class="legend-color" style="background:#38bdf8"></span>URBAIN</div>
      <div class="legend-row"><span class="legend-color" style="background:#10b981"></span>RURAL</div>`;
  } else {
    html += `<div class="legend-group-title">Concentration 20 km</div>`;
    Object.entries(CONC_COLORS).forEach(([k, c]) => {
      html += `<div class="legend-row"><span class="legend-color" style="background:${c}"></span>${k}</div>`;
    });
  }

  const heatOn = document.querySelector('input[data-layer="heatmap"]')?.checked;
  if (heatOn) {
    const metricLabel = {
      density: "Densité des points",
      tarif: "Intensité tarifaire (FCFA/t)",
      ventes: "Volume des ventes (tonnes)",
    }[document.getElementById("heatmap-metric").value];
    html += `<div class="legend-group-title">Carte de chaleur — ${metricLabel}</div>
      <div class="legend-gradient-bar"></div>
      <div class="legend-gradient-labels"><span>Faible</span><span>Moyenne</span><span>Forte</span></div>`;
  }

  const zonesOn = document.querySelector('input[data-layer="zones_tarifaires"]')?.checked;
  if (zonesOn && STATE.meta?.zones_tarifaires?.length) {
    html += `<div class="legend-group-title">Zones de desserte (intervalles de distance)</div>`;
    STATE.meta.zones_tarifaires.forEach((z) => {
      const col = ZONE_COLORS[z.Zones] || "#64748b";
      html += `<div class="legend-row"><span class="legend-color" style="background:${col}"></span>${escapeHtml(z.Zones)} <span class="mono muted" style="margin-left:auto">${escapeHtml(z.Tarif_base)}</span></div>`;
    });
  }

  const concOn = document.querySelector('input[data-layer="concentration"]').checked;
  if (concOn && mode !== "concentration") {
    html += `<div class="legend-group-title">Polygones Concentration 20 km</div>`;
    Object.entries(CONC_COLORS).forEach(([k, c]) => {
      html += `<div class="legend-row"><span class="legend-color" style="background:${c}"></span>${k}</div>`;
    });
  }

  const routesOn = document.querySelector('input[data-layer="routes"]').checked;
  if (routesOn) {
    html += `<div class="legend-group-title">Réseau routier DTGC</div>
      <div class="legend-row"><span class="legend-color" style="background:#f43f5e"></span>Autoroute</div>
      <div class="legend-row"><span class="legend-color" style="background:#f59e0b"></span>Route Nationale</div>
      <div class="legend-row"><span class="legend-color" style="background:#38bdf8"></span>Route Régionale</div>
      <div class="legend-row"><span class="legend-color" style="background:#fb923c"></span>Départementale (pointillé = non bitumé)</div>`;
  }

  box.innerHTML = html;
}

// ---------------- SIMULATEUR DE TARIF ----------------
async function runSimulation(target, flyIfPoint = true) {
  const tonnage = Math.max(0.5, Number(document.getElementById("sim-tonnage").value) || 1);
  STATE.simLastTarget = target;

  // Ouvrir le panneau droit s'il était replié
  document.getElementById("panel-right").classList.remove("collapsed");
  document.getElementById("resizer-right")?.classList.remove("hidden");
  document.getElementById("btn-reopen-right").classList.add("hidden");

  try {
    const res = await apiJson("/api/simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...target, tonnage }),
    });
    STATE.simLastResult = res;
    renderSimulationResult(res);
    drawSimulationOverlay(res, flyIfPoint && target.point_id != null);
    if (!STATE.pickModeForForm) {
      document.getElementById("btn-clear-sim")?.classList.remove("hidden");
    }
  } catch (err) {
    toast(`Simulation impossible : ${err.message}`, true);
  }
}

function clearSimulationSelection(showToastMsg = false) {
  STATE.simOverlayGroup?.clearLayers();
  STATE.simLastTarget = null;
  STATE.simLastResult = null;
  STATE.map?.closePopup();

  const sel = document.getElementById("sim-point-select");
  if (sel) sel.value = "";

  const box = document.getElementById("sim-result");
  if (box) box.innerHTML = SIM_EMPTY_HTML;

  document.getElementById("btn-clear-sim")?.classList.add("hidden");
  if (showToastMsg) {
    toast("Sélection annulée.");
  }
}

function drawSimulationOverlay(res, shouldPan = false) {
  STATE.simOverlayGroup.clearLayers();
  const evsLatLng = [res.site_evs.lat, res.site_evs.lon];
  const destLatLng = [res.lat, res.lon];

  // Ligne directe Site EVS -> Destination
  L.polyline([evsLatLng, destLatLng], {
    pane: "simPane",
    color: "#38bdf8",
    weight: 2.5,
    dashArray: "7 6",
    opacity: 0.9,
  }).addTo(STATE.simOverlayGroup);

  // Connecteur vers route la plus proche si disponible
  if (res.nearest_route_point) {
    L.polyline([destLatLng, [res.nearest_route_point[1], res.nearest_route_point[0]]], {
      pane: "simPane",
      color: "#f59e0b",
      weight: 2,
      dashArray: "3 4",
      opacity: 0.85,
    }).addTo(STATE.simOverlayGroup);
  }

  // Marqueur cible
  L.circleMarker(destLatLng, {
    pane: "simPane",
    radius: 8,
    color: "#ffffff",
    weight: 2.5,
    fillColor: "#f59e0b",
    fillOpacity: 1,
  })
    .bindTooltip(`${res.matched_point ? res.matched_point.LOCALITE : "Point simulé"} • ${res.dist_evs_km} km`, {
      permanent: false,
    })
    .addTo(STATE.simOverlayGroup);

  if (shouldPan) {
    STATE.map.panTo(destLatLng, { animate: true });
  }
}

function renderSimulationResult(r) {
  const box = document.getElementById("sim-result");
  const totalStr =
    r.cout_total_min === r.cout_total_max
      ? fmtFCFA(r.cout_total_min)
      : `${Math.round(r.cout_total_min).toLocaleString("fr-FR")} – ${fmtFCFA(r.cout_total_max)}`;

  const nearbyHtml = (r.nearest_delivery_points || [])
    .map(
      (np) => `
      <div class="nearby-item" onclick="selectSimPoint(${np.id})">
        <div>
          <strong>${escapeHtml(np.localite)}</strong>
          <div class="muted small-text">${escapeHtml(np.region)} • ${escapeHtml(np.tarif_label)}</div>
        </div>
        <span class="mono small-text">${np.distance_km} km</span>
      </div>`
    )
    .join("");

  const routeInfo = r.nearest_route
    ? `${escapeHtml(r.nearest_route.Nom || "Tronçon")} (${escapeHtml(r.nearest_route.CLASS_DTGC)}, ${escapeHtml(r.nearest_route.REVET)}) à <strong>${r.nearest_route_km} km</strong>`
    : "Aucune route détectée à proximité";

  const createBtn = canWrite() && !r.matched_point
    ? `<button class="btn btn-ghost btn-sm" id="btn-sim-to-point">+ Enregistrer comme point de livraison</button>`
    : "";

  const saleBtn = canWrite()
    ? `<button class="btn btn-primary btn-sm" id="btn-sim-to-vente">🛒 Enregistrer en Vente / Devis</button>`
    : `<div class="sim-hint" style="text-align:center">Mode visualisation (lecture seule)</div>`;

  box.innerHTML = `
    <div class="sim-hero">
      <div class="sim-hero-label">Coût total estimé (${r.tonnage} t)</div>
      <div class="sim-hero-price">${totalStr}</div>
      <div class="sim-hero-sub">
        Tarif unitaire : <strong>${escapeHtml(r.tarif_unitaire_label)} / t</strong><br/>
        Base : ${escapeHtml(r.source_tarif)}
      </div>
    </div>

    <div class="sim-grid">
      <div class="sim-stat">
        <div class="sim-stat-k">Zone tarifaire</div>
        <div class="sim-stat-v">${escapeHtml(r.zone_tarifaire)}</div>
      </div>
      <div class="sim-stat">
        <div class="sim-stat-k">Distance Site EVS</div>
        <div class="sim-stat-v mono">${r.dist_evs_km} km <span class="muted small-text">(~${r.est_road_km} route)</span></div>
      </div>
      <div class="sim-stat">
        <div class="sim-stat-k">Région</div>
        <div class="sim-stat-v">${escapeHtml(r.region)}</div>
      </div>
      <div class="sim-stat">
        <div class="sim-stat-k">Département</div>
        <div class="sim-stat-v">${escapeHtml(r.departement)}</div>
      </div>
    </div>

    <div class="sim-box">
      <div class="sim-box-title">Contexte spatial &amp; accès routier</div>
      <div class="small-text"><strong>Concentration (20 km) :</strong> ${escapeHtml(r.concentration)}</div>
      <div class="small-text"><strong>Route la plus proche :</strong> ${routeInfo}</div>
      <div class="small-text mono muted">WGS84: ${r.lat}, ${r.lon} | UTM: ${r.utm_x}, ${r.utm_y}</div>
    </div>

    <div class="sim-box">
      <div class="sim-box-title">Points référencés les plus proches</div>
      ${nearbyHtml}
    </div>

    ${saleBtn}
    ${createBtn}
    <button type="button" class="btn btn-danger-ghost btn-sm" id="btn-sim-clear">✕ Annuler la sélection</button>
  `;

  document.getElementById("btn-sim-to-vente")?.addEventListener("click", () => openVenteModal(r));
  document.getElementById("btn-sim-clear")?.addEventListener("click", () => clearSimulationSelection(true));

  const saveBtn = document.getElementById("btn-sim-to-point");
  if (saveBtn) {
    saveBtn.addEventListener("click", () => {
      openPointModal(null, {
        lon: r.lon,
        lat: r.lat,
        REGION: r.region !== "Hors limite" ? r.region : "",
        DEPARTEMEN: r.departement !== "Hors limite" ? r.departement : "",
        Distance: r.zone_tarifaire,
        Tarif_T: r.tarif_unitaire_min === r.tarif_unitaire_max ? `${r.tarif_unitaire_min}f` : `${r.tarif_unitaire_min} à ${r.tarif_unitaire_max}f`,
      });
    });
  }
}

window.selectSimPoint = function (pointId) {
  document.getElementById("sim-point-select").value = String(pointId);
  runSimulation({ point_id: pointId });
};

// ---------------- TABLEAU DE BORD ANALYTIQUE ----------------
async function refreshAnalytics(showToast = false) {
  try {
    const data = await apiJson("/api/analytics");
    STATE.analytics = data;
    renderKPIs(data.kpis);
    renderCharts(data);
    if (showToast) toast("Indicateurs mis à jour.");
  } catch (err) {
    toast(`Erreur analytique : ${err.message}`, true);
  }
}

function renderKPIs(k) {
  const grid = document.getElementById("kpi-grid");
  grid.innerHTML = `
    <div class="kpi-card">
      <div class="kpi-title">Points de livraison</div>
      <div class="kpi-value">${k.total_points}</div>
      <div class="kpi-sub">${k.urbain_count} urbains • ${k.rural_count} ruraux</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Couverture territoriale</div>
      <div class="kpi-value">${k.regions_covered} / ${k.total_regions} régions</div>
      <div class="kpi-sub">${k.depts_covered} / ${k.total_depts} départements couverts</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Tarif moyen / Tonne</div>
      <div class="kpi-value">${k.avg_tarif.toLocaleString("fr-FR")} F</div>
      <div class="kpi-sub">Min ${k.min_tarif.toLocaleString("fr-FR")} F • Max ${k.max_tarif.toLocaleString("fr-FR")} F</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Distance moyenne Site EVS</div>
      <div class="kpi-value">${k.avg_dist_km} km</div>
      <div class="kpi-sub">Éloignement maximal : ${k.max_dist_km} km</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Réseau routier DTGC</div>
      <div class="kpi-value">${k.total_road_km.toLocaleString("fr-FR")} km</div>
      <div class="kpi-sub">${k.paved_pct}% bitumé • ${k.zones_count} zones tarifaires</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Ventes enregistrées</div>
      <div class="kpi-value">${k.ventes_count || 0}</div>
      <div class="kpi-sub">${k.ventes_tonnage || 0} t • ${(k.ventes_ca_estime || 0).toLocaleString("fr-FR")} F</div>
    </div>
  `;
}

function makeOrReplaceChart(key, canvasId, config) {
  if (STATE.charts[key]) {
    STATE.charts[key].destroy();
  }
  const ctx = document.getElementById(canvasId);
  STATE.charts[key] = new Chart(ctx, config);
}

function renderCharts(data) {
  Chart.defaults.color = "#94a3b8";
  Chart.defaults.borderColor = "rgba(148, 163, 184, 0.12)";

  // 1. Régions : Nombre de points + Tarif moyen
  makeOrReplaceChart("regions", "chart-regions", {
    type: "bar",
    data: {
      labels: data.regions.map((r) => r.region),
      datasets: [
        {
          label: "Nombre de points",
          data: data.regions.map((r) => r.count),
          backgroundColor: "rgba(16, 185, 129, 0.72)",
          borderRadius: 6,
          yAxisID: "y",
        },
        {
          label: "Tarif moyen (FCFA/t)",
          data: data.regions.map((r) => r.avg_tarif),
          type: "line",
          borderColor: "#38bdf8",
          backgroundColor: "#38bdf8",
          tension: 0.3,
          yAxisID: "y1",
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: {
        y: { beginAtZero: true, title: { display: true, text: "Points" } },
        y1: {
          beginAtZero: true,
          position: "right",
          grid: { drawOnChartArea: false },
          title: { display: true, text: "FCFA / tonne" },
        },
      },
    },
  });

  // 2. Zones / tranches
  makeOrReplaceChart("zones", "chart-zones", {
    type: "bar",
    data: {
      labels: data.zones.map((z) => z.zone),
      datasets: [
        {
          label: "Points de livraison",
          data: data.zones.map((z) => z.count),
          backgroundColor: "#f59e0b",
          borderRadius: 6,
        },
      ],
    },
    options: {
      indexAxis: "y",
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { display: false } },
    },
  });

  // 3. Concentration spatiale
  makeOrReplaceChart("concentration", "chart-concentration", {
    type: "doughnut",
    data: {
      labels: data.concentration.map((c) => c.degre),
      datasets: [
        {
          data: data.concentration.map((c) => c.count),
          backgroundColor: data.concentration.map((c) => CONC_COLORS[c.degre] || "#64748b"),
          borderWidth: 0,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { position: "right" } },
    },
  });

  // 4. Routes Bitumé vs Non bitumé
  makeOrReplaceChart("routes", "chart-routes", {
    type: "bar",
    data: {
      labels: data.routes.map((r) => r.classe),
      datasets: [
        {
          label: "Bitumé (km)",
          data: data.routes.map((r) => r.bitume),
          backgroundColor: "#10b981",
          borderRadius: 4,
        },
        {
          label: "Non bitumé (km)",
          data: data.routes.map((r) => r.non_bitume),
          backgroundColor: "#fb923c",
          borderRadius: 4,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      scales: { x: { stacked: true }, y: { stacked: true } },
    },
  });

  // 5. Milieu Urbain vs Rural
  makeOrReplaceChart("milieu", "chart-milieu", {
    type: "doughnut",
    data: {
      labels: data.milieu.map((m) => m.label),
      datasets: [
        {
          data: data.milieu.map((m) => m.count),
          backgroundColor: ["#10b981", "#38bdf8"],
          borderWidth: 0,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: { legend: { position: "right" } },
    },
  });
}

// ---------------- TABLEAU & CRUD DES POINTS ----------------
function renderPointsTable() {
  const q = document.getElementById("tbl-search").value.trim().toLowerCase();
  const reg = document.getElementById("tbl-region").value;
  const mil = document.getElementById("tbl-milieu").value;
  const zone = document.getElementById("tbl-zone").value;

  const rows = STATE.pointsRaw.filter((p) => {
    if (reg && p.REGION !== reg) return false;
    if (mil && p.MILIEU !== mil) return false;
    if (zone && p.Distance !== zone) return false;
    if (q) {
      const hay = `${p.LOCALITE} ${p.COMMUNE} ${p.DEPARTEMEN} ${p.REGION}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  document.getElementById("tbl-count").textContent = `${rows.length} résultat(s)`;
  const tbody = document.getElementById("points-tbody");

  tbody.innerHTML = rows
    .map(
      (p) => `
      <tr>
        <td class="mono muted">${p.id}</td>
        <td><strong>${escapeHtml(p.LOCALITE)}</strong></td>
        <td>${escapeHtml(p.COMMUNE)}</td>
        <td>${escapeHtml(p.DEPARTEMEN)}</td>
        <td>${escapeHtml(p.REGION)}</td>
        <td><span class="tag ${p.MILIEU === "URBAIN" ? "tag-urbain" : "tag-rural"}">${escapeHtml(p.MILIEU)}</span></td>
        <td>${escapeHtml(p.Distance)}</td>
        <td><span class="tag tag-tarif">${escapeHtml(p.tarif_label)}</span></td>
        <td class="mono">${p.dist_evs_km} km</td>
        <td>${escapeHtml(p.concentration)}</td>
        <td>
          <div class="action-links">
            <button class="tbl-btn" onclick="focusPointOnMap(${p.id})">Carte</button>
            ${isSuperAdmin() ? `<button class="tbl-btn" onclick="openPointModal(${p.id})">Éditer</button>
            <button class="tbl-btn danger" onclick="deletePoint(${p.id})">Suppr.</button>` : ""}
          </div>
        </td>
      </tr>`
    )
    .join("");
}

window.focusPointOnMap = function (pointId) {
  const pt = STATE.pointsRaw.find((p) => p.id === pointId);
  if (!pt) return;
  switchToMapTab();
  STATE.map.flyTo([pt.lat, pt.lon], 11, { duration: 0.7 });
  document.getElementById("sim-point-select").value = String(pt.id);
  runSimulation({ point_id: pt.id }, false);
};

window.openPointModal = function (pointId = null, prefill = null) {
  if (pointId && !isSuperAdmin()) {
    toast("Modification de la table attributaire réservée au Super Administrateur.", true);
    return;
  }
  if (!pointId && !canWrite()) {
    toast("Accès en lecture seule : ajout non autorisé.", true);
    return;
  }
  const modal = document.getElementById("point-modal");
  const title = document.getElementById("modal-title");
  document.getElementById("point-form").reset();

  if (pointId) {
    const p = STATE.pointsRaw.find((item) => item.id === pointId);
    if (!p) return;
    title.textContent = `Modifier le point #${p.id} — ${p.LOCALITE}`;
    document.getElementById("f-id").value = p.id;
    document.getElementById("f-localite").value = p.LOCALITE || "";
    document.getElementById("f-commune").value = p.COMMUNE || "";
    document.getElementById("f-lon").value = p.lon;
    document.getElementById("f-lat").value = p.lat;
    document.getElementById("f-region").value = p.REGION || "";
    document.getElementById("f-dept").value = p.DEPARTEMEN || "";
    document.getElementById("f-milieu").value = p.MILIEU || "RURAL";
    document.getElementById("f-distance").value = p.Distance || "";
    document.getElementById("f-tarif").value = p.Tarif_T || "";
  } else {
    title.textContent = "Nouveau point de livraison";
    document.getElementById("f-id").value = "";
    if (prefill) {
      document.getElementById("f-lon").value = prefill.lon ?? "";
      document.getElementById("f-lat").value = prefill.lat ?? "";
      document.getElementById("f-region").value = prefill.REGION ?? "";
      document.getElementById("f-dept").value = prefill.DEPARTEMEN ?? "";
      document.getElementById("f-distance").value = prefill.Distance ?? "";
      document.getElementById("f-tarif").value = prefill.Tarif_T ?? "";
    }
  }
  modal.classList.remove("hidden");
};

function closePointModal() {
  document.getElementById("point-modal").classList.add("hidden");
}

async function handleSavePoint(e) {
  e.preventDefault();
  const id = document.getElementById("f-id").value;
  const payload = {
    LOCALITE: document.getElementById("f-localite").value.trim(),
    COMMUNE: document.getElementById("f-commune").value.trim(),
    lon: Number(document.getElementById("f-lon").value),
    lat: Number(document.getElementById("f-lat").value),
    REGION: document.getElementById("f-region").value.trim(),
    DEPARTEMEN: document.getElementById("f-dept").value.trim(),
    MILIEU: document.getElementById("f-milieu").value,
    Distance: document.getElementById("f-distance").value.trim(),
    Tarif_T: document.getElementById("f-tarif").value.trim(),
  };

  try {
    if (id) {
      await apiJson(`/api/points/${id}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast(`Point #${id} mis à jour.`);
    } else {
      const created = await apiJson("/api/points", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast(`Point "${created.LOCALITE}" ajouté (${created.REGION} • ${created.tarif_label}).`);
    }
    closePointModal();
    await loadPointsAndRender();
    refreshAnalytics();
  } catch (err) {
    toast(err.message, true);
  }
}

window.deletePoint = async function (pointId) {
  if (!isSuperAdmin()) {
    toast("Suppression des points réservée au Super Administrateur.", true);
    return;
  }
  const pt = STATE.pointsRaw.find((p) => p.id === pointId);
  if (!confirm(`Supprimer le point "${pt ? pt.LOCALITE : pointId}" ?`)) return;
  try {
    await apiJson(`/api/points/${pointId}`, { method: "DELETE" });
    toast("Point supprimé.");
    await loadPointsAndRender();
    refreshAnalytics();
  } catch (err) {
    toast(err.message, true);
  }
};

// ---------------- VENTES & COMMANDES (POSTGRESQL) ----------------
async function loadVentes() {
  try {
    STATE.ventes = await apiJson("/api/ventes");
    document.getElementById("nav-ventes-count").textContent = STATE.ventes.length;
    renderVentesView();
    if (document.getElementById("heatmap-metric")?.value === "ventes") {
      renderHeatmapLayer();
    }
  } catch (err) {
    toast(`Erreur chargement ventes : ${err.message}`, true);
  }
}

function renderVentesView() {
  const active = STATE.ventes.filter((v) => v.statut !== "Annulée");
  const totalTonnage = active.reduce((acc, v) => acc + Number(v.tonnage || 0), 0);
  const caMid = active.reduce(
    (acc, v) => acc + (Number(v.cout_total_min || 0) + Number(v.cout_total_max || 0)) / 2,
    0
  );

  document.getElementById("ventes-kpi-grid").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-title">Total commandes / devis</div>
      <div class="kpi-value">${STATE.ventes.length}</div>
      <div class="kpi-sub">${active.length} active(s)</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Tonnage cumulé</div>
      <div class="kpi-value">${totalTonnage.toFixed(1)} t</div>
      <div class="kpi-sub">Hors commandes annulées</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-title">Chiffre d'affaires transport estimé</div>
      <div class="kpi-value">${Math.round(caMid).toLocaleString("fr-FR")} F</div>
      <div class="kpi-sub">Total des ventes actives</div>
    </div>
  `;

  const tbody = document.getElementById("ventes-tbody");
  if (!STATE.ventes.length) {
    tbody.innerHTML =
      '<tr><td colspan="11" class="muted" style="text-align:center;padding:24px">Aucune livraison enregistrée. Cliquez sur une destination sur la carte puis « Enregistrer en Vente / Devis » pour générer une fiche de livraison.</td></tr>';
    return;
  }

  tbody.innerHTML = STATE.ventes
    .map((v) => {
      const refMid = Math.round((Number(v.cout_total_min || 0) + Number(v.cout_total_max || 0)) / 2);
      const prixArrete = v.prix_chauffeur != null ? Number(v.prix_chauffeur) : refMid;
      const isSameAsBase =
        prixArrete >= Number(v.cout_total_min || 0) && prixArrete <= Number(v.cout_total_max || 0);
      const prixChauf = fmtFCFA(prixArrete);
      const refMontant =
        v.cout_total_min === v.cout_total_max
          ? fmtFCFA(v.cout_total_min)
          : `${Math.round(v.cout_total_min).toLocaleString("fr-FR")} – ${fmtFCFA(v.cout_total_max)}`;
      const unitMontant =
        v.tarif_unitaire_min === v.tarif_unitaire_max
          ? `${fmtFCFA(v.tarif_unitaire_min)}/t`
          : `${Math.round(v.tarif_unitaire_min).toLocaleString("fr-FR")}–${fmtFCFA(v.tarif_unitaire_max)}/t`;
      const chauffeur = [v.chauffeur_prenom, v.chauffeur_nom].filter(Boolean).join(" ") || "Non assigné";
      const chargeInfo = [
        v.date_chargement ? `Charg. ${v.date_chargement}` : "",
        v.heure_entree || v.heure_sortie ? `${v.heure_entree || "?"}→${v.heure_sortie || "?"}` : "",
      ].filter(Boolean).join(" • ");
      return `
        <tr>
          <td class="mono"><strong>${escapeHtml(v.numero_fiche)}</strong><div class="muted small-text">${escapeHtml(v.produit || "")}</div></td>
          <td class="mono small-text">${escapeHtml(v.date_creation)}</td>
          <td>
            <strong>${escapeHtml(v.client_nom)}</strong>
            <div class="muted small-text">${escapeHtml(v.client_contact || "—")}</div>
          </td>
          <td>
            <strong>${escapeHtml(v.localite)}</strong>
            <div class="muted small-text mono">${v.lat}, ${v.lon}</div>
          </td>
          <td>
            ${escapeHtml(v.zone_tarifaire)}
            <div class="muted small-text mono">${v.dist_evs_km} km de l'usine</div>
          </td>
          <td class="mono"><strong>${v.tonnage} t</strong></td>
          <td>
            <span class="tag tag-rural">${refMontant}</span>
            <div class="muted small-text mono">${unitMontant}</div>
          </td>
          <td>
            <span class="tag tag-tarif">${prixChauf}</span>
            <div class="muted small-text">${isSameAsBase ? "Tarif de base accepté" : "Prix négocié"}</div>
          </td>
          <td>
            <strong>${escapeHtml(chauffeur)}</strong>
            <div class="muted small-text mono">${escapeHtml(v.chauffeur_plaque || "—")} • ${escapeHtml(v.chauffeur_tel || "—")}</div>
            ${chargeInfo ? `<div class="muted small-text mono">${escapeHtml(chargeInfo)}</div>` : ""}
          </td>
          <td>
            ${
              canWrite()
                ? `<select class="select small-select" onchange="updateVenteStatut(${v.id}, this.value)">
                    ${["Devis", "Confirmée", "Livrée", "Annulée"]
                      .map((s) => `<option value="${s}" ${v.statut === s ? "selected" : ""}>${s}</option>`)
                      .join("")}
                  </select>`
                : `<span class="tag tag-rural">${escapeHtml(v.statut)}</span>`
            }
          </td>
          <td>
            <div class="action-links">
              <button class="tbl-btn" onclick="openFicheModal(${v.id})">📄 Fiche</button>
              ${canWrite() ? `<button class="tbl-btn" onclick="openEditVenteModal(${v.id})">Éditer</button>` : ""}
              <button class="tbl-btn" onclick="focusVenteOnMap(${v.lat}, ${v.lon})">Carte</button>
              ${canWrite() ? `<button class="tbl-btn danger" onclick="deleteVente(${v.id})">Suppr.</button>` : ""}
            </div>
          </td>
        </tr>`;
    })
    .join("");
}

function _refreshVenteBasePriceDisplay(unitMin, unitMax, prevAutoVal = null) {
  const ton = Math.max(0.1, Number(document.getElementById("v-tonnage").value) || 1);
  const cMin = Math.round(Number(unitMin || 0) * ton);
  const cMax = Math.round(Number(unitMax || 0) * ton);
  const cMid = Math.round((cMin + cMax) / 2);
  const baseStr = cMin === cMax ? fmtFCFA(cMin) : `${cMin.toLocaleString("fr-FR")} – ${fmtFCFA(cMax)}`;
  document.getElementById("v-prix-base-auto").value = baseStr;
  const chaufEl = document.getElementById("v-prix-chauffeur");
  if (!chaufEl.value || (prevAutoVal !== null && Number(chaufEl.value) === Number(prevAutoVal))) {
    chaufEl.value = cMid;
  }
  return cMid;
}

function openVenteModal(sim) {
  STATE.simLastResult = sim;
  STATE.editingVenteRates = { unitMin: sim.tarif_unitaire_min, unitMax: sim.tarif_unitaire_max };
  document.getElementById("vente-form").reset();
  document.getElementById("v-id").value = "";
  document.getElementById("vente-modal-title").textContent = "Enregistrer une Livraison & Générer la Fiche";
  document.getElementById("btn-save-vente").textContent = "Enregistrer & Générer Fiche";
  document.getElementById("v-produit").value = "Biofertilisant / Amendement EVS";
  document.getElementById("v-localite").value = sim.matched_point
    ? sim.matched_point.LOCALITE
    : `${sim.departement}, ${sim.region}`;
  document.getElementById("v-tonnage").value = sim.tonnage;
  const cMid = Math.round(((sim.cout_total_min || 0) + (sim.cout_total_max || 0)) / 2);
  document.getElementById("v-prix-chauffeur").value = cMid;

  const totalStr =
    sim.cout_total_min === sim.cout_total_max
      ? fmtFCFA(sim.cout_total_min)
      : `${Math.round(sim.cout_total_min).toLocaleString("fr-FR")} – ${fmtFCFA(sim.cout_total_max)}`;
  document.getElementById("v-prix-base-auto").value = totalStr;
  let lastAuto = cMid;
  document.getElementById("v-tonnage").oninput = () => {
    lastAuto = _refreshVenteBasePriceDisplay(sim.tarif_unitaire_min, sim.tarif_unitaire_max, lastAuto);
  };

  document.getElementById("vente-sim-summary").innerHTML = `
    <div class="small-text"><strong>Destination :</strong> ${escapeHtml(sim.region)} / ${escapeHtml(sim.departement)} • Zone <strong>${escapeHtml(sim.zone_tarifaire)}</strong></div>
    <div class="small-text mono"><strong>Coordonnées :</strong> Lat ${sim.lat}, Lon ${sim.lon} • <strong>Distance Usine EVS :</strong> ${sim.dist_evs_km} km</div>
    <div class="small-text"><strong>Prix de base automatique (${sim.tonnage} t — ${escapeHtml(sim.zone_tarifaire)}) :</strong> <span class="mono" style="color:#6ee7b7">${totalStr}</span></div>
  `;
  document.getElementById("vente-modal").classList.remove("hidden");
}

window.openEditVenteModal = function (venteId) {
  const v = STATE.ventes.find((item) => item.id === venteId);
  if (!v) return;
  document.getElementById("vente-form").reset();
  document.getElementById("v-id").value = v.id;
  document.getElementById("vente-modal-title").textContent = `Modifier la Fiche ${v.numero_fiche}`;
  document.getElementById("btn-save-vente").textContent = "Mettre à jour la Fiche";
  document.getElementById("v-client").value = v.client_nom || "";
  document.getElementById("v-client-contact").value = v.client_contact || "";
  document.getElementById("v-produit").value = v.produit || "";
  document.getElementById("v-localite").value = v.localite || "";
  document.getElementById("v-tonnage").value = v.tonnage || 1;
  const refMid = Math.round((Number(v.cout_total_min || 0) + Number(v.cout_total_max || 0)) / 2);
  document.getElementById("v-prix-chauffeur").value = v.prix_chauffeur != null ? v.prix_chauffeur : refMid;
  document.getElementById("v-chauffeur-nom").value = v.chauffeur_nom || "";
  document.getElementById("v-chauffeur-prenom").value = v.chauffeur_prenom || "";
  document.getElementById("v-chauffeur-tel").value = v.chauffeur_tel || "";
  document.getElementById("v-chauffeur-plaque").value = v.chauffeur_plaque || "";
  document.getElementById("v-pesage-entree").value = v.pesage_entree != null ? v.pesage_entree : "";
  document.getElementById("v-pesage-sortie").value = v.pesage_sortie != null ? v.pesage_sortie : "";
  document.getElementById("v-date-chargement").value = v.date_chargement || "";
  document.getElementById("v-heure-entree").value = v.heure_entree || "";
  document.getElementById("v-heure-sortie").value = v.heure_sortie || "";
  document.getElementById("v-statut").value = v.statut || "Confirmée";
  document.getElementById("v-notes").value = v.notes || "";

  const editRefStr =
    v.cout_total_min === v.cout_total_max
      ? fmtFCFA(v.cout_total_min)
      : `${Math.round(v.cout_total_min).toLocaleString("fr-FR")} – ${fmtFCFA(v.cout_total_max)}`;
  document.getElementById("v-prix-base-auto").value = editRefStr;
  let lastAuto = refMid;
  document.getElementById("v-tonnage").oninput = () => {
    lastAuto = _refreshVenteBasePriceDisplay(v.tarif_unitaire_min, v.tarif_unitaire_max, lastAuto);
  };

  document.getElementById("vente-sim-summary").innerHTML = `
    <div class="small-text"><strong>${escapeHtml(v.numero_fiche)}</strong> • ${escapeHtml(v.region)} / ${escapeHtml(v.departement)} • Zone <strong>${escapeHtml(v.zone_tarifaire)}</strong></div>
    <div class="small-text mono"><strong>Coordonnées :</strong> Lat ${v.lat}, Lon ${v.lon} • <strong>Distance Usine EVS :</strong> ${v.dist_evs_km} km</div>
    <div class="small-text"><strong>Prix de base automatique (${v.tonnage} t) :</strong> <span class="mono" style="color:#6ee7b7">${editRefStr}</span></div>
  `;
  document.getElementById("vente-modal").classList.remove("hidden");
};

function closeVenteModal() {
  document.getElementById("vente-modal").classList.add("hidden");
}

window.openFicheModal = function (venteId) {
  const v = STATE.ventes.find((item) => item.id === venteId);
  if (!v) return;
  document.getElementById("fiche-modal-title").textContent = `Fiche de Livraison ${v.numero_fiche}`;
  document.getElementById("btn-print-fiche").href = `/ventes/${v.id}/fiche`;

  const refMid = Math.round((Number(v.cout_total_min || 0) + Number(v.cout_total_max || 0)) / 2);
  const prixArreteVal = v.prix_chauffeur != null ? Number(v.prix_chauffeur) : refMid;
  const isBaseAccepted =
    prixArreteVal >= Number(v.cout_total_min || 0) && prixArreteVal <= Number(v.cout_total_max || 0);
  const prixBase =
    v.cout_total_min === v.cout_total_max
      ? fmtFCFA(v.cout_total_min)
      : `${Math.round(v.cout_total_min).toLocaleString("fr-FR")} – ${fmtFCFA(v.cout_total_max)}`;
  const tarifUnit =
    v.tarif_unitaire_min === v.tarif_unitaire_max
      ? `${fmtFCFA(v.tarif_unitaire_min)}/t`
      : `${Math.round(v.tarif_unitaire_min).toLocaleString("fr-FR")} – ${fmtFCFA(v.tarif_unitaire_max)}/t`;
  const prixChauf = fmtFCFA(prixArreteVal);
  const prixStatut = isBaseAccepted ? "Prix de base accepté par le chauffeur" : "Prix négocié & arrêté avec le chauffeur";
  const chauffeur = [v.chauffeur_prenom, v.chauffeur_nom].filter(Boolean).join(" ") || "Non renseigné";
  const pesEntree = v.pesage_entree != null ? `${Number(v.pesage_entree).toLocaleString("fr-FR")} kg` : "—";
  const pesSortie = v.pesage_sortie != null ? `${Number(v.pesage_sortie).toLocaleString("fr-FR")} kg` : "—";
  const chargeNette =
    v.pesage_entree != null && v.pesage_sortie != null
      ? `${(Number(v.pesage_sortie) - Number(v.pesage_entree)).toLocaleString("fr-FR")} kg`
      : "—";
  document.getElementById("fiche-modal-body").innerHTML = `
    <div class="sim-hero">
      <div class="sim-hero-label">${escapeHtml(v.numero_fiche)} • ${escapeHtml(v.statut)} • Émise le ${escapeHtml(v.date_creation)}</div>
      <div class="sim-hero-price">${prixChauf}</div>
      <div class="sim-hero-sub">Prix arrêté avec le chauffeur (${prixStatut}) • Prix de base zone : <strong>${prixBase}</strong></div>
    </div>

    <div class="fiche-grid">
      <div class="sim-box">
        <div class="sim-box-title">Lieu de livraison, Zone &amp; Tarification</div>
        <div class="small-text"><strong>Lieu :</strong> ${escapeHtml(v.localite)} (${escapeHtml(v.departement)} / ${escapeHtml(v.region)})</div>
        <div class="small-text mono"><strong>Coordonnées :</strong> Lat ${v.lat}, Lon ${v.lon}</div>
        <div class="small-text"><strong>Distance / Usine EVS :</strong> <span class="mono">${v.dist_evs_km} km</span></div>
        <div class="small-text"><strong>Zone tarifaire :</strong> ${escapeHtml(v.zone_tarifaire)} (<span class="mono">${tarifUnit}</span>)</div>
        <div class="small-text"><strong>Prix de base automatique (${v.tonnage} t) :</strong> <span class="mono">${prixBase}</span></div>
        <div class="small-text"><strong>Prix arrêté avec le chauffeur :</strong> <span class="mono">${prixChauf}</span> (${prixStatut})</div>
      </div>

      <div class="sim-box">
        <div class="sim-box-title">Chauffeur &amp; Camion</div>
        <div class="small-text"><strong>Nom :</strong> ${escapeHtml(v.chauffeur_nom || "—")}</div>
        <div class="small-text"><strong>Prénom :</strong> ${escapeHtml(v.chauffeur_prenom || "—")}</div>
        <div class="small-text"><strong>Téléphone :</strong> <span class="mono">${escapeHtml(v.chauffeur_tel || "—")}</span></div>
        <div class="small-text"><strong>Numéro de plaque :</strong> <span class="mono">${escapeHtml(v.chauffeur_plaque || "—")}</span></div>
        <div class="small-text"><strong>Chauffeur complet :</strong> ${escapeHtml(chauffeur)}</div>
      </div>

      <div class="sim-box" style="grid-column: 1 / -1;">
        <div class="sim-box-title">Pesage &amp; Horaires de Chargement</div>
        <div class="small-text"><strong>Pesage entrée :</strong> <span class="mono">${pesEntree}</span> • <strong>Pesage sortie (après chargement) :</strong> <span class="mono">${pesSortie}</span> • <strong>Charge nette :</strong> <span class="mono">${chargeNette}</span></div>
        <div class="small-text"><strong>Date de chargement :</strong> <span class="mono">${escapeHtml(v.date_chargement || "—")}</span> • <strong>Heure d'entrée :</strong> <span class="mono">${escapeHtml(v.heure_entree || "—")}</span> • <strong>Heure de sortie :</strong> <span class="mono">${escapeHtml(v.heure_sortie || "—")}</span></div>
      </div>

      <div class="sim-box" style="grid-column: 1 / -1;">
        <div class="sim-box-title">Commanditaire (Entreprise / Personne)</div>
        <div class="small-text"><strong>Émetteur commande :</strong> ${escapeHtml(v.client_nom)}</div>
        <div class="small-text"><strong>Contact :</strong> ${escapeHtml(v.client_contact || "—")}</div>
        <div class="small-text"><strong>Produit :</strong> ${escapeHtml(v.produit)}</div>
        <div class="small-text"><strong>Notes :</strong> ${escapeHtml(v.notes || "—")}</div>
      </div>
    </div>
  `;
  document.getElementById("fiche-modal").classList.remove("hidden");
};

function closeFicheModal() {
  document.getElementById("fiche-modal").classList.add("hidden");
}

async function handleSaveVente(e) {
  e.preventDefault();
  const editId = document.getElementById("v-id").value;
  const payload = {
    client_nom: document.getElementById("v-client").value.trim(),
    client_contact: document.getElementById("v-client-contact").value.trim(),
    produit: document.getElementById("v-produit").value.trim(),
    statut: document.getElementById("v-statut").value,
    localite: document.getElementById("v-localite").value.trim(),
    tonnage: Number(document.getElementById("v-tonnage").value),
    prix_chauffeur: document.getElementById("v-prix-chauffeur").value,
    chauffeur_nom: document.getElementById("v-chauffeur-nom").value.trim(),
    chauffeur_prenom: document.getElementById("v-chauffeur-prenom").value.trim(),
    chauffeur_tel: document.getElementById("v-chauffeur-tel").value.trim(),
    chauffeur_plaque: document.getElementById("v-chauffeur-plaque").value.trim(),
    pesage_entree: document.getElementById("v-pesage-entree").value,
    pesage_sortie: document.getElementById("v-pesage-sortie").value,
    date_chargement: document.getElementById("v-date-chargement").value,
    heure_entree: document.getElementById("v-heure-entree").value,
    heure_sortie: document.getElementById("v-heure-sortie").value,
    notes: document.getElementById("v-notes").value.trim(),
  };

  try {
    let saved;
    if (editId) {
      saved = await apiJson(`/api/ventes/${editId}`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast(`Fiche ${saved.numero_fiche} mise à jour.`);
    } else {
      const sim = STATE.simLastResult;
      if (!sim) return;
      payload.lon = sim.lon;
      payload.lat = sim.lat;
      payload.point_id = sim.matched_point ? sim.matched_point.id : null;
      saved = await apiJson("/api/ventes", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      toast(`Fiche ${saved.numero_fiche} générée (${saved.client_nom}).`);
    }
    closeVenteModal();
    await loadVentes();
    refreshAnalytics();
    openFicheModal(saved.id);
  } catch (err) {
    toast(err.message, true);
  }
}

window.updateVenteStatut = async function (venteId, statut) {
  try {
    await apiJson(`/api/ventes/${venteId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ statut }),
    });
    toast(`Statut vente #${venteId} -> ${statut}`);
    await loadVentes();
    refreshAnalytics();
  } catch (err) {
    toast(err.message, true);
  }
};

window.deleteVente = async function (venteId) {
  if (!confirm(`Supprimer la vente #${venteId} ?`)) return;
  try {
    await apiJson(`/api/ventes/${venteId}`, { method: "DELETE" });
    toast(`Vente #${venteId} supprimée.`);
    await loadVentes();
    refreshAnalytics();
  } catch (err) {
    toast(err.message, true);
  }
};

window.focusVenteOnMap = function (lat, lon) {
  switchToMapTab();
  STATE.map.flyTo([lat, lon], 11, { duration: 0.7 });
  runSimulation({ lat, lon }, false);
};

// ---------------- GESTION DES UTILISATEURS ----------------
function resetUserForm() {
  document.getElementById("user-create-form")?.reset();
  const uid = document.getElementById("u-id");
  if (uid) uid.value = "";
  const pwd = document.getElementById("u-password");
  if (pwd) {
    pwd.type = "password";
    pwd.required = true;
    pwd.placeholder = "Mot de passe (min 6 car.)";
  }
  const toggleBtn = document.getElementById("btn-toggle-u-password");
  if (toggleBtn) toggleBtn.textContent = "👁";
  const mode = document.getElementById("user-form-mode");
  if (mode) mode.textContent = "Créer un nouveau compte utilisateur";
  const sub = document.getElementById("u-submit-btn");
  if (sub) sub.textContent = "+ Créer";
  document.getElementById("btn-cancel-user-edit")?.classList.add("hidden");
}

async function openUsersModal() {
  resetUserForm();
  document.getElementById("users-modal").classList.remove("hidden");
  await loadUsers();
}

async function loadUsers() {
  try {
    const users = await apiJson("/api/users");
    STATE.users = users;
    const roleLabels = {
      super_admin: "Super Admin / SIG (2 portails)",
      transport_manager: "Resp. Transport",
      finance: "Resp. Finance (Carte & Fiches)",
      directeur: "Directeur Général (Lecture seule)",
      transport_viewer: "Consultation Transport",
      rse_manager: "Resp. RSE",
      viewer: "Consultation",
    };
    document.getElementById("users-tbody").innerHTML = users
      .map(
        (u) => `
      <tr>
        <td><strong>${escapeHtml(u.full_name)}</strong></td>
        <td class="mono small-text">${escapeHtml(u.email)}</td>
        <td class="mono small-text">
          ${
            u.password_plain
              ? `<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                  <span id="pwd-val-${u.id}" data-visible="0">••••••••</span>
                  <button type="button" class="tbl-btn" id="pwd-eye-${u.id}" onclick="toggleUserPasswordVisibility(${u.id})" title="Afficher / masquer">👁 Voir</button>
                  <button type="button" class="tbl-btn" onclick="copyUserPassword(${u.id})" title="Copier le mot de passe">Copier</button>
                </div>`
              : `<span class="muted">Non enregistré (Modifier)</span>`
          }
        </td>
        <td>${escapeHtml(roleLabels[u.role] || u.role)}</td>
        <td><span class="tag ${u.is_active ? "tag-rural" : "tag-tarif"}">${u.is_active ? "Actif" : "Désactivé"}</span></td>
        <td class="mono small-text">${escapeHtml(u.last_login || "Jamais")}</td>
        <td>
          <div class="action-links">
            <button class="tbl-btn" onclick="editUser(${u.id})">Modifier</button>
            <button class="tbl-btn" onclick="toggleUserActive(${u.id}, ${!u.is_active})">${u.is_active ? "Désactiver" : "Activer"}</button>
            <button class="tbl-btn danger" onclick="deleteUser(${u.id})">Suppr.</button>
          </div>
        </td>
      </tr>`
      )
      .join("");
  } catch (err) {
    toast(err.message, true);
  }
}

window.toggleUserPasswordVisibility = function (userId) {
  const u = (STATE.users || []).find((item) => item.id === userId);
  const span = document.getElementById(`pwd-val-${userId}`);
  const btn = document.getElementById(`pwd-eye-${userId}`);
  if (!u || !span || !u.password_plain) return;
  const isVisible = span.dataset.visible === "1";
  if (isVisible) {
    span.textContent = "••••••••";
    span.dataset.visible = "0";
    if (btn) btn.textContent = "👁 Voir";
  } else {
    span.textContent = u.password_plain;
    span.dataset.visible = "1";
    if (btn) btn.textContent = "🙈 Masquer";
  }
};

window.copyUserPassword = async function (userId) {
  const u = (STATE.users || []).find((item) => item.id === userId);
  if (!u || !u.password_plain) return;
  try {
    await navigator.clipboard.writeText(u.password_plain);
    toast(`Mot de passe copié pour ${u.email}`);
  } catch {
    toast(`Mot de passe : ${u.password_plain}`);
  }
};

window.editUser = function (userId) {
  const u = (STATE.users || []).find((item) => item.id === userId);
  if (!u) return;

  document.getElementById("u-id").value = String(u.id);
  document.getElementById("u-fullname").value = u.full_name || "";
  document.getElementById("u-email").value = u.email || "";

  const roleSel = document.getElementById("u-role");
  if (![...roleSel.options].some((opt) => opt.value === u.role)) {
    const extraOpt = document.createElement("option");
    extraOpt.value = u.role;
    extraOpt.textContent = u.role;
    roleSel.appendChild(extraOpt);
  }
  roleSel.value = u.role;

  const pwd = document.getElementById("u-password");
  pwd.value = "";
  pwd.required = false;
  pwd.placeholder = "Nouveau mot de passe (optionnel)";

  document.getElementById("user-form-mode").textContent = `Modification des identifiants : ${u.email}`;
  document.getElementById("u-submit-btn").textContent = "Enregistrer";
  document.getElementById("btn-cancel-user-edit")?.classList.remove("hidden");
  document.getElementById("u-fullname").focus();
};

async function handleCreateUser(e) {
  e.preventDefault();
  const editId = document.getElementById("u-id")?.value;
  const full_name = document.getElementById("u-fullname").value.trim();
  const email = document.getElementById("u-email").value.trim();
  const role = document.getElementById("u-role").value;
  const password = document.getElementById("u-password").value;

  try {
    if (editId) {
      const payload = { full_name, email, role };
      if (password) {
        payload.password = password;
      }
      const updated = await apiJson(`/api/users/${editId}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (window.CURRENT_USER && Number(window.CURRENT_USER.id) === Number(updated.id)) {
        window.CURRENT_USER = {
          id: updated.id,
          email: updated.email,
          full_name: updated.full_name,
          role: updated.role,
        };
        const pill = document.querySelector(".user-pill");
        if (pill) {
          pill.textContent = updated.full_name;
          pill.title = `${updated.email} (${updated.role})`;
        }
      }
      resetUserForm();
      toast(`Identifiants mis à jour : ${updated.email}`);
      await loadUsers();
      return;
    }

    const created = await apiJson("/api/users", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ full_name, email, role, password }),
    });
    resetUserForm();
    toast(`Compte créé : ${created.email}`);
    await loadUsers();
  } catch (err) {
    toast(err.message, true);
  }
}

window.toggleUserActive = async function (userId, isActive) {
  try {
    await apiJson(`/api/users/${userId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ is_active: isActive }),
    });
    toast(isActive ? "Compte activé." : "Compte désactivé.");
    await loadUsers();
  } catch (err) {
    toast(err.message, true);
  }
};

window.deleteUser = async function (userId) {
  if (!confirm("Supprimer ce compte utilisateur ?")) return;
  try {
    await apiJson(`/api/users/${userId}`, { method: "DELETE" });
    toast("Compte supprimé.");
    await loadUsers();
  } catch (err) {
    toast(err.message, true);
  }
};

// ---------------- JOURNAL D'AUDIT SUPER ADMIN ----------------
function formatAuditDetails(log) {
  const d = log.details || {};
  if (d.changes && typeof d.changes === "object") {
    const entries = Object.entries(d.changes);
    if (!entries.length) return '<span class="muted">Aucun champ modifié</span>';
    return `<div class="audit-details-list">${entries
      .map(
        ([field, vals]) =>
          `<div><strong>${escapeHtml(field)} :</strong> <span class="audit-old">${escapeHtml(vals?.avant ?? "—")}</span> → <span class="audit-new">${escapeHtml(vals?.apres ?? "—")}</span></div>`
      )
      .join("")}</div>`;
  }
  if (d.supprime && typeof d.supprime === "object") {
    return `<div class="audit-details-list">${Object.entries(d.supprime)
      .map(([k, v]) => `<div><strong>${escapeHtml(k)} :</strong> ${escapeHtml(v ?? "—")}</div>`)
      .join("")}</div>`;
  }
  const entries = Object.entries(d);
  if (!entries.length) return '<span class="muted">—</span>';
  return `<div class="audit-details-list">${entries
    .map(([k, v]) => `<div><strong>${escapeHtml(k)} :</strong> ${escapeHtml(v ?? "—")}</div>`)
    .join("")}</div>`;
}

async function loadAuditLogs(showToastMsg = false) {
  if (!isSuperAdmin()) return;
  const q = document.getElementById("audit-search")?.value.trim() || "";
  const action = document.getElementById("audit-filter-action")?.value || "";
  const entity = document.getElementById("audit-filter-entity")?.value || "";

  const params = new URLSearchParams();
  if (q) params.set("q", q);
  if (action) params.set("action", action);
  if (entity) params.set("entity_type", entity);

  const exportLink = document.getElementById("btn-export-audit-csv");
  if (exportLink) {
    exportLink.href = params.toString() ? `/api/audit/export/csv?${params.toString()}` : "/api/audit/export/csv";
  }

  try {
    const data = await apiJson(`/api/audit?${params.toString()}`);
    const s = data.summary || {};
    document.getElementById("audit-kpi-grid").innerHTML = `
      <div class="kpi-card">
        <div class="kpi-title">Total actions tracées</div>
        <div class="kpi-value">${s.total || 0}</div>
        <div class="kpi-sub">Historique PostgreSQL</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Ajouts</div>
        <div class="kpi-value">${s.creates || 0}</div>
        <div class="kpi-sub">Localités, ventes, comptes</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Modifications</div>
        <div class="kpi-value">${s.updates || 0}</div>
        <div class="kpi-sub">Avant → Après enregistrés</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Suppressions &amp; Reset</div>
        <div class="kpi-value">${(s.deletes || 0) + (s.resets || 0)}</div>
        <div class="kpi-sub">Éléments archivés en audit</div>
      </div>
      <div class="kpi-card">
        <div class="kpi-title">Connexions</div>
        <div class="kpi-value">${s.logins || 0}</div>
        <div class="kpi-sub">Sessions ouvertes</div>
      </div>
    `;

    const logs = data.logs || [];
    document.getElementById("audit-count").textContent = `${logs.length} entrée(s)`;

    const actionLabels = {
      CREATE: ["Ajout", "audit-badge-create"],
      UPDATE: ["Modification", "audit-badge-update"],
      DELETE: ["Suppression", "audit-badge-delete"],
      RESET: ["Réinitialisation", "audit-badge-reset"],
      LOGIN: ["Connexion", "audit-badge-login"],
    };
    const entityLabels = {
      localite: "Localité / Point",
      vente: "Vente / Fiche",
      utilisateur: "Compte utilisateur",
      session: "Session",
    };

    const tbody = document.getElementById("audit-tbody");
    if (!logs.length) {
      tbody.innerHTML =
        '<tr><td colspan="6" class="muted" style="text-align:center;padding:24px">Aucune action enregistrée pour ces critères.</td></tr>';
    } else {
      tbody.innerHTML = logs
        .map((log) => {
          const [lbl, cls] = actionLabels[log.action] || [log.action, "tag-urbain"];
          const entLbl = entityLabels[log.entity_type] || log.entity_type;
          return `
            <tr>
              <td class="mono small-text">${escapeHtml(log.date_heure)}</td>
              <td>
                <strong>${escapeHtml(log.actor_name)}</strong>
                <div class="mono small-text muted">${escapeHtml(log.actor_email)} • ${escapeHtml(log.actor_role)}</div>
              </td>
              <td><span class="tag ${cls}">${escapeHtml(lbl)}</span></td>
              <td>
                <div><strong>${escapeHtml(entLbl)}</strong></div>
                <div class="small-text muted">${escapeHtml(log.entity_label || "")} ${log.entity_id ? `(#${escapeHtml(log.entity_id)})` : ""}</div>
              </td>
              <td>${formatAuditDetails(log)}</td>
              <td class="mono small-text muted">${escapeHtml(log.ip_address || "—")}</td>
            </tr>`;
        })
        .join("");
    }
    if (showToastMsg) toast("Journal d'audit actualisé.");
  } catch (err) {
    toast(err.message, true);
  }
}
