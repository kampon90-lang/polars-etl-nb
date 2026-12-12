// ======================== SAVE / LOAD (.ipynb, .py, .json) ========================

function downloadTextFile(filename, content, mimeType) {
  const blob = new Blob([content], { type: mimeType });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function buildDefaultSaveName(ext) {
  if (currentNotebookStem) {
    return `${currentNotebookStem}.${ext}`;
  }
  const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
  return `polars-etl-${stamp}.${ext}`;
}

function splitNbLines(str) {
  const s = String(str || "");
  if (!s) return [];
  return s.split("\n").map((line, idx, arr) => (idx < arr.length - 1 ? line + "\n" : line));
}

function joinNbText(val) {
  if (Array.isArray(val)) return val.join("");
  return val != null ? String(val) : "";
}

function buildStaticHtmlTableFromDf(item) {
  const cols = item.columns || [];
  const dtypes = item.dtypes || [];
  const rows = item.rows || [];
  const ths = cols.map((c, i) => `<th><div>${escapeHtml(c)}</div><small style="opacity:.7;font-family:monospace;">${escapeHtml(dtypes[i] || "")}</small></th>`).join("");
  const trs = rows.map((r) => {
    const tds = r.map((v) => `<td>${v === null || v === undefined ? '<em style="opacity:.55">null</em>' : escapeHtml(typeof v === "object" ? JSON.stringify(v) : String(v))}</td>`).join("");
    return `<tr>${tds}</tr>`;
  }).join("");
  return `<table><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table>`;
}

function richItemToNbOutput(item, outputType = "display_data", execCount = null) {
  if (!item || !item.kind || item.kind === "none") return null;
  if (item.kind === "stdout") {
    return { output_type: "stream", name: "stdout", text: splitNbLines(item.text || "") };
  }

  const data = {};
  if (item.kind === "dataframe") {
    const [rCnt, cCnt] = item.shape || [(item.rows || []).length, (item.columns || []).length];
    data["application/vnd.polars-etl.dataframe+json"] = item;
    data["text/html"] = splitNbLines(buildStaticHtmlTableFromDf(item));
    data["text/plain"] = [`${item.engine || "DataFrame"} (${rCnt} x ${cCnt})`];
  } else if (item.kind === "lazyframe") {
    data["application/vnd.polars-etl.lazyframe+json"] = item;
    data["text/plain"] = [`<Polars LazyFrame (${(item.columns || []).length} cols)>`];
  } else if (item.kind === "vegalite") {
    data["application/vnd.vegalite.v5+json"] = item.spec || {};
    data["text/plain"] = ["<Vega-Lite Chart>"];
  } else if (item.kind === "map") {
    data["application/vnd.polars-etl.map+json"] = item;
    data["text/plain"] = [`<MapView points=${(item.points || []).length}>`];
  } else if (item.kind === "image") {
    const mime = item.mime || "image/png";
    data[mime] = item.data || "";
    data["text/plain"] = [`<Image ${mime}>`];
  } else if (item.kind === "svg") {
    data["image/svg+xml"] = splitNbLines(item.svg || "");
    data["text/plain"] = ["<SVG>"];
  } else if (item.kind === "markdown") {
    data["text/markdown"] = splitNbLines(item.text || "");
    data["text/plain"] = splitNbLines(item.text || "");
  } else if (item.kind === "html") {
    data["text/html"] = splitNbLines(item.html || "");
    data["text/plain"] = ["<HTML>"];
  } else if (item.kind === "text") {
    data["text/plain"] = splitNbLines(item.text != null ? String(item.text) : "");
  } else {
    return null;
  }

  const outObj = { output_type: outputType, data, metadata: {} };
  if (outputType === "execute_result") {
    outObj.execution_count = typeof execCount === "number" ? execCount : null;
  }
  return outObj;
}

function serializeCellOutputsToNbformat(lastResponse, execCount) {
  if (!lastResponse) return [];
  const outputs = [];
  if (Array.isArray(lastResponse.displays)) {
    lastResponse.displays.forEach((item) => {
      const converted = richItemToNbOutput(item, "display_data", execCount);
      if (converted) outputs.push(converted);
    });
  }
  if (lastResponse.stdout) {
    outputs.push({ output_type: "stream", name: "stdout", text: splitNbLines(lastResponse.stdout) });
  }
  if (lastResponse.stderr) {
    outputs.push({ output_type: "stream", name: "stderr", text: splitNbLines(lastResponse.stderr) });
  }
  if (lastResponse.error) {
    const errText = String(lastResponse.error);
    const lines = errText.split("\n");
    const lastLine = lines.filter((l) => l.trim()).pop() || "Error";
    outputs.push({
      output_type: "error",
      ename: lastLine.split(":")[0] || "Error",
      evalue: lastLine,
      traceback: splitNbLines(errText)
    });
  }
  if (lastResponse.result && lastResponse.result.kind && lastResponse.result.kind !== "none") {
    const converted = richItemToNbOutput(lastResponse.result, "execute_result", execCount);
    if (converted) outputs.push(converted);
  }
  return outputs;
}

function nbDataToRichItem(data) {
  if (!data || typeof data !== "object") return null;
  if (data["application/vnd.polars-etl.dataframe+json"]) {
    return Object.assign({}, data["application/vnd.polars-etl.dataframe+json"], { _from_saved_ipynb: true });
  }
  if (data["application/vnd.polars-etl.lazyframe+json"]) {
    return data["application/vnd.polars-etl.lazyframe+json"];
  }
  if (data["application/vnd.polars-etl.map+json"]) {
    return data["application/vnd.polars-etl.map+json"];
  }
  const vegaKey = Object.keys(data).find((k) => k.startsWith("application/vnd.vegalite."));
  if (vegaKey && data[vegaKey]) {
    return { kind: "vegalite", spec: data[vegaKey] };
  }
  if (data["image/svg+xml"]) {
    return { kind: "svg", svg: joinNbText(data["image/svg+xml"]) };
  }
  for (const mime of ["image/png", "image/jpeg", "image/webp", "image/gif"]) {
    if (data[mime]) {
      return { kind: "image", mime, data: joinNbText(data[mime]).replace(/\s+/g, "") };
    }
  }
  if (data["text/markdown"]) {
    return { kind: "markdown", text: joinNbText(data["text/markdown"]) };
  }
  if (data["text/html"]) {
    return { kind: "html", html: joinNbText(data["text/html"]) };
  }
  if (data["text/plain"]) {
    return { kind: "text", text: joinNbText(data["text/plain"]) };
  }
  return null;
}

function deserializeNbformatOutputs(nbOutputs, execCount) {
  if (!Array.isArray(nbOutputs) || nbOutputs.length === 0) return null;
  const displays = [];
  let stdout = "";
  let stderr = "";
  let error = null;
  let result = { kind: "none" };

  nbOutputs.forEach((o) => {
    if (!o || !o.output_type) return;
    if (o.output_type === "stream") {
      const txt = joinNbText(o.text);
      if (o.name === "stderr") stderr += txt;
      else stdout += txt;
    } else if (o.output_type === "error") {
      const tb = Array.isArray(o.traceback) ? o.traceback.join("\n").replace(/\x1b\[[0-9;]*m/g, "") : "";
      error = tb || `${o.ename || "Error"}: ${o.evalue || ""}`;
    } else if (o.output_type === "display_data") {
      const item = nbDataToRichItem(o.data);
      if (item) displays.push(item);
    } else if (o.output_type === "execute_result") {
      const item = nbDataToRichItem(o.data);
      if (item) result = item;
    }
  });

  if (!stdout && !stderr && !error && displays.length === 0 && result.kind === "none") {
    return null;
  }
  return {
    ok: !error,
    execution_count: execCount,
    elapsed_ms: null,
    stdout,
    stderr,
    error,
    displays,
    result
  };
}

function buildIpynbJsonString() {
  const nb = {
    nbformat: 4,
    nbformat_minor: 5,
    metadata: {
      kernelspec: { display_name: "Python 3 (Polars ETL)", language: "python", name: "python3" },
      language_info: { name: "python", version: "3.12" }
    },
    cells: cells.map((c) => {
      const code = getCellCode(c);
      const lines = splitNbLines(code);
      if (c.type === "markdown") {
        const mdMeta = {};
        if (c.collapsed) mdMeta.polars_etl_collapsed = true;
        return {
          id: c.id,
          cell_type: "markdown",
          metadata: mdMeta,
          source: lines
        };
      }
      const execCount = typeof c.execCount === "number" ? c.execCount : null;
      const meta = {};
      if (c.type === "sql") {
        meta.polars_etl_type = "sql";
        meta.sql_var = c.sqlVar || "sql_df";
      }
      if (c.collapsed) meta.polars_etl_collapsed = true;
      if (c.codeCollapsed) meta.polars_etl_code_collapsed = true;
      return {
        id: c.id,
        cell_type: "code",
        execution_count: execCount,
        metadata: meta,
        outputs: serializeCellOutputsToNbformat(c.lastResponse, execCount),
        source: lines
      };
    })
  };
  return JSON.stringify(nb, null, 2);
}

async function saveTextWithDialog(defaultFilename, extension, content, mimeType) {
  if (isSavingFile) return null;
  isSavingFile = true;
  try {
    const res = await fetch("/api/save-file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        default_name: defaultFilename,
        extension,
        content,
        initial_dir: lastSaveDir
      })
    });
    const data = await res.json();

    if (data.ok) {
      if (data.cancelled) {
        if (!isBusy) setBusyState(false, "ยกเลิกการบันทึกไฟล์");
        return null;
      }
      if (data.parent_dir) lastSaveDir = data.parent_dir;
      if (data.name && (extension === "ipynb" || extension === "py")) {
        currentNotebookStem = data.name.replace(/\.[^.]+$/, "") || currentNotebookStem;
      }
      if (extension === "ipynb" && data.path) {
        currentNotebookPath = data.path;
        markDirty(false);
      }
      if (!isBusy) setBusyState(false, `บันทึกไฟล์ ${data.name} สำเร็จ`);
      showToast(`💾 บันทึกไฟล์สำเร็จ: ${data.path}`);
      return data;
    }

    if (data.fallback_browser) {
      if (typeof window.showSaveFilePicker === "function") {
        try {
          const desc = extension === "ipynb"
            ? "Jupyter Notebook"
            : extension === "py"
              ? "Python Script"
              : "HTML File";
          const handle = await window.showSaveFilePicker({
            suggestedName: defaultFilename,
            types: [{
              description: desc,
              accept: { [mimeType.split(";")[0]]: ["." + extension] }
            }]
          });
          const writable = await handle.createWritable();
          await writable.write(content);
          await writable.close();
          if (extension === "ipynb") markDirty(false);
          if (!isBusy) setBusyState(false, `บันทึกไฟล์ ${handle.name} สำเร็จ`);
          showToast(`💾 บันทึกไฟล์สำเร็จ: ${handle.name}`);
          return { ok: true, name: handle.name };
        } catch (err) {
          if (err && err.name === "AbortError") return null;
        }
      }
      downloadTextFile(defaultFilename, content, mimeType);
      if (extension === "ipynb") markDirty(false);
      if (!isBusy) setBusyState(false, `ดาวน์โหลด ${defaultFilename} แล้ว`);
      return { ok: true, name: defaultFilename };
    }

    alert(data.error || "บันทึกไฟล์ไม่สำเร็จ");
    return null;
  } catch (err) {
    alert("เกิดข้อผิดพลาดขณะบันทึกไฟล์: " + err.message);
    return null;
  } finally {
    isSavingFile = false;
  }
}

async function saveCurrentNotebook(forceDialog = false) {
  const content = buildIpynbJsonString();
  if (!forceDialog && currentNotebookPath && currentNotebookPath.toLowerCase().endsWith(".ipynb")) {
    if (isSavingFile) return;
    isSavingFile = true;
    try {
      const res = await fetch("/api/save-file-direct", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: currentNotebookPath, content })
      });
      const data = await res.json();
      if (data.ok) {
        markDirty(false);
        if (!isBusy) setBusyState(false, `บันทึกทับ ${data.name} เรียบร้อย`);
        showToast(`💾 บันทึกทับแล้ว: ${data.name}`);
        return;
      }
      alert(data.error || "บันทึกทับไฟล์เดิมไม่สำเร็จ");
    } catch (err) {
      alert("เกิดข้อผิดพลาดขณะบันทึกทับ: " + err.message);
    } finally {
      isSavingFile = false;
    }
    return;
  }
  await saveIpynb(true);
}

async function saveIpynb(forceDialog = true) {
  if (!forceDialog && currentNotebookPath && currentNotebookPath.toLowerCase().endsWith(".ipynb")) {
    return saveCurrentNotebook(false);
  }
  const defaultName = buildDefaultSaveName("ipynb");
  await saveTextWithDialog(
    defaultName,
    "ipynb",
    buildIpynbJsonString(),
    "application/x-ipynb+json;charset=utf-8"
  );
}

async function exportPyScript() {
  const header = ["# -*- coding: utf-8 -*-", "# Exported from Polars ETL Notebook", "import polars as pl", ""].join("\n");
  const blocks = cells.map((c, i) => {
    const raw = getCellCode(c).trim();
    if (c.type === "markdown") {
      const commented = raw.split("\n").map((l) => (l ? `# ${l}` : "#")).join("\n");
      return `# %% [markdown]\n${commented}\n`;
    }
    if (c.type === "sql") {
      const vname = c.sqlVar || "sql_df";
      const safeSql = raw.replace(/"""/g, '\\"\\"\\"');
      return `# %% [Cell ${i + 1} - SQL -> ${vname}]\n_sql_ctx = pl.SQLContext()\nfor _k, _v in list(globals().items()):\n    if not _k.startswith("_") and isinstance(_v, (pl.DataFrame, pl.LazyFrame)):\n        _sql_ctx.register(_k, _v)\n${vname} = _sql_ctx.execute("""\n${safeSql}\n""", eager=True)\n${vname}\n`;
    }
    return `# %% [Cell ${i + 1}]\n${raw}\n`;
  });
  const defaultName = buildDefaultSaveName("py");
  await saveTextWithDialog(
    defaultName,
    "py",
    header + "\n" + blocks.join("\n"),
    "text/x-python;charset=utf-8"
  );
}

function applyLoadedNotebookText(text, fileName, fullPath = null, parentDir = null) {
  const lower = (fileName || "").toLowerCase();
  let loadedItems = [];

  if (lower.endsWith(".py")) {
    const regex = /^#\s*%%(.*)$/gm;
    let match;
    const markers = [];
    while ((match = regex.exec(text)) !== null) {
      markers.push({ index: match.index, end: regex.lastIndex, header: match[1] || "" });
    }
    if (markers.length === 0) {
      loadedItems.push({ type: "code", rendered: false, code: text.trim() });
    } else {
      markers.forEach((m, idx) => {
        const sliceEnd = idx + 1 < markers.length ? markers[idx + 1].index : text.length;
        const body = text.slice(m.end, sliceEnd).trim();
        const isMd = /\[markdown\]|\bmarkdown\b/i.test(m.header);
        if (isMd) {
          const unprefixed = body.split("\n").map((l) => l.replace(/^#\s?/, "")).join("\n");
          loadedItems.push({ type: "markdown", rendered: true, code: unprefixed });
        } else {
          loadedItems.push({ type: "code", rendered: false, code: body });
        }
      });
    }
  } else {
    const parsed = JSON.parse(text);
    if (Array.isArray(parsed.cells)) {
      loadedItems = parsed.cells
        .filter((item) => !item.cell_type || item.cell_type === "code" || item.cell_type === "markdown")
        .map((item) => {
          let src = "";
          if (Array.isArray(item.source)) src = item.source.join("");
          else if (typeof item.source === "string") src = item.source;
          else if (typeof item.code === "string") src = item.code;
          const isMd = item.cell_type === "markdown" || item.type === "markdown";
          const isSql = !isMd && item.metadata && item.metadata.polars_etl_type === "sql";
          const execCount = typeof item.execution_count === "number" ? item.execution_count : null;
          const restoredResp = !isMd ? deserializeNbformatOutputs(item.outputs, execCount) : null;
          return {
            type: isMd ? "markdown" : (isSql ? "sql" : "code"),
            sqlVar: (item.metadata && item.metadata.sql_var) || "sql_df",
            rendered: isMd,
            collapsed: Boolean(item.metadata && item.metadata.polars_etl_collapsed),
            codeCollapsed: Boolean(!isMd && item.metadata && item.metadata.polars_etl_code_collapsed),
            code: src,
            execCount,
            lastResponse: restoredResp
          };
        });
    } else {
      throw new Error("โครงสร้างไฟล์ไม่ใช่ .ipynb หรือ .json ที่รองรับ");
    }
  }

  if (loadedItems.length === 0) loadedItems = [{ type: "code", sqlVar: "sql_df", rendered: false, code: "" }];
  clearExecutionQueue();
  cells = loadedItems.map((item) => ({
    id: genId(),
    type: item.type,
    sqlVar: item.sqlVar || "sql_df",
    rendered: Boolean(item.rendered),
    collapsed: Boolean(item.collapsed),
    codeCollapsed: Boolean(item.codeCollapsed),
    code: item.code,
    execCount: item.execCount != null ? item.execCount : null,
    elapsedMs: null,
    lastResponse: item.lastResponse || null
  }));
  currentNotebookStem = (fileName || "").replace(/\.[^.]+$/, "") || null;
  currentNotebookPath = (fullPath && lower.endsWith(".ipynb")) ? fullPath : null;
  if (parentDir) lastSaveDir = parentDir;
  activeCellId = cells[0].id;
  renderAllCells();
  saveDraftToLocal(false);
  markDirty(false);
  setBusyState(false, `เปิดไฟล์ ${fileName} สำเร็จ`);
  showToast(`📂 เปิดไฟล์ ${fileName} แล้ว${currentNotebookPath ? " (กด Ctrl+S บันทึกทับได้ทันที)" : ""}`);
}

async function openNotebookSmart() {
  try {
    const res = await fetch("/api/open-notebook", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initial_dir: lastSaveDir || null })
    });
    const data = await res.json();
    if (data.ok) {
      if (data.cancelled) return;
      applyLoadedNotebookText(data.content || "", data.name || "notebook.ipynb", data.path, data.parent_dir);
      return;
    }
    if (data.fallback_browser) {
      document.getElementById("nbFileInput").click();
      return;
    }
    alert(data.error || "เปิดไฟล์ Notebook ไม่สำเร็จ");
  } catch (_) {
    document.getElementById("nbFileInput").click();
  }
}

function loadNotebookFile(event) {
  const file = event.target.files[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = (e) => {
    try {
      applyLoadedNotebookText(String(e.target.result || ""), file.name, null, null);
    } catch (err) {
      alert("ไม่สามารถเปิดไฟล์ได้: " + err.message);
    } finally {
      event.target.value = "";
    }
  };
  reader.readAsText(file, "UTF-8");
}

