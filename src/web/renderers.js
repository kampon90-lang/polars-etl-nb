// ======================== OUTPUT, TABLE, VEGA-LITE & LEAFLET RENDERING ========================

function isNumericDtype(dtype) {
  return /^(Int|UInt|Float|Decimal|int|uint|float)/i.test(dtype || "");
}

async function exportDataFrame(varName, format) {
  if (notifyBusyIfNeeded()) return;
  setBusyState(true, `กำลังเลือกตำแหน่งบันทึกไฟล์ .${format}...`);
  try {
    const res = await fetch("/api/export", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        var_name: varName || "__last_df__",
        format,
        initial_dir: lastSaveDir
      })
    });
    const contentType = (res.headers.get("content-type") || "").toLowerCase();

    if (contentType.includes("application/json")) {
      const data = await res.json();
      if (!res.ok || !data.ok) {
        alert(data.error || "ส่งออกไฟล์ไม่สำเร็จ");
        setBusyState(false, "ส่งออกไฟล์ล้มเหลว", "error");
        return;
      }
      if (data.cancelled) {
        setBusyState(false, "ยกเลิกการส่งออกไฟล์");
        return;
      }
      if (data.parent_dir) lastSaveDir = data.parent_dir;
      const rowInfo = typeof data.rows === "number" ? ` (${data.rows.toLocaleString()} แถว)` : "";
      setBusyState(false, `ส่งออก ${data.name}${rowInfo} สำเร็จ`);
      showToast(`💾 ส่งออกไฟล์สำเร็จ: ${data.path}`);
      return;
    }

    if (!res.ok) {
      const errJson = await res.json().catch(() => ({}));
      alert(errJson.error || "ส่งออกไฟล์ไม่สำเร็จ");
      setBusyState(false, "ส่งออกไฟล์ล้มเหลว", "error");
      return;
    }

    // กรณี Linux Headless ไม่มี GUI -> ดาวน์โหลดผ่านเบราว์เซอร์แทน
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const cleanName = (!varName || varName === "__last_df__") ? "polars_export" : varName;
    a.href = url;
    a.download = `${cleanName}.${format}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
    setBusyState(false, `ส่งออก ${cleanName}.${format} สำเร็จ`);
  } catch (err) {
    setBusyState(false, "ส่งออกไฟล์ล้มเหลว", "error");
    alert("ส่งออกไฟล์ล้มเหลว: " + err.message);
  }
}

function copyTextToClipboard(text, okMsg = "คัดลอกลงคลิปบอร์ดแล้ว") {
  if (navigator.clipboard && navigator.clipboard.writeText) {
    navigator.clipboard.writeText(text).then(() => showToast(okMsg)).catch(() => {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      ta.remove();
      showToast(okMsg);
    });
  } else {
    const ta = document.createElement("textarea");
    ta.value = text;
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
    showToast(okMsg);
  }
}

function buildMarkdownTable(columns, rows) {
  const escCell = (v) => (v === null || v === undefined ? "" : String(typeof v === "object" ? JSON.stringify(v) : v).replace(/\|/g, "\\|").replace(/\n/g, " "));
  const header = "| " + columns.map(escCell).join(" | ") + " |";
  const sep = "| " + columns.map(() => "---").join(" | ") + " |";
  const body = rows.map((r) => "| " + r.map(escCell).join(" | ") + " |").join("\n");
  return header + "\n" + sep + (body ? "\n" + body : "");
}

function renderProfileTableNode(profData, onClose) {
  const panel = document.createElement("div");
  panel.className = "profile-panel";

  const hdr = document.createElement("div");
  hdr.className = "profile-header";
  const [rCnt, cCnt] = profData.shape || [0, 0];
  const title = document.createElement("span");
  title.textContent = `📊 DataFrame Profile — ${rCnt.toLocaleString()} แถว × ${cCnt.toLocaleString()} คอลัมน์ · RAM: ${profData.memory_human || "-"}`;
  const btnClose = document.createElement("button");
  btnClose.textContent = "✕ ซ่อน Profile";
  btnClose.style.padding = "2px 8px";
  btnClose.style.fontSize = "0.73rem";
  btnClose.onclick = onClose;
  hdr.append(title, btnClose);
  panel.appendChild(hdr);

  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  wrap.style.maxHeight = "300px";

  const tbl = document.createElement("table");
  tbl.className = "df-table";
  tbl.innerHTML = `<thead><tr>
    <th>คอลัมน์</th><th>ชนิดข้อมูล</th><th class="num-cell">Non-Null</th>
    <th>Null (%)</th><th class="num-cell">Unique</th><th class="num-cell">Min</th>
    <th class="num-cell">Mean</th><th class="num-cell">Median</th><th class="num-cell">Max</th>
    <th>ตัวอย่างค่า</th>
  </tr></thead>`;
  const tb = document.createElement("tbody");
  (profData.profiles || []).forEach((p) => {
    const tr = document.createElement("tr");
    const fmt = (v) => (v === null || v === undefined ? '<span class="null-badge">-</span>' : escapeHtml(String(v)));
    const pct = Math.min(100, Math.max(0, Number(p.null_pct || 0)));
    tr.innerHTML = `
      <td><strong>${escapeHtml(p.column)}</strong></td>
      <td style="font-family:var(--font-mono);color:var(--dtype-color);">${escapeHtml(p.dtype)}</td>
      <td class="num-cell">${Number(p.count || 0).toLocaleString()}</td>
      <td><span class="null-bar-bg"><span class="null-bar-fill" style="width:${pct}%"></span></span>${p.null_count.toLocaleString()} (${pct.toFixed(1)}%)</td>
      <td class="num-cell">${p.n_unique != null ? Number(p.n_unique).toLocaleString() : "-"}</td>
      <td class="num-cell">${fmt(p.min)}</td>
      <td class="num-cell">${fmt(p.mean)}</td>
      <td class="num-cell">${fmt(p.median)}</td>
      <td class="num-cell">${fmt(p.max)}</td>
      <td>${fmt(p.sample)}</td>
    `;
    tb.appendChild(tr);
  });
  tbl.appendChild(tb);
  wrap.appendChild(tbl);
  panel.appendChild(wrap);
  return panel;
}

function renderDataFrameTable(result) {
  const container = document.createElement("div");
  const [initRowsCount, initColsCount] = result.shape || [(result.rows || []).length, (result.columns || []).length];
  const engineName = result.engine || "Polars DataFrame";
  const srcVar = result.source_var || "__last_df__";
  const initialRows = Array.isArray(result.rows) ? result.rows : [];

  const state = {
    columns: Array.isArray(result.columns) ? result.columns : [],
    dtypes: Array.isArray(result.dtypes) ? result.dtypes : [],
    rows: initialRows,
    totalRows: initRowsCount,
    filteredRows: initRowsCount,
    totalCols: initColsCount,
    offset: 0,
    limit: Number(result.preview_limit) || 100,
    sortCol: null,
    sortDesc: false,
    search: "",
    localFallback: Boolean(result._from_saved_ipynb)
  };

  const bar = document.createElement("div");
  bar.className = "df-toolbar";
  const titleSpan = document.createElement("span");

  const exportGroup = document.createElement("div");
  exportGroup.className = "df-export-btns";

  const btnProfile = document.createElement("button");
  btnProfile.textContent = "📊 Profile";
  btnProfile.title = "สรุปค่าสถิติ, % Null และจำนวน Unique ของทุกคอลัมน์";

  const btnCopyMd = document.createElement("button");
  btnCopyMd.textContent = "📋 Copy MD";
  btnCopyMd.title = "คัดลอกตารางหน้าที่แสดงเป็น Markdown Table";
  btnCopyMd.onclick = () => copyTextToClipboard(buildMarkdownTable(state.columns, state.rows), "📋 คัดลอกตาราง Markdown แล้ว");

  exportGroup.append(btnProfile, btnCopyMd);

  [
    { fmt: "csv", label: "⬇ CSV" },
    { fmt: "xlsx", label: "⬇ Excel" },
    { fmt: "parquet", label: "⬇ Parquet" }
  ].forEach((item) => {
    const btn = document.createElement("button");
    btn.textContent = item.label;
    btn.onclick = () => exportDataFrame(srcVar, item.fmt);
    exportGroup.appendChild(btn);
  });

  bar.append(titleSpan, exportGroup);
  container.appendChild(bar);

  // Interactive Grid Controls Bar
  const controls = document.createElement("div");
  controls.className = "df-grid-controls";

  const ctrlLeft = document.createElement("div");
  ctrlLeft.className = "df-grid-controls-left";

  const searchInput = document.createElement("input");
  searchInput.type = "text";
  searchInput.className = "df-search-input";
  searchInput.placeholder = "🔍 ค้นหาคำในทุกคอลัมน์...";

  const btnClearSearch = document.createElement("button");
  btnClearSearch.textContent = "✕";
  btnClearSearch.title = "ล้างคำค้นหา";
  btnClearSearch.style.display = "none";

  ctrlLeft.append(searchInput, btnClearSearch);

  const ctrlRight = document.createElement("div");
  ctrlRight.className = "df-grid-controls-right";

  const pageSizeSel = document.createElement("select");
  pageSizeSel.className = "df-page-select";
  [50, 100, 250].forEach((n) => {
    const opt = document.createElement("option");
    opt.value = String(n);
    opt.textContent = `${n} แถว/หน้า`;
    if (n === state.limit) opt.selected = true;
    pageSizeSel.appendChild(opt);
  });

  const btnPrev = document.createElement("button");
  btnPrev.textContent = "◀";
  btnPrev.title = "หน้าก่อนหน้า";

  const pageInfo = document.createElement("span");
  pageInfo.style.fontFamily = "var(--font-mono)";
  pageInfo.style.fontSize = "0.75rem";
  pageInfo.style.color = "var(--text-muted)";

  const btnNext = document.createElement("button");
  btnNext.textContent = "▶";
  btnNext.title = "หน้าถัดไป";

  ctrlRight.append(pageSizeSel, btnPrev, pageInfo, btnNext);
  controls.append(ctrlLeft, ctrlRight);
  container.appendChild(controls);

  const profileHost = document.createElement("div");
  container.appendChild(profileHost);

  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  wrap.style.marginTop = "6px";

  const table = document.createElement("table");
  table.className = "df-table";
  const thead = document.createElement("thead");
  const tbody = document.createElement("tbody");
  table.append(thead, tbody);
  wrap.appendChild(table);
  container.appendChild(wrap);

  function applyLocalQuery() {
    let rowsCopy = initialRows.slice();
    const q = state.search.trim().toLowerCase();
    if (q) {
      rowsCopy = rowsCopy.filter((r) =>
        r.some((v) => v !== null && v !== undefined && String(v).toLowerCase().includes(q))
      );
    }
    if (state.sortCol) {
      const ci = state.columns.indexOf(state.sortCol);
      if (ci !== -1) {
        const isNum = isNumericDtype(state.dtypes[ci]);
        rowsCopy.sort((a, b) => {
          const va = a[ci], vb = b[ci];
          if (va === null || va === undefined) return 1;
          if (vb === null || vb === undefined) return -1;
          let cmp = 0;
          if (isNum) cmp = Number(va) - Number(vb);
          else cmp = String(va).localeCompare(String(vb), "th");
          return state.sortDesc ? -cmp : cmp;
        });
      }
    }
    state.filteredRows = rowsCopy.length;
    if (state.offset >= state.filteredRows) state.offset = 0;
    state.rows = rowsCopy.slice(state.offset, state.offset + state.limit);
    paintTable();
  }

  async function fetchServerPage() {
    if (state.localFallback) {
      applyLocalQuery();
      return;
    }
    if (isBusy) {
      showToast("⏳ รอให้ Kernel ทำงานเสร็จก่อนเพื่อเรียง/ค้นหาตาราง");
      return;
    }
    pageInfo.textContent = "กำลังโหลด...";
    try {
      const res = await fetch("/api/table/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          var_name: srcVar,
          offset: state.offset,
          limit: state.limit,
          sort_col: state.sortCol,
          sort_desc: state.sortDesc,
          search: state.search || null
        })
      });
      const data = await res.json();
      if (!data.ok) {
        state.localFallback = true;
        applyLocalQuery();
        return;
      }
      state.columns = data.columns;
      state.dtypes = data.dtypes;
      state.rows = data.rows;
      state.totalRows = data.total_rows;
      state.filteredRows = data.filtered_rows;
      state.totalCols = data.total_cols;
      state.offset = data.offset;
      state.limit = data.limit;
      paintTable();
    } catch (_) {
      state.localFallback = true;
      applyLocalQuery();
    }
  }

  function paintTable() {
    const startRow = state.filteredRows === 0 ? 0 : state.offset + 1;
    const endRow = Math.min(state.offset + state.rows.length, state.filteredRows);
    let label = `${engineName} — ${state.totalRows.toLocaleString()} แถว × ${state.totalCols.toLocaleString()} คอลัมน์`;
    if (state.search.trim()) {
      label += ` · ตรงคำค้น ${state.filteredRows.toLocaleString()} แถว`;
    }
    if (state.localFallback && state.totalRows > initialRows.length) {
      label += ` (โหมดออฟไลน์: เฉพาะ ${initialRows.length} แถวตัวอย่าง)`;
    }
    titleSpan.textContent = label;
    pageInfo.textContent = state.filteredRows === 0
      ? "0 / 0"
      : `${startRow.toLocaleString()}–${endRow.toLocaleString()} / ${state.filteredRows.toLocaleString()}`;
    btnPrev.disabled = state.offset <= 0;
    btnNext.disabled = endRow >= state.filteredRows;
    btnClearSearch.style.display = state.search ? "inline-block" : "none";

    thead.innerHTML = "";
    const headRow = document.createElement("tr");
    const thIdx = document.createElement("th");
    thIdx.className = "row-idx";
    thIdx.textContent = "#";
    headRow.appendChild(thIdx);

    const numericCols = state.dtypes.map(isNumericDtype);
    state.columns.forEach((col, i) => {
      const th = document.createElement("th");
      th.className = "sortable";
      th.title = `คลิกเพื่อเรียงลำดับคอลัมน์ "${col}"`;
      const nameSpan = document.createElement("span");
      nameSpan.className = "col-name";
      nameSpan.textContent = col;
      if (state.sortCol === col) {
        const arrow = document.createElement("span");
        arrow.className = "sort-arrow";
        arrow.textContent = state.sortDesc ? "▼" : "▲";
        nameSpan.appendChild(arrow);
      }
      const dtypeSpan = document.createElement("span");
      dtypeSpan.className = "col-dtype";
      dtypeSpan.textContent = state.dtypes[i] || "";
      th.append(nameSpan, dtypeSpan);
      th.onclick = () => {
        if (state.sortCol !== col) {
          state.sortCol = col;
          state.sortDesc = false;
        } else if (!state.sortDesc) {
          state.sortDesc = true;
        } else {
          state.sortCol = null;
          state.sortDesc = false;
        }
        state.offset = 0;
        fetchServerPage();
      };
      headRow.appendChild(th);
    });
    thead.appendChild(headRow);

    tbody.innerHTML = "";
    if (state.rows.length === 0) {
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = state.columns.length + 1;
      td.style.textAlign = "center";
      td.style.color = "var(--text-muted)";
      td.style.padding = "14px";
      td.textContent = "ไม่พบแถวข้อมูลที่ตรงเงื่อนไข";
      tr.appendChild(td);
      tbody.appendChild(tr);
      return;
    }

    state.rows.forEach((row, rIdx) => {
      const tr = document.createElement("tr");
      const tdIdx = document.createElement("td");
      tdIdx.className = "row-idx";
      tdIdx.textContent = state.offset + rIdx;
      tr.appendChild(tdIdx);

      row.forEach((val, cIdx) => {
        const td = document.createElement("td");
        if (numericCols[cIdx]) td.classList.add("num-cell");
        if (val === null || val === undefined) {
          const nullSpan = document.createElement("span");
          nullSpan.className = "null-badge";
          nullSpan.textContent = "null";
          td.appendChild(nullSpan);
        } else if (typeof val === "object") {
          td.textContent = JSON.stringify(val);
        } else {
          td.textContent = String(val);
        }
        tr.appendChild(td);
      });
      tbody.appendChild(tr);
    });
  }

  let searchTimer = null;
  searchInput.oninput = () => {
    state.search = searchInput.value;
    state.offset = 0;
    clearTimeout(searchTimer);
    searchTimer = setTimeout(fetchServerPage, 280);
  };
  btnClearSearch.onclick = () => {
    searchInput.value = "";
    state.search = "";
    state.offset = 0;
    fetchServerPage();
  };
  pageSizeSel.onchange = () => {
    state.limit = Number(pageSizeSel.value) || 100;
    state.offset = 0;
    fetchServerPage();
  };
  btnPrev.onclick = () => {
    state.offset = Math.max(0, state.offset - state.limit);
    fetchServerPage();
  };
  btnNext.onclick = () => {
    if (state.offset + state.limit < state.filteredRows) {
      state.offset += state.limit;
      fetchServerPage();
    }
  };

  let profileLoaded = false;
  btnProfile.onclick = async () => {
    if (profileLoaded) {
      profileHost.innerHTML = "";
      profileLoaded = false;
      return;
    }
    if (notifyBusyIfNeeded()) return;
    btnProfile.disabled = true;
    btnProfile.textContent = "⏳ Profile...";
    try {
      const res = await fetch("/api/table/profile", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ var_name: srcVar })
      });
      const data = await res.json();
      if (!data.ok) {
        showToast("⚠️ " + (data.error || "ไม่สามารถสร้าง Profile ได้"));
        return;
      }
      profileHost.innerHTML = "";
      profileHost.appendChild(renderProfileTableNode(data, () => {
        profileHost.innerHTML = "";
        profileLoaded = false;
      }));
      profileLoaded = true;
    } catch (err) {
      showToast("⚠️ โหลด Profile ล้มเหลว: " + err.message);
    } finally {
      btnProfile.disabled = false;
      btnProfile.textContent = "📊 Profile";
    }
  };

  paintTable();
  return container;
}

function renderLazyFrame(result) {
  const container = document.createElement("div");
  const warn = document.createElement("div");
  warn.className = "lazy-warning";
  warn.textContent = "⚠️ " + result.warning;
  container.appendChild(warn);

  const actionBar = document.createElement("div");
  actionBar.className = "lazy-actions";

  const previewHost = document.createElement("div");
  const planHost = document.createElement("div");

  const btnPreview = document.createElement("button");
  btnPreview.className = "primary";
  btnPreview.textContent = "👁 Preview 100 แถว (.head(100).collect())";
  btnPreview.onclick = async () => {
    if (notifyBusyIfNeeded()) return;
    btnPreview.disabled = true;
    btnPreview.textContent = "⏳ กำลัง Collect ตัวอย่าง...";
    try {
      const res = await fetch("/api/table/query", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          var_name: result.source_var || "__last_lazy__",
          offset: 0,
          limit: 100
        })
      });
      const data = await res.json();
      if (!data.ok) {
        showToast("⚠️ " + (data.error || "Preview ไม่สำเร็จ"));
        return;
      }
      previewHost.innerHTML = "";
      previewHost.style.marginTop = "8px";
      previewHost.appendChild(renderDataFrameTable({
        kind: "dataframe",
        engine: data.engine,
        shape: [data.total_rows, data.total_cols],
        columns: data.columns,
        dtypes: data.dtypes,
        rows: data.rows,
        truncated: data.total_rows > data.limit,
        preview_limit: data.limit,
        source_var: data.source_var
      }));
    } catch (err) {
      showToast("⚠️ Preview ไม่สำเร็จ: " + err.message);
    } finally {
      btnPreview.disabled = false;
      btnPreview.textContent = "👁 Preview 100 แถว (.head(100).collect())";
    }
  };
  actionBar.appendChild(btnPreview);

  if (result.plan) {
    let planOpen = false;
    const btnPlan = document.createElement("button");
    btnPlan.textContent = "🔍 ดู Optimized Query Plan";
    btnPlan.onclick = () => {
      planOpen = !planOpen;
      if (planOpen) {
        planHost.innerHTML = "";
        const pre = document.createElement("pre");
        pre.className = "stream-box lazy-plan-box";
        pre.textContent = result.plan;
        planHost.appendChild(pre);
        btnPlan.textContent = "✕ ซ่อน Query Plan";
      } else {
        planHost.innerHTML = "";
        btnPlan.textContent = "🔍 ดู Optimized Query Plan";
      }
    };
    actionBar.appendChild(btnPlan);
  }

  container.append(actionBar, planHost, previewHost);

  const wrap = document.createElement("div");
  wrap.className = "table-wrap";
  wrap.style.marginTop = "8px";

  const table = document.createElement("table");
  table.className = "df-table";
  const thead = document.createElement("thead");
  const trHead = document.createElement("tr");
  ["ลำดับ", "ชื่อคอลัมน์ (Schema)", "ชนิดข้อมูล (DataType)"].forEach((t) => {
    const th = document.createElement("th");
    th.textContent = t;
    trHead.appendChild(th);
  });
  thead.appendChild(trHead);
  table.appendChild(thead);

  const tbody = document.createElement("tbody");
  (result.columns || []).forEach((col, idx) => {
    const tr = document.createElement("tr");
    const tdIdx = document.createElement("td");
    tdIdx.className = "row-idx";
    tdIdx.textContent = idx;
    const tdCol = document.createElement("td");
    tdCol.textContent = col;
    const tdType = document.createElement("td");
    tdType.style.fontFamily = "var(--font-mono)";
    tdType.style.color = "var(--dtype-color)";
    tdType.textContent = (result.dtypes || [])[idx] || "";
    tr.append(tdIdx, tdCol, tdType);
    tbody.appendChild(tr);
  });
  table.appendChild(tbody);
  wrap.appendChild(table);
  container.appendChild(wrap);
  return container;
}

function renderImageOutput(item) {
  const card = document.createElement("div");
  card.className = "rich-img-card";
  const mime = item.mime || "image/png";
  const ext = mime.includes("jpeg") ? "jpg" : (mime.includes("webp") ? "webp" : "png");
  const dataUrl = `data:${mime};base64,${item.data || ""}`;

  const bar = document.createElement("div");
  bar.className = "viz-toolbar";
  const title = document.createElement("span");
  title.textContent = `🖼 รูปภาพ (${mime})`;
  const btnDl = document.createElement("button");
  btnDl.textContent = `⬇ บันทึกรูป (.${ext})`;
  btnDl.onclick = () => {
    const a = document.createElement("a");
    a.href = dataUrl;
    a.download = `figure-${Date.now()}.${ext}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
  };
  bar.append(title, btnDl);

  const host = document.createElement("div");
  host.className = "rich-img-host";
  const img = document.createElement("img");
  img.src = dataUrl;
  img.alt = "Generated Plot / Image";
  host.appendChild(img);

  card.append(bar, host);
  return card;
}

function renderSvgOutput(item) {
  const card = document.createElement("div");
  card.className = "rich-img-card";
  const bar = document.createElement("div");
  bar.className = "viz-toolbar";
  const title = document.createElement("span");
  title.textContent = "🎨 ภาพเวกเตอร์ (SVG)";
  const btnDl = document.createElement("button");
  btnDl.textContent = "⬇ บันทึก (.svg)";
  btnDl.onclick = () => downloadTextFile(`figure-${Date.now()}.svg`, item.svg || "", "image/svg+xml;charset=utf-8");
  bar.append(title, btnDl);

  const host = document.createElement("div");
  host.className = "rich-svg-host";
  host.innerHTML = item.svg || "";
  card.append(bar, host);
  return card;
}

function renderVegaLiteChart(result) {
  const card = document.createElement("div");
  card.className = "viz-card";

  const bar = document.createElement("div");
  bar.className = "viz-toolbar";
  const title = document.createElement("span");
  title.textContent = "📈 Interactive Chart (Altair / Vega-Lite Offline)";
  bar.appendChild(title);
  card.appendChild(bar);

  const host = document.createElement("div");
  host.className = "vega-host";
  card.appendChild(host);

  if (typeof window.vegaEmbed !== "function") {
    host.innerHTML = `<div class="stream-box stream-error">ไม่พบไลบรารี Vega-Embed กรุณาตรวจสอบ /vendor/vega-embed.js</div>`;
    return card;
  }

  const spec = JSON.parse(JSON.stringify(result.spec || {}));
  const darkDefaults = {
    background: "#141518",
    title: { color: "#eceef2", font: "Sarabun, Noto Sans Thai, sans-serif", fontSize: 14 },
    axis: {
      labelColor: "#cfd4dc",
      titleColor: "#e2e4e9",
      gridColor: "#262932",
      domainColor: "#484d59",
      tickColor: "#484d59",
      labelFont: "Sarabun, Noto Sans Thai, sans-serif",
      titleFont: "Sarabun, Noto Sans Thai, sans-serif"
    },
    legend: {
      labelColor: "#cfd4dc",
      titleColor: "#e2e4e9",
      labelFont: "Sarabun, Noto Sans Thai, sans-serif",
      titleFont: "Sarabun, Noto Sans Thai, sans-serif"
    },
    view: { stroke: "#32363f" }
  };
  spec.config = Object.assign({}, darkDefaults, spec.config || {});

  setTimeout(() => {
    window.vegaEmbed(host, spec, {
      actions: { export: true, source: false, compiled: false, editor: false },
      renderer: "canvas"
    }).catch((err) => {
      host.innerHTML = `<pre class="stream-box stream-error">แสดงผลกราฟไม่สำเร็จ: ${escapeHtml(err.message || String(err))}</pre>`;
    });
  }, 15);

  return card;
}

function buildPopupTableHtml(obj) {
  if (!obj || typeof obj !== "object") return "";
  const entries = Object.entries(obj);
  if (entries.length === 0) return "";
  const rows = entries
    .map(([k, v]) => `<tr><th>${escapeHtml(k)}</th><td>${v === null || v === undefined ? "<i>null</i>" : escapeHtml(v)}</td></tr>`)
    .join("");
  return `<table class="map-popup-table">${rows}</table>`;
}

async function loadLeafletVendorAssets() {
  if (vendorCache) return vendorCache;
  const [cssRes, jsRes, heatRes] = await Promise.all([
    fetch("/vendor/leaflet.css"),
    fetch("/vendor/leaflet.js"),
    fetch("/vendor/leaflet-heat.js")
  ]);
  vendorCache = {
    leafletCss: await cssRes.text(),
    leafletJs: await jsRes.text(),
    leafletHeatJs: await heatRes.text()
  };
  return vendorCache;
}

async function exportStandaloneMapHtml(mapResult) {
  try {
    const assets = await loadLeafletVendorAssets();
    const safeScript = (s) => s.replace(/<\/script/gi, "<\\/script");
    const safeData = JSON.stringify(mapResult).replace(/<\/script/gi, "<\\/script");
    const docTitle = escapeHtml(mapResult.title || "Polars ETL Interactive Map");

    const html = `<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>${docTitle}</title>
  <style>${assets.leafletCss}</style>
  <style>
html, body, #map { margin: 0; padding: 0; width: 100%; height: 100%; background: #0f131a; font-family: "Sarabun", "Noto Sans Thai", sans-serif; }
.leaflet-container { background: #0f131a !important; }
.leaflet-popup-content-wrapper, .leaflet-popup-tip { background: #1c1e24 !important; color: #e2e4e9 !important; border: 1px solid #3c4250; }
.leaflet-control-layers { background: rgba(28, 30, 36, 0.94) !important; color: #e2e4e9 !important; border: 1px solid #3c4250 !important; }
.map-popup-table { border-collapse: collapse; font-size: 13px; }
.map-popup-table th { text-align: left; color: #9bb4cb; padding: 2px 8px 2px 0; white-space: nowrap; }
.map-popup-table td { color: #eceef2; padding: 2px 0; }
.map-legend { background: rgba(24,26,32,0.92); color: #e2e4e9; border: 1px solid #3c4250; border-radius: 6px; padding: 8px 10px; font-size: 12px; max-height: 240px; overflow-y: auto; }
.map-legend-title { font-weight: 700; margin-bottom: 4px; color: #b5cadb; }
.map-legend-item { display: flex; align-items: center; gap: 6px; white-space: nowrap; }
.map-legend-swatch { width: 11px; height: 11px; border-radius: 50%; display: inline-block; }
  </style>
</head>
<body>
  <div id="map"></div>
  <script>${safeScript(assets.leafletJs)}<\/script>
  <script>${safeScript(assets.leafletHeatJs)}<\/script>
  <script>
const MAP_DATA = ${safeData};
const PALETTE = ${JSON.stringify(MAP_PALETTE)};
const TRANSPARENT_TILE = "${TRANSPARENT_TILE}";
function esc(s){return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");}
function popupHtml(obj){
  if(!obj) return "";
  const rows = Object.entries(obj).map(([k,v]) => "<tr><th>"+esc(k)+"</th><td>"+(v===null||v===undefined?"<i>null</i>":esc(v))+"</td></tr>").join("");
  return rows ? '<table class="map-popup-table">'+rows+'</table>' : "";
}
const map = L.map("map", { preferCanvas: true });
const darkCanvas = L.gridLayer();
darkCanvas.createTile = () => { const d = document.createElement("div"); d.style.background = "#0f131a"; return d; };
const osmTile = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", { maxZoom: 19, errorTileUrl: TRANSPARENT_TILE, attribution: "&copy; OpenStreetMap" });
osmTile.addTo(map);
const baseMaps = { "OpenStreetMap (Online)": osmTile, "Dark Canvas (Offline)": darkCanvas };
const overlays = {};
const bounds = L.latLngBounds([]);

(MAP_DATA.geojson_layers || []).forEach((layer) => {
  const gl = L.geoJSON(layer.geojson, {
    style: () => ({ color: layer.color || "#38bdf8", fillColor: layer.fill_color || layer.color || "#38bdf8", fillOpacity: layer.fill_opacity ?? 0.18, weight: layer.weight ?? 2 }),
    onEachFeature: (f, l) => { const h = popupHtml(f.properties); if(h) l.bindPopup(h); }
  }).addTo(map);
  overlays[layer.name + " (" + layer.feature_count + ")"] = gl;
  try { const gb = gl.getBounds(); if(gb.isValid()) bounds.extend(gb); } catch(_){}
});

const pts = MAP_DATA.points || [];
const cfg = MAP_DATA.config || {};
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
    const hw = (cfg.size_col && typeof p.size_val === "number" && maxS > 0) ? Math.max(0.2, p.size_val / maxS) : 0.7;
    heatPts.push([p.lat, p.lon, hw]);
  });

  grp.addTo(map);
  overlays["จุดพิกัด (" + pts.length.toLocaleString() + ")"] = grp;

  if (cfg.heatmap && typeof L.heatLayer === "function") {
    const hl = L.heatLayer(heatPts, { radius: 22, blur: 16, maxZoom: 15 }).addTo(map);
    overlays["Heatmap ความหนาแน่น"] = hl;
  }

  if (cfg.color_col && colorMap.size > 0) {
    const legend = L.control({ position: "bottomright" });
    legend.onAdd = () => {
      const div = L.DomUtil.create("div", "map-legend");
      let h = '<div class="map-legend-title">' + esc(cfg.color_col) + '</div>';
      colorMap.forEach((hex, k) => { h += '<div class="map-legend-item"><span class="map-legend-swatch" style="background:'+hex+'"></span><span>'+esc(k)+'</span></div>'; });
      div.innerHTML = h;
      return div;
    };
    legend.addTo(map);
  }
}

L.control.layers(baseMaps, overlays, { collapsed: false }).addTo(map);
if (bounds.isValid()) map.fitBounds(bounds, { padding: [24, 24], maxZoom: 15 });
else map.setView([13.75, 100.5], 6);
  <\/script>
</body>
</html>`;

    const stamp = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "-");
    await saveTextWithDialog(`map-export-${stamp}.html`, "html", html, "text/html;charset=utf-8");
  } catch (err) {
    alert("ส่งออกแผนที่ .html ไม่สำเร็จ: " + err.message);
  }
}

function renderLeafletMap(result) {
  const card = document.createElement("div");
  card.className = "viz-card";

  const pts = Array.isArray(result.points) ? result.points : [];
  const geoLayers = Array.isArray(result.geojson_layers) ? result.geojson_layers : [];
  const cfg = result.config || {};

  const bar = document.createElement("div");
  bar.className = "viz-toolbar";

  const titleSpan = document.createElement("span");
  const titlePrefix = result.title ? `🗺 ${result.title} — ` : "🗺 แผนที่พิกัดภูมิศาสตร์ — ";
  titleSpan.textContent = `${titlePrefix}${pts.length.toLocaleString()} จุดพิกัด · ${geoLayers.length} ชั้นข้อมูลพื้นที่`;

  const btnExport = document.createElement("button");
  btnExport.className = "primary";
  btnExport.textContent = "⬇ Export Map (.html)";
  btnExport.onclick = () => exportStandaloneMapHtml(result);

  bar.append(titleSpan, btnExport);
  card.appendChild(bar);

  const mapDiv = document.createElement("div");
  mapDiv.className = "map-host";
  card.appendChild(mapDiv);

  if (typeof window.L === "undefined") {
    mapDiv.innerHTML = `<div class="stream-box stream-error" style="margin:12px;">ไม่พบไลบรารี Leaflet กรุณาตรวจสอบ /vendor/leaflet.js</div>`;
    return card;
  }

  setTimeout(() => {
    if (!document.body.contains(mapDiv)) return;
    const map = L.map(mapDiv, { preferCanvas: true });

    const darkCanvas = L.gridLayer();
    darkCanvas.createTile = () => {
      const d = document.createElement("div");
      d.style.background = "#0f131a";
      return d;
    };

    const osmTile = L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      errorTileUrl: TRANSPARENT_TILE,
      attribution: "&copy; OpenStreetMap"
    });
    osmTile.addTo(map);

    const baseMaps = {
      "OpenStreetMap (Online)": osmTile,
      "Dark Canvas (Offline)": darkCanvas
    };
    const overlays = {};
    const bounds = L.latLngBounds([]);

    geoLayers.forEach((layer) => {
      const gl = L.geoJSON(layer.geojson, {
        style: () => ({
          color: layer.color || "#38bdf8",
          fillColor: layer.fill_color || layer.color || "#38bdf8",
          fillOpacity: layer.fill_opacity ?? 0.18,
          weight: layer.weight ?? 2
        }),
        onEachFeature: (feature, leafletLayer) => {
          const html = buildPopupTableHtml(feature.properties);
          if (html) leafletLayer.bindPopup(html);
        }
      }).addTo(map);
      overlays[`${layer.name} (${layer.feature_count})`] = gl;
      try {
        const gb = gl.getBounds();
        if (gb.isValid()) bounds.extend(gb);
      } catch (_) {}
    });

    const layerControl = L.control.layers(baseMaps, overlays, { collapsed: false }).addTo(map);

    if (pts.length > 0) {
      const colorMap = new Map();
      let colorIdx = 0;
      const sizeVals = pts
        .map((p) => p.size_val)
        .filter((v) => typeof v === "number" && isFinite(v));
      const minSize = sizeVals.length ? Math.min(...sizeVals) : 0;
      const maxSize = sizeVals.length ? Math.max(...sizeVals) : 0;

      const markerGroup = L.layerGroup().addTo(map);
      layerControl.addOverlay(markerGroup, `จุดพิกัด (${pts.length.toLocaleString()})`);
      const heatPts = [];

      const BATCH_SIZE = 400;
      let ptOffset = 0;

      function drawPointBatch() {
        if (!document.body.contains(mapDiv)) return;
        const end = Math.min(ptOffset + BATCH_SIZE, pts.length);
        for (let i = ptOffset; i < end; i++) {
          const p = pts[i];
          let fillColor = "#38bdf8";
          if (cfg.color_col) {
            const key = p.color_val ?? "null";
            if (!colorMap.has(key)) {
              colorMap.set(key, MAP_PALETTE[colorIdx % MAP_PALETTE.length]);
              colorIdx++;
            }
            fillColor = colorMap.get(key);
          }

          let radius = 6;
          if (cfg.size_col && typeof p.size_val === "number" && isFinite(p.size_val)) {
            radius = maxSize > minSize
              ? 5 + ((p.size_val - minSize) / (maxSize - minSize)) * 13
              : 8;
          }

          const marker = L.circleMarker([p.lat, p.lon], {
            radius,
            color: "#0b1220",
            weight: 1,
            fillColor,
            fillOpacity: 0.85
          });
          const popupHtml = buildPopupTableHtml(p.popup);
          if (popupHtml) marker.bindPopup(popupHtml);
          marker.addTo(markerGroup);
          bounds.extend([p.lat, p.lon]);

          const weight = (cfg.size_col && typeof p.size_val === "number" && maxSize > 0)
            ? Math.max(0.2, p.size_val / maxSize)
            : 0.7;
          heatPts.push([p.lat, p.lon, weight]);
        }

        ptOffset = end;
        if (ptOffset < pts.length) {
          titleSpan.textContent = `${titlePrefix}กำลังวาดพิกัด ${ptOffset.toLocaleString()} / ${pts.length.toLocaleString()} จุด...`;
          requestAnimationFrame(drawPointBatch);
        } else {
          titleSpan.textContent = `${titlePrefix}${pts.length.toLocaleString()} จุดพิกัด · ${geoLayers.length} ชั้นข้อมูลพื้นที่`;

          if (cfg.heatmap && typeof L.heatLayer === "function") {
            const heatLayer = L.heatLayer(heatPts, {
              radius: 22,
              blur: 16,
              maxZoom: 15
            }).addTo(map);
            layerControl.addOverlay(heatLayer, "Heatmap ความหนาแน่น");
          }

          if (cfg.color_col && colorMap.size > 0) {
            const legend = L.control({ position: "bottomright" });
            legend.onAdd = () => {
              const div = L.DomUtil.create("div", "map-legend");
              let html = `<div class="map-legend-title">${escapeHtml(cfg.color_col)}</div>`;
              colorMap.forEach((hex, label) => {
                html += `<div class="map-legend-item"><span class="map-legend-swatch" style="background:${hex}"></span><span>${escapeHtml(label)}</span></div>`;
              });
              div.innerHTML = html;
              return div;
            };
            legend.addTo(map);
          }

          if (bounds.isValid()) {
            map.fitBounds(bounds, { padding: [24, 24], maxZoom: 15 });
          } else {
            map.setView([13.75, 100.5], 6);
          }
        }
      }

      drawPointBatch();
    } else {
      if (bounds.isValid()) {
        map.fitBounds(bounds, { padding: [24, 24], maxZoom: 15 });
      } else {
        map.setView([13.75, 100.5], 6);
      }
    }

    setTimeout(() => map.invalidateSize(), 120);
  }, 25);

  return card;
}

function renderRichItem(item) {
  if (!item || !item.kind || item.kind === "none") return null;
  if (item.kind === "stdout") {
    const pre = document.createElement("pre");
    pre.className = "stream-box";
    pre.textContent = item.text || "";
    return pre;
  }
  if (item.kind === "dataframe") {
    return renderDataFrameTable(item);
  }
  if (item.kind === "lazyframe") {
    return renderLazyFrame(item);
  }
  if (item.kind === "vegalite") {
    return renderVegaLiteChart(item);
  }
  if (item.kind === "map") {
    return renderLeafletMap(item);
  }
  if (item.kind === "image") {
    return renderImageOutput(item);
  }
  if (item.kind === "svg") {
    return renderSvgOutput(item);
  }
  if (item.kind === "markdown") {
    const div = document.createElement("div");
    div.className = "markdown-preview rich-md-output";
    div.innerHTML = renderMarkdownToHtml(item.text || "");
    return div;
  }
  if (item.kind === "html") {
    const div = document.createElement("div");
    div.className = "rich-html-output";
    div.innerHTML = item.html || "";
    return div;
  }
  if (item.kind === "text") {
    const pre = document.createElement("pre");
    pre.className = "stream-box";
    pre.textContent = item.text != null ? String(item.text) : "";
    return pre;
  }
  return null;
}

function renderOutputInto(outputEl, data) {
  outputEl.innerHTML = "";
  if (Array.isArray(data.displays)) {
    data.displays.forEach((item) => {
      const node = renderRichItem(item);
      if (node) outputEl.appendChild(node);
    });
  }
  if (data.stdout) {
    const pre = document.createElement("pre");
    pre.className = "stream-box";
    pre.textContent = data.stdout;
    outputEl.appendChild(pre);
  }
  if (data.stderr) {
    const pre = document.createElement("pre");
    pre.className = "stream-box stream-stderr";
    pre.textContent = data.stderr;
    outputEl.appendChild(pre);
  }
  if (data.error) {
    const pre = document.createElement("pre");
    pre.className = "stream-box stream-error";
    pre.textContent = data.error;
    outputEl.appendChild(pre);
  }
  if (data.result) {
    const node = renderRichItem(data.result);
    if (node) outputEl.appendChild(node);
  }
}

