// ======================== STANDALONE HTML REPORT EXPORTER ========================

function openReportModal() {
  const titleInput = document.getElementById("reportTitleInput");
  if (titleInput && currentNotebookStem && titleInput.value.startsWith("รายงานการวิเคราะห์ข้อมูล")) {
    titleInput.value = currentNotebookStem;
  }
  document.getElementById("reportModal").classList.add("open");
}

function closeReportModal() {
  document.getElementById("reportModal").classList.remove("open");
}

async function loadVegaVendorAssets() {
  if (vegaVendorCache) return vegaVendorCache;
  const [vegaRes, vlRes, veRes] = await Promise.all([
    fetch("/vendor/vega.js"),
    fetch("/vendor/vega-lite.js"),
    fetch("/vendor/vega-embed.js")
  ]);
  vegaVendorCache = {
    vegaJs: await vegaRes.text(),
    vegaLiteJs: await vlRes.text(),
    vegaEmbedJs: await veRes.text()
  };
  return vegaVendorCache;
}

async function exportNotebookReportHtml() {
  const titleText = (document.getElementById("reportTitleInput").value || "Polars ETL Report").trim();
  const theme = document.getElementById("reportThemeSelect").value || "light";
  const includeCode = document.getElementById("reportIncludeCode").checked;
  const includeStreams = document.getElementById("reportIncludeStreams").checked;
  closeReportModal();

  const chartJobs = [];
  const mapJobs = [];
  const sectionsHtml = [];

  function renderItemForReport(item) {
    if (!item || !item.kind || item.kind === "none") return "";
    if (item.kind === "stdout") {
      return includeStreams ? `<pre class="rpt-pre">${escapeHtml(item.text || "")}</pre>` : "";
    }
    if (item.kind === "dataframe") {
      const [rCnt, cCnt] = item.shape || [(item.rows || []).length, (item.columns || []).length];
      const caption = `${escapeHtml(item.engine || "DataFrame")} — ${rCnt.toLocaleString()} แถว × ${cCnt.toLocaleString()} คอลัมน์${item.truncated ? ` (แสดง ${item.preview_limit} แถวแรก)` : ""}`;
      return `<div class="rpt-block"><div class="rpt-caption">${caption}</div><div class="rpt-table-wrap">${buildStaticHtmlTableFromDf(item)}</div></div>`;
    }
    if (item.kind === "lazyframe") {
      return `<div class="rpt-block"><div class="rpt-caption">LazyFrame Schema (${(item.columns || []).length} คอลัมน์)</div></div>`;
    }
    if (item.kind === "vegalite") {
      const cid = `rpt_chart_${chartJobs.length}`;
      chartJobs.push({ id: cid, spec: item.spec || {} });
      return `<div class="rpt-block"><div id="${cid}" class="rpt-chart-host"></div></div>`;
    }
    if (item.kind === "map") {
      const mid = `rpt_map_${mapJobs.length}`;
      mapJobs.push({ id: mid, data: item });
      const caption = item.title ? `🗺 ${escapeHtml(item.title)}` : "🗺 แผนที่พิกัดภูมิศาสตร์";
      return `<div class="rpt-block"><div class="rpt-caption">${caption}</div><div id="${mid}" class="rpt-map-host"></div></div>`;
    }
    if (item.kind === "image") {
      const mime = item.mime || "image/png";
      return `<div class="rpt-block rpt-img-wrap"><img src="data:${mime};base64,${item.data || ""}" alt="Chart" /></div>`;
    }
    if (item.kind === "svg") {
      return `<div class="rpt-block rpt-svg-wrap">${item.svg || ""}</div>`;
    }
    if (item.kind === "markdown") {
      return `<div class="rpt-md">${renderMarkdownToHtml(item.text || "")}</div>`;
    }
    if (item.kind === "html") {
      return `<div class="rpt-block">${item.html || ""}</div>`;
    }
    if (item.kind === "text") {
      return includeStreams ? `<pre class="rpt-pre">${escapeHtml(item.text != null ? String(item.text) : "")}</pre>` : "";
    }
    return "";
  }

  cells.forEach((c, idx) => {
    const code = getCellCode(c);
    if (c.type === "markdown") {
      if (code.trim()) {
        sectionsHtml.push(`<section class="rpt-section rpt-md">${renderMarkdownToHtml(code)}</section>`);
      }
      return;
    }

    const parts = [];
    if (includeCode && code.trim()) {
      const langLabel = c.type === "sql" ? `SQL → ${c.sqlVar || "sql_df"}` : `Python [${c.execCount || idx + 1}]`;
      parts.push(`<div class="rpt-code-box"><div class="rpt-code-label">${escapeHtml(langLabel)}</div><pre class="rpt-code"><code>${escapeHtml(code)}</code></pre></div>`);
    }

    const resp = c.lastResponse;
    if (resp) {
      if (Array.isArray(resp.displays)) {
        resp.displays.forEach((it) => {
          const h = renderItemForReport(it);
          if (h) parts.push(h);
        });
      }
      if (includeStreams && resp.stdout) {
        parts.push(`<pre class="rpt-pre">${escapeHtml(resp.stdout)}</pre>`);
      }
      if (includeStreams && resp.stderr) {
        parts.push(`<pre class="rpt-pre rpt-warn">${escapeHtml(resp.stderr)}</pre>`);
      }
      if (resp.error) {
        parts.push(`<pre class="rpt-pre rpt-err">${escapeHtml(resp.error)}</pre>`);
      }
      if (resp.result) {
        const h = renderItemForReport(resp.result);
        if (h) parts.push(h);
      }
    }

    if (parts.length > 0) {
      sectionsHtml.push(`<section class="rpt-section">${parts.join("\n")}</section>`);
    }
  });

  const safeScript = (s) => String(s || "").replace(/<\/script/gi, "<\\/script");
  let headVendorHtml = "";
  let bodyVendorScripts = "";

  if (chartJobs.length > 0) {
    const vAssets = await loadVegaVendorAssets();
    bodyVendorScripts += `<script>${safeScript(vAssets.vegaJs)}<\/script>\n<script>${safeScript(vAssets.vegaLiteJs)}<\/script>\n<script>${safeScript(vAssets.vegaEmbedJs)}<\/script>\n`;
  }
  if (mapJobs.length > 0) {
    const lAssets = await loadLeafletVendorAssets();
    headVendorHtml += `<style>${lAssets.leafletCss}</style>`;
    bodyVendorScripts += `<script>${safeScript(lAssets.leafletJs)}<\/script>\n<script>${safeScript(lAssets.leafletHeatJs)}<\/script>\n`;
  }

  const isDark = theme === "dark";
  const bg = isDark ? "#141517" : "#ffffff";
  const fg = isDark ? "#e2e4e9" : "#1f2937";
  const muted = isDark ? "#9398a3" : "#64748b";
  const cardBg = isDark ? "#1c1d21" : "#f8fafc";
  const border = isDark ? "#32363f" : "#cbd5e1";
  const thBg = isDark ? "#23252a" : "#e2e8f0";
  const nowStr = new Date().toLocaleString("th-TH");

  const reportHtml = `<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${escapeHtml(titleText)}</title>
  ${headVendorHtml}
  <style>
* { box-sizing: border-box; }
body { margin: 0; background: ${bg}; color: ${fg}; font-family: "Sarabun", "Noto Sans Thai", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; line-height: 1.65; }
.rpt-container { max-width: 1080px; margin: 0 auto; padding: 32px 28px 60px; }
.rpt-header { border-bottom: 2px solid ${border}; padding-bottom: 14px; margin-bottom: 24px; display: flex; justify-content: space-between; align-items: flex-end; flex-wrap: wrap; gap: 10px; }
.rpt-header h1 { margin: 0; font-size: 1.7rem; }
.rpt-meta { font-size: 0.85rem; color: ${muted}; }
.rpt-section { margin-bottom: 22px; }
.rpt-md h1, .rpt-md h2, .rpt-md h3 { margin: 0.8em 0 0.4em; line-height: 1.35; }
.rpt-md blockquote { border-left: 3px solid #4a789c; margin: 0.6em 0; padding: 6px 14px; background: ${cardBg}; }
.rpt-md code { font-family: "JetBrains Mono", Consolas, monospace; font-size: 0.86em; background: ${cardBg}; border: 1px solid ${border}; padding: 1px 5px; border-radius: 4px; }
.rpt-md pre { background: ${cardBg}; border: 1px solid ${border}; padding: 10px 14px; border-radius: 6px; overflow-x: auto; }
.rpt-md pre code { border: none; padding: 0; }
.rpt-code-box { margin-bottom: 10px; border: 1px solid ${border}; border-radius: 7px; overflow: hidden; }
.rpt-code-label { font-family: monospace; font-size: 0.78rem; padding: 4px 10px; background: ${thBg}; color: ${muted}; border-bottom: 1px solid ${border}; }
.rpt-code { margin: 0; padding: 10px 12px; background: ${cardBg}; overflow-x: auto; font-family: "JetBrains Mono", Consolas, monospace; font-size: 0.84rem; }
.rpt-pre { margin: 6px 0; padding: 10px 12px; background: ${cardBg}; border: 1px solid ${border}; border-radius: 6px; font-family: "JetBrains Mono", Consolas, monospace; font-size: 0.83rem; white-space: pre-wrap; word-break: break-word; }
.rpt-warn { border-color: #d97706; }
.rpt-err { border-color: #dc2626; color: ${isDark ? "#fca5a5" : "#991b1b"}; }
.rpt-block { margin: 10px 0; }
.rpt-caption { font-size: 0.84rem; font-weight: 600; color: ${muted}; margin-bottom: 6px; }
.rpt-table-wrap { overflow-x: auto; border: 1px solid ${border}; border-radius: 6px; }
table { width: 100%; border-collapse: collapse; font-size: 0.85rem; }
th, td { border: 1px solid ${border}; padding: 6px 10px; text-align: left; }
th { background: ${thBg}; }
.rpt-img-wrap, .rpt-svg-wrap { text-align: center; }
.rpt-img-wrap img, .rpt-svg-wrap svg { max-width: 100%; height: auto; border-radius: 6px; border: 1px solid ${border}; }
.rpt-chart-host { overflow-x: auto; padding: 6px 0; }
.rpt-map-host { width: 100%; height: 460px; border-radius: 7px; border: 1px solid ${border}; background: #0f131a; }
.map-popup-table { border-collapse: collapse; font-size: 12px; }
.map-popup-table th { background: transparent; border: none; padding: 2px 8px 2px 0; }
.map-popup-table td { border: none; padding: 2px 0; }
@media print {
  body { background: #fff !important; color: #111 !important; }
  .rpt-container { max-width: 100%; padding: 0; }
  .rpt-block, .rpt-section { break-inside: avoid; }
}
  </style>
</head>
<body>
  <div class="rpt-container">
<header class="rpt-header">
  <h1>${escapeHtml(titleText)}</h1>
  <div class="rpt-meta">สร้างเมื่อ: ${escapeHtml(nowStr)} · Polars ETL Notebook</div>
</header>
${sectionsHtml.join("\n")}
  </div>
  ${bodyVendorScripts}
  <script>
const CHART_JOBS = ${safeScript(JSON.stringify(chartJobs))};
const MAP_JOBS = ${safeScript(JSON.stringify(mapJobs))};
const IS_DARK = ${isDark ? "true" : "false"};
const PALETTE = ${JSON.stringify(MAP_PALETTE)};
const TRANSPARENT_TILE = "${TRANSPARENT_TILE}";

if (typeof window.vegaEmbed === "function") {
  CHART_JOBS.forEach((job) => {
    const el = document.getElementById(job.id);
    if (!el) return;
    const spec = JSON.parse(JSON.stringify(job.spec || {}));
    if (IS_DARK) {
      spec.config = Object.assign({
        background: "#1c1d21",
        title: { color: "#eceef2" },
        axis: { labelColor: "#cfd4dc", titleColor: "#e2e4e9", gridColor: "#262932" },
        legend: { labelColor: "#cfd4dc", titleColor: "#e2e4e9" }
      }, spec.config || {});
    }
    window.vegaEmbed(el, spec, { actions: { export: true, source: false, compiled: false, editor: false }, renderer: "canvas" }).catch(() => {});
  });
}

function esc(s){return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");}
function popupHtml(obj){
  if(!obj) return "";
  const rows = Object.entries(obj).map(([k,v]) => "<tr><th>"+esc(k)+"</th><td>"+(v===null||v===undefined?"<i>null</i>":esc(v))+"</td></tr>").join("");
  return rows ? '<table class="map-popup-table">'+rows+'</table>' : "";
}

if (typeof window.L !== "undefined") {
  MAP_JOBS.forEach((job) => {
    const el = document.getElementById(job.id);
    if (!el) return;
    const mapData = job.data || {};
    const map = L.map(el, { preferCanvas: true });
    const darkCanvas = L.gridLayer();
    darkCanvas.createTile = () => { const d = document.createElement("div"); d.style.background = "#0f131a"; return d; };
    const osmTile = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, errorTileUrl: TRANSPARENT_TILE, attribution: "&copy; OpenStreetMap" }).addTo(map);
    const baseMaps = { "OpenStreetMap": osmTile, "Dark Canvas (Offline)": darkCanvas };
    const overlays = {};
    const bounds = L.latLngBounds([]);

    (mapData.geojson_layers || []).forEach((layer) => {
      const gl = L.geoJSON(layer.geojson, {
        style: () => ({ color: layer.color || "#38bdf8", fillColor: layer.fill_color || layer.color || "#38bdf8", fillOpacity: layer.fill_opacity ?? 0.18, weight: layer.weight ?? 2 }),
        onEachFeature: (f, l) => { const h = popupHtml(f.properties); if(h) l.bindPopup(h); }
      }).addTo(map);
      overlays[layer.name + " (" + layer.feature_count + ")"] = gl;
      try { const gb = gl.getBounds(); if(gb.isValid()) bounds.extend(gb); } catch(_){}
    });

    const pts = mapData.points || [];
    const cfg = mapData.config || {};
    if (pts.length > 0) {
      const colorMap = new Map();
      let cIdx = 0;
      const sizeVals = pts.map(p => p.size_val).filter(v => typeof v === "number" && isFinite(v));
      const minS = sizeVals.length ? Math.min(...sizeVals) : 0;
      const maxS = sizeVals.length ? Math.max(...sizeVals) : 0;
      const grp = L.layerGroup();
      const heatPts = [];
      pts.forEach((p) => {
        let col = "#38bdf8";
        if (cfg.color_col) {
          const key = p.color_val ?? "null";
          if (!colorMap.has(key)) { colorMap.set(key, PALETTE[cIdx % PALETTE.length]); cIdx++; }
          col = colorMap.get(key);
        }
        let rad = 6;
        if (cfg.size_col && typeof p.size_val === "number" && isFinite(p.size_val)) {
          rad = maxS > minS ? 5 + ((p.size_val - minS) / (maxS - minS)) * 13 : 8;
        }
        const m = L.circleMarker([p.lat, p.lon], { radius: rad, color: "#0b1220", weight: 1, fillColor: col, fillOpacity: 0.85 });
        const h = popupHtml(p.popup);
        if (h) m.bindPopup(h);
        m.addTo(grp);
        bounds.extend([p.lat, p.lon]);
        heatPts.push([p.lat, p.lon, (cfg.size_col && typeof p.size_val === "number" && maxS > 0) ? Math.max(0.2, p.size_val / maxS) : 0.7]);
      });
      grp.addTo(map);
      overlays["จุดพิกัด (" + pts.length.toLocaleString() + ")"] = grp;
      if (cfg.heatmap && typeof L.heatLayer === "function") {
        overlays["Heatmap"] = L.heatLayer(heatPts, { radius: 22, blur: 16, maxZoom: 15 }).addTo(map);
      }
    }
    L.control.layers(baseMaps, overlays, { collapsed: true }).addTo(map);
    if (bounds.isValid()) map.fitBounds(bounds, { padding: [24, 24], maxZoom: 15 });
    else map.setView([13.75, 100.5], 6);
  });
}
  <\/script>
</body>
</html>`;

  const defaultName = buildDefaultSaveName("html").replace(/\.html$/i, "-report.html");
  await saveTextWithDialog(defaultName, "html", reportHtml, "text/html;charset=utf-8");
}

async function initNotebook() {
  let initialList = DEFAULT_CELLS;
  let loadedFromFileDraft = false;

  try {
    const res = await fetch("/api/draft");
    if (res.ok) {
      const data = await res.json();
      const draft = data && data.draft;
      const draftCells = draft && (Array.isArray(draft.cells) ? draft.cells : (Array.isArray(draft) ? draft : null));
      if (draftCells && draftCells.length > 0 && draftCells.some((x) => x.code && x.code.trim())) {
        initialList = draftCells;
        loadedFromFileDraft = true;
        if (draft.currentNotebookStem) currentNotebookStem = draft.currentNotebookStem;
        if (draft.currentNotebookPath) currentNotebookPath = draft.currentNotebookPath;
        if (typeof draft.cellZoom === "number") cellZoom = draft.cellZoom;
      }
    }
  } catch (_) {}

  if (!loadedFromFileDraft) {
    try {
      const saved = localStorage.getItem(AUTOSAVE_KEY) || localStorage.getItem(LEGACY_AUTOSAVE_KEY);
      if (saved) {
        const parsed = JSON.parse(saved);
        if (Array.isArray(parsed) && parsed.length > 0 && parsed.some((x) => x.code && x.code.trim())) {
          initialList = parsed;
        }
      }
    } catch (_) {}
  }

  cells = initialList.map((item) => ({
    id: genId(),
    type: item.type === "markdown" ? "markdown" : (item.type === "sql" ? "sql" : "code"),
    sqlVar: item.sqlVar || "sql_df",
    rendered: item.type === "markdown" ? (item.rendered !== false) : false,
    collapsed: Boolean(item.collapsed),
    codeCollapsed: Boolean(item.type !== "markdown" && item.codeCollapsed),
    code: typeof item.code === "string" ? item.code : "",
    execCount: null,
    elapsedMs: null,
    lastResponse: null
  }));
  try {
    if (cellZoom === 1.0) {
      const savedZoom = parseFloat(localStorage.getItem(CELL_ZOOM_KEY) || "");
      if (isFinite(savedZoom) && savedZoom >= MIN_CELL_ZOOM && savedZoom <= MAX_CELL_ZOOM) {
        cellZoom = savedZoom;
      }
    }
  } catch (_) {}
  applyCellZoom(cellZoom, false, false);
  activeCellId = cells[0].id;
  updateFileStatusUI();
  renderAllCells();
  if (!loadedFromFileDraft) {
    saveDraftToLocal(false);
  }
  pollSystemMetrics();
  refreshVariables();
  setInterval(pollSystemMetrics, 2000);
}

initNotebook();
