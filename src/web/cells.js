// ======================== CELL MOUNTING (CODE & MARKDOWN) ========================

function mountCellDOM(cellObj, insertBeforeNode = null) {
  const isMd = cellObj.type === "markdown";
  const isSql = cellObj.type === "sql";
  const isMdRendered = isMd && cellObj.rendered;
  const isCollapsed = Boolean(cellObj.collapsed);
  const isCodeCollapsed = !isMd && Boolean(cellObj.codeCollapsed);
  const qPos = executionQueue.indexOf(cellObj.id);

  const wrapper = document.createElement("div");
  wrapper.className =
    "cell" +
    (cellObj.id === activeCellId ? " active-cell" : "") +
    (isMdRendered ? " md-rendered-cell" : "") +
    (isSql ? " sql-cell" : "") +
    (isCollapsed ? " cell-collapsed" : "") +
    (isCodeCollapsed ? " code-collapsed" : "") +
    (qPos !== -1 ? " queued-cell" : "") +
    (cellObj.id === runningCellId ? " running-cell" : "");
  wrapper.id = cellObj.id;
  wrapper.addEventListener("mousedown", () => setActiveCell(cellObj.id));

  const header = document.createElement("div");
  header.className = "cell-header";

  const meta = document.createElement("div");
  meta.className = "cell-meta";

  const btnCollapse = document.createElement("button");
  btnCollapse.className = "btn-collapse-toggle";
  btnCollapse.dataset.role = "collapse-btn";
  btnCollapse.textContent = isCollapsed ? "▸" : "▾";
  btnCollapse.title = isCollapsed ? "ขยาย Cell นี้" : "ย่อ Cell นี้";
  btnCollapse.onclick = (e) => {
    e.stopPropagation();
    toggleCellCollapse(cellObj.id);
  };
  meta.appendChild(btnCollapse);

  if (isMd) {
    const badge = document.createElement("span");
    badge.className = "md-badge";
    badge.textContent = "MD";
    meta.appendChild(badge);
  } else {
    const execBadge = document.createElement("span");
    execBadge.className = "exec-count";
    execBadge.textContent = cellObj.execCount ? `[${cellObj.execCount}]` : "[ ]";
    meta.appendChild(execBadge);
    if (isSql) {
      const sqlBadge = document.createElement("span");
      sqlBadge.className = "sql-badge";
      sqlBadge.textContent = "SQL";
      meta.appendChild(sqlBadge);
    }
  }

  const typeSelect = document.createElement("select");
  typeSelect.className = "cell-type-select";
  typeSelect.innerHTML = `
    <option value="code" ${!isMd && !isSql ? "selected" : ""}>Python</option>
    <option value="sql" ${isSql ? "selected" : ""}>SQL (Polars)</option>
    <option value="markdown" ${isMd ? "selected" : ""}>Markdown</option>
  `;
  typeSelect.onchange = (e) => changeCellType(cellObj.id, e.target.value);
  meta.appendChild(typeSelect);

  if (isSql) {
    const sqlVarWrap = document.createElement("label");
    sqlVarWrap.className = "sql-var-wrap";
    sqlVarWrap.title = "ชื่อตัวแปร Polars DataFrame ที่จะเก็บผลลัพธ์จาก SQL นี้";
    sqlVarWrap.innerHTML = `<span>→</span>`;
    const sqlVarInput = document.createElement("input");
    sqlVarInput.type = "text";
    sqlVarInput.className = "sql-var-input";
    sqlVarInput.value = cellObj.sqlVar || "sql_df";
    sqlVarInput.placeholder = "sql_df";
    sqlVarInput.oninput = () => {
      cellObj.sqlVar = sqlVarInput.value.trim() || "sql_df";
      saveDraftToLocal();
    };
    sqlVarWrap.appendChild(sqlVarInput);
    meta.appendChild(sqlVarWrap);
  }

  if (!isMd) {
    const qBadge = document.createElement("span");
    qBadge.className = "queue-badge";
    qBadge.style.display = qPos !== -1 ? "inline-block" : "none";
    if (qPos !== -1) qBadge.textContent = `คิว #${qPos + 1}`;
    meta.appendChild(qBadge);

    const timingSpan = document.createElement("span");
    timingSpan.className = "exec-time";
    timingSpan.textContent = cellObj.elapsedMs != null ? `${cellObj.elapsedMs} ms` : "";
    meta.appendChild(timingSpan);
  }

  const actions = document.createElement("div");
  actions.className = "cell-actions";

  if (isMd) {
    if (isMdRendered) {
      const btnEdit = document.createElement("button");
      btnEdit.textContent = "✏️ แก้ไข";
      btnEdit.title = "หรือดับเบิลคลิกที่ข้อความเพื่อแก้ไข";
      btnEdit.onclick = () => editMarkdownCell(cellObj.id);
      actions.appendChild(btnEdit);
    } else {
      const btnRender = document.createElement("button");
      btnRender.className = "primary";
      btnRender.textContent = "✓ Render";
      btnRender.title = "แปลงเป็นเอกสาร Markdown (Shift + Enter)";
      btnRender.onclick = () => renderMarkdownCell(cellObj.id, false);
      actions.appendChild(btnRender);
    }
  } else {
    const btnRun = document.createElement("button");
    btnRun.className = "primary";
    btnRun.dataset.role = "run-btn";
    btnRun.textContent = "▶ Run";
    btnRun.onclick = () => runCell(cellObj.id, false);

    const btnAbove = document.createElement("button");
    btnAbove.textContent = "⏫ บน";
    btnAbove.title = "รันทุก Cell ด้านบนทั้งหมด";
    btnAbove.onclick = () => runCellsAbove(cellObj.id);

    const btnBelow = document.createElement("button");
    btnBelow.textContent = "⏬ ล่าง";
    btnBelow.title = "รัน Cell นี้และ Cell ด้านล่างทั้งหมด";
    btnBelow.onclick = () => runCellsBelow(cellObj.id);

    actions.append(btnRun, btnAbove, btnBelow);

    if (!isSql) {
      const btnFmt = document.createElement("button");
      btnFmt.textContent = "✨ Format";
      btnFmt.onclick = () => formatCellById(cellObj.id);
      actions.appendChild(btnFmt);
    }

    const btnCodeFold = document.createElement("button");
    btnCodeFold.dataset.role = "code-collapse-btn";
    btnCodeFold.textContent = isCodeCollapsed ? "</> แสดงโค้ด" : "</> ซ่อนโค้ด";
    btnCodeFold.title = "ซ่อนหรือแสดงเฉพาะช่องโค้ด (ยังคงแสดงผลลัพธ์ตาราง/กราฟ)";
    btnCodeFold.onclick = () => toggleCellCodeCollapse(cellObj.id);

    const btnClearOut = document.createElement("button");
    btnClearOut.textContent = "🧹 ล้าง";
    btnClearOut.title = "ล้างผลลัพธ์ของ Cell นี้";
    btnClearOut.onclick = () => clearCellOutput(cellObj.id);
    actions.append(btnCodeFold, btnClearOut);
  }

  const btnUp = document.createElement("button");
  btnUp.textContent = "↑";
  btnUp.onclick = () => moveCell(cellObj.id, -1);

  const btnDown = document.createElement("button");
  btnDown.textContent = "↓";
  btnDown.onclick = () => moveCell(cellObj.id, 1);

  const btnAddCode = document.createElement("button");
  btnAddCode.textContent = "+ Code";
  btnAddCode.title = "แทรก Code Cell ด้านล่าง";
  btnAddCode.onclick = () => addCellAfter(cellObj.id, "", "code");

  const btnAddSql = document.createElement("button");
  btnAddSql.textContent = "+ SQL";
  btnAddSql.title = "แทรก SQL Cell ด้านล่าง";
  btnAddSql.onclick = () => addCellAfter(cellObj.id, "", "sql");

  const btnAddMd = document.createElement("button");
  btnAddMd.textContent = "+ MD";
  btnAddMd.title = "แทรก Markdown Cell ด้านล่าง";
  btnAddMd.onclick = () => addCellAfter(cellObj.id, "", "markdown");

  const btnDel = document.createElement("button");
  btnDel.className = "danger";
  btnDel.textContent = "ลบ";
  btnDel.onclick = () => deleteCell(cellObj.id);

  actions.append(btnUp, btnDown, btnAddCode, btnAddSql, btnAddMd, btnDel);
  header.append(meta, actions);
  wrapper.appendChild(header);

  const progressTrack = document.createElement("div");
  progressTrack.className = "cell-progress-track";
  progressTrack.innerHTML = `<div class="cell-progress-bar"></div>`;
  wrapper.appendChild(progressTrack);

  const collapsedPreview = document.createElement("div");
  collapsedPreview.className = "cell-collapsed-preview";
  collapsedPreview.title = "คลิกเพื่อขยาย Cell นี้";
  collapsedPreview.onclick = () => toggleCellCollapse(cellObj.id);
  const collapsedText = document.createElement("span");
  collapsedText.className = "cell-collapsed-text";
  const collapsedBadge = document.createElement("span");
  collapsedBadge.className = "cell-collapsed-badge";
  collapsedPreview.append(collapsedText, collapsedBadge);
  wrapper.appendChild(collapsedPreview);

  const notebookRoot = document.getElementById("notebookCells");
  const insertWrapper = () => {
    if (insertBeforeNode && insertBeforeNode.parentNode === notebookRoot) {
      notebookRoot.insertBefore(wrapper, insertBeforeNode);
    } else {
      notebookRoot.appendChild(wrapper);
    }
  };

  if (isMdRendered) {
    const previewDiv = document.createElement("div");
    previewDiv.className = "markdown-preview";
    previewDiv.title = "ดับเบิลคลิกเพื่อแก้ไข Markdown";
    previewDiv.innerHTML = renderMarkdownToHtml(cellObj.code);
    previewDiv.addEventListener("dblclick", () => editMarkdownCell(cellObj.id));
    wrapper.appendChild(previewDiv);
    insertWrapper();
    updateCellCollapsedPreview(cellObj);
    return wrapper;
  }

  if (!isMd) {
    const codeHiddenBar = document.createElement("div");
    codeHiddenBar.className = "cell-code-hidden-bar";
    codeHiddenBar.title = "คลิกเพื่อแสดงช่องโค้ด";
    codeHiddenBar.onclick = () => toggleCellCodeCollapse(cellObj.id);
    const codeHiddenSpan = document.createElement("span");
    codeHiddenSpan.className = "cell-collapsed-text cell-code-hidden-text";
    const expandHint = document.createElement("span");
    expandHint.className = "cell-collapsed-badge";
    expandHint.textContent = "แสดงโค้ด";
    codeHiddenBar.append(codeHiddenSpan, expandHint);
    wrapper.appendChild(codeHiddenBar);
  }

  const sigBanner = document.createElement("div");
  sigBanner.className = "sig-banner";
  cellObj.sigBanner = sigBanner;

  const editorHost = document.createElement("div");
  editorHost.className = "cell-editor-host";
  const textarea = document.createElement("textarea");
  textarea.className = "fallback-editor";
  textarea.placeholder = isMd
    ? "# พิมพ์หัวข้อหรือคำอธิบาย Markdown ที่นี่ (กด Shift + Enter เพื่อแสดงผล)..."
    : isSql
      ? "-- พิมพ์ SQL query บนตัวแปร DataFrame/LazyFrame ที่มีอยู่ เช่น SELECT * FROM df LIMIT 20 (Shift + Enter เพื่อรัน)"
      : "# พิมพ์โค้ด Python + Polars ที่นี่ (กด Shift + Enter เพื่อรัน)...";
  textarea.value = cellObj.code || "";
  editorHost.appendChild(textarea);

  const output = document.createElement("div");
  output.className = "cell-output";
  if (!isMd && cellObj.lastResponse) renderOutputInto(output, cellObj.lastResponse);

  wrapper.append(sigBanner, editorHost);
  if (!isMd) wrapper.appendChild(output);
  insertWrapper();

  if (HAS_CODEMIRROR) {
    const cmMode = isMd
      ? null
      : isSql
        ? (CodeMirror.modes && CodeMirror.modes.sql ? "text/x-sql" : null)
        : { name: "python", version: 3, singleLineStringErrors: false };
    const cm = CodeMirror.fromTextArea(textarea, {
      mode: cmMode,
      theme: "dracula",
      lineNumbers: !isMd,
      lineWrapping: isMd,
      indentUnit: 4,
      tabSize: 4,
      indentWithTabs: false,
      matchBrackets: !isMd,
      autoCloseBrackets: true,
      viewportMargin: Infinity,
      extraKeys: isMd
        ? {
            "Shift-Enter": () => renderMarkdownCell(cellObj.id, true),
            "Ctrl-Enter": () => renderMarkdownCell(cellObj.id, false),
            "Cmd-Enter": () => renderMarkdownCell(cellObj.id, false),
            "Esc": () => renderMarkdownCell(cellObj.id, false)
          }
        : {
            "Shift-Enter": () => runCell(cellObj.id, true),
            "Ctrl-Enter": () => runCell(cellObj.id, false),
            "Cmd-Enter": () => runCell(cellObj.id, false),
            "Alt-F": () => formatCellById(cellObj.id),
            "Ctrl-Space": (ed) => openAutocompletePopup(ed, cellObj, true),
            "Ctrl-/": "toggleComment",
            "Cmd-/": "toggleComment",
            "Tab": (ed) => {
              if (ed.somethingSelected()) {
                ed.indentSelection("add");
                return;
              }
              const cur = ed.getCursor();
              const lineBefore = ed.getLine(cur.line).slice(0, cur.ch);
              if (/[A-Za-z0-9_."'(\u0e00-\u0e7f]$/.test(lineBefore)) {
                openAutocompletePopup(ed, cellObj, true);
              } else {
                ed.replaceSelection("    ", "end");
              }
            }
          }
    });

    function isInsideQuotes(str) {
      let q = null;
      for (let i = 0; i < str.length; i++) {
        const c = str[i];
        if (q) {
          if (c === "\\" && i + 1 < str.length) { i++; continue; }
          if (c === q) q = null;
        } else {
          if (c === "#") break;
          if (c === '"' || c === "'") q = c;
        }
      }
      return q !== null;
    }

    cm.on("focus", () => setActiveCell(cellObj.id));
    cm.on("blur", () => {
      setTimeout(() => setCellSignatureBanner(cellObj, null), 200);
    });
    cm.on("change", (ed, change) => {
      cellObj.code = cm.getValue();
      saveDraftToLocal();

      if (isMd) return;
      if (
        change.origin === "setValue" ||
        change.origin === "complete" ||
        change.origin === "undo" ||
        change.origin === "redo" ||
        change.origin === "+delete" ||
        change.origin === "paste"
      ) {
        return;
      }

      // ดักกรณี autoCloseBrackets แทรก "", '', () ซึ่งไม่ยิง inputRead
      const inserted = (change.text && change.text.length === 1) ? change.text[0] : "";
      if (inserted === '""' || inserted === "''" || inserted === "()") {
        clearTimeout(autoHintTimer);
        autoHintTimer = setTimeout(() => {
          if (ed.hasFocus()) openAutocompletePopup(ed, cellObj, false);
        }, 50);
      }
    });

    if (!isMd) {
      cm.on("inputRead", (ed, change) => {
        if (change.origin !== "+input") return;
        const typedChar = (change.text && change.text[0]) || "";
        const cur = ed.getCursor();
        const linePrefix = ed.getLine(cur.line).slice(0, cur.ch);

        const isTriggerSymbol =
          typedChar === "." ||
          typedChar === '"' ||
          typedChar === '""' ||
          typedChar === "'" ||
          typedChar === "''" ||
          typedChar === "(" ||
          typedChar === "()" ||
          typedChar === ",";

        if (ed.state.completionActive && !isTriggerSymbol) return;

        clearTimeout(autoHintTimer);
        const inQuotes = isInsideQuotes(linePrefix);
        const isTypingIdentifier =
          /\.[A-Za-z_]\w*$/.test(linePrefix) ||
          /[A-Za-z_\u0e00-\u0e7f][\w\u0e00-\u0e7f]+$/.test(linePrefix);

        if (isTriggerSymbol) {
          autoHintTimer = setTimeout(() => openAutocompletePopup(ed, cellObj, false), 45);
        } else if (inQuotes || isTypingIdentifier) {
          autoHintTimer = setTimeout(() => openAutocompletePopup(ed, cellObj, false), 70);
        }
      });
    }

    cellObj.cm = cm;
    setTimeout(() => cm.refresh(), 10);
  } else {
    cellObj.textarea = textarea;
    textarea.addEventListener("focus", () => setActiveCell(cellObj.id));
    textarea.addEventListener("input", () => {
      cellObj.code = textarea.value;
      saveDraftToLocal();
    });
    textarea.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && e.shiftKey) {
        e.preventDefault();
        if (isMd) renderMarkdownCell(cellObj.id, true);
        else runCell(cellObj.id, true);
      }
    });
  }
  updateCellCollapsedPreview(cellObj);
  return wrapper;
}

function remountSingleCell(cellObj) {
  const savedScrollY = window.scrollY;
  cellObj.code = getCellCode(cellObj);
  cellObj.cm = null;
  cellObj.textarea = null;
  cellObj.sigBanner = null;
  const oldDom = document.getElementById(cellObj.id);
  const nextSibling = oldDom ? oldDom.nextSibling : null;
  if (oldDom) oldDom.remove();
  mountCellDOM(cellObj, nextSibling);
  updateCollapseAllButtonLabel();
  window.scrollTo({ top: savedScrollY, behavior: "instant" });
}

function renderAllCells() {
  const savedScrollY = window.scrollY;
  cells.forEach((c) => {
    c.code = getCellCode(c);
    c.cm = null;
    c.textarea = null;
    c.sigBanner = null;
  });
  const root = document.getElementById("notebookCells");
  root.innerHTML = "";
  cells.forEach((cell) => mountCellDOM(cell));
  if (!activeCellId && cells.length > 0) setActiveCell(cells[0].id);
  updateCollapseAllButtonLabel();
  requestAnimationFrame(() => window.scrollTo({ top: savedScrollY, behavior: "instant" }));
}

function focusCell(cellObj) {
  if (!cellObj) return;
  setActiveCell(cellObj.id);
  if (cellObj.collapsed) return;
  if (cellObj.cm && !cellObj.codeCollapsed) cellObj.cm.focus();
  else if (cellObj.textarea && !cellObj.codeCollapsed) cellObj.textarea.focus();
}

function addCell(initialCode = "", cellType = "code") {
  const cell = {
    id: genId(),
    type: cellType,
    sqlVar: "sql_df",
    rendered: false,
    collapsed: false,
    codeCollapsed: false,
    code: initialCode,
    execCount: null,
    elapsedMs: null,
    lastResponse: null
  };
  cells.push(cell);
  mountCellDOM(cell);
  updateCollapseAllButtonLabel();
  focusCell(cell);
  saveDraftToLocal();
  return cell;
}

function addCellAfter(targetId, initialCode = "", cellType = "code") {
  const idx = cells.findIndex((c) => c.id === targetId);
  const cell = {
    id: genId(),
    type: cellType,
    sqlVar: "sql_df",
    rendered: false,
    collapsed: false,
    codeCollapsed: false,
    code: initialCode,
    execCount: null,
    elapsedMs: null,
    lastResponse: null
  };
  if (idx === -1) {
    cells.push(cell);
    mountCellDOM(cell);
  } else {
    cells.splice(idx + 1, 0, cell);
    const targetDom = document.getElementById(targetId);
    mountCellDOM(cell, targetDom ? targetDom.nextSibling : null);
  }
  updateCollapseAllButtonLabel();
  focusCell(cell);
  saveDraftToLocal();
  return cell;
}

function deleteCell(id) {
  if (runningCellId === id) {
    showToast("⏳ ไม่สามารถลบ Cell ที่กำลังรันอยู่ได้ กรุณากด ⏹ Stop ก่อนครับ");
    return;
  }
  const qIdx = executionQueue.indexOf(id);
  if (qIdx !== -1) {
    executionQueue.splice(qIdx, 1);
    updateQueueUI();
  }
  const savedScrollY = window.scrollY;
  if (cells.length <= 1) {
    cells[0].type = "code";
    cells[0].rendered = false;
    cells[0].collapsed = false;
    cells[0].codeCollapsed = false;
    cells[0].code = "";
    cells[0].execCount = null;
    cells[0].elapsedMs = null;
    cells[0].lastResponse = null;
    remountSingleCell(cells[0]);
    saveDraftToLocal();
    return;
  }
  const idx = cells.findIndex((c) => c.id === id);
  if (idx === -1) return;
  cells.splice(idx, 1);
  const dom = document.getElementById(id);
  if (dom) dom.remove();

  if (activeCellId === id) {
    const nextCell = cells[Math.min(idx, cells.length - 1)];
    if (nextCell) setActiveCell(nextCell.id);
  }
  updateCollapseAllButtonLabel();
  saveDraftToLocal();
  // รักษาตำแหน่ง Scroll ไม่ให้เด้งขึ้นบนสุด
  window.scrollTo({ top: savedScrollY, behavior: "instant" });
}

function moveCell(id, delta) {
  if (notifyBusyIfNeeded()) return;
  const idx = cells.findIndex((c) => c.id === id);
  const nextIdx = idx + delta;
  if (idx < 0 || nextIdx < 0 || nextIdx >= cells.length) return;
  const savedScrollY = window.scrollY;
  const [moved] = cells.splice(idx, 1);
  cells.splice(nextIdx, 0, moved);

  const root = document.getElementById("notebookCells");
  const movedDom = document.getElementById(moved.id);
  if (root && movedDom) {
    const nextSiblingCell = cells[nextIdx + 1];
    const refNode = nextSiblingCell ? document.getElementById(nextSiblingCell.id) : null;
    root.insertBefore(movedDom, refNode);
    if (moved.cm) setTimeout(() => moved.cm && moved.cm.refresh(), 10);
  }
  setActiveCell(moved.id);
  window.scrollTo({ top: savedScrollY, behavior: "instant" });
  saveDraftToLocal();
}

function clearExecutionQueue() {
  executionQueue = [];
  updateQueueUI();
}

async function executeCellNow(id) {
  const idx = cells.findIndex((c) => c.id === id);
  if (idx === -1) return false;
  const cell = cells[idx];

  if (cell.type === "markdown") {
    if (!cell.rendered) renderMarkdownCell(id, false);
    return true;
  }

  const code = getCellCode(cell);
  cell.code = code;

  const dom = document.getElementById(id);
  if (!dom) return false;
  const execBadge = dom.querySelector(".exec-count");
  const timeBadge = dom.querySelector(".exec-time");
  const outputEl = dom.querySelector(".cell-output");
  const runBtn = dom.querySelector('button[data-role="run-btn"]');

  softInterruptRequested = false;
  const topStopBtn = document.getElementById("btnStop");
  if (topStopBtn) topStopBtn.textContent = "⏹ Stop";
  runningCellId = id;
  runStartedAt = performance.now();
  dom.classList.add("running-cell");
  if (runBtn) {
    runBtn.disabled = true;
    runBtn.textContent = "⏳ กำลังรัน...";
  }
  if (execBadge) execBadge.textContent = "[*]";
  if (timeBadge) timeBadge.textContent = "กำลังรัน 0.0s";
  setBusyState(true, "กำลังประมวลผล... (0.0s)");

  outputEl.innerHTML = "";
  const banner = document.createElement("div");
  banner.className = "running-banner";
  const runTitle = cell.type === "sql" ? "กำลังประมวลผล Polars SQL..." : "กำลังประมวลผลโค้ด Python...";
  banner.innerHTML = `
    <div class="running-banner-left">
      <span class="spinner"></span>
      <span>${runTitle}</span>
      <span id="activeRunTimer" class="running-timer">0.0s</span>
      <span id="activeRunStats" class="running-stats">Kernel CPU: ${lastKernelMetrics.cpu.toFixed(1)}% · RAM: ${formatBytes(lastKernelMetrics.ramBytes)}</span>
    </div>
    <button id="activeStopBtn" class="warn" onclick="interruptKernel()">⏹ หยุดรัน (Soft Stop)</button>
  `;
  const liveWrap = document.createElement("div");
  liveWrap.className = "live-stream-wrap";
  outputEl.append(banner, liveWrap);

  let activeStdoutPre = null;
  let activeStderrPre = null;

  function appendLiveEvent(evt) {
    if (!evt || !evt.event) return;
    if (evt.event === "stream") {
      const isErr = evt.stream === "stderr";
      if (isErr) {
        if (!activeStderrPre) {
          activeStderrPre = document.createElement("pre");
          activeStderrPre.className = "stream-box stream-stderr";
          liveWrap.appendChild(activeStderrPre);
        }
        activeStderrPre.textContent += evt.text || "";
      } else {
        if (!activeStdoutPre) {
          activeStdoutPre = document.createElement("pre");
          activeStdoutPre.className = "stream-box";
          liveWrap.appendChild(activeStdoutPre);
        }
        activeStdoutPre.textContent += evt.text || "";
      }
    } else if (evt.event === "display") {
      activeStdoutPre = null;
      activeStderrPre = null;
      const node = renderRichItem(evt.item);
      if (node) liveWrap.appendChild(node);
    } else if (evt.event === "clear_output") {
      liveWrap.innerHTML = "";
      activeStdoutPre = null;
      activeStderrPre = null;
    }
  }

  clearInterval(runTimerInterval);
  runTimerInterval = setInterval(() => {
    const elapsedText = formatElapsedSec(performance.now() - runStartedAt);
    if (timeBadge) timeBadge.textContent = `กำลังรัน ${elapsedText}`;
    const timerEl = document.getElementById("activeRunTimer");
    if (timerEl) timerEl.textContent = elapsedText;
    document.getElementById("kernelStatusText").textContent = `กำลังประมวลผล... (${elapsedText})`;
  }, 100);

  await new Promise((r) => requestAnimationFrame(() => setTimeout(r, 0)));

  let succeeded = false;
  try {
    const reqBody = JSON.stringify({
      code,
      cell_type: cell.type || "code",
      sql_var: cell.sqlVar || "sql_df"
    });
    const res = await fetch("/api/run-stream", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: reqBody
    });

    let finalData = null;
    if (!res.ok) {
      finalData = await res.json().catch(() => ({
        ok: false,
        error: `HTTP ${res.status}: ไม่สามารถเชื่อมต่อคำสั่งรัน Cell ได้`
      }));
    } else if (res.body && typeof res.body.getReader === "function") {
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true }).replace(/\r\n/g, "\n");

        let sepIdx;
        while ((sepIdx = buffer.indexOf("\n\n")) !== -1) {
          const rawFrame = buffer.slice(0, sepIdx);
          buffer = buffer.slice(sepIdx + 2);
          const dataLines = rawFrame
            .split("\n")
            .filter((l) => l.startsWith("data:"))
            .map((l) => l.slice(5).trimStart());
          if (dataLines.length === 0) continue;
          const rawJson = dataLines.join("\n");
          try {
            const evt = JSON.parse(rawJson);
            if (evt.event === "done") {
              finalData = evt.payload || evt;
            } else {
              appendLiveEvent(evt);
            }
          } catch (_) {}
        }
      }
    }

    if (!finalData) {
      const fallbackRes = await fetch("/api/run", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: reqBody
      });
      finalData = await fallbackRes.json();
    }

    cell.execCount = finalData.execution_count || "-";
    cell.elapsedMs = finalData.elapsed_ms;
    cell.lastResponse = finalData;
    if (finalData.sql_var && cell.type === "sql") {
      cell.sqlVar = finalData.sql_var;
    }

    if (execBadge) execBadge.textContent = `[${cell.execCount}]`;
    if (timeBadge) timeBadge.textContent = finalData.elapsed_ms != null ? `${finalData.elapsed_ms} ms` : "";
    renderOutputInto(outputEl, finalData);

    if (Array.isArray(finalData.variables)) renderVariablesList(finalData.variables);

    succeeded = Boolean(finalData.ok);
    updateCellCollapsedPreview(cell);
    const statusMsg = succeeded
      ? "พร้อมทำงาน"
      : (finalData.interrupted ? "หยุดการประมวลผลแล้ว (ตัวแปรใน RAM ยังอยู่ครบ)" : "พบข้อผิดพลาดใน Cell");
    setBusyState(false, statusMsg, succeeded ? "" : (finalData.interrupted ? "" : "error"));
    pollSystemMetrics();
  } catch (err) {
    if (execBadge) execBadge.textContent = "[!]";
    if (timeBadge) timeBadge.textContent = "";
    const errData = { error: "เชื่อมต่อ Backend ไม่สำเร็จ: " + err.message };
    cell.lastResponse = errData;
    renderOutputInto(outputEl, errData);
    setBusyState(false, "การเชื่อมต่อขัดข้อง", "error");
  } finally {
    softInterruptRequested = false;
    const topStopBtnEnd = document.getElementById("btnStop");
    if (topStopBtnEnd) topStopBtnEnd.textContent = "⏹ Stop";
    clearInterval(runTimerInterval);
    runTimerInterval = null;
    runningCellId = null;
    dom.classList.remove("running-cell");
    if (runBtn) {
      runBtn.disabled = false;
      runBtn.textContent = "▶ Run";
    }
  }
  return succeeded;
}

async function drainExecutionQueue() {
  if (isQueueDraining) return;
  isQueueDraining = true;
  try {
    while (executionQueue.length > 0) {
      const nextId = executionQueue.shift();
      updateQueueUI();
      const ok = await executeCellNow(nextId);
      if (!ok && executionQueue.length > 0) {
        const dropped = executionQueue.length;
        clearExecutionQueue();
        showToast(`⚠️ หยุดคิวรันอัตโนมัติเนื่องจากพบข้อผิดพลาด (ยกเลิกอีก ${dropped} Cell ในคิว)`);
        break;
      }
    }
  } finally {
    isQueueDraining = false;
    updateQueueUI();
  }
}

function enqueueCellIds(ids) {
  let added = 0;
  ids.forEach((id) => {
    if (id !== runningCellId && !executionQueue.includes(id)) {
      executionQueue.push(id);
      added++;
    }
  });
  updateQueueUI();
  if (added > 0 && isBusy) {
    showToast(`📋 เพิ่มเข้าคิวรันแล้ว (รอในคิว ${executionQueue.length} Cell)`);
  }
  drainExecutionQueue();
}

async function runCell(id, moveNext = false) {
  const idx = cells.findIndex((c) => c.id === id);
  if (idx === -1) return false;
  const cell = cells[idx];

  if (cell.type === "markdown") {
    renderMarkdownCell(id, moveNext);
    return true;
  }

  if (moveNext) {
    if (idx + 1 < cells.length) focusCell(cells[idx + 1]);
    else addCell("", "code");
  }

  enqueueCellIds([id]);
  return true;
}

function runCellsAbove(targetId) {
  const idx = cells.findIndex((c) => c.id === targetId);
  if (idx <= 0) {
    showToast("ไม่มี Cell ด้านบนให้รัน");
    return;
  }
  enqueueCellIds(cells.slice(0, idx).map((c) => c.id));
}

function runCellsBelow(targetId) {
  const idx = cells.findIndex((c) => c.id === targetId);
  if (idx === -1) return;
  enqueueCellIds(cells.slice(idx).map((c) => c.id));
}

async function runAllCells() {
  enqueueCellIds(cells.map((c) => c.id));
}

async function restartAndRunAll() {
  const ok = await resetKernel();
  if (ok) {
    enqueueCellIds(cells.map((c) => c.id));
  }
}

async function interruptKernel(forceHard = false) {
  const hadQueue = executionQueue.length > 0;
  clearExecutionQueue();
  if (!isBusy) {
    if (hadQueue) showToast("⏹ ล้างคิวรันเรียบร้อย");
    return;
  }
  const shouldForce = Boolean(forceHard) || softInterruptRequested;
  const topBtn = document.getElementById("btnStop");
  const bannerBtn = document.getElementById("activeStopBtn");

  if (!shouldForce) {
    softInterruptRequested = true;
    if (topBtn) {
      topBtn.disabled = false;
      topBtn.textContent = "⚡ Force Kill";
    }
    if (bannerBtn) {
      bannerBtn.disabled = false;
      bannerBtn.textContent = "⚡ Force Kill (บังคับหยุด)";
    }
    document.getElementById("kernelStatusText").textContent = "กำลังส่ง Soft Interrupt (รักษาตัวแปรใน RAM)...";
    showToast("⏹ ส่ง Soft Interrupt แล้ว (ตัวแปรใน RAM ยังอยู่) — หากค้างใน C/Rust กด ⚡ Force Kill");
    try {
      await fetch("/api/interrupt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: false })
      });
    } catch (_) {}
  } else {
    if (topBtn) topBtn.disabled = true;
    if (bannerBtn) bannerBtn.disabled = true;
    document.getElementById("kernelStatusText").textContent = "กำลัง Force Kill และเริ่ม Kernel ใหม่...";
    showToast("⚡ กำลัง Force Kill โปรเซส Python และเริ่ม Kernel ใหม่...");
    try {
      await fetch("/api/interrupt", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ force: true })
      });
    } catch (_) {}
  }
}

async function resetKernel() {
  clearExecutionQueue();
  if (isBusy) await interruptKernel(true);
  setBusyState(true, "กำลังรีเซ็ต Kernel...");
  try {
    const res = await fetch("/api/reset", { method: "POST" });
    const data = await res.json();
    if (data.ok) {
      cells.forEach((c) => {
        c.code = getCellCode(c);
        c.execCount = null;
        c.elapsedMs = null;
        c.lastResponse = null;
      });
      renderAllCells();
      renderVariablesList([]);
      pollSystemMetrics();
      setBusyState(false, `รีเซ็ต Kernel สำเร็จ (Polars ${data.polars_version || ""})`);
      return true;
    } else {
      setBusyState(false, data.error || "รีเซ็ต Kernel ล้มเหลว", "error");
      return false;
    }
  } catch (err) {
    setBusyState(false, "รีเซ็ต Kernel ล้มเหลว: " + err.message, "error");
    return false;
  }
}

