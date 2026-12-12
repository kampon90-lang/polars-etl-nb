const SESSION_TOKEN = window.__NB_SESSION_TOKEN__ || "";
(function installSessionFetchGuard() {
  const nativeFetch = window.fetch.bind(window);
  window.fetch = function(input, init) {
    const url = typeof input === "string"
      ? input
      : (input instanceof URL ? input.href : ((input && input.url) || ""));
    const apiOriginPrefix = window.location.origin + "/api/";
    if (url.startsWith("/api/") || url.startsWith(apiOriginPrefix)) {
      const nextInit = Object.assign({}, init || {});
      const headers = new Headers(
        nextInit.headers || (typeof Request !== "undefined" && input instanceof Request ? input.headers : undefined)
      );
      headers.set("X-NB-Token", SESSION_TOKEN);
      nextInit.headers = headers;
      return nativeFetch(input, nextInit);
    }
    return nativeFetch(input, init);
  };
})();

const AUTOSAVE_KEY = "polars_etl_notebook_autosave_v3";
const CELL_ZOOM_KEY = "polars_etl_cell_zoom_v1";
const MIN_CELL_ZOOM = 0.7;
const MAX_CELL_ZOOM = 1.8;
const LEGACY_AUTOSAVE_KEY = "polars_etl_notebook_autosave_v2";
const HAS_CODEMIRROR = typeof window.CodeMirror !== "undefined";
const TRANSPARENT_TILE = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=";
const MAP_PALETTE = [
  "#38bdf8", "#f97316", "#22c55e", "#eab308", "#a855f7", "#ec4899",
  "#14b8a6", "#f43f5e", "#84cc16", "#6366f1", "#fb923c", "#2dd4bf"
];
let vendorCache = null;
let vegaVendorCache = null;
let cells = [];
let activeCellId = null;
let isBusy = false;
let currentBrowseParent = null;
let autoHintTimer = null;

let runningCellId = null;
let runTimerInterval = null;
let runStartedAt = 0;
let isPollingMetrics = false;
let toastTimer = null;
let lastKernelMetrics = { cpu: 0, ramBytes: 0, alive: false };

let executionQueue = [];
let isQueueDraining = false;
let softInterruptRequested = false;

let draftSyncTimer = null;
let pendingDraftPayload = null;

let lastSaveDir = null;
let currentNotebookStem = null;
let currentNotebookPath = null;
let isDirty = false;
let isSavingFile = false;
let cellZoom = 1.0;

const DEFAULT_CELLS = [
  {
    type: "markdown",
    rendered: true,
    code: [
      "## รายงานการเตรียมข้อมูล วิเคราะห์สถิติ และแผนที่ด้วย Polars ETL",
      "ดับเบิลคลิกที่กล่องข้อความนี้เพื่อแก้ไข **Markdown** แล้วกด `Shift + Enter` เพื่อแสดงผล",
      "- รองรับ `pl` (Polars), `pd` (Pandas), `np` (NumPy), `gpd` (GeoPandas `.shp`), `alt` (Altair), `scipy`, `sklearn`, `sm`/`smf` (Statsmodels)",
      "- รองรับฟังก์ชันสำเร็จรูป `plot_chart(...)`, `to_geodf(...)`, `plot_map(...)`, `epi_2x2(...)`, `epi_prevalence(...)`, `epi_diagnostic(...)`, `plot_epicurve(...)`"
    ].join("\n")
  },
  {
    type: "code",
    rendered: false,
    code: [
      "# Shift+Enter: รัน Cell | Alt+F: จัดรูปแบบโค้ด | พิมพ์ pl. หรือ df. เพื่อดู Autocomplete สด",
      "df = pl.DataFrame({",
      '    "ตำบล": ["ดอนยายหนู", "ดอนยายหนู", "กุยบุรี", "สามกระทาย"],',
      '    "โคเนื้อ": [2, 12, 18, 9],',
      '    "ไก่พื้นเมือง": [28, 0, 45, 15],',
      '    "LAT": ["12.1438", "12.1495", "12.0750", "12.1210"],',
      '    "LONG": [99.9370, 99.9412, 99.8560, 99.8920],',
      "})",
      "df"
    ].join("\n")
  },
  {
    type: "code",
    rendered: false,
    code: [
      "# ตัวอย่างกราฟ Interactive (Altair / Vega-Lite)",
      'plot_chart(df, chart_type="bar", x="ตำบล", y="โคเนื้อ", color="ตำบล", title="จำนวนโคเนื้อแยกตามตำบล")'
    ].join("\n")
  }
];

function genId() {
  return "cell_" + Math.random().toString(36).slice(2, 10) + Date.now().toString(36);
}

function escapeHtml(str) {
  return String(str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function showToast(msg) {
  const el = document.getElementById("toastNotice");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("show");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("show"), 2600);
}

function formatElapsedSec(ms) {
  const sec = Math.max(0, ms) / 1000;
  if (sec < 60) return `${sec.toFixed(1)}s`;
  const m = Math.floor(sec / 60);
  const s = (sec % 60).toFixed(1).padStart(4, "0");
  return `${m}m ${s}s`;
}

function notifyBusyIfNeeded() {
  if (!isBusy) return false;
  const sec = runStartedAt ? formatElapsedSec(performance.now() - runStartedAt) : "";
  showToast(
    sec
      ? `⏳ Kernel กำลังประมวลผลอยู่ (${sec}) — รอให้เสร็จหรือกด ⏹ Stop ก่อนครับ`
      : "⏳ Kernel กำลังประมวลผลอยู่ — รอสักครู่หรือกด ⏹ Stop ก่อนครับ"
  );
  return true;
}

// ======================== OFFLINE MARKDOWN PARSER ========================

function parseInlineMarkdown(rawText) {
  const codeSpans = [];
  let text = escapeHtml(rawText).replace(/`([^`]+)`/g, (_, code) => {
    const idx = codeSpans.push(`<code>${code}</code>`) - 1;
    return `\x00CODE${idx}\x00`;
  });

  text = text.replace(
    /\[([^\]]+)\]\((https?:\/\/[^\s)]+|mailto:[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>'
  );
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/__([^_]+)__/g, "<strong>$1</strong>");
  text = text.replace(/\*([^*\n]+)\*/g, "<em>$1</em>");
  text = text.replace(/~~([^~]+)~~/g, "<del>$1</del>");

  return text.replace(/\x00CODE(\d+)\x00/g, (_, idx) => codeSpans[Number(idx)]);
}

function renderMarkdownToHtml(mdText) {
  const trimmed = (mdText || "").trim();
  if (!trimmed) {
    return '<span class="markdown-empty-placeholder">ดับเบิลคลิกเพื่อพิมพ์ข้อความ Markdown...</span>';
  }

  const codeBlocks = [];
  const normalized = mdText.replace(/\r\n/g, "\n").replace(/```([\w-]*)\n([\s\S]*?)```/g, (_, lang, body) => {
    const langAttr = lang ? ` data-lang="${escapeHtml(lang)}"` : "";
    const html = `<pre${langAttr}><code>${escapeHtml(body.replace(/\n$/, ""))}</code></pre>`;
    const idx = codeBlocks.push(html) - 1;
    return `\n@@CODEBLOCK_${idx}@@\n`;
  });

  const lines = normalized.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trimLine = line.trim();

    if (!trimLine) {
      i++;
      continue;
    }

    const cbMatch = trimLine.match(/^@@CODEBLOCK_(\d+)@@$/);
    if (cbMatch) {
      out.push(codeBlocks[Number(cbMatch[1])]);
      i++;
      continue;
    }

    const headingMatch = line.match(/^(#{1,6})\s+(.*)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      out.push(`<h${level}>${parseInlineMarkdown(headingMatch[2].trim())}</h${level}>`);
      i++;
      continue;
    }

    if (/^(?:---|\*\*\*|___)\s*$/.test(trimLine)) {
      out.push("<hr />");
      i++;
      continue;
    }

    if (/^>\s?/.test(trimLine)) {
      const quoteLines = [];
      while (i < lines.length && /^>\s?/.test(lines[i].trim())) {
        quoteLines.push(parseInlineMarkdown(lines[i].trim().replace(/^>\s?/, "")));
        i++;
      }
      out.push(`<blockquote>${quoteLines.join("<br />")}</blockquote>`);
      continue;
    }

    if (
      line.includes("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:-]+\|[\s|:-]*$/.test(lines[i + 1])
    ) {
      const splitRow = (r) =>
        r.trim().replace(/^\||\|$/g, "").split("|").map((c) => parseInlineMarkdown(c.trim()));
      const headers = splitRow(lines[i]);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim() !== "") {
        bodyRows.push(splitRow(lines[i]));
        i++;
      }
      const thHtml = headers.map((h) => `<th>${h}</th>`).join("");
      const tbHtml = bodyRows
        .map((r) => `<tr>${headers.map((_, idx) => `<td>${r[idx] || ""}</td>`).join("")}</tr>`)
        .join("");
      out.push(`<table><thead><tr>${thHtml}</tr></thead><tbody>${tbHtml}</tbody></table>`);
      continue;
    }

    if (/^\s*[-*+]\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        let itemText = lines[i].replace(/^\s*[-*+]\s+/, "");
        if (/^\[[ xX]\]\s+/.test(itemText)) {
          const checked = /^\[[xX]\]/.test(itemText) ? "checked" : "";
          itemText = itemText.replace(/^\[[ xX]\]\s+/, "");
          items.push(`<li style="list-style:none;margin-left:-18px;"><input type="checkbox" disabled ${checked} /> ${parseInlineMarkdown(itemText)}</li>`);
        } else {
          items.push(`<li>${parseInlineMarkdown(itemText)}</li>`);
        }
        i++;
      }
      out.push(`<ul>${items.join("")}</ul>`);
      continue;
    }

    if (/^\s*\d+\.\s+/.test(line)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        const itemText = lines[i].replace(/^\s*\d+\.\s+/, "");
        items.push(`<li>${parseInlineMarkdown(itemText)}</li>`);
        i++;
      }
      out.push(`<ol>${items.join("")}</ol>`);
      continue;
    }

    const paraLines = [];
    while (
      i < lines.length &&
      lines[i].trim() !== "" &&
      !/^@@CODEBLOCK_\d+@@$/.test(lines[i].trim()) &&
      !/^#{1,6}\s+/.test(lines[i]) &&
      !/^(?:---|\*\*\*|___)\s*$/.test(lines[i].trim()) &&
      !/^>\s?/.test(lines[i].trim()) &&
      !/^\s*[-*+]\s+/.test(lines[i]) &&
      !/^\s*\d+\.\s+/.test(lines[i])
    ) {
      paraLines.push(parseInlineMarkdown(lines[i]));
      i++;
    }
    out.push(`<p>${paraLines.join("<br />")}</p>`);
  }

  return out.join("\n");
}

// ======================== GENERAL HELPERS ========================

function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return n + " B";
  const units = ["KB", "MB", "GB", "TB"];
  let val = n / 1024;
  for (let i = 0; i < units.length; i++) {
    if (val < 1024 || i === units.length - 1) {
      return val.toFixed(val >= 100 ? 0 : 1) + " " + units[i];
    }
    val /= 1024;
  }
  return val.toFixed(1) + " TB";
}

function setBusyState(busy, statusText, pillState = "") {
  isBusy = busy;
  document.getElementById("btnStop").disabled = !busy && executionQueue.length === 0;
  const btnRestart = document.getElementById("btnRestartRunAll");
  if (btnRestart) btnRestart.disabled = busy;
  const pill = document.getElementById("kernelPill");
  const label = document.getElementById("kernelStatusText");
  const cls = busy ? "busy" : pillState;
  pill.className = "pill" + (cls ? " " + cls : "");
  label.textContent = statusText;
}

function setActiveCell(id) {
  activeCellId = id;
  document.querySelectorAll(".cell").forEach((el) => {
    el.classList.toggle("active-cell", el.id === id);
  });
}

function getCellCode(cellObj) {
  if (cellObj.cm) return cellObj.cm.getValue();
  if (cellObj.textarea) return cellObj.textarea.value;
  return cellObj.code || "";
}

function setCellCode(cellObj, newCode) {
  cellObj.code = newCode;
  if (cellObj.cm) {
    const cursor = cellObj.cm.getCursor();
    cellObj.cm.setValue(newCode);
    cellObj.cm.setCursor({
      line: Math.min(cursor.line, cellObj.cm.lineCount() - 1),
      ch: cursor.ch
    });
  } else if (cellObj.textarea) {
    cellObj.textarea.value = newCode;
  }
  saveDraftToLocal();
}

function updateFileStatusUI() {
  const pill = document.getElementById("fileStatusPill");
  const displayName = currentNotebookPath
    ? currentNotebookPath.split(/[\\/]/).pop()
    : (currentNotebookStem ? `${currentNotebookStem}.ipynb` : "Untitled");
  const dirtyMark = isDirty ? " ●" : "";
  if (pill) {
    pill.textContent = `📄 ${displayName}${dirtyMark}`;
    pill.title = currentNotebookPath
      ? `${currentNotebookPath} (กด Ctrl+S เพื่อบันทึกทับ)`
      : "ยังไม่ได้บันทึกเป็นไฟล์ (กด Ctrl+S เพื่อบันทึก)";
    pill.classList.toggle("file-pill-dirty", isDirty);
  }
  document.title = `${isDirty ? "● " : ""}${displayName} — Polars ETL Notebook`;
}

function markDirty(dirty = true) {
  isDirty = Boolean(dirty);
  updateFileStatusUI();
}

function updateQueueUI() {
  const pill = document.getElementById("queuePill");
  const txt = document.getElementById("queueCountText");
  if (pill && txt) {
    txt.textContent = String(executionQueue.length);
    pill.style.display = executionQueue.length > 0 ? "inline-flex" : "none";
  }
  cells.forEach((c) => {
    const dom = document.getElementById(c.id);
    if (!dom) return;
    const qPos = executionQueue.indexOf(c.id);
    dom.classList.toggle("queued-cell", qPos !== -1);
    const qBadge = dom.querySelector(".queue-badge");
    if (qBadge) {
      if (qPos !== -1) {
        qBadge.textContent = `คิว #${qPos + 1}`;
        qBadge.style.display = "inline-block";
      } else {
        qBadge.style.display = "none";
      }
    }
  });
}

function buildDraftSnapshot() {
  return {
    version: 4,
    updated_at: new Date().toISOString(),
    cellZoom,
    currentNotebookStem: currentNotebookStem || null,
    currentNotebookPath: currentNotebookPath || null,
    cells: cells.map((c) => ({
      type: c.type || "code",
      sqlVar: c.sqlVar || "sql_df",
      rendered: Boolean(c.rendered),
      collapsed: Boolean(c.collapsed),
      codeCollapsed: Boolean(c.codeCollapsed),
      code: getCellCode(c)
    }))
  };
}

function flushDraftToDisk(useKeepalive = false) {
  if (!pendingDraftPayload) return;
  const payload = pendingDraftPayload;
  pendingDraftPayload = null;
  fetch("/api/draft", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    keepalive: Boolean(useKeepalive)
  }).catch(() => {});
}

function saveDraftToLocal(markAsDirty = true) {
  if (markAsDirty) markDirty(true);
  const snapshot = buildDraftSnapshot();
  try {
    localStorage.setItem(AUTOSAVE_KEY, JSON.stringify(snapshot.cells));
  } catch (_) {}
  pendingDraftPayload = snapshot;
  clearTimeout(draftSyncTimer);
  draftSyncTimer = setTimeout(() => flushDraftToDisk(false), 450);
}

window.addEventListener("beforeunload", () => {
  if (pendingDraftPayload) {
    clearTimeout(draftSyncTimer);
    flushDraftToDisk(true);
  }
});

// ======================== MARKDOWN MODE SWITCHING ========================

function getCellPreviewLine(cellObj) {
  const raw = getCellCode(cellObj) || "";
  const firstLine = raw.split("\n").map((l) => l.trim()).find((l) => l.length > 0);
  if (!firstLine) {
    if (cellObj.type === "markdown") return "(Markdown ว่าง)";
    if (cellObj.type === "sql") return "(SQL ว่าง)";
    return "(Code ว่าง)";
  }
  return firstLine.length > 110 ? firstLine.slice(0, 107) + "..." : firstLine;
}

function updateCellCollapsedPreview(cellObj) {
  const dom = document.getElementById(cellObj.id);
  if (!dom) return;
  const txtEl = dom.querySelector(".cell-collapsed-text");
  const badgeEl = dom.querySelector(".cell-collapsed-badge");
  if (txtEl) txtEl.textContent = getCellPreviewLine(cellObj);
  if (badgeEl) {
    const hasOut = Boolean(
      cellObj.lastResponse &&
      (cellObj.lastResponse.stdout ||
        cellObj.lastResponse.stderr ||
        cellObj.lastResponse.error ||
        (Array.isArray(cellObj.lastResponse.displays) && cellObj.lastResponse.displays.length > 0) ||
        (cellObj.lastResponse.result && cellObj.lastResponse.result.kind && cellObj.lastResponse.result.kind !== "none"))
    );
    const lineCount = (getCellCode(cellObj) || "").split("\n").length;
    badgeEl.textContent = hasOut ? `${lineCount} บรรทัด · มีผลลัพธ์` : `${lineCount} บรรทัด`;
  }
  const codeHiddenText = dom.querySelector(".cell-code-hidden-text");
  if (codeHiddenText) {
    const lineCount = (getCellCode(cellObj) || "").split("\n").length;
    codeHiddenText.textContent = `</> ซ่อนโค้ดอยู่ (${lineCount} บรรทัด) — คลิกเพื่อแสดงโค้ด: ${getCellPreviewLine(cellObj)}`;
  }
}

function updateCollapseAllButtonLabel() {
  const btn = document.getElementById("btnCollapseAll");
  if (!btn) return;
  const allCollapsed = cells.length > 0 && cells.every((c) => c.collapsed);
  btn.textContent = allCollapsed ? "⊞ ขยายทั้งหมด" : "⊟ ย่อทั้งหมด";
}

function toggleCellCollapse(id) {
  const cell = cells.find((c) => c.id === id);
  if (!cell) return;
  cell.collapsed = !cell.collapsed;
  const dom = document.getElementById(id);
  if (dom) {
    dom.classList.toggle("cell-collapsed", cell.collapsed);
    const btn = dom.querySelector('button[data-role="collapse-btn"]');
    if (btn) {
      btn.textContent = cell.collapsed ? "▸" : "▾";
      btn.title = cell.collapsed ? "ขยาย Cell นี้" : "ย่อ Cell นี้";
    }
    updateCellCollapsedPreview(cell);
    if (!cell.collapsed && cell.cm) {
      setTimeout(() => cell.cm && cell.cm.refresh(), 10);
    }
  }
  updateCollapseAllButtonLabel();
  saveDraftToLocal(false);
}

function toggleCellCodeCollapse(id) {
  const cell = cells.find((c) => c.id === id);
  if (!cell || cell.type === "markdown") return;
  if (cell.collapsed) {
    toggleCellCollapse(id);
  }
  cell.codeCollapsed = !cell.codeCollapsed;
  const dom = document.getElementById(id);
  if (dom) {
    dom.classList.toggle("code-collapsed", cell.codeCollapsed);
    const btn = dom.querySelector('button[data-role="code-collapse-btn"]');
    if (btn) {
      btn.textContent = cell.codeCollapsed ? "</> แสดงโค้ด" : "</> ซ่อนโค้ด";
    }
    updateCellCollapsedPreview(cell);
    if (!cell.codeCollapsed && cell.cm) {
      setTimeout(() => cell.cm && cell.cm.refresh(), 10);
    }
  }
  saveDraftToLocal(false);
}

function applyCellZoom(nextZoom, persist = true, notify = false) {
  const clamped = Math.round(Math.min(MAX_CELL_ZOOM, Math.max(MIN_CELL_ZOOM, Number(nextZoom) || 1.0)) * 10) / 10;
  cellZoom = clamped;
  document.documentElement.style.setProperty("--cell-zoom", String(clamped));
  const pct = Math.round(clamped * 100);
  const lbl = document.getElementById("cellZoomLabel");
  if (lbl) lbl.textContent = `${pct}%`;
  const btnOut = document.getElementById("btnZoomOut");
  const btnIn = document.getElementById("btnZoomIn");
  if (btnOut) btnOut.disabled = clamped <= MIN_CELL_ZOOM + 1e-6;
  if (btnIn) btnIn.disabled = clamped >= MAX_CELL_ZOOM - 1e-6;

  // รีเฟรช CodeMirror ทุก Cell เพื่อให้ตำแหน่งเคอร์เซอร์และการคลิกแม่นยำตามขนาดใหม่
  requestAnimationFrame(() => {
    cells.forEach((c) => {
      if (c.cm) c.cm.refresh();
    });
  });

  if (persist) {
    try { localStorage.setItem(CELL_ZOOM_KEY, String(clamped)); } catch (_) {}
    saveDraftToLocal(false);
  }
  if (notify) {
    showToast(`🔍 ขนาด Cell: ${pct}%`);
  }
}

function adjustCellZoom(delta) {
  applyCellZoom(cellZoom + delta, true, true);
}

function resetCellZoom() {
  applyCellZoom(1.0, true, true);
}

function toggleCollapseAllCells() {
  const allCollapsed = cells.length > 0 && cells.every((c) => c.collapsed);
  const nextState = !allCollapsed;
  cells.forEach((cell) => {
    cell.collapsed = nextState;
    const dom = document.getElementById(cell.id);
    if (dom) {
      dom.classList.toggle("cell-collapsed", nextState);
      const btn = dom.querySelector('button[data-role="collapse-btn"]');
      if (btn) {
        btn.textContent = nextState ? "▸" : "▾";
        btn.title = nextState ? "ขยาย Cell นี้" : "ย่อ Cell นี้";
      }
      updateCellCollapsedPreview(cell);
      if (!nextState && cell.cm) {
        setTimeout(() => cell.cm && cell.cm.refresh(), 10);
      }
    }
  });
  updateCollapseAllButtonLabel();
  saveDraftToLocal(false);
}

function renderMarkdownCell(id, moveNext = false) {
  const idx = cells.findIndex((c) => c.id === id);
  if (idx === -1) return;
  const cell = cells[idx];
  cell.code = getCellCode(cell);
  cell.rendered = true;
  remountSingleCell(cell);
  saveDraftToLocal();

  if (moveNext) {
    if (idx + 1 < cells.length) {
      focusCell(cells[idx + 1]);
    } else {
      addCell("", "code");
    }
  }
}

function editMarkdownCell(id) {
  const cell = cells.find((c) => c.id === id);
  if (!cell || cell.type !== "markdown") return;
  cell.rendered = false;
  cell.collapsed = false;
  activeCellId = id;
  remountSingleCell(cell);
  focusCell(cell);
  saveDraftToLocal();
}

function changeCellType(id, newType) {
  const cell = cells.find((c) => c.id === id);
  if (!cell || cell.type === newType) return;
  cell.code = getCellCode(cell);
  cell.type = newType;
  if (newType === "sql" && !cell.sqlVar) {
    cell.sqlVar = "sql_df";
  }
  if (newType === "markdown") {
    cell.lastResponse = null;
    cell.execCount = null;
    cell.elapsedMs = null;
    cell.rendered = false;
    cell.codeCollapsed = false;
  } else {
    cell.rendered = false;
  }
  activeCellId = id;
  remountSingleCell(cell);
  focusCell(cell);
  saveDraftToLocal();
}

// ======================== CLEAR OUTPUT FUNCTIONS ========================

function clearCellOutput(id) {
  const cell = cells.find((c) => c.id === id);
  if (!cell || cell.type === "markdown") return;
  cell.lastResponse = null;
  cell.elapsedMs = null;
  cell.execCount = null;
  const dom = document.getElementById(id);
  if (dom) {
    const execBadge = dom.querySelector(".exec-count");
    const timeBadge = dom.querySelector(".exec-time");
    const outputEl = dom.querySelector(".cell-output");
    if (execBadge) execBadge.textContent = "[ ]";
    if (timeBadge) timeBadge.textContent = "";
    if (outputEl) outputEl.innerHTML = "";
  }
}

function clearAllOutputs() {
  cells.forEach((c) => clearCellOutput(c.id));
  if (!isBusy) {
    setBusyState(false, "ล้างผลลัพธ์บนหน้าจอเรียบร้อย (ตัวแปรยังอยู่ครบ)");
  }
}

// ======================== SYSTEM METRICS & VARIABLES ========================

async function pollSystemMetrics() {
  if (isPollingMetrics) return;
  isPollingMetrics = true;
  try {
    const res = await fetch("/api/system");
    if (!res.ok) return;
    const s = await res.json();
    document.getElementById("cpuMetric").textContent =
      `CPU: ${s.physical_cores}C/${s.logical_cores}T (${s.cpu_usage_percent.toFixed(1)}%)`;
    const usedGb = (s.ram_used_bytes / (1024 ** 3)).toFixed(1);
    const totalGb = (s.ram_total_bytes / (1024 ** 3)).toFixed(1);
    document.getElementById("ramMetric").textContent = `RAM: ${usedGb} / ${totalGb} GB`;

    const kCpu = Number(s.kernel_cpu_percent || 0);
    lastKernelMetrics = {
      cpu: kCpu,
      ramBytes: s.kernel_ram_bytes || 0,
      alive: Boolean(s.kernel_alive)
    };
    document.getElementById("kernelRamMetric").textContent = s.kernel_alive
      ? `Kernel: ${formatBytes(s.kernel_ram_bytes)} (${kCpu.toFixed(0)}% CPU)`
      : "Kernel: Idle";

    const activeStatsEl = document.getElementById("activeRunStats");
    if (activeStatsEl) {
      activeStatsEl.textContent = s.kernel_alive
        ? `Kernel CPU: ${kCpu.toFixed(1)}% · RAM: ${formatBytes(s.kernel_ram_bytes)}`
        : "กำลังรอ Kernel...";
    }

    const pickBtn = document.getElementById("btnNativePick");
    const barBrowseBtn = document.getElementById("btnPathBarBrowse");
    if (pickBtn && !pickBtn.disabled) {
      if (s.gui_available === false) {
        pickBtn.style.display = "none";
        if (barBrowseBtn) barBrowseBtn.style.display = "none";
      } else if (s.os === "macos") {
        pickBtn.textContent = "📂 Browse เลือกไฟล์ (Finder)...";
      } else {
        pickBtn.textContent = "📂 Browse เลือกไฟล์...";
      }
    }
  } catch (_) {
  } finally {
    isPollingMetrics = false;
  }
}

function toggleVarSidebar() {
  document.getElementById("workspaceGrid").classList.toggle("sidebar-hidden");
  cells.forEach((c) => { if (c.cm) c.cm.refresh(); });
}

function renderVariablesList(vars) {
  const list = Array.isArray(vars) ? vars : [];
  document.getElementById("varCountBadge").textContent = String(list.length);
  const container = document.getElementById("varListContainer");
  container.innerHTML = "";

  if (list.length === 0) {
    const empty = document.createElement("div");
    empty.className = "var-empty";
    empty.innerHTML = "ยังไม่มีตัวแปรในหน่วยความจำ<br/>ลองรัน Cell เพื่อสร้าง DataFrame";
    container.appendChild(empty);
    return;
  }

  list.forEach((v) => {
    const card = document.createElement("div");
    card.className = "var-card";
    const top = document.createElement("div");
    top.className = "var-card-top";

    const nameSpan = document.createElement("span");
    nameSpan.className = "var-name";
    nameSpan.textContent = v.name;
    nameSpan.title = v.name;

    const actions = document.createElement("div");
    actions.className = "var-actions";

    const btnView = document.createElement("button");
    btnView.textContent = "👁 ดู";
    btnView.onclick = () => inspectVariable(v.name);

    const btnInsert = document.createElement("button");
    btnInsert.textContent = "➕";
    btnInsert.title = "แทรกชื่อตัวแปรลง Cell ปัจจุบัน";
    btnInsert.onclick = () => insertTextIntoActiveCell(v.name);

    const btnDel = document.createElement("button");
    btnDel.className = "danger";
    btnDel.textContent = "🗑";
    btnDel.onclick = () => deleteSingleVariable(v.name);

    actions.append(btnView, btnInsert, btnDel);
    top.append(nameSpan, actions);

    const meta = document.createElement("div");
    meta.className = "var-meta";
    const left = document.createElement("span");
    left.textContent = `${v.type} · ${v.detail}`;
    const right = document.createElement("span");
    right.textContent = v.size_human;
    meta.append(left, right);

    card.append(top, meta);
    container.appendChild(card);
  });
}

async function refreshVariables() {
  if (isBusy) return;
  try {
    const res = await fetch("/api/variables");
    const data = await res.json();
    if (data.ok) renderVariablesList(data.variables);
  } catch (_) {}
}

async function deleteSingleVariable(name) {
  if (notifyBusyIfNeeded()) return;
  try {
    const res = await fetch("/api/variables/delete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name })
    });
    const data = await res.json();
    if (data.ok) {
      renderVariablesList(data.variables);
      pollSystemMetrics();
    }
  } catch (_) {}
}

async function clearAllVariables() {
  if (notifyBusyIfNeeded()) return;
  if (!confirm("ต้องการล้างตัวแปรทั้งหมดในหน่วยความจำใช่หรือไม่?")) return;
  try {
    const res = await fetch("/api/variables/clear", { method: "POST" });
    const data = await res.json();
    if (data.ok) {
      renderVariablesList(data.variables);
      pollSystemMetrics();
      setBusyState(false, "ล้างตัวแปรทั้งหมดแล้ว");
    }
  } catch (_) {}
}

async function inspectVariable(name) {
  if (notifyBusyIfNeeded()) return;
  try {
    const res = await fetch("/api/variables/inspect", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name })
    });
    const data = await res.json();
    if (!data.ok) {
      alert(data.error || "ไม่สามารถดูค่าตัวแปรได้");
      return;
    }
    document.getElementById("inspectModalTitle").textContent = `ตัวแปร: ${name}`;
    const body = document.getElementById("inspectModalBody");
    body.innerHTML = "";
    renderOutputInto(body, { result: data.result });
    document.getElementById("inspectModal").classList.add("open");
  } catch (err) {
    alert("เกิดข้อผิดพลาด: " + err.message);
  }
}

function closeInspectModal() {
  document.getElementById("inspectModal").classList.remove("open");
}

function insertTextIntoActiveCell(text) {
  const target = cells.find((c) => c.id === activeCellId && c.type !== "markdown") ||
                 cells.find((c) => c.type !== "markdown");
  if (!target) return;
  if (target.cm) {
    target.cm.replaceSelection(text);
    target.cm.focus();
  } else if (target.textarea) {
    target.textarea.value += text;
    target.textarea.focus();
  }
}

// ======================== AUTOCOMPLETE & FORMATTER ========================

function setCellSignatureBanner(cellObj, sigText) {
  if (!cellObj || !cellObj.sigBanner) return;
  if (sigText) {
    cellObj.sigBanner.textContent = "💡 " + sigText;
    cellObj.sigBanner.classList.add("visible");
  } else {
    cellObj.sigBanner.textContent = "";
    cellObj.sigBanner.classList.remove("visible");
  }
}

function makeAsyncPythonHint(cellObj) {
  const hintFn = function(cm, callback) {
    if (isBusy) {
      callback(null);
      return;
    }
    const cur = cm.getCursor();
    const code = cm.getValue();

    fetch("/api/complete", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, line: cur.line, ch: cur.ch, cell_type: cellObj.type || "code" })
    })
      .then((r) => r.json())
      .then((data) => {
        setCellSignatureBanner(cellObj, data.signature || null);
        if (!data.ok || !Array.isArray(data.items) || data.items.length === 0) {
          callback(null);
          return;
        }
        const latest = cm.getCursor();
        if (latest.line !== cur.line || latest.ch < data.from_ch) {
          callback(null);
          return;
        }
        const list = data.items.map((item) => ({
          text: item.text,
          displayText: item.display,
          meta: item.meta || "",
          render: function(el, self, curItem) {
            const nameEl = document.createElement("span");
            nameEl.textContent = curItem.displayText;
            const metaEl = document.createElement("span");
            metaEl.className = "hint-meta";
            metaEl.textContent = curItem.meta;
            el.append(nameEl, metaEl);
          }
        }));

        callback({
          list,
          from: CodeMirror.Pos(cur.line, data.from_ch),
          to: CodeMirror.Pos(latest.line, latest.ch)
        });
      })
      .catch(() => callback(null));
  };
  hintFn.async = true;
  return hintFn;
}

function openAutocompletePopup(cm, cellObj, completeSingle = false) {
  if (isBusy || !HAS_CODEMIRROR || !cm.showHint) return;
  cm.showHint({
    hint: makeAsyncPythonHint(cellObj),
    completeSingle,
    closeCharacters: /[)\]{};:]/
  });
}

async function formatCellById(cellId) {
  if (notifyBusyIfNeeded()) return;
  const cell = cells.find((c) => c.id === cellId);
  if (!cell || cell.type === "markdown") return;
  const rawCode = getCellCode(cell);
  if (!rawCode.trim()) return;

  try {
    const res = await fetch("/api/format", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code: rawCode })
    });
    const data = await res.json();
    if (data.ok && typeof data.formatted === "string") {
      setCellCode(cell, data.formatted.replace(/\n$/, ""));
      setBusyState(false, "จัดรูปแบบโค้ดเรียบร้อย (Alt+F)");
    } else if (data.error) {
      setBusyState(false, data.error, "error");
    }
  } catch (err) {
    setBusyState(false, "จัดรูปแบบโค้ดไม่สำเร็จ: " + err.message, "error");
  }
}

function formatActiveCell() {
  const targetId = activeCellId || (cells[0] && cells[0].id);
  if (targetId) formatCellById(targetId);
}

window.addEventListener("keydown", (e) => {
  if (e.altKey && !e.ctrlKey && !e.metaKey) {
    if (e.code === "KeyF") {
      e.preventDefault();
      formatActiveCell();
    } else if (e.code === "Equal" || e.code === "NumpadAdd") {
      e.preventDefault();
      adjustCellZoom(0.1);
    } else if (e.code === "Minus" || e.code === "NumpadSubtract") {
      e.preventDefault();
      adjustCellZoom(-0.1);
    } else if (e.code === "Digit0" || e.code === "Numpad0") {
      e.preventDefault();
      resetCellZoom();
    }
  } else if ((e.ctrlKey || e.metaKey) && !e.altKey && e.code === "KeyS") {
    e.preventDefault();
    if (e.shiftKey) {
      saveIpynb(true);
    } else {
      saveCurrentNotebook(false);
    }
  }
});

