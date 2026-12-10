/**
 * Crowd Management System - Enterprise Client Controller
 * Supports Desktop, Tablet, Android, and iPhone browsers (Chrome & Edge).
 */

// ==========================================
// GLOBAL APPLICATION STATE
// ==========================================
let activeLocationId = null;
let allLocations = [];
let allCameras = [];
let allAlerts = [];
let allImageRecords = [];
let currentThresholds = { alert_threshold: 3, critical_threshold: 6, low: 2, medium: 3, high: 6 };
let systemSettings = {};

// Maps State
let dashboardMap = null;
let locationsMap = null;
let locationPickerMarker = null;
let dashboardTileLayer = null;
let locationsTileLayer = null;
let gpsBeaconMarkerDash = null;
let gpsCircleDash = null;
let gpsBeaconMarkerLoc = null;
let gpsCircleLoc = null;
let searchMarkerDash = null;
let searchDebounceTimerDash = null;
let searchResultsCache = { dashboard: [], locations: [] };

const MAP_TILE_URLS = {
    google_road: "https://mt1.google.com/vt/lyrs=m&x={x}&y={y}&z={z}",
    google_satellite: "https://mt1.google.com/vt/lyrs=y&x={x}&y={y}&z={z}",
    osm: "https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png"
};
const MAP_TILE_ATTRS = {
    google_road: "&copy; Google Maps",
    google_satellite: "&copy; Google Satellite",
    osm: '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a>'
};
let activeDashLayer = "google_road";
let activeLocLayer = "google_road";

// Charts State
let timelineChart = null;
let densityPieChart = null;
let videoTimelineChart = null;

// Live Camera & Video Playback State
let cameraPollingInterval = null;
let isCameraStreaming = false;
let browserMediaStream = null;
let browserCaptureInterval = null;
let currentCameraMode = "browser"; // "browser" | "backend" | "cctv"
let availableVideoDevices = [];
let currentDeviceIndex = 0;
let currentFacingMode = "user";
let activeLiveSubTab = "camera";
let videoPlayerFrames = [];
let videoPlayerIndex = 0;
let videoPlayerTimer = null;
let videoPlayerState = "stopped";
let videoPreviewObjectUrl = null;
let selectedImageFile = null;
let roiCanvas = null;
let roiCtx = null;
let sourceImage = null;
let isDraggingRoi = false;
let roiStart = { x: 0, y: 0 };
let currentRoi = null;
let selectedVideoFile = null;

// Sound & 30-Second Alert Scheduler State
let audioCtx = null;
let isSoundMuted = false;
let audioVolume = 0.8;
let alertSoundProfile = localStorage.getItem("crowdms_sound_profile") || "dispatch_chime";
let activeAlarmNodes = [];
let lastAlertSoundTime = 0;
let lastAlertLevelPlayed = null;
const ALERT_SOUND_COOLDOWN_MS = 30000;
let alertTimerActive = false;
let alertCountdownSec = 30;
let alertTimerInterval = null;
let alertPausedByAcknowledge = false;
let lastAlertActiveCount = 0;
let lastAlertActiveLocation = "Monitored Sector";
let lastAlertActiveLevel = "Low";
let lastAlertActiveSource = "LIVE_MONITORING";
let lastAlertDateTimeStr = "";
let activeVideoLocationName = "Surveillance Video";
let surgeBannerDismissed = false;

// Thresholds, Mode & Alert Filtering
let crowdAlertThreshold = 3;
let crowdCriticalThreshold = 6;
let monitoringMode = "real";
let emergencyPhone = "112";
let currentAlertFilterTab = "ALL";
let selectedGeoLocation = {
    id: 1,
    name: "City Center Mall",
    address: "Central Atrium, Downtown Metro",
    city: "Downtown Metro",
    area: "Central Atrium",
    place_type: "mall",
    lat: 13.9326,
    lng: 75.5750
};
let useManualEmergencyOverride = false;

// ==========================================
// 1. INITIALIZATION & NAVIGATION
// ==========================================

document.addEventListener("DOMContentLoaded", () => {
    initNavigation();
    initSoundProfileUI();
    initRoiCanvas();
    refreshCameraDeviceList();
    startClock();
    checkBrowserCompatibility();

    loadSettings();
    loadLocations().then(() => {
        initMaps();
        initCharts();
        refreshDashboard();
    });

    loadAllCameras();
    loadRecentImageHistory();
    loadRecentVideoHistory();
    loadAlerts();
    loadEmailHistory();
    loadEmergencyContacts();
    fetchAlertsSummary();
    fetchCameraStatus();
    refreshSystemDiagnostics();

    window.addEventListener("beforeunload", () => {
        if (browserMediaStream) {
            browserMediaStream.getTracks().forEach(t => t.stop());
            browserMediaStream = null;
        }
    });

    setInterval(refreshDashboard, 4000);
    setInterval(fetchAlertsSummary, 5000);
});

function startClock() {
    const clockEl = document.getElementById("liveClockDisplay");
    function update() {
        if (clockEl) clockEl.textContent = new Date().toTimeString().split(" ")[0];
    }
    update();
    setInterval(update, 1000);
}

function toggleMobileSidebar(forceOpen) {
    const sb = document.getElementById("sidebar");
    const bd = document.getElementById("sidebarBackdrop");
    if (!sb) return;
    const open = typeof forceOpen === "boolean" ? forceOpen : !sb.classList.contains("open");
    sb.classList.toggle("open", open);
    if (bd) bd.classList.toggle("active", open);
}

function initNavigation() {
    document.querySelectorAll(".nav-link").forEach(link => {
        link.addEventListener("click", () => {
            const targetId = link.getAttribute("data-target");
            switchNav(targetId);
        });
    });

    const selector = document.getElementById("activeLocationSelector");
    if (selector) {
        selector.addEventListener("change", (e) => {
            activeLocationId = e.target.value ? parseInt(e.target.value) : null;
            if (activeLocationId) selectActiveLocation(activeLocationId);
        });
    }
}

function switchNav(targetId) {
    document.querySelectorAll(".nav-link").forEach(l => {
        l.classList.toggle("active", l.getAttribute("data-target") === targetId);
    });
    document.querySelectorAll(".page-pane").forEach(p => {
        p.classList.toggle("active", p.id === targetId);
    });

    // Close mobile menu after selecting
    if (window.innerWidth <= 960) toggleMobileSidebar(false);

    // Release active webcam when navigating away from Live Monitoring
    if (targetId !== "liveMonitoringView" && isCameraStreaming) {
        stopCameraMonitoring();
    }

    if (targetId === "cameraManagementView") {
        loadAllCameras();
    } else if (targetId === "osirisView") {
        initOsirisMap();
        if (!osirisLoadedOnce) {
            loadOsirisCameras(false);
        }
    } else if (targetId === "emailSettingsView") {
        loadSettings();
        loadEmailHistory();
    } else if (targetId === "reportsView") {
        loadAlerts();
        loadTelemetryHistory();
        loadEmailHistory();
        loadSessionsHistory();
    } else if (targetId === "systemSettingsView") {
        loadSettings();
        loadEmergencyContacts();
        refreshSystemDiagnostics();
    }

    setTimeout(() => {
        if (targetId === "dashboardView" && dashboardMap) dashboardMap.invalidateSize();
        if (targetId === "cameraManagementView" && locationsMap) locationsMap.invalidateSize();
        if (targetId === "osirisView" && osirisMap) osirisMap.invalidateSize();
    }, 150);
}

function switchLiveSubTab(tab) {
    activeLiveSubTab = tab;
    const map = {
        camera: ["btnSubTabCamera", "liveSubCamera"],
        image: ["btnSubTabImage", "liveSubImage"],
        video: ["btnSubTabVideo", "liveSubVideo"]
    };
    Object.keys(map).forEach(k => {
        const btn = document.getElementById(map[k][0]);
        const pane = document.getElementById(map[k][1]);
        if (btn) btn.classList.toggle("active", k === tab);
        if (pane) pane.style.display = (k === tab) ? "block" : "none";
    });
    if (tab !== "camera" && isCameraStreaming) {
        stopCameraMonitoring();
    }
}

function switchHistoryTab(tab) {
    const map = {
        alerts: ["histTabAlerts", "histPaneAlerts"],
        telemetry: ["histTabTelemetry", "histPaneTelemetry"],
        images: ["histTabImages", "histPaneImages"],
        videos: ["histTabVideos", "histPaneVideos"],
        emails: ["histTabEmails", "histPaneEmails"],
        sessions: ["histTabSessions", "histPaneSessions"]
    };
    Object.keys(map).forEach(k => {
        const btn = document.getElementById(map[k][0]);
        const pane = document.getElementById(map[k][1]);
        if (btn) btn.classList.toggle("active", k === tab);
        if (pane) pane.style.display = (k === tab) ? "block" : "none";
    });
    if (tab === "telemetry") loadTelemetryHistory();
    if (tab === "images") loadRecentImageHistory();
    if (tab === "videos") loadRecentVideoHistory();
    if (tab === "emails") loadEmailHistory();
    if (tab === "sessions") loadSessionsHistory();
}

function getBrowserEnvInfo() {
    const ua = navigator.userAgent || "";
    let osName = "Desktop OS";
    if (/Android/i.test(ua)) osName = "Android";
    else if (/iPhone|iPad|iPod/i.test(ua)) osName = "iOS / iPadOS";
    else if (/Windows/i.test(ua)) osName = "Windows";
    else if (/Mac/i.test(ua)) osName = "macOS";
    else if (/Linux/i.test(ua)) osName = "Linux";

    let browserName = "Browser";
    if (/Edg\//i.test(ua)) browserName = "Microsoft Edge";
    else if (/Chrome\//i.test(ua)) browserName = "Google Chrome";
    else if (/Firefox\//i.test(ua)) browserName = "Mozilla Firefox";
    else if (/Safari\//i.test(ua)) browserName = "Apple Safari";

    const w = window.innerWidth;
    const formFactor = w <= 640 ? "Mobile" : (w <= 960 ? "Tablet" : "Desktop / Laptop");
    const hasGetUserMedia = !!(navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
    const hasAudioCtx = !!(window.AudioContext || window.webkitAudioContext);
    return {
        osName,
        browserName,
        formFactor,
        viewport: `${window.innerWidth}x${window.innerHeight}`,
        secureContext: !!window.isSecureContext,
        hasGetUserMedia,
        hasAudioCtx
    };
}

function checkBrowserCompatibility() {
    const env = getBrowserEnvInfo();
    const warnBox = document.getElementById("browserCompatWarningBox");
    if (!warnBox) return;

    if (!env.secureContext && !env.hasGetUserMedia) {
        warnBox.style.display = "block";
        warnBox.innerHTML = `<strong>⚠️ Browser Camera Notice (${escapeHtml(env.browserName)} on ${escapeHtml(env.osName)}):</strong> Browsers require <code>http://localhost:5000</code> or <strong>HTTPS</strong> to allow direct Browser WebCam access (currently <code>${escapeHtml(window.location.origin)}</code>). On this network URL, use <strong>USB / Laptop OpenCV</strong>, <strong>RTSP CCTV</strong>, or open <code>http://localhost:5000</code> on the host PC.`;
    } else if (!env.hasGetUserMedia) {
        warnBox.style.display = "block";
        warnBox.innerHTML = `<strong>⚠️ Device Notice:</strong> This browser does not expose <code>navigator.mediaDevices.getUserMedia</code>. Use Chrome/Edge over localhost/HTTPS or switch to <strong>USB / Laptop OpenCV</strong> / <strong>RTSP</strong>.`;
    } else {
        warnBox.style.display = "none";
    }
}

// ==========================================
// 2. LOCATIONS, GIS MAPS & PLACE DETECTION
// ==========================================

async function loadLocations() {
    try {
        const res = await fetch("/api/locations");
        const data = await res.json();
        allLocations = data || [];
        renderLocationsUI(allLocations);
        if (allLocations.length > 0 && !activeLocationId) {
            const preferred = allLocations.find(l => (l.name || "").toLowerCase().includes("city center mall")) || allLocations[0];
            selectActiveLocation(preferred.id);
        }
        return allLocations;
    } catch (err) {
        console.error("Error loading locations:", err);
        return [];
    }
}

function renderLocationsUI(locations) {
    ["activeLocationSelector", "imageLocationSelector", "videoLocationSelector", "mgmtCamLocation"].forEach(id => {
        const sel = document.getElementById(id);
        if (!sel) return;
        const curVal = sel.value;
        const prefix = id === "activeLocationSelector" ? '<option value="">All Monitored Locations</option>' :
                       (id === "mgmtCamLocation" ? "" : '<option value="">Global / Unassigned</option>');
        sel.innerHTML = prefix;
        locations.forEach(loc => {
            const opt = document.createElement("option");
            opt.value = loc.id;
            opt.textContent = `${loc.name}${loc.city ? ' (' + loc.city + ')' : ''}`;
            if (loc.id === (curVal ? parseInt(curVal) : activeLocationId)) opt.selected = true;
            sel.appendChild(opt);
        });
    });

    const tableBody = document.getElementById("locationsListTable");
    const countBadge = document.getElementById("locationsCountBadge");
    if (countBadge) countBadge.textContent = `${locations.length} Locations`;
    if (!tableBody) return;

    if (!locations.length) {
        tableBody.innerHTML = '<tr><td colspan="9" style="text-align:center; color:#64748b; padding:18px;">No locations registered.</td></tr>';
        return;
    }

    tableBody.innerHTML = locations.map(loc => {
        const density = loc.latest_density || "Low";
        const count = loc.latest_count != null ? loc.latest_count : "--";
        const isSelected = loc.id === activeLocationId;
        return `
            <tr style="${isSelected ? 'background:#eff6ff;' : ''}">
                <td style="font-family:var(--font-mono); font-weight:700; color:var(--navy-900);">#${loc.id}</td>
                <td><strong>${escapeHtml(loc.name)}</strong></td>
                <td>${escapeHtml(loc.city || loc.area || '--')}</td>
                <td style="font-family:var(--font-mono); font-size:0.76rem;">${Number(loc.latitude).toFixed(4)}, ${Number(loc.longitude).toFixed(4)}</td>
                <td>${loc.area_sqm || 150} m²</td>
                <td>${loc.camera_count || 0}</td>
                <td><b>${count}</b></td>
                <td><span class="density-pill ${density}">${density}</span></td>
                <td style="white-space:nowrap;">
                    <button class="btn-ui btn-sm-ui ${isSelected ? 'btn-primary' : ''}" onclick="selectActiveLocation(${loc.id})">${isSelected ? 'Active' : 'Select'}</button>
                    <button class="btn-ui btn-sm-ui btn-danger-ui" onclick="deleteLocation(${loc.id})">Delete</button>
                </td>
            </tr>
        `;
    }).join("");

    updateMapMarkers();
}

async function selectActiveLocation(locId) {
    activeLocationId = locId;
    renderLocationsUI(allLocations);

    const loc = allLocations.find(l => l.id === locId);
    if (loc) {
        selectedGeoLocation = {
            id: loc.id,
            name: loc.name,
            address: loc.address || `${loc.area || ''}, ${loc.city || ''}`,
            city: loc.city || "",
            area: loc.area || "",
            place_type: "",
            lat: loc.latitude,
            lng: loc.longitude
        };
        useManualEmergencyOverride = false;
        syncEmergencyLocationLinks();
        if (dashboardMap) dashboardMap.flyTo([loc.latitude, loc.longitude], 14, { animate: true, duration: 1.0 });
        if (locationsMap) locationsMap.flyTo([loc.latitude, loc.longitude], 14, { animate: true, duration: 1.0 });
        updateDashLocationDisplay(loc);
    }

    try {
        const res = await fetch(`/api/locations/${locId}`);
        if (res.ok) {
            const locDetail = await res.json();
            updateDashLocationDisplay(locDetail);
            if (monitoringMode === "demo") {
                await triggerAutoLocationDetection({
                    location_id: locDetail.id,
                    location_name: locDetail.name,
                    address: locDetail.address || "",
                    city: locDetail.city || "",
                    lat: locDetail.latitude,
                    lng: locDetail.longitude
                });
            }
        }
    } catch (e) {}
}

function updateDashLocationDisplay(loc) {
    if (!loc) return;
    const nameEl = document.getElementById("dashSelectedLocName");
    const addrEl = document.getElementById("dashSelectedLocAddress");
    const emptyName = document.getElementById("dashEmptyLocName");
    const badge = document.getElementById("dashSelectedLocBadge");
    const coordPlace = document.getElementById("coordPlaceDash");
    const coordDisplay = document.getElementById("coordDisplayDash");

    if (nameEl) nameEl.textContent = loc.name;
    if (emptyName) emptyName.textContent = loc.name;
    if (coordPlace) coordPlace.textContent = loc.name;
    if (coordDisplay && loc.latitude && loc.longitude) {
        coordDisplay.textContent = `${Number(loc.latitude).toFixed(5)}, ${Number(loc.longitude).toFixed(5)}`;
    }
    if (addrEl) addrEl.textContent = loc.address || `${loc.area || ''}, ${loc.city || ''}`;
    if (monitoringMode === "demo") return;

    const matchingRecord = allImageRecords.find(r =>
        r.location_id === loc.id &&
        !(r.file_name || "").startsWith("[SAMPLE]") &&
        !(r.accuracy_note || "").includes("[SAMPLE IMAGE")
    );
    const emptyState = document.getElementById("dashLocEmptyState");
    const analysisContent = document.getElementById("dashLocAnalysisContent");

    if (matchingRecord && matchingRecord.processed_path) {
        if (emptyState) emptyState.style.display = "none";
        if (analysisContent) analysisContent.style.display = "block";
        renderLocationDetectionResult({
            is_sample: false,
            mode: "real",
            original_image_url: matchingRecord.original_path || matchingRecord.processed_path,
            processed_image_url: matchingRecord.processed_path,
            side_by_side_url: matchingRecord.side_by_side_path || matchingRecord.processed_path,
            head_count: matchingRecord.estimated_count,
            timestamp: matchingRecord.created_at || "Recorded",
            monitoring_source: "Uploaded Crowd Photo",
            location_name: loc.name
        }, false);
    } else {
        if (emptyState) emptyState.style.display = "block";
        if (analysisContent) analysisContent.style.display = "none";
        if (badge) {
            badge.className = "density-pill Low";
            badge.textContent = "STANDBY";
        }
    }
}

function initMaps() {
    const defaultCenter = [13.9326, 75.5750];
    if (typeof L === "undefined") return;

    const dashMapEl = document.getElementById("dashboardMap");
    if (dashMapEl && !dashboardMap) {
        dashboardMap = L.map("dashboardMap").setView(defaultCenter, 13);
        dashboardTileLayer = L.tileLayer(MAP_TILE_URLS.google_road, { attribution: MAP_TILE_ATTRS.google_road, maxZoom: 20 }).addTo(dashboardMap);

        dashboardMap.on("click", async (e) => {
            const { lat, lng } = e.latlng;
            updateCoordinatesDisplay(lat, lng, "Resolving...", "dashboard");
            if (searchMarkerDash) searchMarkerDash.setLatLng([lat, lng]);
            else searchMarkerDash = L.marker([lat, lng]).addTo(dashboardMap);

            try {
                const res = await fetch(`/api/reverse-geocode?lat=${lat}&lon=${lng}`);
                const data = await res.json();
                const placeName = data.name || "Selected Site";
                updateCoordinatesDisplay(lat, lng, placeName, "dashboard");
                selectedGeoLocation = { id: null, name: placeName, address: data.display_name || "", city: data.city || "", area: data.area || "", place_type: "", lat, lng };
                syncEmergencyLocationLinks();
                const nameEl = document.getElementById("dashSelectedLocName");
                const addrEl = document.getElementById("dashSelectedLocAddress");
                if (nameEl) nameEl.textContent = placeName;
                if (addrEl) addrEl.textContent = data.display_name || `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
                if (monitoringMode === "demo") {
                    triggerAutoLocationDetection({ location_name: placeName, address: data.display_name || "", city: data.city || "", lat, lng });
                }
            } catch (err) {
                updateCoordinatesDisplay(lat, lng, "Pinned Point", "dashboard");
            }
        });
    }

    const locMapEl = document.getElementById("locationsMap");
    if (locMapEl && !locationsMap) {
        locationsMap = L.map("locationsMap").setView(defaultCenter, 13);
        locationsTileLayer = L.tileLayer(MAP_TILE_URLS.google_road, { attribution: MAP_TILE_ATTRS.google_road, maxZoom: 20 }).addTo(locationsMap);

        locationsMap.on("click", async (e) => {
            const { lat, lng } = e.latlng;
            const latInp = document.getElementById("locLat");
            const lngInp = document.getElementById("locLng");
            if (latInp) latInp.value = lat.toFixed(6);
            if (lngInp) lngInp.value = lng.toFixed(6);
            if (locationPickerMarker) locationPickerMarker.setLatLng(e.latlng);
            else locationPickerMarker = L.marker(e.latlng, { draggable: true }).addTo(locationsMap);
            updateCoordinatesDisplay(lat, lng, "Pinned Coordinates", "locations");
            try {
                const res = await fetch(`/api/reverse-geocode?lat=${lat}&lon=${lng}`);
                const data = await res.json();
                const nameEl = document.getElementById("locName");
                const cityEl = document.getElementById("locCity");
                if (nameEl && !nameEl.value.trim()) nameEl.value = data.name || "Site";
                if (cityEl && !cityEl.value.trim() && data.city) cityEl.value = data.city;
                updateCoordinatesDisplay(lat, lng, data.name || "Pinned Point", "locations");
            } catch (e2) {}
        });
    }
    updateMapMarkers();
}

function switchMapLayer(layerType, mapType) {
    const url = MAP_TILE_URLS[layerType] || MAP_TILE_URLS.google_road;
    const attr = MAP_TILE_ATTRS[layerType] || MAP_TILE_ATTRS.google_road;
    const maxZ = layerType === "osm" ? 19 : 20;

    if (mapType === "dashboard" && dashboardMap) {
        activeDashLayer = layerType;
        if (dashboardTileLayer) dashboardMap.removeLayer(dashboardTileLayer);
        dashboardTileLayer = L.tileLayer(url, { attribution: attr, maxZoom: maxZ }).addTo(dashboardMap);
        document.getElementById("btnLayerGoogleDash")?.classList.toggle("active", layerType === "google_road");
        document.getElementById("btnLayerSatDash")?.classList.toggle("active", layerType === "google_satellite");
        document.getElementById("btnLayerOsmDash")?.classList.toggle("active", layerType === "osm");
    } else if (mapType === "locations" && locationsMap) {
        activeLocLayer = layerType;
        if (locationsTileLayer) locationsMap.removeLayer(locationsTileLayer);
        locationsTileLayer = L.tileLayer(url, { attribution: attr, maxZoom: maxZ }).addTo(locationsMap);
        document.getElementById("btnLayerGoogleLoc")?.classList.toggle("active", layerType === "google_road");
        document.getElementById("btnLayerSatLoc")?.classList.toggle("active", layerType === "google_satellite");
        document.getElementById("btnLayerOsmLoc")?.classList.toggle("active", layerType === "osm");
    }
}

function updateCoordinatesDisplay(lat, lng, name, mapType) {
    const coordEl = document.getElementById(mapType === "dashboard" ? "coordDisplayDash" : "coordDisplayLoc");
    const placeEl = document.getElementById(mapType === "dashboard" ? "coordPlaceDash" : "coordPlaceLoc");
    if (coordEl) coordEl.textContent = `${Number(lat).toFixed(5)}, ${Number(lng).toFixed(5)}`;
    if (placeEl) placeEl.textContent = name || "Selected Point";
}

function updateMapMarkers() {
    if (typeof L === "undefined") return;
    const densityColors = { Low: "#10b981", Moderate: "#f59e0b", Medium: "#f59e0b", High: "#f97316", Critical: "#dc2626" };
    [dashboardMap, locationsMap].forEach(map => {
        if (!map) return;
        if (map._crowdMarkers) map._crowdMarkers.forEach(m => map.removeLayer(m));
        map._crowdMarkers = [];
        allLocations.forEach(loc => {
            const density = loc.latest_density || "Low";
            const color = densityColors[density] || "#10b981";
            const marker = L.circleMarker([loc.latitude, loc.longitude], {
                radius: 9, fillColor: color, color: "#ffffff", weight: 2, opacity: 1, fillOpacity: 0.9
            }).addTo(map);
            marker.bindPopup(`<b>${escapeHtml(loc.name)}</b><br>Heads: ${loc.latest_count != null ? loc.latest_count : 0} (${density})`);
            marker.on("click", () => selectActiveLocation(loc.id));
            map._crowdMarkers.push(marker);
        });
    });
}

function onSearchInput(event, mapType) {
    const query = event.target.value.trim();
    const dropdown = document.getElementById("mapSearchResultsDash");
    if (!dropdown) return;
    if (query.length < 2) { dropdown.style.display = "none"; return; }
    clearTimeout(searchDebounceTimerDash);
    searchDebounceTimerDash = setTimeout(() => fetchSearchResults(query, mapType), 280);
}

async function fetchSearchResults(query, mapType) {
    const dropdown = document.getElementById("mapSearchResultsDash");
    if (!dropdown) return;
    dropdown.style.display = "block";
    dropdown.innerHTML = '<div style="padding:10px; font-size:0.80rem; color:#64748b;">Searching places...</div>';
    try {
        const res = await fetch(`/api/geocode?q=${encodeURIComponent(query)}`);
        const data = await res.json();
        searchResultsCache[mapType] = data || [];
        if (!data || !data.length) {
            dropdown.innerHTML = `<div style="padding:10px; font-size:0.80rem; color:#64748b;">No results for "${escapeHtml(query)}"</div>`;
            return;
        }
        dropdown.innerHTML = data.map((item, idx) => `
            <div class="search-dropdown-item" onclick="selectSearchResult(${idx}, '${mapType}')">
                <div class="search-item-title">${item.category_icon || '📍'} ${escapeHtml(item.name)}</div>
                <div class="search-item-sub">${escapeHtml(item.display_name)}</div>
            </div>
        `).join("");
    } catch (err) {
        dropdown.innerHTML = `<div style="padding:10px; font-size:0.80rem; color:#dc2626;">Error: ${escapeHtml(err.message)}</div>`;
    }
}

function handleMapSearch(event, mapType) {
    if (event.key === "Enter") { event.preventDefault(); executeMapSearch(mapType); }
}

async function executeMapSearch(mapType) {
    const input = document.getElementById("mapSearchInputDash");
    if (!input || !input.value.trim()) return;
    const res = await fetch(`/api/geocode?q=${encodeURIComponent(input.value.trim())}`);
    const data = await res.json();
    searchResultsCache[mapType] = data || [];
    if (data && data.length) selectSearchResult(0, mapType);
}

function selectSearchResult(idx, mapType) {
    const item = searchResultsCache[mapType]?.[idx];
    const dropdown = document.getElementById("mapSearchResultsDash");
    if (dropdown) dropdown.style.display = "none";
    if (!item) return;

    const lat = parseFloat(item.lat), lon = parseFloat(item.lon);
    if (dashboardMap) dashboardMap.flyTo([lat, lon], 15, { animate: true, duration: 1.0 });
    updateCoordinatesDisplay(lat, lon, item.name, "dashboard");
    selectedGeoLocation = { id: null, name: item.name, address: item.display_name || "", city: item.city || "", area: item.area || "", place_type: item.type || "", lat, lng: lon };
    syncEmergencyLocationLinks();

    const nameEl = document.getElementById("dashSelectedLocName");
    const addrEl = document.getElementById("dashSelectedLocAddress");
    if (nameEl) nameEl.textContent = item.name;
    if (addrEl) addrEl.textContent = item.display_name || item.city || "";
    if (searchMarkerDash && dashboardMap) dashboardMap.removeLayer(searchMarkerDash);
    if (dashboardMap) searchMarkerDash = L.marker([lat, lon]).addTo(dashboardMap).bindPopup(`<b>${escapeHtml(item.name)}</b>`).openPopup();

    if (monitoringMode === "demo") {
        triggerAutoLocationDetection({ location_name: item.name, place_type: item.type || "", address: item.display_name || "", city: item.city || "", lat, lng: lon });
    }
}

async function useLiveLocation(mapType) {
    if (!navigator.geolocation) {
        alert("Geolocation is unavailable in this browser.");
        return;
    }
    navigator.geolocation.getCurrentPosition(pos => {
        const lat = pos.coords.latitude, lng = pos.coords.longitude;
        if (mapType === "dashboard" && dashboardMap) {
            dashboardMap.flyTo([lat, lng], 15);
            if (gpsBeaconMarkerDash) dashboardMap.removeLayer(gpsBeaconMarkerDash);
            gpsBeaconMarkerDash = L.marker([lat, lng]).addTo(dashboardMap).bindPopup("Current GPS Location").openPopup();
            updateCoordinatesDisplay(lat, lng, "Current GPS", "dashboard");
        } else if (locationsMap) {
            locationsMap.flyTo([lat, lng], 15);
            const latInp = document.getElementById("locLat");
            const lngInp = document.getElementById("locLng");
            if (latInp) latInp.value = lat.toFixed(6);
            if (lngInp) lngInp.value = lng.toFixed(6);
            updateCoordinatesDisplay(lat, lng, "Current GPS", "locations");
        }
    }, err => alert("GPS unavailable: " + err.message), { enableHighAccuracy: true, timeout: 10000 });
}

document.addEventListener("click", (e) => {
    if (!e.target.closest(".search-wrapper")) {
        const d1 = document.getElementById("mapSearchResultsDash");
        if (d1) d1.style.display = "none";
    }
});

async function handleLocationSubmit(e) {
    e.preventDefault();
    const payload = {
        name: document.getElementById("locName").value.trim(),
        city: document.getElementById("locCity").value.trim(),
        area: document.getElementById("locArea")?.value.trim() || "",
        latitude: parseFloat(document.getElementById("locLat").value),
        longitude: parseFloat(document.getElementById("locLng").value),
        area_sqm: parseFloat(document.getElementById("locAreaSqm").value) || 150
    };
    const res = await fetch("/api/locations", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
    });
    const data = await res.json();
    if (res.ok) {
        document.getElementById("locationForm").reset();
        await loadLocations();
        selectActiveLocation(data.id);
    } else {
        alert(data.error || "Failed to save location.");
    }
}

async function deleteLocation(locId) {
    if (!confirm("Delete this monitored location?")) return;
    const res = await fetch(`/api/locations/${locId}`, { method: "DELETE" });
    if (res.ok) {
        if (activeLocationId === locId) activeLocationId = null;
        await loadLocations();
        refreshDashboard();
    }
}

// ==========================================
// 3. DASHBOARD CHARTS & TELEMETRY (ZERO FAKE DATA)
// ==========================================

function initCharts() {
    const ctxTimeline = document.getElementById("crowdTimelineChart")?.getContext("2d");
    if (ctxTimeline && !timelineChart) {
        timelineChart = new Chart(ctxTimeline, {
            type: "line",
            data: {
                labels: [],
                datasets: [{
                    label: "Visible Headcount",
                    data: [],
                    borderColor: "#0f2957",
                    backgroundColor: "rgba(15, 41, 87, 0.12)",
                    fill: true,
                    tension: 0.3,
                    pointRadius: 3.5,
                    pointBackgroundColor: "#1d4ed8"
                }]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                plugins: { legend: { display: false } },
                scales: {
                    x: { ticks: { color: "#475569", font: { family: "JetBrains Mono", size: 10 } }, grid: { color: "#e2e8f0" } },
                    y: { ticks: { color: "#475569", font: { family: "JetBrains Mono", size: 10 } }, grid: { color: "#e2e8f0" }, beginAtZero: true }
                }
            }
        });
    }

    const ctxPie = document.getElementById("densityPieChart")?.getContext("2d");
    if (ctxPie && !densityPieChart) {
        densityPieChart = new Chart(ctxPie, {
            type: "doughnut",
            data: {
                labels: ["Normal", "Moderate", "High", "Critical"],
                datasets: [{ data: [0, 0, 0, 0], backgroundColor: ["#10b981", "#f59e0b", "#f97316", "#dc2626"], borderWidth: 0 }]
            },
            options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } }, cutout: "68%" }
        });
    }
}

async function refreshDashboard() {
    try {
        const res = await fetch("/api/dashboard-summary");
        const data = await res.json();

        const totEl = document.getElementById("statTotalDetected");
        const actEl = document.getElementById("statActiveSessions");
        const locEl = document.getElementById("statTotalLocations");
        const highEl = document.getElementById("statHighDensity");
        const highSub = document.getElementById("statHighDensitySub");
        const camSub = document.getElementById("statCameraSub");

        if (totEl) totEl.textContent = data.total_detected || 0;
        if (actEl) actEl.textContent = data.active_sessions || 0;
        if (locEl) locEl.textContent = data.total_locations || 0;
        if (camSub && data.camera_status) camSub.textContent = data.camera_status.connection_status || "STANDBY";

        const activeAlertsCount = data.critical_alerts_count || 0;
        if (highEl) highEl.textContent = activeAlertsCount;
        if (highSub) highSub.textContent = activeAlertsCount > 0 ? "Unresolved crowd alerts" : "All corridors nominal";

        if (data.model_info) {
            const sbModel = document.getElementById("sidebarModelStatus");
            if (sbModel) sbModel.textContent = data.model_info.yolo_head_loaded ? "YOLOv8 Head-Only Active" : (data.model_info.yunet_loaded ? "YuNet ONNX Active" : "Haar Fallback Active");
        }

        if (timelineChart && Array.isArray(data.timeline_data)) {
            const pts = data.timeline_data;
            timelineChart.data.labels = pts.map(p => (p.timestamp || "").split(" ")[1] || `#${p.id}`);
            timelineChart.data.datasets[0].data = pts.map(p => p.headcount || 0);
            timelineChart.update("none");
        }

        if (densityPieChart && data.density_breakdown) {
            const db = data.density_breakdown;
            densityPieChart.data.datasets[0].data = [db.Low || 0, db.Moderate || 0, db.High || 0, db.Critical || 0];
            densityPieChart.update("none");
        }
    } catch (err) {}
}

// ==========================================
// 4. CAMERA MANAGEMENT, SCANNER & LIVE STREAMS
// ==========================================

async function scanLocalHardwareCameras() {
    const badge = document.getElementById("hwCamScanBadge");
    const container = document.getElementById("hwLocalCamerasList");
    if (badge) { badge.className = "density-pill NOT_TESTED"; badge.textContent = "Scanning USB/Laptop Devices..."; }
    try {
        const res = await fetch("/api/hardware/status?scan=1");
        const data = await res.json();
        const cams = data.local_cameras || [];
        if (!cams.length) {
            if (badge) { badge.className = "density-pill UNREACHABLE"; badge.textContent = "No Available Local Webcam Detected"; }
            if (container) container.innerHTML = 'No free OpenCV local webcams detected. If Chrome is currently using Browser WebCam, stop it before scanning.';
            return;
        }
        if (badge) { badge.className = "density-pill CONNECTED"; badge.textContent = `${cams.length} Hardware Camera(s) Found`; }
        if (container) {
            container.innerHTML = cams.map(c => `
                <div style="border:1px solid var(--border-color); background:var(--bg-subtle); border-radius:8px; padding:10px 12px; display:flex; align-items:center; gap:10px; flex-wrap:wrap;">
                    <span class="density-pill CONNECTED">${escapeHtml(c.status)}</span>
                    <div>
                        <div style="font-weight:700; color:var(--navy-900);">${escapeHtml(c.label)}</div>
                        <div style="font-size:0.74rem; color:var(--text-muted);">Index: <code>${c.index}</code> | Resolution: <code>${escapeHtml(c.resolution)}</code></div>
                    </div>
                    <button class="btn-ui btn-sm-ui btn-primary" onclick="launchCameraSource('backend', ${c.index})">▶ Open Live</button>
                </div>
            `).join("");
        }
    } catch (err) {
        if (badge) { badge.className = "density-pill FAILED"; badge.textContent = "Scan Error"; }
    }
}

function onMgmtCamTypeChange() {
    const type = document.getElementById("mgmtCamType")?.value;
    const dvrBar = document.getElementById("dvrPresetBar");
    const urlInput = document.getElementById("mgmtCamUrl");
    if (dvrBar) dvrBar.style.display = (type === "rtsp" || type === "dvr_nvr") ? "flex" : "none";
    if (urlInput && (type === "webcam" || type === "usb_webcam") && urlInput.value.startsWith("rtsp://")) {
        urlInput.value = type === "usb_webcam" ? "1" : "0";
    }
}

function fillDvrTemplate(vendor) {
    const inp = document.getElementById("mgmtCamUrl");
    if (!inp) return;
    if (vendor === "hikvision") inp.value = "rtsp://admin:password@192.168.1.64:554/Streaming/Channels/101";
    else if (vendor === "dahua") inp.value = "rtsp://admin:password@192.168.1.108:554/cam/realmonitor?channel=1&subtype=0";
    else inp.value = "rtsp://admin:password@192.168.1.50:554/stream1";
}

async function testNewCameraConnection() {
    const url = document.getElementById("mgmtCamUrl")?.value.trim();
    const resBox = document.getElementById("mgmtCamTestResult");
    if (!resBox) return;
    resBox.style.display = "block";
    resBox.style.background = "#eff6ff";
    resBox.style.color = "#1e3a8a";
    resBox.textContent = "Probing camera / RTSP stream (4.5s timeout)...";

    try {
        const res = await fetch("/api/cameras/test-stream", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ stream_url: url })
        });
        const data = await res.json();
        if (data.connected) {
            resBox.style.background = "#ecfdf5";
            resBox.style.color = "#047857";
            resBox.textContent = `✓ CONNECTED (${data.source_type} | ${data.resolution}${data.fps ? ' | ' + data.fps + ' FPS' : ''})`;
        } else {
            resBox.style.background = "#fef2f2";
            resBox.style.color = "#b91c1c";
            resBox.textContent = `✕ FAILED: ${data.error || 'Stream unreachable'}`;
        }
    } catch (err) {
        resBox.style.background = "#fef2f2";
        resBox.style.color = "#b91c1c";
        resBox.textContent = "✕ Error: " + err.message;
    }
}

async function submitManagedCamera(e) {
    e.preventDefault();
    const locId = document.getElementById("mgmtCamLocation").value || activeLocationId || (allLocations[0]?.id);
    if (!locId) { alert("Please register a Location first."); return; }
    const payload = {
        camera_name: document.getElementById("mgmtCamName").value.trim(),
        camera_type: document.getElementById("mgmtCamType").value,
        stream_url: document.getElementById("mgmtCamUrl").value.trim(),
        position_desc: document.getElementById("mgmtCamPosition").value.trim(),
        resolution: document.getElementById("mgmtCamResolution").value
    };
    const res = await fetch(`/api/locations/${locId}/cameras`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload)
    });
    if (res.ok) {
        document.getElementById("mgmtCamName").value = "";
        await loadAllCameras();
        await loadLocations();
        alert("Camera saved!");
    } else {
        const d = await res.json();
        alert(d.error || "Failed to save camera.");
    }
}

async function loadAllCameras() {
    try {
        const res = await fetch("/api/cameras");
        allCameras = await res.json();
        const tbody = document.getElementById("camerasInventoryTable");
        const quickSel = document.getElementById("liveSavedCameraSelect");

        if (quickSel) {
            quickSel.innerHTML = '<option value="">Saved Cameras (Quick Load)...</option>';
            allCameras.forEach(c => {
                const opt = document.createElement("option");
                opt.value = c.id;
                opt.textContent = `${c.camera_name} [${c.camera_type}]`;
                quickSel.appendChild(opt);
            });
        }
        if (!tbody) return;
        if (!allCameras.length) {
            tbody.innerHTML = '<tr><td colspan="8" style="text-align:center; color:#64748b; padding:18px;">No cameras configured yet.</td></tr>';
            return;
        }
        tbody.innerHTML = allCameras.map(c => {
            const st = c.connection_state || "NOT_TESTED";
            return `
                <tr>
                    <td style="font-family:var(--font-mono); font-weight:700;">#${c.id}</td>
                    <td><strong>${escapeHtml(c.camera_name)}</strong><div style="font-size:0.72rem; color:#64748b;">${escapeHtml(c.position_desc || '')}</div></td>
                    <td><code>${escapeHtml(c.camera_type)}</code></td>
                    <td>${escapeHtml(c.location_name || '--')}</td>
                    <td style="font-family:var(--font-mono); font-size:0.74rem; max-width:210px; word-break:break-all;">${escapeHtml(c.stream_url)}</td>
                    <td><span class="density-pill ${st}">${st}</span>${c.last_error ? '<div style="font-size:0.70rem; color:#dc2626; margin-top:2px;">' + escapeHtml(c.last_error) + '</div>' : ''}</td>
                    <td style="font-family:var(--font-mono); font-size:0.74rem; color:#64748b;">${c.last_checked_at || '--'}</td>
                    <td style="white-space:nowrap;">
                        <button class="btn-ui btn-sm-ui" onclick="testSavedCamera(${c.id})">Test</button>
                        <button class="btn-ui btn-sm-ui btn-primary" onclick="launchSavedCamera(${c.id})">Live</button>
                        <button class="btn-ui btn-sm-ui btn-danger-ui" onclick="deleteCamera(${c.id})">Delete</button>
                    </td>
                </tr>
            `;
        }).join("");
    } catch (e) {}
}

async function testSavedCamera(camId) {
    await fetch(`/api/cameras/${camId}/test`, { method: "POST" });
    loadAllCameras();
}

async function deleteCamera(camId) {
    if (!confirm("Delete this camera?")) return;
    await fetch(`/api/cameras/${camId}`, { method: "DELETE" });
    loadAllCameras();
    loadLocations();
}

function launchCameraSource(mode, deviceIndex = 0, streamUrl = "") {
    switchNav("liveMonitoringView");
    switchLiveSubTab("camera");
    currentCameraMode = mode;
    const radioMap = { browser: "camModeBrowser", backend: "camModeBackend", cctv: "camModeCctv" };
    const r = document.getElementById(radioMap[mode]);
    if (r) r.checked = true;
    onCameraSourceModeChange();
    if (mode === "backend") currentDeviceIndex = deviceIndex;
    if (mode === "cctv" && streamUrl) {
        const inp = document.getElementById("cctvStreamUrlInput");
        if (inp) inp.value = streamUrl;
    }
    startCameraMonitoring();
}

function launchSavedCamera(camId) {
    const cam = allCameras.find(c => c.id === camId);
    if (!cam) return;
    if (cam.location_id) activeLocationId = cam.location_id;
    const isIdx = /^\d+$/.test((cam.stream_url || "").trim());
    if (isIdx) launchCameraSource("backend", parseInt(cam.stream_url), "");
    else launchCameraSource("cctv", 0, cam.stream_url);
}

function applySavedCameraSelection() {
    const val = document.getElementById("liveSavedCameraSelect")?.value;
    if (!val) return;
    const cam = allCameras.find(c => c.id === parseInt(val));
    if (!cam) return;
    const isIdx = /^\d+$/.test((cam.stream_url || "").trim());
    if (isIdx) {
        currentDeviceIndex = parseInt(cam.stream_url);
        document.getElementById("camModeBackend").checked = true;
    } else {
        document.getElementById("camModeCctv").checked = true;
        document.getElementById("cctvStreamUrlInput").value = cam.stream_url;
    }
    onCameraSourceModeChange();
}

async function testLiveCctvInput() {
    const url = document.getElementById("cctvStreamUrlInput")?.value.trim();
    const fb = document.getElementById("cctvTestFeedback");
    if (!fb) return;
    fb.textContent = "Testing connection...";
    fb.style.color = "#1e3a8a";
    const res = await fetch("/api/cameras/test-stream", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ stream_url: url })
    });
    const d = await res.json();
    if (d.connected) {
        fb.textContent = `✓ Stream Online (${d.resolution})`;
        fb.style.color = "#047857";
    } else {
        fb.textContent = `✕ Stream Offline: ${d.error || 'Cannot connect'}`;
        fb.style.color = "#dc2626";
    }
}

function showCameraError(msg) {
    const box = document.getElementById("cameraErrorBox");
    if (!box) return;
    if (!msg) { box.style.display = "none"; box.innerHTML = ""; return; }
    box.style.display = "block";
    box.innerHTML = `<strong>⚠️ Camera Notice:</strong> ${escapeHtml(msg)}`;
}

async function refreshCameraDeviceList() {
    const sel = document.getElementById("cameraDeviceSelect");
    if (!sel) return;
    if (currentCameraMode === "browser" && navigator.mediaDevices && navigator.mediaDevices.enumerateDevices) {
        try {
            const devs = await navigator.mediaDevices.enumerateDevices();
            availableVideoDevices = devs.filter(d => d.kind === "videoinput");
            if (availableVideoDevices.length > 0) {
                const prev = sel.value;
                sel.innerHTML = availableVideoDevices.map((d, idx) =>
                    `<option value="${escapeHtml(d.deviceId || String(idx))}">${escapeHtml(d.label || `Front/USB Webcam #${idx + 1}`)}</option>`
                ).join("");
                if (prev && Array.from(sel.options).some(o => o.value === prev)) sel.value = prev;
                else if (availableVideoDevices[currentDeviceIndex]) sel.selectedIndex = currentDeviceIndex;
                return;
            }
        } catch (e) {}
    } else if (currentCameraMode === "backend") {
        sel.innerHTML = `<option value="0">Device #0 (Integrated Front Webcam)</option><option value="1">Device #1 (USB Camera)</option><option value="2">Device #2 (External Camera)</option>`;
        sel.value = String(currentDeviceIndex || 0);
        return;
    }
    sel.innerHTML = `<option value="">Default Front Camera</option>`;
}

async function onCameraDeviceSelectChange() {
    const sel = document.getElementById("cameraDeviceSelect");
    if (!sel) return;
    if (currentCameraMode === "browser") {
        currentDeviceIndex = Math.max(0, sel.selectedIndex || 0);
    } else if (currentCameraMode === "backend") {
        currentDeviceIndex = parseInt(sel.value || "0") || 0;
    }
    if (isCameraStreaming) {
        await stopCameraMonitoring();
        startCameraMonitoring();
    }
}

function onCameraSourceModeChange() {
    for (const r of document.getElementsByName("cameraSourceMode")) {
        if (r.checked) currentCameraMode = r.value;
    }
    const cctvRow = document.getElementById("cctvStreamConfigRow");
    if (cctvRow) cctvRow.style.display = (currentCameraMode === "cctv") ? "block" : "none";
    showCameraError("");
    refreshCameraDeviceList();
}

function startCameraMonitoring() {
    getAudioContext();
    showCameraError("");
    for (const r of document.getElementsByName("cameraSourceMode")) {
        if (r.checked) currentCameraMode = r.value;
    }
    if (currentCameraMode === "browser") startBrowserWebcam();
    else if (currentCameraMode === "cctv") {
        const url = (document.getElementById("cctvStreamUrlInput")?.value || "").trim();
        if (!url) { showCameraError("Enter an authorized RTSP or HTTP CCTV stream URL."); return; }
        startBackendCamera(false, 0, url);
    } else {
        const sel = document.getElementById("cameraDeviceSelect");
        const devIdx = (sel && sel.value !== "" && !isNaN(parseInt(sel.value))) ? parseInt(sel.value) : (currentDeviceIndex || 0);
        currentDeviceIndex = devIdx;
        startBackendCamera(false, devIdx, null);
    }
}

async function switchCameraDevice() {
    getAudioContext();
    showCameraError("");
    if (currentCameraMode === "browser") {
        if (!navigator.mediaDevices || !navigator.mediaDevices.enumerateDevices) {
            currentFacingMode = (currentFacingMode === "user") ? "environment" : "user";
            if (isCameraStreaming) { await stopCameraMonitoring(); await startBrowserWebcam(); }
            return;
        }
        try {
            const devs = await navigator.mediaDevices.enumerateDevices();
            availableVideoDevices = devs.filter(d => d.kind === "videoinput");
            if (availableVideoDevices.length > 1) {
                currentDeviceIndex = (currentDeviceIndex + 1) % availableVideoDevices.length;
                await refreshCameraDeviceList();
                const sel = document.getElementById("cameraDeviceSelect");
                if (sel) sel.selectedIndex = currentDeviceIndex;
                const lbl = document.getElementById("activeCameraDeviceLabel");
                if (lbl) lbl.textContent = availableVideoDevices[currentDeviceIndex].label || `Camera #${currentDeviceIndex + 1}`;
            } else {
                currentFacingMode = (currentFacingMode === "user") ? "environment" : "user";
            }
            if (isCameraStreaming) await stopCameraMonitoring();
            await startBrowserWebcam();
        } catch (err) {
            showCameraError("Camera switch error: " + err.message);
        }
    } else if (currentCameraMode === "backend") {
        currentDeviceIndex = (currentDeviceIndex + 1) % 3;
        await refreshCameraDeviceList();
        const lbl = document.getElementById("activeCameraDeviceLabel");
        if (lbl) lbl.textContent = `OpenCV Device #${currentDeviceIndex}`;
        if (isCameraStreaming) { await stopCameraMonitoring(); await startBackendCamera(false, currentDeviceIndex, null); }
    }
}

async function startBrowserWebcam() {
    const btnStart = document.getElementById("btnStartCamera");
    const btnStop = document.getElementById("btnStopCamera");
    const videoEl = document.getElementById("browserWebcamVideo");
    const wrap = document.getElementById("browserWebcamWrap");
    const placeholder = document.getElementById("cameraPlaceholder");
    const hud = document.getElementById("liveHudStrip");
    const hudStatus = document.getElementById("hudCameraStatus");
    const overlayCanvas = document.getElementById("browserOverlayCanvas");
    const overlayCtx = overlayCanvas ? overlayCanvas.getContext("2d") : null;

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        showCameraError("Browser getUserMedia is unavailable here (use http://localhost:5000 or HTTPS, or switch to USB / Laptop OpenCV).");
        return;
    }

    // Release any active backend OpenCV handle so Windows camera driver never locks
    try { await fetch("/api/camera/stop", { method: "POST" }); } catch (e) {}
    if (browserCaptureInterval) { clearInterval(browserCaptureInterval); clearTimeout(browserCaptureInterval); browserCaptureInterval = null; }
    if (browserMediaStream) {
        browserMediaStream.getTracks().forEach(t => t.stop());
        browserMediaStream = null;
    }

    try {
        btnStart.disabled = true;
        const chosen = availableVideoDevices?.[currentDeviceIndex];
        const vConstraints = chosen?.deviceId
            ? { deviceId: { ideal: chosen.deviceId }, width: { ideal: 640 }, height: { ideal: 480 } }
            : { width: { ideal: 640 }, height: { ideal: 480 }, facingMode: currentFacingMode || "user" };
        try {
            browserMediaStream = await navigator.mediaDevices.getUserMedia({ video: vConstraints, audio: false });
        } catch (e) {
            browserMediaStream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "user" }, audio: false }).catch(() =>
                navigator.mediaDevices.getUserMedia({ video: true, audio: false })
            );
        }

        try {
            await refreshCameraDeviceList();
            const activeTrack = browserMediaStream.getVideoTracks()[0];
            const lbl = document.getElementById("activeCameraDeviceLabel");
            if (lbl && activeTrack) lbl.textContent = activeTrack.label || "Front WebCam Active";
            const sel = document.getElementById("cameraDeviceSelect");
            if (sel && activeTrack) {
                const trackId = activeTrack.getSettings?.().deviceId;
                if (trackId && Array.from(sel.options).some(o => o.value === trackId)) sel.value = trackId;
            }
        } catch (e) {}

        videoEl.srcObject = browserMediaStream;
        await new Promise(resolve => {
            if (videoEl.readyState >= 1) resolve();
            else { videoEl.onloadedmetadata = () => resolve(); setTimeout(resolve, 1800); }
        });
        await videoEl.play();

        isCameraStreaming = true;
        btnStart.disabled = true;
        btnStop.disabled = false;
        placeholder.style.display = "none";
        document.getElementById("liveVideoFeed").style.display = "none";
        wrap.style.display = "block";
        hud.style.display = "flex";
        hudStatus.textContent = "WEBCAM LIVE";
        document.getElementById("camDetailStatus").innerHTML = '<span style="color:#047857;">● CONNECTED (Browser WebCam)</span>';
        document.getElementById("camStatusDot").style.background = "#10b981";
        document.getElementById("camStatusText").textContent = "Live";

        startBrowserFrameProcessing(videoEl, overlayCanvas, overlayCtx);
    } catch (err) {
        let friendly = err.message || "Camera access failed.";
        if (err.name === "NotAllowedError") friendly = "Camera permission denied. Allow Camera in browser address bar lock icon, then click Start Camera again.";
        else if (err.name === "NotFoundError") friendly = "No webcam detected on this device. Connect a camera or try USB / Laptop OpenCV.";
        else if (err.name === "NotReadableError") friendly = "Camera is busy in another app/tab. Close other camera apps or switch source.";
        showCameraError(friendly);
        btnStart.disabled = false;
        btnStop.disabled = true;
        isCameraStreaming = false;
    }
}

function startBrowserFrameProcessing(videoEl, overlayCanvas, overlayCtx) {
    const hiddenCanvas = document.createElement("canvas");
    const hiddenCtx = hiddenCanvas.getContext("2d");

    let frameCounter = 0;
    let lastFpsTime = Date.now();
    let consecutiveErrors = 0;

    async function runNextFrame() {
        if (!isCameraStreaming || !browserMediaStream) return;
        const natW = videoEl.videoWidth || 0;
        const natH = videoEl.videoHeight || 0;
        if (natW === 0 || natH === 0) {
            browserCaptureInterval = setTimeout(runNextFrame, 80);
            return;
        }

        const capW = Math.min(640, natW);
        const capH = Math.max(120, Math.round(capW * (natH / natW)));
        if (hiddenCanvas.width !== capW || hiddenCanvas.height !== capH) {
            hiddenCanvas.width = capW;
            hiddenCanvas.height = capH;
        }

        const cW = videoEl.clientWidth || overlayCanvas?.clientWidth || capW;
        const cH = videoEl.clientHeight || overlayCanvas?.clientHeight || capH;
        if (overlayCanvas && (overlayCanvas.width !== cW || overlayCanvas.height !== cH)) {
            overlayCanvas.width = cW;
            overlayCanvas.height = cH;
        }

        try {
            hiddenCtx.drawImage(videoEl, 0, 0, capW, capH);
            const frameData = hiddenCanvas.toDataURL("image/jpeg", 0.72);
            const sens = document.getElementById("camSensitivitySelect")?.value || "normal";
            const res = await fetch("/api/camera/process-frame", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ frame: frameData, location_id: activeLocationId, sensitivity: sens })
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.error || "Frame processing failed");
            consecutiveErrors = 0;

            frameCounter++;
            const now = Date.now();
            if (now - lastFpsTime >= 1000) {
                const fpsEl = document.getElementById("camFps");
                if (fpsEl) fpsEl.textContent = (frameCounter * 1000 / (now - lastFpsTime)).toFixed(1) + " FPS";
                frameCounter = 0;
                lastFpsTime = now;
            }
            const infEl = document.getElementById("camInferenceMs");
            if (infEl && data.inference_ms != null) infEl.textContent = `${data.inference_ms} ms`;

            updateLiveCameraUI(data, "BROWSER_WEBCAM");

            if (overlayCtx && overlayCanvas) {
                overlayCtx.clearRect(0, 0, overlayCanvas.width, overlayCanvas.height);
                // Align exactly with object-fit:contain rendered rectangle inside overlayCanvas
                const fitScale = Math.min(overlayCanvas.width / capW, overlayCanvas.height / capH);
                const offX = (overlayCanvas.width - capW * fitScale) / 2;
                const offY = (overlayCanvas.height - capH * fitScale) / 2;
                (data.head_boxes || []).forEach((b, idx) => {
                    const bx = offX + b[0] * fitScale;
                    const by = offY + b[1] * fitScale;
                    const bw = (b[2] - b[0]) * fitScale;
                    const bh = (b[3] - b[1]) * fitScale;
                    overlayCtx.strokeStyle = "#facc15";
                    overlayCtx.lineWidth = 2.2;
                    overlayCtx.strokeRect(bx, by, bw, bh);
                    overlayCtx.fillStyle = "#091a3a";
                    overlayCtx.fillRect(bx, Math.max(0, by - 16), 54, 15);
                    overlayCtx.fillStyle = "#facc15";
                    overlayCtx.font = "bold 9px monospace";
                    overlayCtx.fillText(`HEAD #${idx + 1}`, bx + 4, Math.max(11, by - 5));
                });
            }
            const warnEl = document.getElementById("cameraDarkWarning");
            if (warnEl) warnEl.style.display = data.is_dark ? "block" : "none";
        } catch (e) {
            consecutiveErrors++;
            const infEl = document.getElementById("camInferenceMs");
            if (infEl) infEl.textContent = "Retrying...";
            if (consecutiveErrors >= 5) {
                showCameraError(`Frame detection error: ${e.message}. Check server connection.`);
            }
        }
        if (isCameraStreaming && browserMediaStream) {
            browserCaptureInterval = setTimeout(runNextFrame, 20);
        }
    }

    runNextFrame();
}

async function startBackendCamera(useSimulation, deviceIdx = 0, streamUrl = null) {
    const btnStart = document.getElementById("btnStartCamera");
    const btnStop = document.getElementById("btnStopCamera");
    const videoImg = document.getElementById("liveVideoFeed");
    const wrap = document.getElementById("browserWebcamWrap");
    const placeholder = document.getElementById("cameraPlaceholder");
    const hud = document.getElementById("liveHudStrip");
    const hudStatus = document.getElementById("hudCameraStatus");

    // Stop any open Browser WebCam stream first so OpenCV can claim the hardware webcam
    if (browserCaptureInterval) { clearInterval(browserCaptureInterval); clearTimeout(browserCaptureInterval); browserCaptureInterval = null; }
    if (browserMediaStream) { browserMediaStream.getTracks().forEach(t => t.stop()); browserMediaStream = null; }
    const videoEl = document.getElementById("browserWebcamVideo");
    if (videoEl) videoEl.srcObject = null;

    try {
        btnStart.disabled = true;
        const sens = document.getElementById("camSensitivitySelect")?.value || "normal";
        const res = await fetch("/api/camera/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                location_id: activeLocationId,
                use_simulation: useSimulation,
                device_index: deviceIdx,
                stream_url: streamUrl,
                sensitivity: sens,
                restart: true
            })
        });
        const data = await res.json();
        if (!res.ok || data.status === "error") {
            showCameraError(data.error || "Unable to open camera or RTSP stream.");
            btnStart.disabled = false;
            btnStop.disabled = true;
            isCameraStreaming = false;
            return;
        }

        isCameraStreaming = true;
        btnStart.disabled = true;
        btnStop.disabled = false;
        wrap.style.display = "none";
        placeholder.style.display = "none";
        videoImg.src = "/api/camera/stream?t=" + Date.now();
        videoImg.style.display = "block";
        hud.style.display = "flex";
        hudStatus.textContent = streamUrl ? "RTSP CCTV LIVE" : `USB / DEVICE #${deviceIdx}`;
        if (cameraPollingInterval) clearInterval(cameraPollingInterval);
        cameraPollingInterval = setInterval(fetchCameraStatus, 650);
        fetchCameraStatus();
    } catch (err) {
        showCameraError("Camera error: " + err.message);
        btnStart.disabled = false;
    }
}

async function stopCameraMonitoring() {
    isCameraStreaming = false;
    if (browserCaptureInterval) { clearInterval(browserCaptureInterval); clearTimeout(browserCaptureInterval); browserCaptureInterval = null; }
    if (browserMediaStream) { browserMediaStream.getTracks().forEach(t => t.stop()); browserMediaStream = null; }
    const videoEl = document.getElementById("browserWebcamVideo");
    if (videoEl) videoEl.srcObject = null;
    const oc = document.getElementById("browserOverlayCanvas");
    if (oc) oc.getContext("2d")?.clearRect(0, 0, oc.width, oc.height);

    try { await fetch("/api/camera/stop", { method: "POST" }); } catch (e) {}

    showCameraError("");
    const bStart = document.getElementById("btnStartCamera");
    const bStop = document.getElementById("btnStopCamera");
    if (bStart) bStart.disabled = false;
    if (bStop) bStop.disabled = true;
    const wrap = document.getElementById("browserWebcamWrap");
    if (wrap) wrap.style.display = "none";
    const vi = document.getElementById("liveVideoFeed");
    if (vi) { vi.src = ""; vi.style.display = "none"; }
    const ph = document.getElementById("cameraPlaceholder");
    if (ph) ph.style.display = "block";
    const hud = document.getElementById("liveHudStrip");
    if (hud) hud.style.display = "none";
    if (cameraPollingInterval) { clearInterval(cameraPollingInterval); cameraPollingInterval = null; }
    fetchCameraStatus();
    refreshDashboard();
}

function updateLiveCameraUI(data, srcLabel = "CAMERA") {
    const count = data.count != null ? data.count : 0;
    const isCrit = (data.is_critical_alert === true) || (count >= crowdCriticalThreshold);
    const isAlert = (data.is_crowd_alert === true) || (count >= crowdAlertThreshold);
    const lvl = isCrit ? "Critical" : (isAlert ? "High" : "Low");

    const liveCount = document.getElementById("camLiveCount");
    const peakCount = document.getElementById("camPeakCount");
    const badge = document.getElementById("camDensityBadge");
    const hudBadge = document.getElementById("hudDensityLevel");

    if (liveCount) liveCount.textContent = count;
    if (badge) { badge.className = `density-pill ${lvl}`; badge.textContent = isCrit ? "CRITICAL" : (isAlert ? "CROWD ALERT" : "NORMAL"); }
    if (hudBadge) hudBadge.textContent = isCrit ? "CRITICAL" : (isAlert ? "ALERT" : "NORMAL");
    if (peakCount && count > parseInt(peakCount.textContent || "0")) peakCount.textContent = count;

    if (data.highest_crowd_count > 0 && data.highest_crowd_snapshot_url) {
        const pb = document.getElementById("highestPeakBadge");
        const pp = document.getElementById("highestPeakPlaceholder");
        const pc = document.getElementById("highestPeakContent");
        const pi = document.getElementById("highestPeakSnapshotImg");
        const ps = document.getElementById("highestPeakSummary");
        const pl = document.getElementById("highestPeakFullLink");
        if (pb) { pb.style.display = "inline-block"; pb.textContent = `PEAK: ${data.highest_crowd_count}`; }
        if (pp) pp.style.display = "none";
        if (pc) pc.style.display = "block";
        if (pi) pi.src = data.highest_crowd_snapshot_url;
        if (ps) ps.textContent = `Peak: ${data.highest_crowd_count} heads (${data.highest_crowd_timestamp || ''})`;
        if (pl) pl.href = data.highest_crowd_snapshot_url;
    }

    const hl = document.getElementById("camAwarenessHeadline");
    const dir = document.getElementById("camAwarenessDirective");
    const card = document.getElementById("camAwarenessCard");
    if (hl) hl.textContent = data.safety_awareness?.headline || (isAlert ? "CROWD ALERT" : "ALL CORRIDORS NOMINAL");
    if (dir) dir.textContent = data.safety_awareness?.directive || "Monitoring safely.";
    if (card) card.className = `guidance-box ${lvl}`;

    const locName = allLocations.find(l => l.id === activeLocationId)?.name || selectedGeoLocation.name || "Live Camera";
    evaluateCrowdAlert(count, locName, srcLabel, !!data.alert_created);
    if (data.alert_created) { loadAlerts(); fetchAlertsSummary(); }
}

async function fetchCameraStatus() {
    if (currentCameraMode === "browser" && isCameraStreaming) return;
    try {
        const res = await fetch("/api/camera/status");
        const st = await res.json();
        const dot = document.getElementById("camStatusDot");
        const pillText = document.getElementById("camStatusText");
        const detailStatus = document.getElementById("camDetailStatus");
        const fpsText = document.getElementById("camFps");
        const infText = document.getElementById("camInferenceMs");

        if (st.active) {
            const cState = st.connection_status || "CONNECTED";
            if (dot) dot.style.background = cState === "CONNECTED" ? "#10b981" : "#f59e0b";
            if (pillText) pillText.textContent = cState === "RECONNECTING" ? `Reconnecting (${st.reconnect_attempts}/5)` : "Live Active";
            if (detailStatus) detailStatus.innerHTML = `<span class="density-pill ${cState}">${cState}</span> <span style="font-size:0.78rem; color:#64748b;">(${escapeHtml(st.source_mode || '')})</span>`;
            if (fpsText) fpsText.textContent = `${st.fps} FPS`;
            if (infText) infText.textContent = `${st.inference_ms} ms`;
            updateLiveCameraUI({
                count: st.latest_count,
                density_level: st.density_level,
                is_crowd_alert: st.is_crowd_alert,
                is_critical_alert: st.is_critical_alert,
                safety_awareness: st.safety_awareness,
                highest_crowd_count: st.highest_crowd_count,
                highest_crowd_timestamp: st.highest_crowd_timestamp,
                highest_crowd_snapshot_url: st.highest_crowd_snapshot_url
            }, st.source_mode === "cctv" ? "RTSP_CCTV" : "CAMERA");
        } else {
            if (dot) dot.style.background = "#64748b";
            if (pillText) pillText.textContent = "Standby";
            if (detailStatus) detailStatus.textContent = st.connection_status === "DISCONNECTED" ? "Disconnected" : "Standby";
            if (fpsText) fpsText.textContent = "0.0 FPS";
            if (infText) infText.textContent = "-- ms";
            if (st.error && currentCameraMode !== "browser") showCameraError(st.error);
        }
    } catch (e) {}
}

// ==========================================
// 5. IMAGE UPLOAD, ROI & VIDEO UPLOAD
// ==========================================

function initRoiCanvas() {
    roiCanvas = document.getElementById("roiCanvas");
    if (!roiCanvas) return;
    roiCtx = roiCanvas.getContext("2d");
    roiCanvas.addEventListener("mousedown", onRoiMouseDown);
    roiCanvas.addEventListener("mousemove", onRoiMouseMove);
    roiCanvas.addEventListener("mouseup", () => { isDraggingRoi = false; });
}

function showImageUploadError(msg) {
    const el = document.getElementById("imageUploadError");
    if (!el) return;
    el.style.display = msg ? "block" : "none";
    el.textContent = msg ? "⚠️ " + msg : "";
}

function clearImageSelection(openBrowse = false) {
    selectedImageFile = null; sourceImage = null; currentRoi = null;
    const inp = document.getElementById("imageFileInput");
    if (inp) inp.value = "";
    document.getElementById("roiContainer").style.display = "none";
    document.getElementById("dropzone").style.display = "block";
    document.getElementById("btnAnalyzeImage").disabled = true;
    showImageUploadError("");
    if (openBrowse && inp) inp.click();
}

function handleFileSelect(e) {
    const file = e.target.files[0];
    if (!file) return;
    showImageUploadError("");
    const ext = (file.name.split(".").pop() || "").toLowerCase();
    if (!["jpg", "jpeg", "png"].includes(ext) || file.size <= 0 || file.size > 25 * 1024 * 1024) {
        showImageUploadError("Invalid image file. Use JPG, JPEG, or PNG under 25 MB.");
        e.target.value = "";
        return;
    }
    selectedImageFile = file;
    const reader = new FileReader();
    reader.onload = ev => {
        sourceImage = new Image();
        sourceImage.onload = () => {
            document.getElementById("dropzone").style.display = "none";
            document.getElementById("roiContainer").style.display = "block";
            document.getElementById("btnAnalyzeImage").disabled = false;
            document.getElementById("imageDimensionsLabel").textContent = `${file.name} (${sourceImage.naturalWidth}x${sourceImage.naturalHeight})`;
            drawRoiCanvas();
        };
        sourceImage.src = ev.target.result;
    };
    reader.readAsDataURL(file);
}

function drawRoiCanvas() {
    if (!sourceImage || !roiCanvas) return;
    const scale = Math.min(1.0, 680 / sourceImage.naturalWidth);
    roiCanvas.width = sourceImage.naturalWidth * scale;
    roiCanvas.height = sourceImage.naturalHeight * scale;
    roiCtx.clearRect(0, 0, roiCanvas.width, roiCanvas.height);
    roiCtx.drawImage(sourceImage, 0, 0, roiCanvas.width, roiCanvas.height);
    if (currentRoi) {
        roiCtx.strokeStyle = "#facc15";
        roiCtx.lineWidth = 2.5;
        roiCtx.strokeRect(currentRoi.x * scale, currentRoi.y * scale, currentRoi.w * scale, currentRoi.h * scale);
    }
}

function onRoiMouseDown(e) {
    if (!sourceImage) return;
    const rect = roiCanvas.getBoundingClientRect();
    const scale = sourceImage.naturalWidth / roiCanvas.width;
    isDraggingRoi = true;
    roiStart = { x: (e.clientX - rect.left) * scale, y: (e.clientY - rect.top) * scale };
}

function onRoiMouseMove(e) {
    if (!isDraggingRoi || !sourceImage) return;
    const rect = roiCanvas.getBoundingClientRect();
    const scale = sourceImage.naturalWidth / roiCanvas.width;
    const cx = (e.clientX - rect.left) * scale, cy = (e.clientY - rect.top) * scale;
    const w = Math.abs(cx - roiStart.x), h = Math.abs(cy - roiStart.y);
    if (w > 10 && h > 10) {
        currentRoi = { x: Math.round(Math.min(roiStart.x, cx)), y: Math.round(Math.min(roiStart.y, cy)), w: Math.round(w), h: Math.round(h) };
        document.getElementById("roiCoordinatesLabel").textContent = `ROI: ${currentRoi.w}x${currentRoi.h} px`;
        drawRoiCanvas();
    }
}

function resetROI() {
    currentRoi = null;
    document.getElementById("roiCoordinatesLabel").textContent = "ROI: Entire Frame";
    drawRoiCanvas();
}

async function submitImageAnalysis() {
    if (!selectedImageFile) return;
    getAudioContext();
    const btn = document.getElementById("btnAnalyzeImage");
    const progWrap = document.getElementById("imageProgressContainer");
    const progBar = document.getElementById("imageProgressBar");
    const progPct = document.getElementById("imageProgressPercent");
    btn.disabled = true; btn.textContent = "Detecting...";
    if (progWrap) progWrap.style.display = "block";

    const fd = new FormData();
    fd.append("image", selectedImageFile);
    const locId = document.getElementById("imageLocationSelector")?.value || activeLocationId;
    if (locId) fd.append("location_id", locId);
    const areaVal = document.getElementById("imageAreaSqm")?.value;
    if (areaVal) fd.append("area_sqm", areaVal);
    fd.append("sensitivity", document.getElementById("imageSensitivity")?.value || "normal");
    if (currentRoi) fd.append("roi", JSON.stringify(currentRoi));

    try {
        const res = await fetch("/api/image/upload", { method: "POST", body: fd });
        const data = await res.json();
        if (progBar) progBar.style.width = "100%";
        if (progPct) progPct.textContent = "100%";

        if (res.ok) {
            document.getElementById("analysisEmptyState").style.display = "none";
            document.getElementById("analysisResultContent").style.display = "block";
            document.getElementById("originalImagePreview").src = data.original_image_url;
            document.getElementById("processedImagePreview").src = data.processed_image_url;
            const sbs = document.getElementById("btnInspectSideBySide");
            if (sbs) { sbs.href = data.side_by_side_url || data.processed_image_url; sbs.style.display = "inline-flex"; }

            document.getElementById("resultHeadcount").textContent = data.estimated_count;
            document.getElementById("resultBoxesSub").textContent = `${data.estimated_count} head boxes`;
            document.getElementById("resultAreaSqm").textContent = data.area_sqm ? `${data.area_sqm} m²` : "Auto";
            document.getElementById("resultDensityPerSqm").textContent = data.density_per_sqm != null ? `${data.density_per_sqm} p/m²` : "--";

            const isCrit = data.is_critical_alert || data.estimated_count >= crowdCriticalThreshold;
            const isAlert = data.is_crowd_alert || data.estimated_count >= crowdAlertThreshold;
            const lvl = isCrit ? "Critical" : (isAlert ? "High" : "Low");
            document.getElementById("resultDensityBadge").className = `density-pill ${lvl}`;
            document.getElementById("resultDensityBadge").textContent = isCrit ? "CRITICAL" : (isAlert ? "CROWD ALERT" : "NORMAL");
            document.getElementById("resultDensityTitle").textContent = isCrit ? "CRITICAL" : (isAlert ? "ALERT" : "NORMAL");
            document.getElementById("resultGuidanceBox").className = `guidance-box ${lvl}`;
            document.getElementById("resultAwarenessHeadline").textContent = data.management_actions?.headline || "NOMINAL";
            document.getElementById("resultAwarenessDirective").textContent = data.management_actions?.directive || "";

            const locName = allLocations.find(l => l.id === parseInt(locId))?.name || "Uploaded Image";
            evaluateCrowdAlert(data.estimated_count, locName, "IMAGE_UPLOAD", true);
            loadRecentImageHistory(); loadAlerts(); loadEmailHistory(); refreshDashboard(); fetchAlertsSummary();
        } else {
            showImageUploadError(data.error || "Analysis failed.");
        }
    } catch (err) {
        showImageUploadError(err.message);
    } finally {
        btn.disabled = false; btn.textContent = "Detect Heads";
        setTimeout(() => { if (progWrap) progWrap.style.display = "none"; }, 500);
    }
}

function showVideoUploadError(msg) {
    const el = document.getElementById("videoUploadError");
    if (!el) return;
    el.style.display = msg ? "block" : "none";
    el.textContent = msg ? "⚠️ " + msg : "";
}

function clearVideoSelection(openBrowse = false) {
    selectedVideoFile = null;
    if (videoPreviewObjectUrl) { URL.revokeObjectURL(videoPreviewObjectUrl); videoPreviewObjectUrl = null; }
    const pre = document.getElementById("videoPreUploadPreview");
    if (pre) { pre.pause(); pre.src = ""; }
    const inp = document.getElementById("videoFileInput");
    if (inp) inp.value = "";
    document.getElementById("videoFileInfo").style.display = "none";
    document.getElementById("videoDropzone").style.display = "block";
    showVideoUploadError("");
    if (openBrowse && inp) inp.click();
}

function handleVideoFileSelect(e) {
    const file = e.target.files[0];
    if (!file) return;
    showVideoUploadError("");
    const ext = (file.name.split(".").pop() || "").toLowerCase();
    if (!["mp4", "avi", "mov", "mkv", "webm"].includes(ext) || file.size <= 0 || file.size > 100 * 1024 * 1024) {
        showVideoUploadError("Invalid video file (supports MP4, AVI, MOV, MKV, WEBM under 100 MB).");
        e.target.value = "";
        return;
    }
    selectedVideoFile = file;
    document.getElementById("videoDropzone").style.display = "none";
    document.getElementById("videoFileInfo").style.display = "block";
    document.getElementById("videoSelectedFileName").textContent = file.name;
    document.getElementById("videoSelectedFileSize").textContent = `(${(file.size / (1024 * 1024)).toFixed(2)} MB)`;
    if (videoPreviewObjectUrl) URL.revokeObjectURL(videoPreviewObjectUrl);
    videoPreviewObjectUrl = URL.createObjectURL(file);
    const pre = document.getElementById("videoPreUploadPreview");
    if (pre) pre.src = videoPreviewObjectUrl;
}

let fullVideoTimeline = [];

function _syncVideoStatsFromItem(frame, idxForLabel = null) {
    if (!frame) return;
    const hc = frame.headcount != null ? frame.headcount : (frame.count || 0);
    const tsEl = document.getElementById("videoPeakTimestampLabel");
    if (tsEl) tsEl.textContent = frame.time_str || `${frame.timestamp_sec || 0}s`;
    const curEl = document.getElementById("videoPlayerCurrentHeads");
    if (curEl) curEl.textContent = hc;
    const statCur = document.getElementById("videoStatCurrentCount");
    if (statCur) statCur.textContent = hc;
    if (frame.unique_count != null) {
        const uqEl = document.getElementById("videoStatUniqueCount");
        if (uqEl) uqEl.textContent = frame.unique_count;
    }
    if (idxForLabel != null) {
        const sc = document.getElementById("videoScrubber");
        if (sc) sc.value = idxForLabel;
        const fc = document.getElementById("videoFrameCounterLabel");
        if (fc) fc.textContent = `${idxForLabel + 1}/${Math.max(1, videoPlayerFrames.length)}`;
    }
    evaluateCrowdAlert(hc, activeVideoLocationName || "Surveillance Video", "VIDEO_PLAYER", false);
}

function syncVideoStatsAtTime(tSec) {
    if (!fullVideoTimeline.length) return;
    let best = fullVideoTimeline[0];
    for (let i = 0; i < fullVideoTimeline.length; i++) {
        if ((fullVideoTimeline[i].timestamp_sec || 0) <= tSec + 0.12) best = fullVideoTimeline[i];
        else break;
    }
    _syncVideoStatsFromItem(best, null);
    if (videoPlayerFrames.length > 0) {
        let fIdx = 0;
        for (let i = 0; i < videoPlayerFrames.length; i++) {
            if ((videoPlayerFrames[i].timestamp_sec || 0) <= tSec + 0.12) fIdx = i;
            else break;
        }
        const sc = document.getElementById("videoScrubber");
        if (sc) sc.value = fIdx;
        const fc = document.getElementById("videoFrameCounterLabel");
        if (fc) fc.textContent = `${fIdx + 1}/${videoPlayerFrames.length}`;
    }
}

function renderVideoPlayerFrame(idx) {
    if (!videoPlayerFrames.length) return;
    idx = Math.max(0, Math.min(videoPlayerFrames.length - 1, parseInt(idx) || 0));
    videoPlayerIndex = idx;
    const frame = videoPlayerFrames[idx];
    if (frame.frame_url) {
        const imgEl = document.getElementById("videoPeakSnapshotImg");
        if (imgEl) imgEl.src = frame.frame_url;
        const linkEl = document.getElementById("videoPeakFullLink");
        if (linkEl) linkEl.href = frame.frame_url;
    }
    _syncVideoStatsFromItem(frame, idx);
}

function playAnnotatedVideo() {
    getAudioContext();
    const vidEl = document.getElementById("videoAnnotatedPlayer");
    if (vidEl && vidEl.style.display !== "none" && vidEl.src) {
        vidEl.loop = !!document.getElementById("chkVideoLoopPlayback")?.checked;
        vidEl.play().catch(() => {});
        videoPlayerState = "playing";
        return;
    }
    if (!videoPlayerFrames.length) return;
    if (videoPlayerIndex >= videoPlayerFrames.length - 1) videoPlayerIndex = 0;
    videoPlayerState = "playing";
    clearInterval(videoPlayerTimer);
    renderVideoPlayerFrame(videoPlayerIndex);
    videoPlayerTimer = setInterval(() => {
        if (videoPlayerState !== "playing") return;
        if (videoPlayerIndex < videoPlayerFrames.length - 1) {
            videoPlayerIndex++;
            renderVideoPlayerFrame(videoPlayerIndex);
        } else if (document.getElementById("chkVideoLoopPlayback")?.checked) {
            videoPlayerIndex = 0;
            renderVideoPlayerFrame(videoPlayerIndex);
        } else {
            pauseAnnotatedVideo();
        }
    }, 650);
}

function pauseAnnotatedVideo() {
    videoPlayerState = "paused";
    clearInterval(videoPlayerTimer);
    videoPlayerTimer = null;
    const vidEl = document.getElementById("videoAnnotatedPlayer");
    if (vidEl && !vidEl.paused) vidEl.pause();
}

function resumeAnnotatedVideo() {
    const vidEl = document.getElementById("videoAnnotatedPlayer");
    if (vidEl && vidEl.style.display !== "none" && vidEl.src) {
        vidEl.play().catch(() => {});
        videoPlayerState = "playing";
        return;
    }
    if (videoPlayerFrames.length && videoPlayerState !== "playing") playAnnotatedVideo();
}

function stopAnnotatedVideo() {
    pauseAnnotatedVideo();
    const vidEl = document.getElementById("videoAnnotatedPlayer");
    if (vidEl && vidEl.style.display !== "none" && vidEl.src) {
        vidEl.currentTime = 0;
        syncVideoStatsAtTime(0);
    } else {
        renderVideoPlayerFrame(0);
    }
    videoPlayerState = "stopped";
}

function restartAnnotatedVideo() {
    pauseAnnotatedVideo();
    const vidEl = document.getElementById("videoAnnotatedPlayer");
    if (vidEl && vidEl.style.display !== "none" && vidEl.src) {
        vidEl.currentTime = 0;
        syncVideoStatsAtTime(0);
        playAnnotatedVideo();
        return;
    }
    videoPlayerIndex = 0;
    renderVideoPlayerFrame(0);
    playAnnotatedVideo();
}

function seekAnnotatedVideo(idx) {
    pauseAnnotatedVideo();
    renderVideoPlayerFrame(idx);
    const vidEl = document.getElementById("videoAnnotatedPlayer");
    const frame = videoPlayerFrames[parseInt(idx) || 0];
    if (vidEl && vidEl.style.display !== "none" && vidEl.src && frame && frame.timestamp_sec != null) {
        vidEl.currentTime = frame.timestamp_sec;
    }
}

function applyCompletedVideoResult(data, locId) {
    const statsTxt = document.getElementById("videoProcessingStatsText");
    const discEl = document.getElementById("videoSamplingDisclosure");
    document.getElementById("videoAnalysisEmptyState").style.display = "none";
    document.getElementById("videoAnalysisResultContent").style.display = "block";

    fullVideoTimeline = data.timeline || [];
    videoPlayerFrames = fullVideoTimeline.filter(f => f.frame_url);
    const scrub = document.getElementById("videoScrubber");
    if (scrub) { scrub.min = 0; scrub.max = Math.max(0, videoPlayerFrames.length - 1); scrub.value = 0; }

    activeVideoLocationName = allLocations.find(l => l.id === parseInt(locId))?.name || "Surveillance Video";
    stopAlertRepeatingTimer();

    if (statsTxt) {
        const fpsVal = data.processing_fps != null ? `${data.processing_fps} FPS` : "-- FPS";
        const secVal = data.processing_time_sec != null ? `${data.processing_time_sec}s` : "--";
        const covVal = data.coverage_pct != null ? `${data.coverage_pct}%` : "100%";
        const accVal = data.accelerator ? ` • ${data.accelerator}` : "";
        statsTxt.textContent = `${fpsVal} • ${data.sampled_frames_count || 0}/${data.total_frames || 0} frames (${covVal}, ${secVal})${accVal}`;
    }
    if (discEl) discEl.textContent = data.sampling_disclosure || data.confidence_note || "";

    const vidEl = document.getElementById("videoAnnotatedPlayer");
    const imgEl = document.getElementById("videoPeakSnapshotImg");
    const linkEl = document.getElementById("videoPeakFullLink");
    if (data.peak_snapshot_url && linkEl) linkEl.href = data.peak_snapshot_url;

    if (vidEl && data.annotated_video_url) {
        vidEl.src = data.annotated_video_url;
        vidEl.style.display = "block";
        if (imgEl) imgEl.style.display = "none";
        vidEl.ontimeupdate = () => syncVideoStatsAtTime(vidEl.currentTime || 0);
        if (fullVideoTimeline.length > 0) _syncVideoStatsFromItem(fullVideoTimeline[0], 0);
        playAnnotatedVideo();
    } else {
        if (vidEl) { vidEl.removeAttribute("src"); vidEl.style.display = "none"; }
        if (imgEl) imgEl.style.display = "block";
        if (videoPlayerFrames.length > 0) {
            renderVideoPlayerFrame(0);
            playAnnotatedVideo();
        }
    }

    document.getElementById("videoStatUniqueCount").textContent = data.unique_people_count ?? data.peak_count;
    document.getElementById("videoStatPeakCount").textContent = data.peak_count;
    document.getElementById("videoStatAvgCount").textContent = data.avg_count;

    const isCrit = data.peak_count >= crowdCriticalThreshold;
    const isAlert = data.peak_count >= crowdAlertThreshold;
    const tier = isCrit ? "Critical" : (isAlert ? "High" : "Low");
    document.getElementById("videoStatPeakTier").textContent = isCrit ? "CRITICAL" : (isAlert ? "ALERT" : "NORMAL");
    document.getElementById("videoDensityBadge").className = `density-pill ${tier}`;
    document.getElementById("videoDensityBadge").textContent = isCrit ? "CRITICAL" : (isAlert ? "CROWD ALERT" : "NORMAL");

    renderVideoTimelineChart(fullVideoTimeline);
    loadRecentVideoHistory(); loadAlerts(); loadEmailHistory(); refreshDashboard(); fetchAlertsSummary();
}

async function submitVideoAnalysis() {
    if (!selectedVideoFile) return;
    getAudioContext();
    showVideoUploadError("");
    pauseAnnotatedVideo();
    const btn = document.getElementById("btnProcessVideo");
    const progWrap = document.getElementById("videoProgressContainer");
    const progBar = document.getElementById("videoProgressBar");
    const progPct = document.getElementById("videoProgressPercent");
    const progLbl = document.getElementById("videoProgressLabel");
    btn.disabled = true; btn.textContent = "Processing...";
    if (progWrap) progWrap.style.display = "block";
    if (progBar) progBar.style.width = "3%";
    if (progPct) progPct.textContent = "3%";
    if (progLbl) progLbl.textContent = "Uploading video & queuing background head detection...";

    const jobId = `vid_${Date.now()}`;
    const fd = new FormData();
    fd.append("video", selectedVideoFile);
    fd.append("job_id", jobId);
    fd.append("async_mode", "1");
    const locId = document.getElementById("videoLocationSelector")?.value || activeLocationId;
    if (locId) fd.append("location_id", locId);
    const areaVal = document.getElementById("videoAreaSqm")?.value;
    if (areaVal) fd.append("area_sqm", areaVal);
    fd.append("sample_interval_sec", document.getElementById("videoSampleInterval")?.value || "0.0");

    let progTimer = null;
    try {
        const res = await fetch("/api/video/upload", { method: "POST", body: fd });
        const initData = await res.json();
        if (!res.ok) {
            showVideoUploadError(initData.error || "Video upload failed.");
            return;
        }

        if (initData.async && res.status === 202) {
            await new Promise((resolve, reject) => {
                progTimer = setInterval(async () => {
                    try {
                        const pRes = await fetch(`/api/video/progress?job_id=${encodeURIComponent(jobId)}`);
                        if (!pRes.ok) return;
                        const p = await pRes.json();
                        if (p.status === "processing") {
                            if (progBar) progBar.style.width = `${p.percent || 5}%`;
                            if (progPct) progPct.textContent = `${p.percent || 5}%`;
                            if (progLbl) {
                                progLbl.textContent = `Analyzing complete video: ${p.processed_frames || 0}/${p.total_frames || "?"} frames • ${p.fps || 0} FPS • Heads: ${p.current_count || 0} (Peak: ${p.peak_count || 0}) • ${p.accelerator || ""}`;
                            }
                        } else if (p.status === "completed" && p.result) {
                            clearInterval(progTimer); progTimer = null;
                            if (progBar) progBar.style.width = "100%";
                            if (progPct) progPct.textContent = "100%";
                            applyCompletedVideoResult(p.result, locId);
                            resolve();
                        } else if (p.status === "error") {
                            clearInterval(progTimer); progTimer = null;
                            reject(new Error(p.error || "Video processing failed."));
                        }
                    } catch (pollErr) {}
                }, 400);
            });
        } else {
            if (progBar) progBar.style.width = "100%";
            if (progPct) progPct.textContent = "100%";
            applyCompletedVideoResult(initData, locId);
        }
    } catch (err) {
        showVideoUploadError(err.message || "Video analysis failed.");
    } finally {
        if (progTimer) clearInterval(progTimer);
        btn.disabled = false; btn.textContent = "🚀 Analyze Video";
        setTimeout(() => { if (progWrap) progWrap.style.display = "none"; }, 700);
    }
}

function renderVideoTimelineChart(timeline) {
    const ctx = document.getElementById("videoTimelineChart")?.getContext("2d");
    if (!ctx) return;
    if (videoTimelineChart) videoTimelineChart.destroy();
    videoTimelineChart = new Chart(ctx, {
        type: "line",
        data: {
            labels: timeline.map(t => t.time_str || `${t.timestamp_sec}s`),
            datasets: [{
                label: "Visible Heads",
                data: timeline.map(t => t.headcount ?? t.count ?? 0),
                borderColor: "#0f2957",
                backgroundColor: "rgba(15,41,87,0.12)",
                fill: true,
                tension: 0.25
            }]
        },
        options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { display: false } },
            scales: {
                x: { ticks: { color: "#475569", font: { size: 10 } } },
                y: { ticks: { color: "#475569", font: { size: 10 } }, beginAtZero: true }
            }
        }
    });
}

// ==========================================
// 6. ALERTS, SOUND & 30-SECOND REPEAT ENGINE
// ==========================================

function getAudioContext() {
    if (!audioCtx) {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (Ctx) audioCtx = new Ctx();
    }
    if (audioCtx && audioCtx.state === "suspended") audioCtx.resume();
    return audioCtx;
}

function toggleSoundEngine() {
    isSoundMuted = !isSoundMuted;
    const icon = document.getElementById("soundToggleIcon");
    const label = document.getElementById("soundToggleLabel");
    const btn = document.getElementById("btnSoundToggle");
    if (isSoundMuted) stopActiveAlarmSound();
    if (icon) icon.textContent = isSoundMuted ? "🔇" : "🔊";
    if (label) label.textContent = isSoundMuted ? "Sound: OFF" : "Sound: ON";
    if (btn) btn.classList.toggle("btn-danger-ui", isSoundMuted);
}

function onVolumeSliderChange(val) {
    audioVolume = Math.max(0, Math.min(100, parseInt(val) || 0)) / 100;
    const disp = document.getElementById("soundVolumeDisplay");
    if (disp) disp.textContent = `${Math.round(audioVolume * 100)}%`;
}

function initSoundProfileUI() {
    const sel = document.getElementById("soundProfileSelect");
    if (sel) sel.value = alertSoundProfile;
}

function onAlertSoundProfileChange(profile) {
    alertSoundProfile = profile || "dispatch_chime";
    try { localStorage.setItem("crowdms_sound_profile", alertSoundProfile); } catch (e) {}
    testAlertAudio();
}

function stopActiveAlarmSound() {
    for (const node of activeAlarmNodes) {
        try {
            if (typeof node.stop === "function") node.stop();
            if (typeof node.disconnect === "function") node.disconnect();
        } catch (e) {}
    }
    activeAlarmNodes = [];
}

function _playToneBurst(ctx, { type = "sine", freqStart, freqEnd = null, startOffset = 0, duration = 0.16, peakGain = 0.3, filterHz = 0 }) {
    const now = ctx.currentTime;
    const t0 = now + startOffset;
    const t1 = t0 + duration;
    const osc = ctx.createOscillator();
    const gain = ctx.createGain();
    osc.type = type;
    osc.frequency.setValueAtTime(freqStart, t0);
    if (freqEnd !== null) {
        osc.frequency.exponentialRampToValueAtTime(Math.max(40, freqEnd), t1);
    }
    const gLevel = Math.max(0.01, audioVolume * peakGain);
    gain.gain.setValueAtTime(0.0001, t0);
    gain.gain.linearRampToValueAtTime(gLevel, t0 + Math.min(0.018, duration * 0.2));
    gain.gain.exponentialRampToValueAtTime(0.0008, t1);

    if (filterHz > 0) {
        const filt = ctx.createBiquadFilter();
        filt.type = "lowpass";
        filt.frequency.setValueAtTime(filterHz, t0);
        osc.connect(filt);
        filt.connect(gain);
        activeAlarmNodes.push(filt);
    } else {
        osc.connect(gain);
    }
    gain.connect(ctx.destination);
    activeAlarmNodes.push(osc, gain);
    osc.start(t0);
    osc.stop(t1 + 0.01);
}

function _renderProfileSound(isCritical = false) {
    if (isSoundMuted || audioVolume <= 0) return;
    try {
        const ctx = getAudioContext();
        if (!ctx) return;
        stopActiveAlarmSound();
        const p = alertSoundProfile || "dispatch_chime";

        if (p === "security_klaxon") {
            const steps = isCritical ? [660, 520, 660, 520, 660] : [640, 500];
            steps.forEach((f, idx) => {
                _playToneBurst(ctx, { type: "sawtooth", freqStart: f, startOffset: idx * 0.21, duration: 0.19, peakGain: 0.24, filterHz: 1800 });
            });
        } else if (p === "sonar_ping") {
            const offsets = isCritical ? [0, 0.34, 0.68] : [0, 0.36];
            offsets.forEach((off) => {
                _playToneBurst(ctx, { type: "sine", freqStart: 1046.5, freqEnd: 987.8, startOffset: off, duration: 0.30, peakGain: 0.36 });
                _playToneBurst(ctx, { type: "triangle", freqStart: 2093.0, startOffset: off, duration: 0.22, peakGain: 0.10 });
            });
        } else if (p === "digital_buzzer") {
            const count = isCritical ? 6 : 3;
            for (let i = 0; i < count; i++) {
                _playToneBurst(ctx, { type: "square", freqStart: i % 2 === 0 ? 1320 : 1100, startOffset: i * 0.12, duration: 0.085, peakGain: 0.18, filterHz: 2600 });
            }
        } else if (p === "bell_gong") {
            const hits = isCritical ? [0, 0.38, 0.76] : [0, 0.38];
            hits.forEach((off) => {
                _playToneBurst(ctx, { type: "sine", freqStart: 740, startOffset: off, duration: 0.42, peakGain: 0.34 });
                _playToneBurst(ctx, { type: "sine", freqStart: 1480, startOffset: off, duration: 0.35, peakGain: 0.16 });
                _playToneBurst(ctx, { type: "triangle", freqStart: 2220, startOffset: off, duration: 0.24, peakGain: 0.08 });
            });
        } else {
            // Default: "dispatch_chime" — clean 3-tone security dispatch chime
            const notes = isCritical ? [587.33, 880.0, 1174.66, 880.0, 1174.66] : [587.33, 880.0, 1174.66];
            notes.forEach((f, idx) => {
                _playToneBurst(ctx, { type: "triangle", freqStart: f, startOffset: idx * 0.13, duration: 0.16, peakGain: 0.32 });
                _playToneBurst(ctx, { type: "sine", freqStart: f * 2, startOffset: idx * 0.13, duration: 0.12, peakGain: 0.10 });
            });
        }
    } catch (e) {}
}

function playWarningBeep() {
    _renderProfileSound(false);
}

function playCriticalAlarm(durationSec = 1.4) {
    _renderProfileSound(true);
}

function testAlertAudio() {
    if (isSoundMuted) toggleSoundEngine();
    getAudioContext();
    playCriticalAlarm();
}

function stopAlertRepeatingTimer() {
    alertTimerActive = false;
    alertPausedByAcknowledge = false;
    alertCountdownSec = 30;
    if (alertTimerInterval) { clearInterval(alertTimerInterval); alertTimerInterval = null; }
    stopActiveAlarmSound();
}

function updateCountdownBadges() {
    const cdEl = document.getElementById("surgeBannerCountdown");
    const vidCdEl = document.getElementById("videoAlertCountdownText");
    if (alertTimerActive) {
        const text = alertPausedByAcknowledge ? `✓ Acknowledged (Next check: ${alertCountdownSec}s)` : `⏱ Next alert in: ${alertCountdownSec}s`;
        if (cdEl) cdEl.textContent = text;
        if (vidCdEl) vidCdEl.textContent = text;
    } else {
        if (cdEl) cdEl.textContent = "Standby";
        if (vidCdEl) vidCdEl.textContent = "Timer: Standby";
    }
}

async function notifyBackendAlertCycle(headcount, locName, source) {
    try {
        await fetch("/api/alerts/notify", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                headcount: headcount,
                location_id: activeLocationId,
                location_name: locName,
                source: source
            })
        });
        loadAlerts();
        loadEmailHistory();
        fetchAlertsSummary();
    } catch (e) {}
}

function tickAlertCountdown() {
    if (!alertTimerActive) { clearInterval(alertTimerInterval); alertTimerInterval = null; return; }
    alertCountdownSec -= 1;
    if (alertCountdownSec <= 0) {
        alertCountdownSec = 30;
        lastAlertDateTimeStr = new Date().toLocaleString();
        if (!alertPausedByAcknowledge) {
            surgeBannerDismissed = false;
            const lvl = lastAlertActiveLevel || "High";
            triggerAutomaticCrowdAlertSound(lvl, true);
            updateSurgeBanner(lvl, lastAlertActiveCount, lastAlertActiveLocation);
            notifyBackendAlertCycle(lastAlertActiveCount, lastAlertActiveLocation, lastAlertActiveSource || "30S_REPEAT_ALERT");
        }
    }
    updateCountdownBadges();
}

function evaluateCrowdAlert(count, locName, source = "LIVE_MONITORING", alreadyLoggedInitial = false) {
    const numCount = parseInt(count) || 0;
    const venue = locName || selectedGeoLocation.name || "Monitored Site";
    const bar = document.getElementById("videoFrameAlertBar");
    const barText = document.getElementById("videoFrameAlertStatusText");

    if (numCount < crowdAlertThreshold) {
        const wasActive = alertTimerActive;
        stopAlertRepeatingTimer();
        surgeBannerDismissed = false;
        const sb = document.getElementById("activeSurgeAlertBanner");
        if (sb) sb.style.display = "none";
        if (bar && barText) {
            bar.style.background = "#ecfdf5"; bar.style.borderColor = "#a7f3d0"; bar.style.color = "#065f46";
            barText.textContent = `NORMAL — ${numCount} visible heads (threshold: ${crowdAlertThreshold})`;
        }
        updateCountdownBadges();
        if (wasActive) {
            fetch("/api/alerts/reset-cooldown", {
                method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ location_id: activeLocationId })
            }).catch(() => {});
        }
        return;
    }

    const isCrit = numCount >= crowdCriticalThreshold;
    const level = isCrit ? "Critical" : "High";
    lastAlertActiveCount = numCount;
    lastAlertActiveLocation = venue;
    lastAlertActiveLevel = level;
    lastAlertActiveSource = source;

    if (!alertTimerActive) {
        alertTimerActive = true;
        alertPausedByAcknowledge = false;
        surgeBannerDismissed = false;
        alertCountdownSec = 30;
        lastAlertDateTimeStr = new Date().toLocaleString();
        triggerAutomaticCrowdAlertSound(level, true);
        updateSurgeBanner(level, numCount, venue);
        if (!alreadyLoggedInitial) notifyBackendAlertCycle(numCount, venue, source);
        if (alertTimerInterval) clearInterval(alertTimerInterval);
        alertTimerInterval = setInterval(tickAlertCountdown, 1000);
    } else if (!surgeBannerDismissed) {
        updateSurgeBanner(level, numCount, venue);
    }

    if (bar && barText) {
        bar.style.background = "#fef2f2"; bar.style.borderColor = "#fecaca"; bar.style.color = "#991b1b";
        barText.textContent = `🚨 ${isCrit ? 'CRITICAL CROWD ALERT' : 'CROWD ALERT'} — ${numCount} heads at ${venue} (${lastAlertDateTimeStr})`;
    }
    updateCountdownBadges();
}

function triggerAutomaticCrowdAlertSound(level, force = false) {
    const l = (level || "").toLowerCase();
    if (l !== "high" && l !== "critical") return;
    const now = Date.now();
    if (force || (lastAlertLevelPlayed === "high" && l === "critical") || (now - lastAlertSoundTime >= ALERT_SOUND_COOLDOWN_MS)) {
        lastAlertSoundTime = now;
        lastAlertLevelPlayed = l;
        if (l === "critical") playCriticalAlarm();
        else playWarningBeep();
    }
}

function updateSurgeBanner(level, count, locName) {
    const banner = document.getElementById("activeSurgeAlertBanner");
    if (!banner || surgeBannerDismissed) return;
    const isCrit = level === "Critical" || count >= crowdCriticalThreshold;
    banner.style.display = "block";
    banner.style.borderLeftColor = isCrit ? "#dc2626" : "#f97316";
    document.getElementById("surgeBannerBadge").className = `density-pill ${isCrit ? 'Critical' : 'High'}`;
    document.getElementById("surgeBannerBadge").textContent = isCrit ? "CRITICAL CROWD ALERT" : "CROWD ALERT";
    document.getElementById("surgeBannerTitle").textContent = `${isCrit ? 'CRITICAL CROWD ALERT' : 'CROWD ALERT'} (${count} Heads)`;
    document.getElementById("surgeBannerMessage").innerHTML = `<strong>${escapeHtml(locName)}</strong> — Detected Heads: <b>${count}</b> | Time: <b>${escapeHtml(lastAlertDateTimeStr || new Date().toLocaleString())}</b>`;
    document.getElementById("surgeBannerDirectives").innerHTML = `<strong>Recommended Action:</strong> Notify onsite security, monitor entrances, and keep emergency exits clear.`;
    syncEmergencyLocationLinks();
    updateCountdownBadges();
}

function dismissSurgeBanner() {
    const b = document.getElementById("activeSurgeAlertBanner");
    if (b) b.style.display = "none";
    surgeBannerDismissed = true;
}

function acknowledgeActiveAlert() {
    stopActiveAlarmSound();
    alertPausedByAcknowledge = true;
    dismissSurgeBanner();
    updateCountdownBadges();
}

async function fetchAlertsSummary() {
    try {
        const res = await fetch("/api/alerts/summary");
        const data = await res.json();
        const badge = document.getElementById("sidebarAlertBadge");
        if (badge) {
            badge.style.display = data.unacknowledged > 0 ? "inline-block" : "none";
            badge.textContent = data.unacknowledged;
        }
    } catch (e) {}
}

async function loadAlerts() {
    try {
        const res = await fetch("/api/alerts");
        allAlerts = await res.json();
        filterAlertsUI();
        renderReportsTable();

        const dashAlerts = document.getElementById("dashAlertsHistoryTable");
        if (dashAlerts) {
            if (!allAlerts.length) {
                dashAlerts.innerHTML = '<tr><td colspan="6" style="text-align:center; color:#64748b;">No active alerts.</td></tr>';
            } else {
                dashAlerts.innerHTML = allAlerts.slice(0, 8).map(a => `
                    <tr>
                        <td><span class="density-pill ${a.density_level}">${a.density_level}</span></td>
                        <td><strong>${escapeHtml(a.location_name || a.source)}</strong></td>
                        <td><b>${a.headcount}</b></td>
                        <td style="font-family:var(--font-mono); font-size:0.74rem;">${(a.created_at || '').split(' ')[1] || a.created_at}</td>
                        <td>${a.is_resolved ? '<span style="color:#047857;">Resolved</span>' : '<span style="color:#dc2626; font-weight:700;">Active</span>'}</td>
                        <td>${!a.is_resolved ? `<button class="btn-ui btn-sm-ui" onclick="resolveAlert(${a.id})">Resolve</button>` : 'Done'}</td>
                    </tr>
                `).join("");
            }
        }
    } catch (e) {}
}

function setAlertFilterTab(tab) {
    currentAlertFilterTab = tab;
    const map = { ALL: "tabAlertsAll", ACTIVE: "tabAlertsActive", CRITICAL: "tabAlertsCrit", RESOLVED: "tabAlertsResolved" };
    Object.keys(map).forEach(k => document.getElementById(map[k])?.classList.toggle("active", k === tab));
    filterAlertsUI();
}

function filterAlertsUI() {
    const container = document.getElementById("alertsContainer");
    if (!container) return;
    const q = (document.getElementById("alertFilterSearch")?.value || "").toLowerCase().trim();
    const list = allAlerts.filter(a => {
        if (currentAlertFilterTab === "ACTIVE" && a.is_resolved) return false;
        if (currentAlertFilterTab === "CRITICAL" && a.density_level !== "Critical") return false;
        if (currentAlertFilterTab === "RESOLVED" && !a.is_resolved) return false;
        if (q) return (a.location_name || "").toLowerCase().includes(q) || (a.message || "").toLowerCase().includes(q);
        return true;
    });
    if (!list.length) { container.innerHTML = '<div style="text-align:center; color:#64748b; padding:18px;">No alerts match filter.</div>'; return; }
    container.innerHTML = list.map(a => `
        <div class="alert-card-item ${a.density_level}">
            <div style="flex:1;">
                <div style="display:flex; gap:8px; align-items:center; flex-wrap:wrap;">
                    <span class="density-pill ${a.density_level}">${a.density_level}</span>
                    <strong>${escapeHtml(a.location_name || a.source)}</strong>
                    <span style="font-family:var(--font-mono); font-size:0.78rem;">(${a.headcount} heads)</span>
                </div>
                <div style="font-size:0.84rem; margin-top:4px;">${escapeHtml(a.message)}</div>
                <div style="font-size:0.74rem; color:#64748b; margin-top:4px;">
                    Time: ${a.created_at} | Email: <strong>${escapeHtml(a.email_status || 'NOT_SENT')}</strong>
                    ${a.email_error ? ' (' + escapeHtml(a.email_error) + ')' : ''}
                </div>
            </div>
            <div style="display:flex; gap:6px; align-items:center;">
                ${!a.is_resolved ? `
                    ${!a.is_acknowledged ? `<button class="btn-ui btn-sm-ui btn-primary" onclick="acknowledgeAlert(${a.id})">Acknowledge</button>` : ''}
                    <button class="btn-ui btn-sm-ui btn-danger-ui" onclick="resolveAlert(${a.id})">Resolve</button>
                ` : '<span class="density-pill Low">Resolved</span>'}
            </div>
        </div>
    `).join("");
}

async function acknowledgeAlert(id) { await fetch(`/api/alerts/${id}/acknowledge`, { method: "POST" }); loadAlerts(); fetchAlertsSummary(); }
async function resolveAlert(id) { await fetch(`/api/alerts/${id}/resolve`, { method: "POST" }); loadAlerts(); fetchAlertsSummary(); refreshDashboard(); }
async function resolveAllAlerts() { await fetch("/api/alerts/resolve-all", { method: "POST" }); loadAlerts(); fetchAlertsSummary(); refreshDashboard(); }

// ==========================================
// 7. SIMPLIFIED EMAIL SETTINGS & DELIVERY HISTORY
// ==========================================

function _applyEmailConnBadge(statusCode, labelText) {
    const badge = document.getElementById("emailConnectionBadge");
    if (!badge) return;
    const isOk = statusCode === "CONNECTED";
    const isFail = statusCode === "FAILED";
    badge.className = `density-pill ${isOk ? 'CONNECTED' : (isFail ? 'FAILED' : 'NOT_TESTED')}`;
    badge.textContent = labelText || (isOk ? "Email Connected" : (isFail ? "Email Connection Failed" : "Not Configured"));
}

async function saveEmailSettingsForm(e) {
    e.preventDefault();
    const emailVal = document.getElementById("emailAddressInput")?.value.trim() || "";
    const passVal = document.getElementById("emailPasswordInput")?.value.trim() || "";
    const fb = document.getElementById("testEmailFeedback");
    const btn = document.getElementById("btnSaveEmailSettings");
    if (btn) btn.disabled = true;
    if (fb) { fb.style.color = "#1e3a8a"; fb.textContent = "Encrypting credentials & verifying email connection..."; }

    try {
        const res = await fetch("/api/settings/email", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ email: emailVal, password: passVal })
        });
        const data = await res.json();
        const passEl = document.getElementById("emailPasswordInput");
        if (passEl) passEl.value = "";
        await loadSettings();

        if (data.connected) {
            _applyEmailConnBadge("CONNECTED", "Email Connected");
            if (fb) { fb.style.color = "#047857"; fb.textContent = "✓ Email Connected — credentials encrypted on backend."; }
        } else {
            _applyEmailConnBadge("FAILED", "Email Connection Failed");
            if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ Email Connection Failed: " + (data.error || data.message || "Verify Email Address and Gmail App Password."); }
        }
    } catch (err) {
        _applyEmailConnBadge("FAILED", "Email Connection Failed");
        if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ Email Connection Failed: " + err.message; }
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function sendTestEmail() {
    const fb = document.getElementById("testEmailFeedback");
    const btn = document.getElementById("btnTestEmail");
    const recipient = document.getElementById("emailAddressInput")?.value.trim() || "";
    if (btn) btn.disabled = true;
    if (fb) { fb.style.color = "#1e3a8a"; fb.textContent = "Sending test alert email..."; }

    try {
        const res = await fetch("/api/alerts/test-email", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ recipient })
        });
        const data = await res.json();
        if (data.status === "success" || data.success) {
            _applyEmailConnBadge("CONNECTED", "Email Connected");
            if (fb) { fb.style.color = "#047857"; fb.textContent = "✓ " + (data.message || "Email Connected — test alert sent."); }
        } else {
            _applyEmailConnBadge("FAILED", "Email Connection Failed");
            if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ Email Connection Failed: " + (data.error || "Unknown mail server error"); }
        }
        loadEmailHistory();
    } catch (err) {
        _applyEmailConnBadge("FAILED", "Email Connection Failed");
        if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ Email Connection Failed: " + err.message; }
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function loadEmailHistory() {
    try {
        const res = await fetch("/api/email/history");
        const rows = await res.json();
        const html = !rows.length
            ? '<tr><td colspan="7" style="text-align:center; color:#64748b; padding:18px;">No email attempts recorded yet.</td></tr>'
            : rows.map(r => `
                <tr>
                    <td style="font-family:var(--font-mono); font-size:0.74rem;">${r.created_at}</td>
                    <td>${r.is_test ? '<span class="density-pill Moderate">TEST</span>' : '<span class="density-pill High">ALERT</span>'}</td>
                    <td>${escapeHtml(r.location_name || '--')}</td>
                    <td><strong>${escapeHtml(r.severity || '--')}</strong> (${r.headcount || 0})</td>
                    <td style="font-size:0.78rem;">${escapeHtml(r.recipients || '--')}</td>
                    <td><span class="density-pill ${r.status === 'SENT' ? 'SENT' : 'FAILED'}">${escapeHtml(r.status)}</span></td>
                    <td style="font-size:0.76rem; color:#b91c1c;">${escapeHtml(r.error_message || 'Delivered')}</td>
                </tr>
            `).join("");
        const t1 = document.getElementById("emailHistoryTableBody");
        const t2 = document.getElementById("reportsEmailHistoryTable");
        if (t1) t1.innerHTML = html;
        if (t2) t2.innerHTML = html;
    } catch (e) {}
}

function _applyPushBadge(statusCode, labelText) {
    const b = document.getElementById("pushStatusBadge");
    if (!b) return;
    const ok = statusCode === "CONNECTED";
    const fail = statusCode === "FAILED";
    b.className = `density-pill ${ok ? 'CONNECTED' : (fail ? 'FAILED' : 'NOT_TESTED')}`;
    b.textContent = labelText || (ok ? "Push Connected" : (fail ? "Push Failed" : "Not Configured"));
}

async function savePushSettingsForm(e) {
    e.preventDefault();
    const topic = document.getElementById("ntfyTopicInput")?.value.trim() || "";
    const fb = document.getElementById("pushFeedback");
    const btn = document.getElementById("btnSavePushSettings");
    if (btn) btn.disabled = true;
    if (fb) { fb.style.color = "#1e3a8a"; fb.textContent = "Connecting phone channel..."; }
    try {
        const res = await fetch("/api/settings/push", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ topic })
        });
        const data = await res.json();
        await loadSettings();
        if (data.success) {
            _applyPushBadge("CONNECTED", "Push Connected");
            if (fb) { fb.style.color = "#047857"; fb.textContent = "✓ " + data.message; }
        } else {
            _applyPushBadge("FAILED", "Push Failed");
            if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ " + (data.error || "Push Failed"); }
        }
    } catch (err) {
        _applyPushBadge("FAILED", "Push Failed");
        if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ " + err.message; }
    } finally {
        if (btn) btn.disabled = false;
    }
}

async function sendTestPush() {
    const topic = document.getElementById("ntfyTopicInput")?.value.trim() || "";
    const fb = document.getElementById("pushFeedback");
    const btn = document.getElementById("btnTestPush");
    if (btn) btn.disabled = true;
    if (fb) { fb.style.color = "#1e3a8a"; fb.textContent = "Pushing alert to phone channel..."; }
    try {
        const res = await fetch("/api/alerts/test-push", {
            method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ topic })
        });
        const data = await res.json();
        if (data.success) {
            _applyPushBadge("CONNECTED", "Push Connected");
            if (fb) { fb.style.color = "#047857"; fb.textContent = "✓ " + data.message; }
        } else {
            _applyPushBadge("FAILED", "Push Failed");
            if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ " + (data.error || "Push Failed"); }
        }
    } catch (err) {
        _applyPushBadge("FAILED", "Push Failed");
        if (fb) { fb.style.color = "#dc2626"; fb.textContent = "✕ " + err.message; }
    } finally {
        if (btn) btn.disabled = false;
    }
}

// ==========================================
// 8. REPORTS & HISTORY TABLES
// ==========================================

function renderReportsTable() {
    const tbody = document.getElementById("reportsTableBody");
    if (!tbody) return;
    const q = (document.getElementById("reportSearchInput")?.value || "").toLowerCase().trim();
    const sev = document.getElementById("reportSeverityFilter")?.value || "ALL";
    const st = document.getElementById("reportStatusFilter")?.value || "ALL";
    const filtered = allAlerts.filter(a => {
        if (sev !== "ALL" && a.density_level !== sev) return false;
        if (st === "ACTIVE" && a.is_resolved) return false;
        if (st === "RESOLVED" && !a.is_resolved) return false;
        if (q) return (a.location_name || "").toLowerCase().includes(q);
        return true;
    });
    if (!filtered.length) {
        tbody.innerHTML = '<tr><td colspan="9" style="text-align:center; color:#64748b; padding:18px;">No matching alert records.</td></tr>';
        return;
    }
    tbody.innerHTML = filtered.map(a => `
        <tr>
            <td style="font-family:var(--font-mono); font-weight:700;">#${a.id}</td>
            <td style="font-family:var(--font-mono); font-size:0.76rem;">${a.created_at}</td>
            <td><strong>${escapeHtml(a.location_name || a.source)}</strong></td>
            <td><b>${a.headcount}</b></td>
            <td><span class="density-pill ${a.density_level}">${a.density_level}</span></td>
            <td>${a.density_per_sqm ?? '--'} p/m²</td>
            <td>${escapeHtml(a.email_status || 'NOT_SENT')}</td>
            <td>${a.is_resolved ? 'Resolved' : 'Active'}</td>
            <td>${!a.is_resolved ? `<button class="btn-ui btn-sm-ui" onclick="resolveAlert(${a.id})">Resolve</button>` : 'Archived'}</td>
        </tr>
    `).join("");
}

function filterReportTable() { renderReportsTable(); }

async function loadTelemetryHistory() {
    try {
        const res = await fetch("/api/history/telemetry");
        const rows = await res.json();
        const tbody = document.getElementById("telemetryHistoryTableBody");
        if (!tbody) return;
        tbody.innerHTML = !rows.length
            ? '<tr><td colspan="7" style="text-align:center; color:#64748b;">No telemetry logs yet.</td></tr>'
            : rows.map(r => `
                <tr>
                    <td style="font-family:var(--font-mono);">#${r.id}</td>
                    <td style="font-family:var(--font-mono); font-size:0.74rem;">${r.timestamp}</td>
                    <td><code>${escapeHtml(r.source_type)}</code></td>
                    <td>${escapeHtml(r.location_name || 'Global')}</td>
                    <td><b>${r.headcount}</b></td>
                    <td><span class="density-pill ${r.density_level}">${r.density_level}</span></td>
                    <td style="font-size:0.76rem; color:#64748b;">${escapeHtml(r.details || '')}</td>
                </tr>
            `).join("");
    } catch (e) {}
}

async function loadSessionsHistory() {
    try {
        const res = await fetch("/api/history/sessions");
        const rows = await res.json();
        const tbody = document.getElementById("sessionsHistoryTableBody");
        if (!tbody) return;
        tbody.innerHTML = !rows.length
            ? '<tr><td colspan="8" style="text-align:center; color:#64748b;">No camera sessions logged.</td></tr>'
            : rows.map(s => `
                <tr>
                    <td style="font-family:var(--font-mono);">#${s.id}</td>
                    <td><strong>${escapeHtml(s.session_name)}</strong></td>
                    <td>${escapeHtml(s.location_name || 'Global')}</td>
                    <td><span class="density-pill ${s.status === 'RUNNING' ? 'CONNECTED' : 'Low'}">${s.status}</span></td>
                    <td style="font-size:0.74rem;">${s.started_at}</td>
                    <td style="font-size:0.74rem;">${s.ended_at || 'Active'}</td>
                    <td><b>${s.peak_count || 0}</b></td>
                    <td>${escapeHtml(s.latest_density_level || 'Low')}</td>
                </tr>
            `).join("");
    } catch (e) {}
}

async function loadRecentImageHistory() {
    try {
        const res = await fetch("/api/image/history");
        const list = await res.json();
        allImageRecords = list || [];

        const dashTable = document.getElementById("dashMonitoringHistoryTable");
        if (dashTable) {
            dashTable.innerHTML = !list.length
                ? '<tr><td colspan="6" style="text-align:center; color:#64748b;">No records yet.</td></tr>'
                : list.slice(0, 8).map(item => `
                    <tr>
                        <td><img src="${item.processed_path}" style="width:46px; height:32px; object-fit:cover; border-radius:4px;" alt="" /></td>
                        <td><strong>${escapeHtml(item.location_name || 'Site')}</strong></td>
                        <td><b>${item.estimated_count}</b></td>
                        <td><span class="density-pill ${item.estimated_count >= crowdAlertThreshold ? 'Critical' : 'Low'}">${item.estimated_count >= crowdAlertThreshold ? 'ALERT' : 'NORMAL'}</span></td>
                        <td style="font-family:var(--font-mono); font-size:0.72rem;">${(item.created_at || '').split(' ')[1] || item.created_at}</td>
                        <td><a href="${item.side_by_side_path || item.processed_path}" target="_blank" class="btn-ui btn-sm-ui">View</a></td>
                    </tr>
                `).join("");
        }

        const tbody = document.getElementById("imageHistoryTable");
        if (tbody) {
            tbody.innerHTML = !list.length
                ? '<tr><td colspan="7" style="text-align:center; color:#64748b;">No image history.</td></tr>'
                : list.map(i => `
                    <tr>
                        <td><img src="${i.processed_path}" style="width:52px; height:36px; object-fit:cover; border-radius:4px;" /></td>
                        <td><strong>${escapeHtml(i.file_name)}</strong></td>
                        <td>${escapeHtml(i.location_name || 'Global')}</td>
                        <td><b>${i.estimated_count}</b></td>
                        <td><span class="density-pill ${i.density_level}">${i.density_level}</span></td>
                        <td style="font-family:var(--font-mono); font-size:0.74rem;">${i.created_at}</td>
                        <td><a href="${i.side_by_side_path || i.processed_path}" target="_blank" class="btn-ui btn-sm-ui">Inspect</a></td>
                    </tr>
                `).join("");
        }
    } catch (e) {}
}

async function loadRecentVideoHistory() {
    try {
        const res = await fetch("/api/video/history");
        const list = await res.json();
        const tbody = document.getElementById("videoHistoryTable");
        if (!tbody) return;
        tbody.innerHTML = !list.length
            ? '<tr><td colspan="10" style="text-align:center; color:#64748b;">No video records yet.</td></tr>'
            : list.map(v => `
                <tr>
                    <td><img src="${v.peak_processed_path || ''}" style="width:52px; height:36px; object-fit:cover; border-radius:4px;" /></td>
                    <td><strong>${escapeHtml(v.file_name)}</strong></td>
                    <td>${escapeHtml(v.location_name || 'Global')}</td>
                    <td>${v.duration_seconds != null ? Number(v.duration_seconds).toFixed(1) + 's' : '--'}</td>
                    <td>${v.sampled_frames ?? '--'}</td>
                    <td><b style="color:#dc2626;">${v.peak_count ?? 0}</b></td>
                    <td>${v.average_count ?? '--'}</td>
                    <td><span class="density-pill ${v.peak_density_level || 'Low'}">${v.peak_density_level || 'Low'}</span></td>
                    <td style="font-family:var(--font-mono); font-size:0.74rem;">${v.created_at}</td>
                    <td><a href="${v.peak_processed_path || '#'}" target="_blank" class="btn-ui btn-sm-ui">Inspect</a></td>
                </tr>
            `).join("");
    } catch (e) {}
}

// ==========================================
// 9. SYSTEM SETTINGS, HARDWARE & EMERGENCY
// ==========================================

async function loadSettings() {
    try {
        const res = await fetch("/api/settings");
        const data = await res.json();
        systemSettings = data;
        currentThresholds = data.thresholds || currentThresholds;
        crowdAlertThreshold = parseInt(currentThresholds.alert_threshold || 3);
        crowdCriticalThreshold = parseInt(currentThresholds.critical_threshold || 6);

        const setElVal = (id, v) => { const el = document.getElementById(id); if (el && v !== undefined && v !== null) el.value = v; };
        setElVal("settingAlertThreshold", crowdAlertThreshold);
        setElVal("settingCriticalThreshold", crowdCriticalThreshold);
        setElVal("alertPageThreshInput", crowdAlertThreshold);
        setElVal("alertPageCritInput", crowdCriticalThreshold);

        if (data.performance) {
            setElVal("perfFrameSkipSelect", data.performance.frame_skip);
            setElVal("perfMaxWidthSelect", data.performance.max_width);
            setElVal("perfSensitivitySelect", data.performance.sensitivity);
        }

        if (data.email) {
            setElVal("emailAddressInput", data.email.address || "");
            const passInput = document.getElementById("emailPasswordInput");
            if (passInput) {
                passInput.placeholder = data.email.has_password
                    ? "•••••••• (saved encrypted — enter new password to change)"
                    : "Enter Gmail App Password (stored encrypted on backend)";
            }
            _applyEmailConnBadge(data.email.connection_status || "NOT_TESTED", data.email.connection_label || "Not Configured");
        }

        if (data.push) {
            setElVal("ntfyTopicInput", data.push.topic || "");
            _applyPushBadge(data.push.status || "NOT_CONFIGURED", data.push.status_label || "Not Configured");
        }

        if (data.hardware) {
            setElVal("buzzerModeSelect", data.hardware.buzzer_mode || "none");
            setElVal("buzzerSerialPortInput", data.hardware.buzzer_serial_port || "");
            setElVal("buzzerBaudInput", data.hardware.buzzer_baud_rate || 9600);
            setElVal("buzzerHttpUrlInput", data.hardware.buzzer_http_url || "");
            const spk = document.getElementById("chkServerSpeaker");
            if (spk) spk.checked = !!data.hardware.server_speaker_enabled;
            onBuzzerModeChange();
        }
    } catch (e) {}
}

async function saveThresholdSettingsQuick() {
    const a = parseInt(document.getElementById("alertPageThreshInput")?.value || 3);
    const c = parseInt(document.getElementById("alertPageCritInput")?.value || 6);
    await fetch("/api/settings", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ alert_threshold: a, critical_threshold: Math.max(a + 1, c) })
    });
    await loadSettings();
    alert(`Thresholds saved: Alert >= ${crowdAlertThreshold}, Critical >= ${crowdCriticalThreshold}`);
}

async function savePerformanceAndThresholds() {
    const a = parseInt(document.getElementById("settingAlertThreshold")?.value || 3);
    const c = parseInt(document.getElementById("settingCriticalThreshold")?.value || 6);
    await fetch("/api/settings", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ alert_threshold: a, critical_threshold: Math.max(a + 1, c) })
    });
    await fetch("/api/settings/performance", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            frame_skip: parseInt(document.getElementById("perfFrameSkipSelect").value),
            max_width: parseInt(document.getElementById("perfMaxWidthSelect").value),
            sensitivity: document.getElementById("perfSensitivitySelect").value
        })
    });
    await loadSettings();
    const fb = document.getElementById("perfSaveFeedback");
    if (fb) fb.textContent = "✓ Thresholds & performance settings updated.";
}

function onBuzzerModeChange() {
    const mode = document.getElementById("buzzerModeSelect")?.value || "none";
    const sRow = document.getElementById("buzzerSerialRow");
    const hRow = document.getElementById("buzzerHttpRow");
    if (sRow) sRow.style.display = mode === "serial_com" ? "grid" : "none";
    if (hRow) hRow.style.display = mode === "http_webhook" ? "block" : "none";
}

async function saveHardwareBuzzerConfig() {
    const res = await fetch("/api/hardware/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            buzzer_mode: document.getElementById("buzzerModeSelect").value,
            buzzer_serial_port: document.getElementById("buzzerSerialPortInput").value.trim(),
            buzzer_baud_rate: parseInt(document.getElementById("buzzerBaudInput").value) || 9600,
            buzzer_http_url: document.getElementById("buzzerHttpUrlInput").value.trim(),
            server_speaker_enabled: document.getElementById("chkServerSpeaker").checked
        })
    });
    const d = await res.json();
    const fb = document.getElementById("buzzerStatusFeedback");
    if (fb) fb.textContent = `Saved (${d.buzzer?.status || 'Updated'})`;
}

async function testPhysicalBuzzer() {
    await saveHardwareBuzzerConfig();
    const res = await fetch("/api/hardware/test-buzzer", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ severity: "High" })
    });
    const d = await res.json();
    const fb = document.getElementById("buzzerStatusFeedback");
    if (fb) {
        fb.style.color = d.triggered ? "#047857" : "#b91c1c";
        fb.textContent = `Buzzer: ${d.status}${d.error ? ' — ' + d.error : ''} | OS Speaker: ${d.server_speaker}`;
    }
}

async function refreshSystemDiagnostics() {
    const grid = document.getElementById("sysDiagnosticsGrid");
    const portsTxt = document.getElementById("detectedComPortsText");
    if (!grid) return;
    try {
        const res = await fetch("/api/hardware/status?scan=0");
        const data = await res.json();
        const env = getBrowserEnvInfo();
        const model = data.model || {};
        const net = data.network || {};
        const adapters = (net.adapters || []).map(a => `<div>• <strong>${escapeHtml(a.type)}</strong> (${escapeHtml(a.name)}): <span class="density-pill ${a.connected ? 'CONNECTED' : 'DISCONNECTED'}">${escapeHtml(a.status)}</span> ${a.ipv4 ? '<code>' + escapeHtml(a.ipv4) + '</code>' : ''}</div>`).join("");
        const ports = (data.serial_ports || []).map(p => p.port).join(", ") || "None detected";
        if (portsTxt) portsTxt.textContent = ports;

        const modelOk = !!(model.phd_head_loaded || model.yolo_head_loaded || model.yunet_loaded);
        grid.innerHTML = `
            <div style="margin-bottom:8px;"><strong>Trained Model:</strong> <span class="density-pill ${modelOk ? 'CONNECTED' : 'FAILED'}">${escapeHtml(model.primary_model || 'Unknown')}</span> (${model.weights_size_kb || 0} KB)</div>
            <div style="margin-bottom:8px;"><strong>Acceleration Runtime:</strong> <span class="density-pill CONNECTED">${escapeHtml(model.accelerator || 'CPU')}</span> (PHD: <code>${escapeHtml(model.phd_provider || 'N/A')}</code> | YOLO: <code>${escapeHtml(model.yolo_provider || 'N/A')}</code>)</div>
            <div style="margin-bottom:8px;"><strong>Client Device:</strong> ${escapeHtml(env.formFactor)} | ${escapeHtml(env.browserName)} on ${escapeHtml(env.osName)} (${escapeHtml(env.viewport)}) | WebRTC Cam: <strong>${env.hasGetUserMedia && env.secureContext ? 'Supported' : 'Requires localhost/HTTPS'}</strong></div>
            <div style="margin-bottom:8px;"><strong>LAN / Mobile Access URL:</strong> ${net.lan_url ? '<code>' + escapeHtml(net.lan_url) + '</code>' : '<code>http://localhost:5000</code>'}</div>
            <div><strong>Network Adapters:</strong>${adapters}</div>
            <div style="margin-top:6px;"><strong>Serial COM Ports (Buzzer):</strong> <code>${escapeHtml(ports)}</code> | pyserial: <code>${data.has_pyserial ? 'Installed' : 'Not Installed'}</code> | Windows winsound: <code>${data.has_winsound ? 'Available' : 'N/A'}</code></div>
        `;
    } catch (e) {
        grid.textContent = "Unable to load diagnostics.";
    }
}

async function loadEmergencyContacts() {
    try {
        const res = await fetch("/api/emergency/contacts");
        const data = await res.json();
        emergencyPhone = data.emergency_phone || "112";
        const sec = data.security_phone || "+91 98765 43210";
        const sup = data.supervisor_phone || "+91 98765 43211";
        if (document.getElementById("txtEmergencyPhoneDisplay")) document.getElementById("txtEmergencyPhoneDisplay").textContent = emergencyPhone;
        if (document.getElementById("txtSecurityPhoneDisplay")) document.getElementById("txtSecurityPhoneDisplay").textContent = sec;
        if (document.getElementById("txtSupervisorPhoneDisplay")) document.getElementById("txtSupervisorPhoneDisplay").textContent = sup;
        if (document.getElementById("navEmergencyCallBtn")) document.getElementById("navEmergencyCallBtn").href = `tel:${emergencyPhone}`;
        if (document.getElementById("bannerEmergencyCallBtn")) document.getElementById("bannerEmergencyCallBtn").href = `tel:${emergencyPhone}`;
        if (document.getElementById("linkCallEmergency112")) document.getElementById("linkCallEmergency112").href = `tel:${emergencyPhone}`;
        if (document.getElementById("linkCallSecurity")) document.getElementById("linkCallSecurity").href = `tel:${sec.replace(/[^0-9+*#]/g, '')}`;
        if (document.getElementById("linkCallSupervisor")) document.getElementById("linkCallSupervisor").href = `tel:${sup.replace(/[^0-9+*#]/g, '')}`;
        if (document.getElementById("settingEmergencyPhone")) document.getElementById("settingEmergencyPhone").value = emergencyPhone;
        if (document.getElementById("settingSecurityPhone")) document.getElementById("settingSecurityPhone").value = sec;
        if (document.getElementById("settingSupervisorPhone")) document.getElementById("settingSupervisorPhone").value = sup;
        syncEmergencyLocationLinks();
    } catch (e) {}
}

async function saveEmergencyContactsOnly() {
    const res = await fetch("/api/emergency/contacts", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
            emergency_phone: document.getElementById("settingEmergencyPhone").value.trim() || "112",
            security_phone: document.getElementById("settingSecurityPhone").value.trim(),
            supervisor_phone: document.getElementById("settingSupervisorPhone").value.trim()
        })
    });
    if (res.ok) {
        await loadEmergencyContacts();
        const fb = document.getElementById("contactsSaveFeedback");
        if (fb) { fb.style.color = "#047857"; fb.textContent = "✓ Emergency contacts updated."; }
    }
}

function syncEmergencyLocationLinks() {
    const coords = `${Number(selectedGeoLocation.lat || 13.9326).toFixed(5)},${Number(selectedGeoLocation.lng || 75.5750).toFixed(5)}`;
    const setHref = (id, q) => { const el = document.getElementById(id); if (el) el.href = `https://www.google.com/maps/search/?api=1&query=${q}+near+${encodeURIComponent(coords)}`; };
    setHref("btnFindNearbyServices", "emergency+services");
    setHref("bannerNearbyServicesBtn", "hospital");
    setHref("linkNearbyHospitals", "hospital");
    setHref("linkNearbyPolice", "police+station");
    setHref("linkNearbyFire", "fire+station");
}

async function dispatchSecurityTeam() {
    await fetch("/api/emergency/dispatch", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ location_id: activeLocationId, target: "Onsite Security" })
    });
    alert("Security dispatch logged.");
}

// ==========================================
// 10. LOCATION DEMO / REAL AUTO-DETECT
// ==========================================

function setMonitoringMode(mode) {
    monitoringMode = mode === "real" ? "real" : "demo";
    document.getElementById("btnModeDemo")?.classList.toggle("active", monitoringMode === "demo");
    document.getElementById("btnModeReal")?.classList.toggle("active", monitoringMode === "real");
    const badge = document.getElementById("dashModeStatusBadge");
    const row = document.getElementById("dashDemoPresetsRow");
    if (row) row.style.display = monitoringMode === "demo" ? "flex" : "none";
    if (badge) {
        badge.textContent = monitoringMode === "demo" ? "SAMPLE IMAGE MODE (Not Live CCTV)" : "REAL MONITORING MODE";
        badge.style.background = monitoringMode === "demo" ? "#fef3c7" : "#dcfce7";
        badge.style.color = monitoringMode === "demo" ? "#92400e" : "#166534";
    }
    if (monitoringMode === "demo") {
        triggerAutoLocationDetection({ location_id: selectedGeoLocation.id, location_name: selectedGeoLocation.name, place_type: selectedGeoLocation.place_type, address: selectedGeoLocation.address, city: selectedGeoLocation.city });
    } else {
        updateDashLocationDisplay(allLocations.find(l => l.id === activeLocationId) || selectedGeoLocation);
    }
}

async function selectDemoPreset(locName, categoryKey) {
    monitoringMode = "demo";
    setMonitoringMode("demo");
    document.getElementById("dashSelectedLocName").textContent = locName;
    await triggerAutoLocationDetection({ location_id: activeLocationId, location_name: locName, place_type: categoryKey, category_override: categoryKey });
}

async function triggerAutoLocationDetection(opts) {
    if (monitoringMode !== "demo") return;
    try {
        const res = await fetch("/api/location/auto-detect", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ mode: "demo", ...opts })
        });
        const data = await res.json();
        if (!res.ok || data.sample_found === false) {
            document.getElementById("dashLocEmptyState").style.display = "block";
            document.getElementById("dashLocAnalysisContent").style.display = "none";
            return;
        }
        renderLocationDetectionResult(data, true);
        loadRecentImageHistory(); loadAlerts(); refreshDashboard(); fetchAlertsSummary();
    } catch (e) {}
}

function renderLocationDetectionResult(data, triggerAlerts = true) {
    const emptyEl = document.getElementById("dashLocEmptyState");
    const contentEl = document.getElementById("dashLocAnalysisContent");
    if (emptyEl) emptyEl.style.display = "none";
    if (contentEl) contentEl.style.display = "block";
    const origEl = document.getElementById("dashOriginalImgPreview");
    const procEl = document.getElementById("dashProcessedImgPreview");
    if (origEl) origEl.src = data.original_image_url || data.processed_image_url;
    if (procEl) procEl.src = data.processed_image_url;

    const isSample = !!data.is_sample;
    const overlayBadge = document.getElementById("dashOrigBadgeOverlay");
    if (overlayBadge) overlayBadge.textContent = isSample ? "SAMPLE IMAGE" : "REAL UPLOAD";

    const count = data.head_count ?? data.estimated_count ?? 0;
    const isCrit = count >= crowdCriticalThreshold;
    const isAlert = count >= crowdAlertThreshold;
    document.getElementById("dashHeadcountVal").textContent = count;
    document.getElementById("dashStatusTitle").textContent = isCrit ? "CRITICAL" : (isAlert ? "CROWD ALERT" : "NORMAL");
    document.getElementById("dashStatusTitle").style.color = isCrit ? "#dc2626" : (isAlert ? "#f97316" : "#10b981");
    document.getElementById("dashConfidenceVal").textContent = (data.confidence_score ?? 90) + "%";
    document.getElementById("dashAnalysisTime").textContent = (data.timestamp || "").split(" ")[1] || data.timestamp || "--:--:--";
    const badge = document.getElementById("dashSelectedLocBadge");
    if (badge) { badge.className = `density-pill ${isCrit ? 'Critical' : (isAlert ? 'High' : 'Low')}`; badge.textContent = isCrit ? "CRITICAL" : (isAlert ? "CROWD ALERT" : "NORMAL"); }

    if (triggerAlerts) evaluateCrowdAlert(count, data.location_name || selectedGeoLocation.name, isSample ? "DEMO_SAMPLE" : "DASH_UPLOAD", true);
}

function monitorSelectedLocationDash() {
    switchNav("liveMonitoringView");
    switchLiveSubTab("camera");
    startCameraMonitoring();
}

async function handleDashCrowdImageUpload(event) {
    const file = event.target.files?.[0];
    if (!file) return;
    getAudioContext();
    monitoringMode = "real";
    setMonitoringMode("real");
    const fd = new FormData();
    fd.append("image", file);
    if (activeLocationId) fd.append("location_id", activeLocationId);
    const res = await fetch("/api/image/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (res.ok) {
        data.is_sample = false;
        data.location_name = selectedGeoLocation.name || "Uploaded Location";
        renderLocationDetectionResult(data, true);
        loadRecentImageHistory(); loadAlerts(); refreshDashboard(); fetchAlertsSummary();
    } else {
        alert(data.error || "Image upload failed.");
    }
}

function escapeHtml(str) {
    if (!str) return "";
    return String(str).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;").replace(/'/g, "&#039;");
}

// ==========================================
// 11. OSIRIS GLOBAL CCTV LIVE MONITORING (INDEPENDENT OF GOOGLE MAPS & UPLOADED VIDEO)
// ==========================================
let osirisMap = null;
let osirisCanvasRenderer = null;
let osirisMapMarkers = [];
let osirisCamerasAll = [];
let osirisFilteredCameras = [];
let osirisSelectedCamera = null;
let osirisPollingInterval = null;
let osirisIsStreaming = false;
let osirisLoadedOnce = false;

function initOsirisMap() {
    if (typeof L === "undefined") return;
    const el = document.getElementById("osirisMap");
    if (!el || osirisMap) return;
    osirisCanvasRenderer = L.canvas({ padding: 0.5 });
    osirisMap = L.map("osirisMap", { preferCanvas: true }).setView([25.0, 20.0], 2);
    L.tileLayer(MAP_TILE_URLS.osm, { attribution: MAP_TILE_ATTRS.osm, maxZoom: 19 }).addTo(osirisMap);
}

async function loadOsirisCameras(forceRefresh = false) {
    initOsirisMap();
    const region = document.getElementById("osirisRegionSelect")?.value || "default";
    const customUrl = document.getElementById("osirisCustomUrlInput")?.value.trim() || "";
    const listEl = document.getElementById("osirisCameraList");
    const sourcesEl = document.getElementById("osirisSourcesBar");

    if (listEl) listEl.innerHTML = '<div style="text-align:center; padding:18px; color:#64748b; font-size:0.80rem;">Fetching OSIRIS public CCTV registry...</div>';
    if (sourcesEl) sourcesEl.innerHTML = '<span style="color:#64748b;">Querying live public CCTV sources...</span>';

    try {
        const qs = new URLSearchParams({ region, refresh: forceRefresh ? "1" : "0" });
        if (customUrl) qs.set("custom_url", customUrl);
        const res = await fetch(`/api/osiris/cameras?${qs.toString()}`);
        const data = await res.json();
        osirisLoadedOnce = true;

        osirisCamerasAll = Array.isArray(data.cameras) ? data.cameras : [];
        const totalEl = document.getElementById("osirisTotalCameras");
        const accEl = document.getElementById("osirisAccessibleCameras");
        if (totalEl) totalEl.textContent = data.total_cameras ?? osirisCamerasAll.length;
        if (accEl) accEl.textContent = data.accessible_cameras ?? osirisCamerasAll.filter(c => c.accessible).length;

        if (sourcesEl) {
            const srcs = Array.isArray(data.sources) ? data.sources : [];
            if (!srcs.length) {
                sourcesEl.innerHTML = '<span style="color:#dc2626;">No OSIRIS source responded.</span>';
            } else {
                sourcesEl.innerHTML = srcs.map(s => {
                    const ok = s.status === "OK";
                    return `<span style="padding:3px 8px; border-radius:4px; border:1px solid ${ok ? '#cbd5e1' : '#fecaca'}; background:${ok ? '#f8fafc' : '#fef2f2'}; color:${ok ? '#0f172a' : '#991b1b'}; font-weight:600;">
                        ${escapeHtml(s.source)}: <strong>${s.total || 0}</strong> total (${s.accessible || 0} open)${s.error ? ' - ' + escapeHtml(s.error) : ''}
                    </span>`;
                }).join("");
            }
        }

        renderOsirisCameraList();
        renderOsirisMapMarkers();

        if (!osirisSelectedCamera) {
            const firstOpen = osirisCamerasAll.find(c => c.accessible);
            if (firstOpen) selectOsirisCamera(firstOpen.id, false);
        }
    } catch (err) {
        if (listEl) listEl.innerHTML = `<div style="padding:14px; color:#dc2626; font-size:0.80rem;">Failed to load OSIRIS registry: ${escapeHtml(err.message)}</div>`;
    }
}

function getOsirisFilteredList() {
    const q = (document.getElementById("osirisSearchInput")?.value || "").trim().toLowerCase();
    const onlyAccessible = document.getElementById("osirisAccessibleOnly")?.checked !== false;
    return osirisCamerasAll.filter(c => {
        if (onlyAccessible && !c.accessible) return false;
        if (q) {
            const hay = `${c.name || ""} ${c.city || ""} ${c.country || ""} ${c.source || ""}`.toLowerCase();
            if (!hay.includes(q)) return false;
        }
        return true;
    });
}

function renderOsirisMapMarkers() {
    if (!osirisMap || typeof L === "undefined") return;
    osirisMapMarkers.forEach(m => osirisMap.removeLayer(m));
    osirisMapMarkers = [];

    const filtered = getOsirisFilteredList();
    // Cap map pins cleanly at 1200 for browser smoothness while keeping all searchable
    const toPlot = filtered.slice(0, 1200);
    const bounds = [];

    toPlot.forEach(c => {
        if (c.lat == null || c.lng == null) return;
        const isSel = osirisSelectedCamera && osirisSelectedCamera.id === c.id;
        const color = isSel ? "#2563eb" : (c.accessible ? "#10b981" : "#94a3b8");
        const m = L.circleMarker([c.lat, c.lng], {
            renderer: osirisCanvasRenderer,
            radius: isSel ? 7 : 5,
            fillColor: color,
            color: "#ffffff",
            weight: isSel ? 2 : 1,
            fillOpacity: 0.88
        }).addTo(osirisMap);
        m.bindPopup(`<b>${escapeHtml(c.name)}</b><br>${escapeHtml(c.city || "")}, ${escapeHtml(c.country || "")}<br>Feed: ${(c.stream_type || "none").toUpperCase()} (${c.accessible ? "Accessible" : "Unavailable"})`);
        m.on("click", () => selectOsirisCamera(c.id, true));
        osirisMapMarkers.push(m);
        bounds.push([c.lat, c.lng]);
    });

    if (bounds.length && !osirisSelectedCamera) {
        osirisMap.fitBounds(bounds, { padding: [24, 24], maxZoom: 12 });
    }
}

function renderOsirisCameraList() {
    const listEl = document.getElementById("osirisCameraList");
    if (!listEl) return;
    osirisFilteredCameras = getOsirisFilteredList();

    if (!osirisFilteredCameras.length) {
        listEl.innerHTML = '<div style="text-align:center; padding:18px; color:#64748b; font-size:0.80rem;">No OSIRIS cameras match this filter.</div>';
        return;
    }

    const slice = osirisFilteredCameras.slice(0, 150);
    listEl.innerHTML = slice.map(c => {
        const isSel = osirisSelectedCamera && osirisSelectedCamera.id === c.id;
        const badgeBg = c.accessible ? "#dcfce7" : "#f1f5f9";
        const badgeCol = c.accessible ? "#166534" : "#64748b";
        const stLabel = (c.stream_type || "none").toUpperCase();
        return `<div onclick="selectOsirisCamera('${escapeHtml(c.id)}', true)" style="display:flex; justify-content:space-between; align-items:center; gap:8px; padding:7px 9px; margin-bottom:4px; border-radius:6px; cursor:pointer; background:${isSel ? '#eff6ff' : '#ffffff'}; border:1px solid ${isSel ? '#3b82f6' : '#e2e8f0'};">
            <div style="min-width:0;">
                <div style="font-size:0.80rem; font-weight:700; color:#0f172a; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${escapeHtml(c.name)}</div>
                <div style="font-size:0.71rem; color:#64748b;">${escapeHtml(c.city || "")}${c.country ? ', ' + escapeHtml(c.country) : ''} &bull; ${escapeHtml(c.source || "OSIRIS")}</div>
            </div>
            <span style="flex-shrink:0; font-size:0.68rem; font-weight:700; padding:2px 7px; border-radius:4px; background:${badgeBg}; color:${badgeCol};">${c.accessible ? stLabel + ' OPEN' : 'OFFLINE'}</span>
        </div>`;
    }).join("") + (osirisFilteredCameras.length > 150 ? `<div style="text-align:center; font-size:0.72rem; color:#64748b; padding:6px;">Showing first 150 of ${osirisFilteredCameras.length} cameras — use filter box above to narrow down.</div>` : "");
}

function selectOsirisCamera(camId, panMap = true) {
    const cam = osirisCamerasAll.find(c => c.id === camId);
    if (!cam) return;
    osirisSelectedCamera = cam;

    const nameEl = document.getElementById("osirisSelName");
    const locEl = document.getElementById("osirisSelLocation");
    const subEl = document.getElementById("osirisActiveCamSub");
    const tagEl = document.getElementById("osirisStreamTypeTag");
    const startBtn = document.getElementById("btnStartOsiris");
    const errEl = document.getElementById("osirisErrorBox");

    if (nameEl) nameEl.textContent = cam.name;
    if (locEl) locEl.textContent = `${cam.city || ""}${cam.country ? ", " + cam.country : ""} (${cam.source || "OSIRIS"})`;
    if (subEl) subEl.textContent = cam.name;
    if (tagEl) tagEl.textContent = `Feed: ${(cam.stream_type || "none").toUpperCase()} | ${cam.accessible ? "Accessible" : "Unavailable"}`;
    if (startBtn) startBtn.disabled = false;
    if (errEl) {
        if (!cam.accessible) {
            errEl.style.display = "block";
            errEl.textContent = cam.stream_type === "iframe"
                ? "Note: This OSIRIS camera uses an embedded web iframe player rather than a raw video/snapshot URL, so server OpenCV frame counting is unavailable."
                : "Notice: This public camera is marked offline or has no direct stream URL. Clicking Connect will attempt verification and report any error honestly.";
        } else {
            errEl.style.display = "none";
        }
    }

    if (panMap && osirisMap && cam.lat != null && cam.lng != null) {
        osirisMap.flyTo([cam.lat, cam.lng], Math.max(osirisMap.getZoom(), 11), { animate: true, duration: 0.7 });
    }
    renderOsirisCameraList();
    renderOsirisMapMarkers();
}

async function startOsirisFeed() {
    if (!osirisSelectedCamera) {
        alert("Please select an OSIRIS camera first.");
        return;
    }
    getAudioContext();
    const errEl = document.getElementById("osirisErrorBox");
    const connBadge = document.getElementById("osirisConnectionBadge");
    const detailConn = document.getElementById("osirisDetailConnStatus");
    const btnStart = document.getElementById("btnStartOsiris");
    const btnStop = document.getElementById("btnStopOsiris");

    if (errEl) errEl.style.display = "none";
    if (connBadge) connBadge.textContent = "CONNECTING...";
    if (detailConn) detailConn.textContent = "Connecting to public feed...";
    if (btnStart) btnStart.disabled = true;

    try {
        const res = await fetch("/api/osiris/start", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                camera: osirisSelectedCamera,
                sensitivity: document.getElementById("settingSensitivity")?.value || "normal"
            })
        });
        const data = await res.json();
        if (!res.ok || data.status === "error") {
            const msg = data.error || "Unable to connect to selected OSIRIS camera stream.";
            if (errEl) {
                errEl.textContent = "OSIRIS Feed Error: " + msg;
                errEl.style.display = "block";
            }
            if (connBadge) connBadge.textContent = data.connection_status || "FAILED";
            if (detailConn) detailConn.textContent = data.connection_status || "Failed";
            if (btnStart) btnStart.disabled = false;
            return;
        }

        osirisIsStreaming = true;
        if (btnStop) btnStop.disabled = false;
        if (connBadge) connBadge.textContent = "CONNECTED";
        if (detailConn) detailConn.textContent = "Connected (Live)";

        const placeholder = document.getElementById("osirisPlaceholder");
        const streamImg = document.getElementById("osirisStreamImg");
        const hud = document.getElementById("osirisHudStrip");
        if (placeholder) placeholder.style.display = "none";
        if (streamImg) {
            streamImg.src = `/api/osiris/stream?t=${Date.now()}`;
            streamImg.style.display = "block";
        }
        if (hud) hud.style.display = "inline-flex";

        if (osirisPollingInterval) clearInterval(osirisPollingInterval);
        osirisPollingInterval = setInterval(pollOsirisStatus, 650);
        pollOsirisStatus();
    } catch (err) {
        if (errEl) {
            errEl.textContent = "Connection error: " + err.message;
            errEl.style.display = "block";
        }
        if (connBadge) connBadge.textContent = "FAILED";
        if (btnStart) btnStart.disabled = false;
    }
}

async function stopOsirisFeed() {
    osirisIsStreaming = false;
    if (osirisPollingInterval) {
        clearInterval(osirisPollingInterval);
        osirisPollingInterval = null;
    }
    try { await fetch("/api/osiris/stop", { method: "POST" }); } catch (e) {}

    const placeholder = document.getElementById("osirisPlaceholder");
    const streamImg = document.getElementById("osirisStreamImg");
    const hud = document.getElementById("osirisHudStrip");
    if (streamImg) { streamImg.src = ""; streamImg.style.display = "none"; }
    if (placeholder) placeholder.style.display = "block";
    if (hud) hud.style.display = "none";

    const btnStart = document.getElementById("btnStartOsiris");
    const btnStop = document.getElementById("btnStopOsiris");
    if (btnStart) btnStart.disabled = !osirisSelectedCamera;
    if (btnStop) btnStop.disabled = true;

    const connBadge = document.getElementById("osirisConnectionBadge");
    const detailConn = document.getElementById("osirisDetailConnStatus");
    const alertSt = document.getElementById("osirisAlertStatus");
    const alertPill = document.getElementById("osirisAlertPill");
    if (connBadge) connBadge.textContent = "DISCONNECTED";
    if (detailConn) detailConn.textContent = "Disconnected";
    if (alertSt) { alertSt.textContent = "STANDBY"; alertSt.style.color = "var(--navy-900)"; }
    if (alertPill) { alertPill.className = "density-pill Low"; alertPill.textContent = "STANDBY"; }

    if (lastAlertActiveSource === "OSIRIS_CCTV") {
        stopRepeatingAlertSystem();
    }
}

async function pollOsirisStatus() {
    if (!osirisIsStreaming) return;
    try {
        const res = await fetch("/api/osiris/status");
        if (!res.ok) return;
        const st = await res.json();

        const headsEl = document.getElementById("osirisCurrentHeads");
        const peakEl = document.getElementById("osirisPeakHeads");
        const fpsEl = document.getElementById("osirisDetectionFps");
        const lastEl = document.getElementById("osirisLastFrameAt");
        const lastValEl = document.getElementById("osirisLastUpdatedVal");
        const connBadge = document.getElementById("osirisConnectionBadge");
        const detailConn = document.getElementById("osirisDetailConnStatus");
        const alertSt = document.getElementById("osirisAlertStatus");
        const alertPill = document.getElementById("osirisAlertPill");
        const hudSt = document.getElementById("osirisHudStatus");
        const hudAlert = document.getElementById("osirisHudAlertLevel");
        const errEl = document.getElementById("osirisErrorBox");

        const cnt = Number(st.current_head_count ?? 0);
        if (headsEl) headsEl.textContent = cnt;
        if (peakEl) peakEl.textContent = st.peak_head_count ?? 0;
        if (fpsEl) fpsEl.textContent = Number(st.detection_fps ?? 0).toFixed(1);
        const tsShort = st.last_frame_at ? st.last_frame_at.split(" ")[1] || st.last_frame_at : "--";
        if (lastEl) lastEl.textContent = tsShort;
        if (lastValEl) lastValEl.textContent = st.last_frame_at || "--";

        if (connBadge) connBadge.textContent = st.connection_status || (st.connected ? "CONNECTED" : "DISCONNECTED");
        if (detailConn) detailConn.textContent = st.connection_status || "Disconnected";
        if (hudSt) hudSt.textContent = st.connection_status || "LIVE";

        const isCrit = !!st.is_critical_alert || cnt >= crowdCriticalThreshold;
        const isAlert = !!st.is_crowd_alert || cnt >= crowdAlertThreshold;
        const label = isCrit ? "CRITICAL ALERT" : (isAlert ? "CROWD ALERT" : "NORMAL");
        if (alertSt) {
            alertSt.textContent = label;
            alertSt.style.color = isCrit ? "#dc2626" : (isAlert ? "#ea580c" : "#10b981");
        }
        if (alertPill) {
            alertPill.className = `density-pill ${isCrit ? 'Critical' : (isAlert ? 'High' : 'Low')}`;
            alertPill.textContent = label;
        }
        if (hudAlert) hudAlert.textContent = label;

        if (st.error && errEl) {
            errEl.textContent = "OSIRIS Stream Notice: " + st.error;
            errEl.style.display = "block";
        } else if (st.connected && errEl) {
            errEl.style.display = "none";
        }

        const camName = st.camera?.name || osirisSelectedCamera?.name || "OSIRIS Public CCTV";
        evaluateCrowdAlert(cnt, camName, "OSIRIS_CCTV", true);
    } catch (e) {}
}

async function probeOsirisFeeds() {
    const btn = document.getElementById("btnProbeOsiris");
    const box = document.getElementById("osirisProbeSummary");
    const region = document.getElementById("osirisRegionSelect")?.value || "default";
    const customUrl = document.getElementById("osirisCustomUrlInput")?.value.trim() || "";
    if (btn) { btn.disabled = true; btn.textContent = "⏳ Probing..."; }
    if (box) { box.style.display = "block"; box.innerHTML = "Testing sample accessible OSIRIS feeds with live head-only detector..."; }

    try {
        const res = await fetch("/api/osiris/test-feeds", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ region, custom_url: customUrl || null, limit: 4 })
        });
        const rpt = await res.json();
        const rows = (rpt.results || []).map(r => `
            <div style="display:flex; justify-content:space-between; gap:8px; padding:4px 0; border-bottom:1px solid #e2e8f0;">
                <span><strong>${escapeHtml(r.name)}</strong> (${escapeHtml(r.city || "")}, ${(r.stream_type || "").toUpperCase()})</span>
                <span style="font-family:var(--font-mono); color:${r.connected ? '#166534' : '#dc2626'};">
                    ${r.connected ? `OK • ${r.resolution} • Heads: ${r.detected_heads} • ${r.processing_fps} FPS` : `FAILED: ${escapeHtml(r.error || "unreachable")}`}
                </span>
            </div>`).join("");
        if (box) {
            box.innerHTML = `<div style="font-weight:700; margin-bottom:5px; color:var(--navy-900);">Probe Summary: Tested ${rpt.tested} | Connected ${rpt.connected} | Failed ${rpt.failed}</div>${rows}`;
        }
    } catch (err) {
        if (box) box.innerHTML = `<span style="color:#dc2626;">Probe failed: ${escapeHtml(err.message)}</span>`;
    } finally {
        if (btn) { btn.disabled = false; btn.textContent = "🧪 Probe Feeds"; }
    }
}
