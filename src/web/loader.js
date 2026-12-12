// ======================== DATA LOADER MODAL ========================

function openLoaderModal() {
  document.getElementById("loaderModal").classList.add("open");
  browseDir(document.getElementById("fsCurrentPath").value || "");
}

function closeLoaderModal() {
  document.getElementById("loaderModal").classList.remove("open");
}

async function pickNativeFile() {
  const btn = document.getElementById("btnNativePick");
  const barBtn = document.getElementById("btnPathBarBrowse");
  const origText = btn.textContent;
  btn.disabled = true;
  if (barBtn) barBtn.disabled = true;
  btn.textContent = "⏳ กำลังเปิดหน้าต่าง Browse...";

  try {
    const initDir = document.getElementById("fsCurrentPath").value.trim();
    const res = await fetch("/api/pick-file", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ initial_dir: initDir || null })
    });
    const data = await res.json();
    if (!data.ok) {
      alert(data.error || "เปิดหน้าต่าง Browse ไฟล์ไม่สำเร็จ");
      return;
    }
    if (!data.cancelled && data.path) {
      await selectDataFile(data.path, data.name || "data.csv");
      if (data.parent_dir) await browseDir(data.parent_dir);
    }
  } catch (err) {
    alert("เกิดข้อผิดพลาดในการเปิดหน้าต่าง Browse: " + err.message);
  } finally {
    btn.disabled = false;
    if (barBtn) barBtn.disabled = false;
    btn.textContent = origText;
  }
}

async function browseDir(pathStr = "") {
  try {
    const q = pathStr ? `?path=${encodeURIComponent(pathStr)}` : "";
    const res = await fetch(`/api/fs${q}`);
    const data = await res.json();

    const scWrap = document.getElementById("fsShortcuts");
    scWrap.innerHTML = "";
    (data.shortcuts || []).forEach((sc) => {
      const btn = document.createElement("button");
      btn.textContent = sc.label;
      btn.onclick = () => browseDir(sc.path);
      scWrap.appendChild(btn);
    });

    if (!data.ok) {
      alert(data.error || "เปิดโฟลเดอร์ไม่สำเร็จ");
      return;
    }

    document.getElementById("fsCurrentPath").value = data.current_path || "";
    currentBrowseParent = data.parent_path || null;

    if (data.selected_file && data.selected_file.path) {
      await selectDataFile(data.selected_file.path, data.selected_file.name);
    }

    const listEl = document.getElementById("fsEntriesList");
    listEl.innerHTML = "";
    const currentSel = document.getElementById("selectedFilePath").value.trim();

    if (!data.entries || data.entries.length === 0) {
      listEl.innerHTML = `<div style="padding:16px;text-align:center;color:var(--text-muted);">ไม่พบโฟลเดอร์หรือไฟล์ข้อมูลที่รองรับในตำแหน่งนี้</div>`;
      return;
    }

    data.entries.forEach((entry) => {
      const row = document.createElement("div");
      row.className = "fs-item" + (currentSel && entry.path === currentSel ? " selected" : "");
      const left = document.createElement("span");
      const isGis = /\.(shp|geojson|gpkg)$/i.test(entry.name);
      left.textContent = (entry.is_dir ? "📁 " : (isGis ? "🗺 " : "📄 ")) + entry.name;
      const right = document.createElement("span");
      right.style.color = "var(--text-muted)";
      right.style.fontFamily = "var(--font-mono)";
      right.style.fontSize = "0.75rem";
      right.textContent = entry.is_dir ? "เปิดโฟลเดอร์ →" : formatBytes(entry.size_bytes);
      row.append(left, right);

      row.onclick = () => {
        if (entry.is_dir) {
          browseDir(entry.path);
        } else {
          listEl.querySelectorAll(".fs-item").forEach((el) => el.classList.remove("selected"));
          row.classList.add("selected");
          selectDataFile(entry.path, entry.name);
        }
      };
      listEl.appendChild(row);
    });
  } catch (err) {
    alert("สำรวจโฟลเดอร์ไม่สำเร็จ: " + err.message);
  }
}

function browseParentDir() {
  if (currentBrowseParent) browseDir(currentBrowseParent);
}

function onManualFilePathInput(rawVal) {
  const cleaned = rawVal.trim().replace(/^r["']|["']$/g, "");
  if (!cleaned) return;
  const parts = cleaned.split(/[\\/]/);
  const fname = parts[parts.length - 1] || "data.csv";
  updateLoaderFieldsByFilename(cleaned, fname, false);
}

async function handleFileUpload(file) {
  if (!file) return;
  setBusyState(true, `กำลังอัปโหลด ${file.name}...`);
  try {
    const fd = new FormData();
    fd.append("file", file);
    const res = await fetch("/api/upload", { method: "POST", body: fd });
    const data = await res.json();
    if (!data.ok) {
      alert(data.error || "อัปโหลดไฟล์ล้มเหลว");
      setBusyState(false, "อัปโหลดล้มเหลว", "error");
      return;
    }
    setBusyState(false, `อัปโหลด ${data.name} สำเร็จ`);
    await selectDataFile(data.path, data.name);
  } catch (err) {
    setBusyState(false, "อัปโหลดล้มเหลว", "error");
    alert("อัปโหลดไฟล์ล้มเหลว: " + err.message);
  }
}

async function updateLoaderFieldsByFilename(fullPath, fileName, fetchSheets = true) {
  const lower = fileName.toLowerCase();
  const isGis = /\.(shp|geojson|gpkg)$/.test(lower);
  const stem = fileName.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9_]/g, "_").replace(/^(\d)/, "_$1");
  if (stem && stem !== "_" && !/^_+$/.test(stem)) {
    const prefix = isGis ? "gdf_" : "df_";
    document.getElementById("loaderVarName").value = `${prefix}${stem.toLowerCase().slice(0, 18)}`;
  }

  const isCsv = /\.(csv|tsv|txt)$/.test(lower);
  const isExcel = /\.(xlsx|xls)$/.test(lower);

  document.getElementById("execModeField").style.display = isGis ? "none" : "flex";
  document.getElementById("csvSepField").style.display = isCsv ? "flex" : "none";
  document.getElementById("csvEncField").style.display = isCsv ? "flex" : "none";
  document.getElementById("csvSchemaField").style.display = isCsv ? "flex" : "none";
  document.getElementById("excelSheetField").style.display = isExcel ? "flex" : "none";

  if (lower.endsWith(".tsv")) document.getElementById("loaderCsvSep").value = "TAB";

  if (isExcel && fetchSheets) {
    const sheetSel = document.getElementById("loaderExcelSheet");
    sheetSel.innerHTML = `<option value="">กำลังอ่านรายชื่อ Sheet...</option>`;
    try {
      const res = await fetch("/api/excel-sheets", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: fullPath })
      });
      const data = await res.json();
      sheetSel.innerHTML = "";
      if (data.ok && data.sheets && data.sheets.length > 0) {
        data.sheets.forEach((sh) => {
          const opt = document.createElement("option");
          opt.value = sh;
          opt.textContent = sh;
          sheetSel.appendChild(opt);
        });
      } else {
        sheetSel.innerHTML = `<option value="">Sheet แรก (ค่าเริ่มต้น)</option>`;
      }
    } catch (_) {
      sheetSel.innerHTML = `<option value="">Sheet แรก (ค่าเริ่มต้น)</option>`;
    }
  }
}

async function selectDataFile(fullPath, fileName) {
  document.getElementById("selectedFilePath").value = fullPath;
  await updateLoaderFieldsByFilename(fullPath, fileName, true);
}

async function insertLoaderCode(runImmediately) {
  const rawInput = document.getElementById("selectedFilePath").value.trim();
  const filePath = rawInput.replace(/^r["']|["']$/g, "");
  if (!filePath) {
    alert("กรุณากดปุ่ม Browse เลือกไฟล์ข้อมูลก่อนครับ");
    return;
  }

  const varName = (document.getElementById("loaderVarName").value.trim() || "df").replace(/\s+/g, "_");
  const mode = document.getElementById("loaderExecMode").value;
  const lower = filePath.toLowerCase();
  const safeRawPath = `r"${filePath.replace(/"/g, '\\"')}"`;

  let snippet = "";
  let previewExpr = varName;

  if (/\.(shp|geojson|gpkg)$/.test(lower)) {
    snippet = `${varName} = gpd.read_file(${safeRawPath})`;
    previewExpr = varName;
  } else if (/\.(csv|tsv|txt)$/.test(lower)) {
    const sep = document.getElementById("loaderCsvSep").value;
    const enc = document.getElementById("loaderCsvEnc").value;
    const schemaMode = document.getElementById("loaderCsvSchema").value;
    const sepLiteral = sep === "TAB" ? '"\\t"' : `"${sep}"`;

    let extraArgs = "";
    let postChain = "";
    if (schemaMode === "full") {
      extraArgs += ", infer_schema_length=100000";
    } else if (schemaMode === "safe_str") {
      extraArgs += ", infer_schema=False";
      postChain = ".with_columns(pl.all().str.strip_chars())";
    } else if (schemaMode === "ignore_err") {
      extraArgs += ", infer_schema_length=100000, ignore_errors=True";
    }

    if (enc === "cp874") {
      snippet = `${varName} = read_csv_encoded(${safeRawPath}, encoding="cp874", separator=${sepLiteral}${extraArgs})${postChain}`;
      if (mode === "lazy") snippet += ".lazy()";
    } else {
      const fn = mode === "lazy" ? "pl.scan_csv" : "pl.read_csv";
      const encArg = enc === "utf8-lossy" ? `, encoding="utf8-lossy"` : "";
      snippet = `${varName} = ${fn}(${safeRawPath}, separator=${sepLiteral}${encArg}${extraArgs})${postChain}`;
    }
    previewExpr = mode === "lazy" ? `${varName}.head(100).collect()` : varName;
  } else if (/\.(xlsx|xls)$/.test(lower)) {
    const sheetName = document.getElementById("loaderExcelSheet").value;
    const sheetArg = sheetName ? `, sheet_name="${sheetName.replace(/"/g, '\\"')}"` : "";
    snippet = `${varName} = pl.read_excel(${safeRawPath}${sheetArg})`;
    if (mode === "lazy") snippet += ".lazy()";
    previewExpr = mode === "lazy" ? `${varName}.head(100).collect()` : varName;
  } else if (/\.(parquet|pq)$/.test(lower)) {
    const fn = mode === "lazy" ? "pl.scan_parquet" : "pl.read_parquet";
    snippet = `${varName} = ${fn}(${safeRawPath})`;
    previewExpr = mode === "lazy" ? `${varName}.head(100).collect()` : varName;
  } else if (/\.(ndjson|jsonl)$/.test(lower)) {
    const fn = mode === "lazy" ? "pl.scan_ndjson" : "pl.read_ndjson";
    snippet = `${varName} = ${fn}(${safeRawPath})`;
    previewExpr = mode === "lazy" ? `${varName}.head(100).collect()` : varName;
  } else {
    snippet = `${varName} = pl.read_json(${safeRawPath})`;
  }

  const fullCode = `${snippet}\n${previewExpr}`;

  closeLoaderModal();
  const targetCell = activeCellId ? addCellAfter(activeCellId, fullCode, "code") : addCell(fullCode, "code");
  if (runImmediately) await runCell(targetCell.id, false);
}

