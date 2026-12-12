use axum::{
    Json,
    body::Bytes,
    extract::{Multipart, Query, State},
    http::{StatusCode, header},
    response::{
        IntoResponse, Response,
        sse::{Event, KeepAlive, Sse},
    },
};
use futures_core::Stream;
use serde_json::{Value, json};
use std::{
    convert::Infallible,
    env, fs,
    path::{Path, PathBuf},
    sync::{Arc, atomic::Ordering},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use sysinfo::{Pid, ProcessesToUpdate, System};
use tokio::sync::mpsc;

use crate::{
    dialogs::{clean_user_path_input, pick_native_save_path, strip_windows_unc},
    models::{
        CodeRequest, CompleteRequest, ExportRequest, FsQuery, InterruptRequest, PathRequest,
        ProfileRequest, ResetResponse, TableQueryRequest, VarNameRequest,
    },
    worker::{AppState, PythonWorker, SseChannelStream},
};

pub(crate) async fn system_status_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let state_clone = state.clone();
    let metrics = tokio::task::spawn_blocking(move || {
        let pid_opt = *state_clone.active_pid.lock().unwrap();
        let mut sys = state_clone.sys.lock().unwrap();
        sys.refresh_cpu_all();
        sys.refresh_memory();

        let logical_cores = sys.cpus().len();
        let physical_cores = System::physical_core_count().unwrap_or(logical_cores);
        let cpu_usage = sys.global_cpu_usage();
        let ram_total_bytes = sys.total_memory();
        let ram_used_bytes = sys.used_memory();

        let mut kernel_ram_bytes: u64 = 0;
        let mut kernel_cpu_percent: f32 = 0.0;
        let mut kernel_alive = false;
        if let Some(pid_u32) = pid_opt {
            let pid = Pid::from_u32(pid_u32);
            let target_pids = [pid];
            sys.refresh_processes(ProcessesToUpdate::Some(&target_pids), true);
            if let Some(proc_info) = sys.process(pid) {
                kernel_ram_bytes = proc_info.memory();
                kernel_cpu_percent = proc_info.cpu_usage();
                kernel_alive = true;
            }
        }

        #[cfg(all(unix, not(target_os = "macos")))]
        let gui_available =
            env::var_os("DISPLAY").is_some() || env::var_os("WAYLAND_DISPLAY").is_some();
        #[cfg(not(all(unix, not(target_os = "macos"))))]
        let gui_available = true;

        json!({
            "os": env::consts::OS,
            "gui_available": gui_available,
            "physical_cores": physical_cores,
            "logical_cores": logical_cores,
            "cpu_usage_percent": (cpu_usage * 10.0).round() / 10.0,
            "ram_used_bytes": ram_used_bytes,
            "ram_total_bytes": ram_total_bytes,
            "kernel_ram_bytes": kernel_ram_bytes,
            "kernel_cpu_percent": (kernel_cpu_percent * 10.0).round() / 10.0,
            "kernel_alive": kernel_alive
        })
    })
    .await
    .unwrap_or_else(|_| json!({ "kernel_alive": false }));

    Json(metrics)
}

pub(crate) async fn run_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<CodeRequest>,
) -> impl IntoResponse {
    state.interrupted.store(false, Ordering::SeqCst);
    state.clear_stale_interrupt_flag();

    match state
        .send_worker_action(json!({
            "action": "run",
            "code": req.code,
            "cell_type": req.cell_type.unwrap_or_else(|| "code".to_string()),
            "sql_var": req.sql_var.unwrap_or_else(|| "sql_df".to_string()),
            "stream": false
        }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => {
            let was_interrupted = state.interrupted.swap(false, Ordering::SeqCst);
            let mut guard = state.worker.lock().await;
            if guard.is_none() {
                if let Ok(new_w) = PythonWorker::spawn(
                    &state.python_bin,
                    &state.worker_script,
                    &state.runtime_dir,
                )
                .await
                {
                    *state.active_pid.lock().unwrap() = new_w.pid;
                    *state.active_interrupt_file.lock().unwrap() = Some(new_w.interrupt_file.clone());
                    *guard = Some(new_w);
                }
            }

            let msg = if was_interrupted {
                "⏹ หยุดการประมวลผลตามคำสั่งผู้ใช้ (Interrupted) — ระบบเริ่ม Kernel ใหม่ให้พร้อมใช้งานแล้ว (รัน Cell ก่อนหน้าใหม่อีกครั้งเพื่อโหลดตัวแปร)".to_string()
            } else {
                format!("{err}\n(ระบบได้รีเซ็ต Kernel ใหม่ให้แล้ว สามารถกดรันอีกครั้งได้ทันที)")
            };

            (
                StatusCode::OK,
                Json(json!({
                    "ok": false,
                    "execution_count": 0,
                    "elapsed_ms": 0.0,
                    "stdout": "",
                    "stderr": "",
                    "error": msg,
                    "result": { "kind": "none" },
                    "variables": []
                })),
            )
        }
    }
}

pub(crate) async fn run_stream_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<CodeRequest>,
) -> Sse<impl Stream<Item = Result<Event, Infallible>>> {
    state.interrupted.store(false, Ordering::SeqCst);
    state.clear_stale_interrupt_flag();
    let (tx, rx) = mpsc::unbounded_channel::<Result<Event, Infallible>>();
    let payload = json!({
        "action": "run",
        "code": req.code,
        "cell_type": req.cell_type.unwrap_or_else(|| "code".to_string()),
        "sql_var": req.sql_var.unwrap_or_else(|| "sql_df".to_string()),
        "stream": true
    });

    tokio::spawn(async move {
        let mut guard = state.worker.lock().await;
        if guard.is_none() {
            match PythonWorker::spawn(&state.python_bin, &state.worker_script, &state.runtime_dir)
                .await
            {
                Ok(w) => {
                    *state.active_pid.lock().unwrap() = w.pid;
                    *state.active_interrupt_file.lock().unwrap() = Some(w.interrupt_file.clone());
                    *guard = Some(w);
                }
                Err(err) => {
                    let done_evt = json!({
                        "event": "done",
                        "payload": {
                            "ok": false,
                            "execution_count": 0,
                            "elapsed_ms": 0.0,
                            "stdout": "",
                            "stderr": "",
                            "error": err,
                            "displays": [],
                            "result": { "kind": "none" },
                            "variables": []
                        }
                    });
                    if let Ok(s) = serde_json::to_string(&done_evt) {
                        let _ = tx.send(Ok(Event::default().data(s)));
                    }
                    return;
                }
            }
        }

        let tx_clone = tx.clone();
        let stream_res = guard
            .as_mut()
            .unwrap()
            .request_stream(&payload, |evt| {
                let normalized = if evt.get("event").is_some() {
                    evt
                } else {
                    json!({ "event": "done", "payload": evt })
                };
                if let Ok(s) = serde_json::to_string(&normalized) {
                    let _ = tx_clone.send(Ok(Event::default().data(s)));
                }
            })
            .await;

        if let Err(err) = stream_res {
            if let Some(mut dead) = guard.take() {
                dead.shutdown().await;
            }
            *state.active_pid.lock().unwrap() = None;
            *state.active_interrupt_file.lock().unwrap() = None;

            let was_interrupted = state.interrupted.swap(false, Ordering::SeqCst);
            if let Ok(new_w) = PythonWorker::spawn(
                &state.python_bin,
                &state.worker_script,
                &state.runtime_dir,
            )
            .await
            {
                *state.active_pid.lock().unwrap() = new_w.pid;
                *state.active_interrupt_file.lock().unwrap() = Some(new_w.interrupt_file.clone());
                *guard = Some(new_w);
            }

            let msg = if was_interrupted {
                "⏹ หยุดการประมวลผลตามคำสั่งผู้ใช้ (Interrupted) — ระบบเริ่ม Kernel ใหม่ให้พร้อมใช้งานแล้ว (รัน Cell ก่อนหน้าใหม่อีกครั้งเพื่อโหลดตัวแปร)".to_string()
            } else {
                format!("{err}\n(ระบบได้รีเซ็ต Kernel ใหม่ให้แล้ว สามารถกดรันอีกครั้งได้ทันที)")
            };

            let done_evt = json!({
                "event": "done",
                "payload": {
                    "ok": false,
                    "execution_count": 0,
                    "elapsed_ms": 0.0,
                    "stdout": "",
                    "stderr": "",
                    "error": msg,
                    "displays": [],
                    "result": { "kind": "none" },
                    "variables": []
                }
            });
            if let Ok(s) = serde_json::to_string(&done_evt) {
                let _ = tx.send(Ok(Event::default().data(s)));
            }
        }
    });

    Sse::new(SseChannelStream { rx }).keep_alive(
        KeepAlive::new()
            .interval(Duration::from_secs(15))
            .text("ping"),
    )
}

pub(crate) async fn table_query_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<TableQueryRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({
            "action": "table_query",
            "var_name": req.var_name,
            "offset": req.offset,
            "limit": req.limit,
            "sort_col": req.sort_col,
            "sort_desc": req.sort_desc,
            "search": req.search
        }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

pub(crate) async fn table_profile_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<ProfileRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({
            "action": "profile_df",
            "var_name": req.var_name
        }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

pub(crate) async fn interrupt_handler(
    State(state): State<Arc<AppState>>,
    body: Bytes,
) -> impl IntoResponse {
    let force = serde_json::from_slice::<InterruptRequest>(&body)
        .map(|r| r.force)
        .unwrap_or(false);

    if !force {
        let mut signaled = false;
        if let Some(ref flag_path) = *state.active_interrupt_file.lock().unwrap() {
            if fs::write(flag_path, b"1").is_ok() {
                signaled = true;
            }
        }
        #[cfg(unix)]
        {
            if let Some(pid_u32) = *state.active_pid.lock().unwrap() {
                crate::security::send_unix_sigint(pid_u32);
                signaled = true;
            }
        }
        if signaled {
            return Json(json!({ "ok": true, "mode": "soft" }));
        }
    }

    state.interrupted.store(true, Ordering::SeqCst);
    let pid_opt = state.active_pid.lock().unwrap().take();
    if let Some(flag_path) = state.active_interrupt_file.lock().unwrap().take() {
        let _ = fs::remove_file(flag_path);
    }

    if let Some(pid_u32) = pid_opt {
        {
            let mut sys = state.sys.lock().unwrap();
            let pid = Pid::from_u32(pid_u32);
            let target_pids = [pid];
            sys.refresh_processes(ProcessesToUpdate::Some(&target_pids), true);
            if let Some(proc_info) = sys.process(pid) {
                proc_info.kill();
            }
        }

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            let _ = std::process::Command::new("taskkill")
                .args(["/F", "/T", "/PID", &pid_u32.to_string()])
                .creation_flags(CREATE_NO_WINDOW)
                .output();
        }
    }

    Json(json!({ "ok": true, "mode": "hard" }))
}

pub(crate) async fn get_draft_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let path_str = strip_windows_unc(&state.autosave_file);
    match fs::read_to_string(&state.autosave_file) {
        Ok(raw) => match serde_json::from_str::<Value>(&raw) {
            Ok(draft) => (
                StatusCode::OK,
                Json(json!({ "ok": true, "draft": draft, "path": path_str })),
            ),
            Err(_) => (
                StatusCode::OK,
                Json(json!({ "ok": true, "draft": Value::Null, "path": path_str })),
            ),
        },
        Err(_) => (
            StatusCode::OK,
            Json(json!({ "ok": true, "draft": Value::Null, "path": path_str })),
        ),
    }
}

pub(crate) async fn save_draft_handler(
    State(state): State<Arc<AppState>>,
    Json(payload): Json<Value>,
) -> impl IntoResponse {
    if let Some(parent) = state.autosave_file.parent() {
        if let Err(e) = fs::create_dir_all(parent) {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({ "ok": false, "error": format!("สร้างโฟลเดอร์ autosave ไม่สำเร็จ: {e}") })),
            );
        }
    }

    let serialized = match serde_json::to_string(&payload) {
        Ok(s) => s,
        Err(e) => {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({ "ok": false, "error": format!("แปลงข้อมูล draft ไม่สำเร็จ: {e}") })),
            );
        }
    };

    let tmp_path = state.autosave_file.with_extension("json.tmp");
    if let Err(e) = fs::write(&tmp_path, serialized.as_bytes()) {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": format!("เขียนไฟล์ draft ไม่สำเร็จ: {e}") })),
        );
    }

    if fs::rename(&tmp_path, &state.autosave_file).is_err() {
        let _ = fs::remove_file(&tmp_path);
        if let Err(e) = fs::write(&state.autosave_file, serialized.as_bytes()) {
            return (
                StatusCode::INTERNAL_SERVER_ERROR,
                Json(json!({ "ok": false, "error": format!("บันทึกไฟล์ draft ไม่สำเร็จ: {e}") })),
            );
        }
    }

    (
        StatusCode::OK,
        Json(json!({ "ok": true, "path": strip_windows_unc(&state.autosave_file) })),
    )
}

pub(crate) async fn format_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<CodeRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({ "action": "format", "code": req.code }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

pub(crate) async fn complete_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<CompleteRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({
            "action": "complete",
            "code": req.code,
            "line": req.line,
            "ch": req.ch,
            "cell_type": req.cell_type.unwrap_or_else(|| "code".to_string())
        }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(_) => (
            StatusCode::OK,
            Json(json!({
                "ok": false,
                "from_ch": req.ch,
                "to_ch": req.ch,
                "items": [],
                "signature": null
            })),
        ),
    }
}

pub(crate) async fn variables_list_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    match state
        .send_worker_action(json!({ "action": "variables" }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err, "variables": [] })),
        ),
    }
}

pub(crate) async fn variables_inspect_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<VarNameRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({ "action": "inspect", "name": req.name }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

pub(crate) async fn variables_delete_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<VarNameRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({ "action": "delete_var", "name": req.name }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

pub(crate) async fn variables_clear_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    match state
        .send_worker_action(json!({ "action": "clear_vars" }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

pub(crate) async fn reset_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let mut guard = state.worker.lock().await;
    if let Some(mut existing) = guard.take() {
        existing.shutdown().await;
    }
    *state.active_pid.lock().unwrap() = None;
    *state.active_interrupt_file.lock().unwrap() = None;

    match PythonWorker::spawn(&state.python_bin, &state.worker_script, &state.runtime_dir).await {
        Ok(new_worker) => {
            let ver = new_worker.polars_version.clone();
            *state.active_pid.lock().unwrap() = new_worker.pid;
            *state.active_interrupt_file.lock().unwrap() = Some(new_worker.interrupt_file.clone());
            *guard = Some(new_worker);
            (
                StatusCode::OK,
                Json(ResetResponse {
                    ok: true,
                    polars_version: Some(ver),
                    error: None,
                }),
            )
        }
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(ResetResponse {
                ok: false,
                polars_version: None,
                error: Some(err),
            }),
        ),
    }
}

fn build_fs_shortcuts(workspace_dir: &Path) -> Vec<Value> {
    let mut shortcuts = Vec::new();
    shortcuts.push(json!({
        "label": "📦 workspace_data",
        "path": workspace_dir.to_string_lossy()
    }));

    if let Ok(cwd) = env::current_dir() {
        shortcuts.push(json!({
            "label": "🏠 โฟลเดอร์ปัจจุบัน",
            "path": cwd.to_string_lossy()
        }));
    }

    let user_home = env::var_os("USERPROFILE").or_else(|| env::var_os("HOME"));
    if let Some(home_os) = user_home {
        let home = PathBuf::from(home_os);
        for (label, sub) in [
            ("🖥 Desktop", "Desktop"),
            ("📥 Downloads", "Downloads"),
            ("📄 Documents", "Documents"),
        ] {
            let candidate = home.join(sub);
            if candidate.exists() {
                shortcuts.push(json!({
                    "label": label,
                    "path": candidate.to_string_lossy()
                }));
            }
        }
    }

    #[cfg(windows)]
    {
        for letter in b'C'..=b'Z' {
            let drive = format!("{}:\\", letter as char);
            if Path::new(&drive).exists() {
                shortcuts.push(json!({
                    "label": format!("💿 {}:", letter as char),
                    "path": drive
                }));
            }
        }
    }

    #[cfg(not(windows))]
    {
        shortcuts.push(json!({ "label": "💿 /", "path": "/" }));
    }

    shortcuts
}

fn is_supported_data_file(path: &Path) -> bool {
    let Some(ext) = path.extension().and_then(|e| e.to_str()) else {
        return false;
    };
    matches!(
        ext.to_ascii_lowercase().as_str(),
        "csv"
            | "tsv"
            | "txt"
            | "xlsx"
            | "xls"
            | "parquet"
            | "pq"
            | "json"
            | "ndjson"
            | "jsonl"
            | "shp"
            | "geojson"
            | "gpkg"
    )
}


pub(crate) async fn fs_list_handler(
    State(state): State<Arc<AppState>>,
    Query(query): Query<FsQuery>,
) -> impl IntoResponse {
    let cleaned_input = query
        .path
        .as_deref()
        .map(clean_user_path_input)
        .unwrap_or_default();

    let raw_target = if cleaned_input.is_empty() {
        env::current_dir().unwrap_or_else(|_| state.workspace_dir.clone())
    } else {
        PathBuf::from(&cleaned_input)
    };

    let mut auto_selected_file: Option<Value> = None;
    let target_dir = if raw_target.is_file() {
        let full_file = fs::canonicalize(&raw_target).unwrap_or_else(|_| raw_target.clone());
        let file_clean = strip_windows_unc(&full_file);
        let file_name = full_file
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("data.csv")
            .to_string();
        auto_selected_file = Some(json!({
            "path": file_clean,
            "name": file_name
        }));
        full_file
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| state.workspace_dir.clone())
    } else {
        raw_target
    };

    let canonical = fs::canonicalize(&target_dir).unwrap_or(target_dir);
    let clean_current = strip_windows_unc(&canonical);
    let parent_path = Path::new(&clean_current)
        .parent()
        .map(|p| p.to_string_lossy().to_string());

    let Ok(dir_iter) = fs::read_dir(&clean_current) else {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({
                "ok": false,
                "error": format!("ไม่พบหรือไม่มีสิทธิ์เปิดโฟลเดอร์: {}", clean_current),
                "shortcuts": build_fs_shortcuts(&state.workspace_dir)
            })),
        );
    };

    let mut dirs = Vec::new();
    let mut files = Vec::new();

    for entry in dir_iter.flatten() {
        let path = entry.path();
        let Some(name_str) = path.file_name().and_then(|n| n.to_str()) else {
            continue;
        };
        if name_str.starts_with('.') {
            continue;
        }
        let Ok(meta) = entry.metadata() else {
            continue;
        };
        let path_str = strip_windows_unc(&path);
        if meta.is_dir() {
            dirs.push(json!({
                "name": name_str,
                "path": path_str,
                "is_dir": true,
                "size_bytes": 0
            }));
        } else if is_supported_data_file(&path) {
            files.push(json!({
                "name": name_str,
                "path": path_str,
                "is_dir": false,
                "size_bytes": meta.len()
            }));
        }
    }

    dirs.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
    files.sort_by(|a, b| a["name"].as_str().cmp(&b["name"].as_str()));
    dirs.extend(files);

    (
        StatusCode::OK,
        Json(json!({
            "ok": true,
            "current_path": clean_current,
            "parent_path": parent_path,
            "shortcuts": build_fs_shortcuts(&state.workspace_dir),
            "entries": dirs,
            "selected_file": auto_selected_file
        })),
    )
}


pub(crate) async fn upload_file_handler(
    State(state): State<Arc<AppState>>,
    mut multipart: Multipart,
) -> impl IntoResponse {
    if let Err(e) = fs::create_dir_all(&state.workspace_dir) {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(
                json!({ "ok": false, "error": format!("สร้างโฟลเดอร์ workspace_data ไม่สำเร็จ: {e}") }),
            ),
        );
    }

    while let Ok(Some(field)) = multipart.next_field().await {
        let Some(orig_name) = field.file_name().map(|s| s.to_string()) else {
            continue;
        };
        let safe_name: String = orig_name
            .chars()
            .map(|c| {
                if matches!(c, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|') {
                    '_'
                } else {
                    c
                }
            })
            .collect();

        let dest_path = state.workspace_dir.join(&safe_name);
        match field.bytes().await {
            Ok(data) => {
                if let Err(e) = fs::write(&dest_path, &data) {
                    return (
                        StatusCode::INTERNAL_SERVER_ERROR,
                        Json(json!({ "ok": false, "error": format!("บันทึกไฟล์ไม่สำเร็จ: {e}") })),
                    );
                }
                let full_path = fs::canonicalize(&dest_path)
                    .map(|p| strip_windows_unc(&p))
                    .unwrap_or_else(|_| dest_path.to_string_lossy().to_string());
                return (
                    StatusCode::OK,
                    Json(json!({
                        "ok": true,
                        "name": safe_name,
                        "path": full_path,
                        "size_bytes": data.len()
                    })),
                );
            }
            Err(e) => {
                return (
                    StatusCode::BAD_REQUEST,
                    Json(json!({ "ok": false, "error": format!("อ่านข้อมูลไฟล์อัปโหลดล้มเหลว: {e}") })),
                );
            }
        }
    }

    (
        StatusCode::BAD_REQUEST,
        Json(json!({ "ok": false, "error": "ไม่พบไฟล์ในคำขออัปโหลด" })),
    )
}

pub(crate) async fn excel_sheets_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<PathRequest>,
) -> impl IntoResponse {
    match state
        .send_worker_action(json!({ "action": "excel_sheets", "path": req.path }))
        .await
    {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err, "sheets": [] })),
        ),
    }
}

pub(crate) async fn export_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<ExportRequest>,
) -> Response {
    let ext = match req.format.as_str() {
        "csv" => "csv",
        "xlsx" => "xlsx",
        "parquet" => "parquet",
        _ => {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({ "ok": false, "error": "รูปแบบไฟล์ไม่ถูกต้อง" })),
            )
                .into_response();
        }
    };

    let clean_var: String = req
        .var_name
        .chars()
        .filter(|c| c.is_alphanumeric() || *c == '_')
        .collect();
    let base = if clean_var.is_empty() || clean_var == "__last_df__" {
        "polars_export".to_string()
    } else if let Some(rest) = clean_var.strip_prefix("__display_") {
        rest.split_once("__")
            .map(|(_, name)| name)
            .filter(|name| !name.is_empty())
            .unwrap_or("polars_export")
            .to_string()
    } else {
        clean_var
    };
    let default_name = format!("{base}.{ext}");

    let init_dir = req
        .initial_dir
        .as_deref()
        .map(clean_user_path_input)
        .filter(|s| !s.is_empty() && Path::new(s).is_dir());

    match pick_native_save_path(default_name.clone(), ext.to_string(), init_dir).await {
        Ok(Some(final_path)) => {
            let worker_res = state
                .send_worker_action(json!({
                    "action": "export",
                    "var_name": req.var_name,
                    "format": ext,
                    "out_path": final_path.to_string_lossy()
                }))
                .await;

            match worker_res {
                Ok(val) if val.get("ok").and_then(|v| v.as_bool()) == Some(true) => {
                    let saved_str = strip_windows_unc(&final_path);
                    let file_name = final_path
                        .file_name()
                        .and_then(|n| n.to_str())
                        .unwrap_or(&default_name)
                        .to_string();
                    let parent_dir = final_path.parent().map(strip_windows_unc);

                    (
                        StatusCode::OK,
                        Json(json!({
                            "ok": true,
                            "cancelled": false,
                            "saved_native": true,
                            "path": saved_str,
                            "name": file_name,
                            "parent_dir": parent_dir,
                            "rows": val.get("rows").cloned().unwrap_or(Value::Null),
                            "cols": val.get("cols").cloned().unwrap_or(Value::Null)
                        })),
                    )
                        .into_response()
                }
                Ok(val) => (StatusCode::BAD_REQUEST, Json(val)).into_response(),
                Err(err) => (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    Json(json!({ "ok": false, "error": err })),
                )
                    .into_response(),
            }
        }
        Ok(None) => (
            StatusCode::OK,
            Json(json!({ "ok": true, "cancelled": true })),
        )
            .into_response(),
        Err(ref err) if err == "NO_GUI" => {
            let export_dir = state.runtime_dir.join("exports");
            let _ = fs::create_dir_all(&export_dir);
            let stamp = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map(|d| d.as_millis())
                .unwrap_or(0);
            let temp_file = export_dir.join(format!("export_{stamp}.{ext}"));

            let worker_res = state
                .send_worker_action(json!({
                    "action": "export",
                    "var_name": req.var_name,
                    "format": ext,
                    "out_path": temp_file.to_string_lossy()
                }))
                .await;

            match worker_res {
                Ok(val) if val.get("ok").and_then(|v| v.as_bool()) == Some(true) => {
                    match fs::read(&temp_file) {
                        Ok(bytes) => {
                            let _ = fs::remove_file(&temp_file);
                            let content_type = match ext {
                                "csv" => "text/csv; charset=utf-8",
                                "xlsx" => {
                                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                                }
                                _ => "application/octet-stream",
                            };
                            let disposition = format!("attachment; filename=\"{default_name}\"");
                            (
                                StatusCode::OK,
                                [
                                    (header::CONTENT_TYPE, content_type.to_string()),
                                    (header::CONTENT_DISPOSITION, disposition),
                                ],
                                bytes,
                            )
                                .into_response()
                        }
                        Err(e) => (
                            StatusCode::INTERNAL_SERVER_ERROR,
                            Json(json!({ "ok": false, "error": format!("อ่านไฟล์ส่งออกไม่สำเร็จ: {e}") })),
                        )
                            .into_response(),
                    }
                }
                Ok(val) => {
                    let _ = fs::remove_file(&temp_file);
                    (StatusCode::BAD_REQUEST, Json(val)).into_response()
                }
                Err(err) => {
                    let _ = fs::remove_file(&temp_file);
                    (
                        StatusCode::INTERNAL_SERVER_ERROR,
                        Json(json!({ "ok": false, "error": err })),
                    )
                        .into_response()
                }
            }
        }
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        )
            .into_response(),
    }
}

