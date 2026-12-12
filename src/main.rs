use axum::{
    Json, Router,
    body::Bytes,
    extract::{DefaultBodyLimit, Multipart, Query, Request, State},
    http::{HeaderValue, StatusCode, header},
    middleware::{self, Next},
    response::{
        Html, IntoResponse, Response,
        sse::{Event, KeepAlive, Sse},
    },
    routing::{get, post},
};
use futures_core::Stream;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use std::{
    convert::Infallible,
    env,
    fs::{self, File},
    io::{Read, Seek, SeekFrom},
    net::{Ipv4Addr, SocketAddr},
    path::{Path, PathBuf},
    pin::Pin,
    process::Stdio,
    sync::{
        Arc, Mutex as StdMutex,
        atomic::{AtomicBool, Ordering},
    },
    task::{Context, Poll},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use sysinfo::{Pid, ProcessesToUpdate, System};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines},
    net::TcpListener,
    process::{Child, ChildStdin, ChildStdout, Command},
    sync::{Mutex as TokioMutex, mpsc},
};

const TRAILER_MAGIC: &[u8; 8] = b"PETLRT01";
const TRAILER_LEN: u64 = 48; // 8 bytes payload_size (u64 LE) + 32 bytes sha256 + 8 bytes magic

const CODEMIRROR_CSS: &str = include_str!("../assets/codemirror.css");
const CODEMIRROR_JS: &str = include_str!("../assets/codemirror.js");

const VEGA_JS: &str = include_str!("../assets/vendor/vega.min.js");
const VEGA_LITE_JS: &str = include_str!("../assets/vendor/vega-lite.min.js");
const VEGA_EMBED_JS: &str = include_str!("../assets/vendor/vega-embed.min.js");
const LEAFLET_JS: &str = include_str!("../assets/vendor/leaflet.js");
const LEAFLET_CSS: &str = include_str!("../assets/vendor/leaflet.css");
const LEAFLET_HEAT_JS: &str = include_str!("../assets/vendor/leaflet-heat.js");

const WORKER_PY: &str = include_str!("worker.py");
const INDEX_HTML: &str = include_str!("index.html");
const PROTO_PREFIX: &str = "__NB_JSON__:";

#[cfg(windows)]
mod win32_dialog {
    use std::ffi::OsString;
    use std::os::windows::ffi::{OsStrExt, OsStringExt};
    use std::ptr;

    #[repr(C)]
    #[allow(non_snake_case)]
    struct OPENFILENAMEW {
        lStructSize: u32,
        hwndOwner: isize,
        hInstance: isize,
        lpstrFilter: *const u16,
        lpstrCustomFilter: *mut u16,
        nMaxCustFilter: u32,
        nFilterIndex: u32,
        lpstrFile: *mut u16,
        nMaxFile: u32,
        lpstrFileTitle: *mut u16,
        nMaxFileTitle: u32,
        lpstrInitialDir: *const u16,
        lpstrTitle: *const u16,
        Flags: u32,
        nFileOffset: u16,
        nFileExtension: u16,
        lpstrDefExt: *const u16,
        lCustData: isize,
        lpfnHook: usize,
        lpTemplateName: *const u16,
        pvReserved: *mut core::ffi::c_void,
        dwReserved: u32,
        FlagsEx: u32,
    }

    #[link(name = "comdlg32")]
    unsafe extern "system" {
        fn GetOpenFileNameW(lpofn: *mut OPENFILENAMEW) -> i32;
        fn GetSaveFileNameW(lpofn: *mut OPENFILENAMEW) -> i32;
    }

    #[link(name = "user32")]
    unsafe extern "system" {
        fn GetForegroundWindow() -> isize;
    }

    #[link(name = "ole32")]
    unsafe extern "system" {
        fn CoInitializeEx(pvReserved: *const core::ffi::c_void, dwCoInit: u32) -> i32;
        fn CoUninitialize();
    }

    pub fn open_file_dialog(initial_dir: Option<&str>) -> Option<String> {
        const COINIT_APARTMENTTHREADED: u32 = 0x2;
        const OFN_FILEMUSTEXIST: u32 = 0x0000_1000;
        const OFN_PATHMUSTEXIST: u32 = 0x0000_0800;
        const OFN_NOCHANGEDIR: u32 = 0x0000_0008;
        const OFN_EXPLORER: u32 = 0x0008_0000;

        let filter_str = concat!(
            "Data & GIS Files (*.csv;*.xlsx;*.parquet;*.json;*.shp;*.geojson)\0",
            "*.csv;*.tsv;*.txt;*.xlsx;*.xls;*.parquet;*.pq;*.json;*.ndjson;*.jsonl;*.shp;*.geojson;*.gpkg\0",
            "CSV / Text (*.csv;*.tsv;*.txt)\0*.csv;*.tsv;*.txt\0",
            "Excel (*.xlsx;*.xls)\0*.xlsx;*.xls\0",
            "Parquet (*.parquet;*.pq)\0*.parquet;*.pq\0",
            "GIS / Shapefile (*.shp;*.geojson;*.gpkg)\0*.shp;*.geojson;*.gpkg\0",
            "All Files (*.*)\0*.*\0\0"
        );
        let filter_utf16: Vec<u16> = filter_str.encode_utf16().collect();
        let title_utf16: Vec<u16> = "Browse เลือกไฟล์ข้อมูล (Polars ETL Notebook)\0"
            .encode_utf16()
            .collect();

        let init_dir_utf16: Option<Vec<u16>> = initial_dir.map(|d| {
            std::ffi::OsStr::new(d)
                .encode_wide()
                .chain(std::iter::once(0))
                .collect()
        });

        let mut file_buf: Vec<u16> = vec![0u16; 4096];

        unsafe {
            let hr = CoInitializeEx(ptr::null(), COINIT_APARTMENTTHREADED);
            let should_uninit = hr == 0 || hr == 1;

            let hwnd = GetForegroundWindow();
            let mut ofn: OPENFILENAMEW = std::mem::zeroed();
            ofn.lStructSize = std::mem::size_of::<OPENFILENAMEW>() as u32;
            ofn.hwndOwner = hwnd;
            ofn.lpstrFilter = filter_utf16.as_ptr();
            ofn.nFilterIndex = 1;
            ofn.lpstrFile = file_buf.as_mut_ptr();
            ofn.nMaxFile = file_buf.len() as u32;
            ofn.lpstrInitialDir = init_dir_utf16
                .as_ref()
                .map(|v| v.as_ptr())
                .unwrap_or(ptr::null());
            ofn.lpstrTitle = title_utf16.as_ptr();
            ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER;

            let accepted = GetOpenFileNameW(&mut ofn) != 0;
            if should_uninit {
                CoUninitialize();
            }

            if accepted {
                let len = file_buf
                    .iter()
                    .position(|&c| c == 0)
                    .unwrap_or(file_buf.len());
                let os_str = OsString::from_wide(&file_buf[..len]);
                return Some(os_str.to_string_lossy().to_string());
            }
        }
        None
    }

    pub fn save_file_dialog(
        default_name: &str,
        ext: &str,
        initial_dir: Option<&str>,
    ) -> Option<String> {
        const COINIT_APARTMENTTHREADED: u32 = 0x2;
        const OFN_OVERWRITEPROMPT: u32 = 0x0000_0002;
        const OFN_PATHMUSTEXIST: u32 = 0x0000_0800;
        const OFN_NOCHANGEDIR: u32 = 0x0000_0008;
        const OFN_EXPLORER: u32 = 0x0008_0000;

        let filter_str = match ext {
            "ipynb" => concat!(
                "Jupyter Notebook (*.ipynb)\0*.ipynb\0",
                "JSON Files (*.json)\0*.json\0",
                "All Files (*.*)\0*.*\0\0"
            ),
            "py" => concat!("Python Script (*.py)\0*.py\0", "All Files (*.*)\0*.*\0\0"),
            "html" => concat!("HTML File (*.html)\0*.html\0", "All Files (*.*)\0*.*\0\0"),
            "csv" => concat!("CSV File (*.csv)\0*.csv\0", "All Files (*.*)\0*.*\0\0"),
            "xlsx" => concat!(
                "Excel Workbook (*.xlsx)\0*.xlsx\0",
                "All Files (*.*)\0*.*\0\0"
            ),
            "parquet" => concat!(
                "Apache Parquet (*.parquet)\0*.parquet\0",
                "All Files (*.*)\0*.*\0\0"
            ),
            _ => "All Files (*.*)\0*.*\0\0",
        };
        let filter_utf16: Vec<u16> = filter_str.encode_utf16().collect();
        let title_str = match ext {
            "ipynb" => "บันทึกไฟล์ Notebook (.ipynb)\0",
            "py" => "ส่งออกเป็นไฟล์ Python Script (.py)\0",
            "html" => "บันทึกไฟล์ HTML / รายงาน (.html)\0",
            "csv" => "ส่งออกตารางเป็น CSV (.csv)\0",
            "xlsx" => "ส่งออกตารางเป็น Excel (.xlsx)\0",
            "parquet" => "ส่งออกตารางเป็น Parquet (.parquet)\0",
            _ => "บันทึกไฟล์ (Polars ETL Notebook)\0",
        };
        let title_utf16: Vec<u16> = title_str.encode_utf16().collect();
        let def_ext_utf16: Vec<u16> = ext.encode_utf16().chain(std::iter::once(0)).collect();

        let init_dir_utf16: Option<Vec<u16>> = initial_dir.map(|d| {
            std::ffi::OsStr::new(d)
                .encode_wide()
                .chain(std::iter::once(0))
                .collect()
        });

        let mut file_buf: Vec<u16> = vec![0u16; 4096];
        let def_name_utf16: Vec<u16> = default_name.encode_utf16().collect();
        let copy_len = def_name_utf16.len().min(file_buf.len() - 1);
        file_buf[..copy_len].copy_from_slice(&def_name_utf16[..copy_len]);

        unsafe {
            let hr = CoInitializeEx(ptr::null(), COINIT_APARTMENTTHREADED);
            let should_uninit = hr == 0 || hr == 1;

            let hwnd = GetForegroundWindow();
            let mut ofn: OPENFILENAMEW = std::mem::zeroed();
            ofn.lStructSize = std::mem::size_of::<OPENFILENAMEW>() as u32;
            ofn.hwndOwner = hwnd;
            ofn.lpstrFilter = filter_utf16.as_ptr();
            ofn.nFilterIndex = 1;
            ofn.lpstrFile = file_buf.as_mut_ptr();
            ofn.nMaxFile = file_buf.len() as u32;
            ofn.lpstrInitialDir = init_dir_utf16
                .as_ref()
                .map(|v| v.as_ptr())
                .unwrap_or(ptr::null());
            ofn.lpstrTitle = title_utf16.as_ptr();
            ofn.lpstrDefExt = if ext.is_empty() {
                ptr::null()
            } else {
                def_ext_utf16.as_ptr()
            };
            ofn.Flags = OFN_OVERWRITEPROMPT | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER;

            let accepted = GetSaveFileNameW(&mut ofn) != 0;
            if should_uninit {
                CoUninitialize();
            }

            if accepted {
                let len = file_buf
                    .iter()
                    .position(|&c| c == 0)
                    .unwrap_or(file_buf.len());
                let os_str = OsString::from_wide(&file_buf[..len]);
                return Some(os_str.to_string_lossy().to_string());
            }
        }
        None
    }

    pub fn open_notebook_dialog(initial_dir: Option<&str>) -> Option<String> {
        const COINIT_APARTMENTTHREADED: u32 = 0x2;
        const OFN_FILEMUSTEXIST: u32 = 0x0000_1000;
        const OFN_PATHMUSTEXIST: u32 = 0x0000_0800;
        const OFN_NOCHANGEDIR: u32 = 0x0000_0008;
        const OFN_EXPLORER: u32 = 0x0008_0000;

        let filter_str = concat!(
            "Notebook & Python (*.ipynb;*.json;*.py)\0*.ipynb;*.json;*.py\0",
            "Jupyter Notebook (*.ipynb)\0*.ipynb\0",
            "Python Script (*.py)\0*.py\0",
            "All Files (*.*)\0*.*\0\0"
        );
        let filter_utf16: Vec<u16> = filter_str.encode_utf16().collect();
        let title_utf16: Vec<u16> = "เปิดไฟล์ Notebook (.ipynb / .py / .json)\0"
            .encode_utf16()
            .collect();

        let init_dir_utf16: Option<Vec<u16>> = initial_dir.map(|d| {
            std::ffi::OsStr::new(d)
                .encode_wide()
                .chain(std::iter::once(0))
                .collect()
        });

        let mut file_buf: Vec<u16> = vec![0u16; 4096];

        unsafe {
            let hr = CoInitializeEx(ptr::null(), COINIT_APARTMENTTHREADED);
            let should_uninit = hr == 0 || hr == 1;

            let hwnd = GetForegroundWindow();
            let mut ofn: OPENFILENAMEW = std::mem::zeroed();
            ofn.lStructSize = std::mem::size_of::<OPENFILENAMEW>() as u32;
            ofn.hwndOwner = hwnd;
            ofn.lpstrFilter = filter_utf16.as_ptr();
            ofn.nFilterIndex = 1;
            ofn.lpstrFile = file_buf.as_mut_ptr();
            ofn.nMaxFile = file_buf.len() as u32;
            ofn.lpstrInitialDir = init_dir_utf16
                .as_ref()
                .map(|v| v.as_ptr())
                .unwrap_or(ptr::null());
            ofn.lpstrTitle = title_utf16.as_ptr();
            ofn.Flags = OFN_FILEMUSTEXIST | OFN_PATHMUSTEXIST | OFN_NOCHANGEDIR | OFN_EXPLORER;

            let accepted = GetOpenFileNameW(&mut ofn) != 0;
            if should_uninit {
                CoUninitialize();
            }

            if accepted {
                let len = file_buf
                    .iter()
                    .position(|&c| c == 0)
                    .unwrap_or(file_buf.len());
                let os_str = OsString::from_wide(&file_buf[..len]);
                return Some(os_str.to_string_lossy().to_string());
            }
        }
        None
    }
}

#[cfg(windows)]
fn fill_os_random(buf: &mut [u8]) -> bool {
    const BCRYPT_USE_SYSTEM_PREFERRED_RNG: u32 = 0x0000_0002;
    #[link(name = "bcrypt")]
    unsafe extern "system" {
        fn BCryptGenRandom(
            hAlgorithm: *mut core::ffi::c_void,
            pbBuffer: *mut u8,
            cbBuffer: u32,
            dwFlags: u32,
        ) -> i32;
    }
    let status = unsafe {
        BCryptGenRandom(
            std::ptr::null_mut(),
            buf.as_mut_ptr(),
            buf.len() as u32,
            BCRYPT_USE_SYSTEM_PREFERRED_RNG,
        )
    };
    status == 0
}

#[cfg(unix)]
fn fill_os_random(buf: &mut [u8]) -> bool {
    if let Ok(mut fh) = File::open("/dev/urandom") {
        if fh.read_exact(buf).is_ok() {
            return true;
        }
    }
    false
}

#[cfg(unix)]
fn send_unix_sigint(pid: u32) {
    unsafe extern "C" {
        fn kill(pid: i32, sig: i32) -> i32;
    }
    const SIGINT: i32 = 2;
    unsafe {
        let _ = kill(pid as i32, SIGINT);
    }
}

fn generate_session_token() -> String {
    let mut bytes = [0u8; 32];
    if !fill_os_random(&mut bytes) {
        use std::collections::hash_map::RandomState;
        use std::hash::{BuildHasher, Hasher};
        let now_nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let pid = std::process::id();
        for chunk in bytes.chunks_mut(8) {
            let mut h = RandomState::new().build_hasher();
            h.write_u128(now_nanos);
            h.write_u32(pid);
            let v = h.finish().to_le_bytes();
            let n = chunk.len().min(v.len());
            chunk[..n].copy_from_slice(&v[..n]);
        }
    }
    bytes_to_hex(&bytes)
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

fn is_allowed_local_host(host: &str, port: u16) -> bool {
    let h = host.trim().to_ascii_lowercase();
    h == format!("127.0.0.1:{port}")
        || h == format!("localhost:{port}")
        || h == format!("[::1]:{port}")
        || (port == 80 && (h == "127.0.0.1" || h == "localhost" || h == "[::1]"))
}

fn is_allowed_local_origin(origin: &str, port: u16) -> bool {
    let o = origin.trim().to_ascii_lowercase();
    o == format!("http://127.0.0.1:{port}")
        || o == format!("http://localhost:{port}")
        || o == format!("http://[::1]:{port}")
        || (port == 80 && (o == "http://127.0.0.1" || o == "http://localhost" || o == "http://[::1]"))
}

async fn security_guard_middleware(
    State(state): State<Arc<AppState>>,
    req: Request,
    next: Next,
) -> Response {
    if let Some(host_val) = req.headers().get(header::HOST) {
        let ok = host_val
            .to_str()
            .map(|s| is_allowed_local_host(s, state.bound_port))
            .unwrap_or(false);
        if !ok {
            return (
                StatusCode::FORBIDDEN,
                Json(json!({ "ok": false, "error": "Forbidden host header" })),
            )
                .into_response();
        }
    }

    if let Some(sec_site) = req.headers().get("sec-fetch-site") {
        if let Ok(s) = sec_site.to_str() {
            if s.eq_ignore_ascii_case("cross-site") {
                return (
                    StatusCode::FORBIDDEN,
                    Json(json!({ "ok": false, "error": "Cross-site request blocked" })),
                )
                    .into_response();
            }
        }
    }

    if let Some(origin_val) = req.headers().get(header::ORIGIN) {
        let ok = origin_val
            .to_str()
            .map(|s| is_allowed_local_origin(s, state.bound_port))
            .unwrap_or(false);
        if !ok {
            return (
                StatusCode::FORBIDDEN,
                Json(json!({ "ok": false, "error": "Forbidden origin" })),
            )
                .into_response();
        }
    }

    let path = req.uri().path().to_string();
    if path.starts_with("/api/") {
        let token_ok = req
            .headers()
            .get("x-nb-token")
            .and_then(|v| v.to_str().ok())
            .map(|tok| constant_time_eq(tok.as_bytes(), state.session_token.as_bytes()))
            .unwrap_or(false);
        if !token_ok {
            return (
                StatusCode::FORBIDDEN,
                Json(json!({
                    "ok": false,
                    "error": "Session Token ไม่ถูกต้องหรือหมดอายุ — กรุณารีเฟรชหน้าเบราว์เซอร์ (F5)"
                })),
            )
                .into_response();
        }
    }

    let mut resp = next.run(req).await;
    if path == "/" || path.starts_with("/api/") {
        resp.headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    }
    resp
}

struct SseChannelStream {
    rx: mpsc::UnboundedReceiver<Result<Event, Infallible>>,
}

impl Stream for SseChannelStream {
    type Item = Result<Event, Infallible>;

    fn poll_next(mut self: Pin<&mut Self>, cx: &mut Context<'_>) -> Poll<Option<Self::Item>> {
        self.rx.poll_recv(cx)
    }
}

struct PythonWorker {
    child: Child,
    pid: Option<u32>,
    stdin: ChildStdin,
    stdout_lines: Lines<BufReader<ChildStdout>>,
    polars_version: String,
    interrupt_file: PathBuf,
}

impl PythonWorker {
    async fn spawn(
        python_bin: &Path,
        worker_script: &Path,
        runtime_dir: &Path,
    ) -> Result<Self, String> {
        let stamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_nanos())
            .unwrap_or(0);
        let interrupt_file = runtime_dir.join(format!(".nb_interrupt_{stamp}.flag"));
        let _ = fs::remove_file(&interrupt_file);

        let mut cmd = Command::new(python_bin);
        cmd.arg("-I")
            .arg("-X")
            .arg("utf8")
            .arg("-u")
            .arg(worker_script)
            .env_remove("PYTHONPATH")
            .env_remove("PYTHONHOME")
            .env("PYTHONUTF8", "1")
            .env("PYTHONIOENCODING", "utf-8")
            .env("PYTHONNOUSERSITE", "1")
            .env("NB_INTERRUPT_FILE", &interrupt_file)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        #[cfg(windows)]
        {
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("ไม่สามารถเปิดโปรเซส Python ได้: {e}"))?;

        let pid = child.id();
        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "ไม่สามารถเชื่อมต่อ stdin ของ Python Worker".to_string())?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "ไม่สามารถเชื่อมต่อ stdout ของ Python Worker".to_string())?;

        if let Some(stderr) = child.stderr.take() {
            tokio::spawn(async move {
                let mut reader = BufReader::new(stderr).lines();
                while let Ok(Some(line)) = reader.next_line().await {
                    eprintln!("[python-worker] {line}");
                }
            });
        }

        let mut stdout_lines = BufReader::new(stdout).lines();
        let ready_payload = read_protocol_json(&mut stdout_lines).await?;
        if ready_payload.get("status").and_then(|v| v.as_str()) != Some("ready") {
            return Err(format!("Worker ส่งสถานะเริ่มต้นผิดปกติ: {ready_payload}"));
        }

        let polars_version = ready_payload
            .get("polars_version")
            .and_then(|v| v.as_str())
            .unwrap_or("unknown")
            .to_string();

        Ok(Self {
            child,
            pid,
            stdin,
            stdout_lines,
            polars_version,
            interrupt_file,
        })
    }

    async fn send_payload(&mut self, payload_obj: &Value) -> Result<(), String> {
        let payload = serde_json::to_string(payload_obj)
            .map_err(|e| format!("แปลงคำสั่งเป็น JSON ไม่สำเร็จ: {e}"))?;

        self.stdin
            .write_all(payload.as_bytes())
            .await
            .map_err(|e| format!("ส่งข้อมูลไปยัง Python Worker ล้มเหลว: {e}"))?;
        self.stdin
            .write_all(b"\n")
            .await
            .map_err(|e| format!("ส่ง newline ไปยัง Python Worker ล้มเหลว: {e}"))?;
        self.stdin
            .flush()
            .await
            .map_err(|e| format!("flush ข้อมูลไปยัง Python Worker ล้มเหลว: {e}"))?;
        Ok(())
    }

    async fn request(&mut self, payload_obj: &Value) -> Result<Value, String> {
        self.send_payload(payload_obj).await?;
        read_protocol_json(&mut self.stdout_lines).await
    }

    async fn request_stream<F>(&mut self, payload_obj: &Value, mut on_event: F) -> Result<(), String>
    where
        F: FnMut(Value),
    {
        self.send_payload(payload_obj).await?;
        loop {
            let msg = read_protocol_json(&mut self.stdout_lines).await?;
            let is_done = match msg.get("event").and_then(|v| v.as_str()) {
                Some("done") => true,
                None => true,
                _ => false,
            };
            on_event(msg);
            if is_done {
                return Ok(());
            }
        }
    }

    async fn shutdown(&mut self) {
        let _ = fs::remove_file(&self.interrupt_file);
        let _ = self.child.kill().await;
        let _ = self.child.wait().await;
    }
}

async fn read_protocol_json(
    stdout_lines: &mut Lines<BufReader<ChildStdout>>,
) -> Result<Value, String> {
    while let Some(line) = stdout_lines
        .next_line()
        .await
        .map_err(|e| format!("อ่านผลลัพธ์จาก Python Worker ล้มเหลว: {e}"))?
    {
        if let Some(raw_json) = line.strip_prefix(PROTO_PREFIX) {
            return serde_json::from_str::<Value>(raw_json)
                .map_err(|e| format!("แปลง JSON จาก Python Worker ไม่สำเร็จ: {e}"));
        }
    }
    Err("Python Worker ปิดตัวลงกะทันหัน".to_string())
}

struct AppState {
    runtime_dir: PathBuf,
    workspace_dir: PathBuf,
    autosave_file: PathBuf,
    python_bin: PathBuf,
    worker_script: PathBuf,
    session_token: String,
    bound_port: u16,
    worker: TokioMutex<Option<PythonWorker>>,
    active_pid: StdMutex<Option<u32>>,
    active_interrupt_file: StdMutex<Option<PathBuf>>,
    interrupted: AtomicBool,
    sys: StdMutex<System>,
}

impl AppState {
    fn clear_stale_interrupt_flag(&self) {
        if let Some(ref p) = *self.active_interrupt_file.lock().unwrap() {
            let _ = fs::remove_file(p);
        }
    }

    async fn send_worker_action(&self, payload: Value) -> Result<Value, String> {
        let mut guard = self.worker.lock().await;
        if guard.is_none() {
            let w = PythonWorker::spawn(&self.python_bin, &self.worker_script, &self.runtime_dir)
                .await?;
            *self.active_pid.lock().unwrap() = w.pid;
            *self.active_interrupt_file.lock().unwrap() = Some(w.interrupt_file.clone());
            *guard = Some(w);
        }

        let res = guard.as_mut().unwrap().request(&payload).await;
        if res.is_err() {
            if let Some(mut dead) = guard.take() {
                dead.shutdown().await;
            }
            *self.active_pid.lock().unwrap() = None;
            *self.active_interrupt_file.lock().unwrap() = None;
        }
        res
    }
}

#[derive(Deserialize)]
struct CodeRequest {
    code: String,
    #[serde(default)]
    cell_type: Option<String>,
    #[serde(default)]
    sql_var: Option<String>,
}

#[derive(Deserialize)]
struct CompleteRequest {
    code: String,
    line: usize,
    ch: usize,
    #[serde(default)]
    cell_type: Option<String>,
}

#[derive(Deserialize)]
struct DirectSaveFileRequest {
    path: String,
    content: String,
}

fn default_table_limit() -> usize {
    100
}

#[derive(Deserialize)]
struct TableQueryRequest {
    var_name: String,
    #[serde(default)]
    offset: usize,
    #[serde(default = "default_table_limit")]
    limit: usize,
    #[serde(default)]
    sort_col: Option<String>,
    #[serde(default)]
    sort_desc: bool,
    #[serde(default)]
    search: Option<String>,
}

#[derive(Deserialize)]
struct ProfileRequest {
    var_name: String,
}

#[derive(Deserialize)]
struct VarNameRequest {
    name: String,
}

#[derive(Deserialize)]
struct PathRequest {
    path: String,
}

#[derive(Deserialize)]
struct PickFileRequest {
    initial_dir: Option<String>,
}

#[derive(Deserialize)]
struct SaveFileRequest {
    default_name: String,
    extension: String,
    content: String,
    initial_dir: Option<String>,
}

#[derive(Deserialize)]
struct ExportRequest {
    var_name: String,
    format: String,
    #[serde(default)]
    initial_dir: Option<String>,
}

#[derive(Deserialize)]
struct FsQuery {
    path: Option<String>,
}

#[derive(Deserialize)]
struct InterruptRequest {
    #[serde(default)]
    force: bool,
}

#[derive(Serialize)]
struct ResetResponse {
    ok: bool,
    polars_version: Option<String>,
    error: Option<String>,
}

fn cache_base_dir() -> Result<PathBuf, String> {
    #[cfg(windows)]
    {
        if let Some(local_app_data) = env::var_os("LOCALAPPDATA") {
            return Ok(PathBuf::from(local_app_data));
        }
        if let Some(user_profile) = env::var_os("USERPROFILE") {
            return Ok(PathBuf::from(user_profile).join("AppData").join("Local"));
        }
        Err("ไม่พบตัวแปรแวดล้อม LOCALAPPDATA หรือ USERPROFILE".to_string())
    }

    #[cfg(not(windows))]
    {
        if let Some(xdg_cache) = env::var_os("XDG_CACHE_HOME") {
            return Ok(PathBuf::from(xdg_cache));
        }
        if let Some(home) = env::var_os("HOME") {
            return Ok(PathBuf::from(home).join(".cache"));
        }
        Err("ไม่พบตัวแปรแวดล้อม HOME สำหรับสร้างโฟลเดอร์ Cache".to_string())
    }
}

fn python_binary_path(runtime_dir: &Path) -> PathBuf {
    #[cfg(windows)]
    {
        runtime_dir.join("python").join("python.exe")
    }
    #[cfg(not(windows))]
    {
        runtime_dir.join("python").join("bin").join("python3")
    }
}

#[cfg(unix)]
fn ensure_unix_executable_permissions(runtime_dir: &Path) -> Result<(), String> {
    use std::os::unix::fs::PermissionsExt;

    let bin_dir = runtime_dir.join("python").join("bin");
    if bin_dir.exists() {
        let entries =
            fs::read_dir(&bin_dir).map_err(|e| format!("อ่านโฟลเดอร์ python/bin ไม่สำเร็จ: {e}"))?;
        for entry in entries.flatten() {
            let path = entry.path();
            if path.is_file() {
                if let Ok(meta) = fs::metadata(&path) {
                    let mut perms = meta.permissions();
                    perms.set_mode(0o755);
                    let _ = fs::set_permissions(&path, perms);
                }
            }
        }
    }
    Ok(())
}

fn bytes_to_hex(bytes: &[u8]) -> String {
    let mut s = String::with_capacity(bytes.len() * 2);
    for b in bytes {
        use std::fmt::Write;
        let _ = write!(&mut s, "{b:02x}");
    }
    s
}

enum RuntimeSource {
    /// โหมด Single Binary (ต่อท้าย exe ด้วย pack_binary)
    AppendedTrailer {
        exe_path: PathBuf,
        payload_offset: u64,
        payload_size: u64,
        hash: String,
    },
    /// โหมด Dev (`cargo run`) หรือ Sidecar (`assets/runtime.tar.zst` ข้างไฟล์)
    ExternalArchive { zst_path: PathBuf, hash: String },
    /// โฟลเดอร์ runtime/python ที่แตกไว้แล้วข้างไฟล์
    PreUnpackedDir { runtime_dir: PathBuf },
}

fn detect_runtime_source() -> Result<RuntimeSource, String> {
    // 1. ตรวจหา Trailer ท้ายไฟล์ binary ปัจจุบัน (โหมด Append Single Binary)
    if let Ok(exe_path) = env::current_exe() {
        if let Ok(mut fh) = File::open(&exe_path) {
            if let Ok(meta) = fh.metadata() {
                let file_len = meta.len();
                if file_len > TRAILER_LEN {
                    if fh.seek(SeekFrom::End(-(TRAILER_LEN as i64))).is_ok() {
                        let mut trailer = [0u8; TRAILER_LEN as usize];
                        if fh.read_exact(&mut trailer).is_ok() && &trailer[40..48] == TRAILER_MAGIC
                        {
                            let payload_size =
                                u64::from_le_bytes(trailer[0..8].try_into().unwrap());
                            let hash = bytes_to_hex(&trailer[8..40]);
                            if payload_size > 0 && file_len >= TRAILER_LEN + payload_size {
                                let payload_offset = file_len - TRAILER_LEN - payload_size;
                                return Ok(RuntimeSource::AppendedTrailer {
                                    exe_path,
                                    payload_offset,
                                    payload_size,
                                    hash,
                                });
                            }
                        }
                    }
                }
            }
        }
    }

    // 2. ค้นหาไฟล์ assets/runtime.tar.zst หรือโฟลเดอร์ runtime/ ข้างไฟล์ exe / cwd / CARGO_MANIFEST_DIR
    let mut search_roots: Vec<PathBuf> = Vec::new();
    if let Ok(exe_path) = env::current_exe() {
        if let Some(dir) = exe_path.parent() {
            search_roots.push(dir.to_path_buf());
        }
    }
    if let Ok(cwd) = env::current_dir() {
        search_roots.push(cwd);
    }
    if let Some(manifest) = option_env!("CARGO_MANIFEST_DIR") {
        search_roots.push(PathBuf::from(manifest));
    }

    for root in &search_roots {
        let zst_path = root.join("assets").join("runtime.tar.zst");
        if zst_path.is_file() {
            let sha_path = root.join("assets").join("runtime.sha256");
            let hash = fs::read_to_string(&sha_path)
                .ok()
                .map(|s| s.trim().to_string())
                .filter(|s| s.len() >= 16)
                .unwrap_or_else(|| {
                    let size = fs::metadata(&zst_path).map(|m| m.len()).unwrap_or(0);
                    format!("dev_runtime_{size:016x}")
                });
            return Ok(RuntimeSource::ExternalArchive { zst_path, hash });
        }
    }

    for root in &search_roots {
        let runtime_dir = root.join("runtime");
        if python_binary_path(&runtime_dir).is_file() {
            return Ok(RuntimeSource::PreUnpackedDir { runtime_dir });
        }
    }

    Err(
        "ไม่พบ Python Runtime ทั้งแบบฝังท้าย Binary และแบบ assets/runtime.tar.zst — กรุณารัน scripts/setup_runtime และ scripts/pack_binary ก่อนครับ"
            .to_string(),
    )
}

fn unpack_zstd_stream<R: Read>(reader: R, runtime_dir: &Path, hash: &str) -> Result<(), String> {
    if runtime_dir.exists() {
        fs::remove_dir_all(runtime_dir).map_err(|e| format!("ล้างโฟลเดอร์ Cache เดิมล้มเหลว: {e}"))?;
    }
    fs::create_dir_all(runtime_dir).map_err(|e| format!("สร้างโฟลเดอร์ Cache ไม่สำเร็จ: {e}"))?;

    let decoder = zstd::stream::read::Decoder::new(reader)
        .map_err(|e| format!("สร้างตัวถอดรหัส zstd ไม่สำเร็จ: {e}"))?;
    let mut archive = tar::Archive::new(decoder);
    archive
        .unpack(runtime_dir)
        .map_err(|e| format!("แตกไฟล์ runtime.tar.zst ไม่สำเร็จ: {e}"))?;

    #[cfg(unix)]
    ensure_unix_executable_permissions(runtime_dir)?;

    let ready_marker = runtime_dir.join(".ready");
    fs::write(&ready_marker, hash).map_err(|e| format!("บันทึกไฟล์สถานะ .ready ไม่สำเร็จ: {e}"))?;
    Ok(())
}

fn prepare_embedded_runtime() -> Result<(PathBuf, PathBuf, PathBuf), String> {
    let source = detect_runtime_source()?;

    let (runtime_dir, python_bin) = match source {
        RuntimeSource::PreUnpackedDir { runtime_dir } => {
            let py = python_binary_path(&runtime_dir);
            println!("ใช้โฟลเดอร์ Python Runtime ตรงจาก: {}", runtime_dir.display());
            (runtime_dir, py)
        }
        RuntimeSource::AppendedTrailer {
            exe_path,
            payload_offset,
            payload_size,
            hash,
        } => {
            let short_hash = &hash[..hash.len().min(16)];
            let runtime_dir = cache_base_dir()?
                .join("polars-etl-notebook")
                .join(short_hash);
            let ready_marker = runtime_dir.join(".ready");
            let python_bin = python_binary_path(&runtime_dir);

            if !ready_marker.exists() || !python_bin.exists() {
                println!(
                    "กำลังแตก Python + Polars + GIS + ML Runtime (Streaming) ครั้งแรกไปยัง: {}",
                    runtime_dir.display()
                );
                let mut fh = File::open(&exe_path)
                    .map_err(|e| format!("เปิดไฟล์ binary เพื่อแตก runtime ไม่สำเร็จ: {e}"))?;
                fh.seek(SeekFrom::Start(payload_offset))
                    .map_err(|e| format!("เลื่อนตำแหน่งไฟล์ไปที่ payload ไม่สำเร็จ: {e}"))?;
                let limited = fh.take(payload_size);
                unpack_zstd_stream(limited, &runtime_dir, &hash)?;
                println!("แตกไฟล์ Runtime เสร็จสมบูรณ์!");
            } else {
                println!(
                    "พบ Runtime ใน Cache พร้อมใช้งานทันที: {}",
                    runtime_dir.display()
                );
            }
            (runtime_dir, python_bin)
        }
        RuntimeSource::ExternalArchive { zst_path, hash } => {
            let short_hash = &hash[..hash.len().min(16)];
            let runtime_dir = cache_base_dir()?
                .join("polars-etl-notebook")
                .join(short_hash);
            let ready_marker = runtime_dir.join(".ready");
            let python_bin = python_binary_path(&runtime_dir);

            if !ready_marker.exists() || !python_bin.exists() {
                println!(
                    "กำลังแตก Runtime จาก {} ไปยัง: {}",
                    zst_path.display(),
                    runtime_dir.display()
                );
                let fh = File::open(&zst_path)
                    .map_err(|e| format!("เปิดไฟล์ {} ไม่สำเร็จ: {e}", zst_path.display()))?;
                unpack_zstd_stream(fh, &runtime_dir, &hash)?;
                println!("แตกไฟล์ Runtime เสร็จสมบูรณ์!");
            } else {
                println!(
                    "พบ Runtime ใน Cache พร้อมใช้งานทันที: {}",
                    runtime_dir.display()
                );
            }
            (runtime_dir, python_bin)
        }
    };

    let worker_script = runtime_dir.join("worker.py");
    fs::write(&worker_script, WORKER_PY.as_bytes())
        .map_err(|e| format!("เขียนไฟล์ worker.py ไม่สำเร็จ: {e}"))?;

    Ok((runtime_dir, python_bin, worker_script))
}

async fn index_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let rendered = INDEX_HTML.replace("__NB_SESSION_TOKEN__", &state.session_token);
    Html(rendered)
}

async fn codemirror_css_handler() -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "text/css; charset=utf-8")],
        CODEMIRROR_CSS,
    )
}

async fn codemirror_js_handler() -> impl IntoResponse {
    (
        [(
            header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        CODEMIRROR_JS,
    )
}

async fn vega_js_handler() -> impl IntoResponse {
    (
        [(
            header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        VEGA_JS,
    )
}

async fn vega_lite_js_handler() -> impl IntoResponse {
    (
        [(
            header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        VEGA_LITE_JS,
    )
}

async fn vega_embed_js_handler() -> impl IntoResponse {
    (
        [(
            header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        VEGA_EMBED_JS,
    )
}

async fn leaflet_js_handler() -> impl IntoResponse {
    (
        [(
            header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        LEAFLET_JS,
    )
}

async fn leaflet_css_handler() -> impl IntoResponse {
    (
        [(header::CONTENT_TYPE, "text/css; charset=utf-8")],
        LEAFLET_CSS,
    )
}

async fn leaflet_heat_js_handler() -> impl IntoResponse {
    (
        [(
            header::CONTENT_TYPE,
            "application/javascript; charset=utf-8",
        )],
        LEAFLET_HEAT_JS,
    )
}

async fn system_status_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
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

async fn run_handler(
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

async fn run_stream_handler(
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

async fn table_query_handler(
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

async fn table_profile_handler(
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

async fn interrupt_handler(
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
                send_unix_sigint(pid_u32);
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

async fn get_draft_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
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

async fn save_draft_handler(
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

async fn format_handler(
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

async fn complete_handler(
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

async fn variables_list_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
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

async fn variables_inspect_handler(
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

async fn variables_delete_handler(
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

async fn variables_clear_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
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

async fn reset_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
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

fn clean_user_path_input(raw: &str) -> String {
    let mut s = raw.trim();
    if let Some(rest) = s.strip_prefix("r\"").or_else(|| s.strip_prefix("r'")) {
        s = rest;
    }
    s.trim_matches(|c| c == '"' || c == '\'').trim().to_string()
}

fn strip_windows_unc(p: &Path) -> String {
    let raw = p.to_string_lossy().to_string();
    raw.strip_prefix(r"\\?\").unwrap_or(&raw).to_string()
}

async fn fs_list_handler(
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

async fn native_pick_file_handler(body: Bytes) -> impl IntoResponse {
    let init_dir = serde_json::from_slice::<PickFileRequest>(&body)
        .ok()
        .and_then(|r| r.initial_dir)
        .map(|s| clean_user_path_input(&s))
        .filter(|s| !s.is_empty() && Path::new(s).is_dir());

    let picked = tokio::task::spawn_blocking(move || -> Result<Option<String>, String> {
        #[cfg(windows)]
        {
            Ok(win32_dialog::open_file_dialog(init_dir.as_deref()))
        }

        #[cfg(target_os = "macos")]
        {
            let osa = r#"
on run argv
    tell application "System Events"
        activate
        set thePrompt to "เลือกไฟล์ข้อมูล (CSV, Excel, Parquet, JSON, Shapefile)"
        if (count of argv) > 0 and (item 1 of argv) is not "" then
            try
                set initFolder to POSIX file (item 1 of argv) as alias
                set chosenFile to choose file with prompt thePrompt default location initFolder
                return POSIX path of chosenFile
            end try
        end if
        set chosenFile to choose file with prompt thePrompt
        return POSIX path of chosenFile
    end tell
end run
"#;
            let mut cmd = std::process::Command::new("osascript");
            cmd.arg("-e").arg(osa);
            if let Some(ref dir) = init_dir {
                cmd.arg("--").arg(dir);
            }
            let output = cmd
                .output()
                .map_err(|e| format!("เปิด macOS Finder ไม่สำเร็จ: {e}"))?;
            if !output.status.success() {
                return Ok(None);
            }
            let path_str = String::from_utf8_lossy(&output.stdout).trim().to_string();
            Ok(if path_str.is_empty() { None } else { Some(path_str) })
        }

        #[cfg(all(unix, not(target_os = "macos")))]
        {
            if env::var_os("DISPLAY").is_none() && env::var_os("WAYLAND_DISPLAY").is_none() {
                return Err(
                    "เครื่อง Linux นี้ไม่มีหน้าจอ GUI (Headless) กรุณาคลิกเลือกไฟล์จากรายการโฟลเดอร์ด้านล่างแทนครับ"
                        .to_string(),
                );
            }

            let start_dir = init_dir
                .map(|d| if d.ends_with('/') { d } else { format!("{d}/") })
                .unwrap_or_default();

            let mut zenity_cmd = std::process::Command::new("zenity");
            zenity_cmd.args([
                "--file-selection",
                "--title=เลือกไฟล์ข้อมูลเข้า Polars",
                "--file-filter=Data & GIS Files | *.csv *.tsv *.txt *.xlsx *.xls *.parquet *.pq *.json *.ndjson *.jsonl *.shp *.geojson *.gpkg",
                "--file-filter=All Files | *",
            ]);
            if !start_dir.is_empty() {
                zenity_cmd.arg(format!("--filename={start_dir}"));
            }
            if let Ok(output) = zenity_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            let mut kdialog_cmd = std::process::Command::new("kdialog");
            kdialog_cmd.arg("--getopenfilename");
            kdialog_cmd.arg(if start_dir.is_empty() { "." } else { &start_dir });
            kdialog_cmd.arg(
                "*.csv *.tsv *.txt *.xlsx *.xls *.parquet *.pq *.json *.ndjson *.jsonl *.shp *.geojson *.gpkg|Data & GIS Files",
            );
            if let Ok(output) = kdialog_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            let mut yad_cmd = std::process::Command::new("yad");
            yad_cmd.args(["--file", "--title=เลือกไฟล์ข้อมูลเข้า Polars"]);
            if !start_dir.is_empty() {
                yad_cmd.arg(format!("--filename={start_dir}"));
            }
            if let Ok(output) = yad_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            Err(
                "ไม่พบโปรแกรมเปิดหน้าต่างไฟล์ (zenity / kdialog / yad) บน Linux เครื่องนี้ — สามารถคลิกเลือกไฟล์จากตารางโฟลเดอร์ด้านล่างได้ทันทีครับ"
                    .to_string(),
            )
        }
    })
    .await
    .map_err(|e| format!("Task join error: {e}"));

    match picked {
        Ok(Ok(Some(full_path))) => {
            let p = PathBuf::from(&full_path);
            let name = p
                .file_name()
                .and_then(|n| n.to_str())
                .unwrap_or("data.csv")
                .to_string();
            let parent = p.parent().map(|d| d.to_string_lossy().to_string());
            (
                StatusCode::OK,
                Json(json!({
                    "ok": true,
                    "cancelled": false,
                    "path": full_path,
                    "name": name,
                    "parent_dir": parent
                })),
            )
        }
        Ok(Ok(None)) => (
            StatusCode::OK,
            Json(json!({ "ok": true, "cancelled": true })),
        ),
        Ok(Err(err)) | Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

fn ensure_save_extension(chosen_path: &str, clean_ext: &str) -> PathBuf {
    let mut final_path = PathBuf::from(chosen_path);
    if !clean_ext.is_empty() {
        let has_valid_ext = final_path
            .extension()
            .and_then(|e| e.to_str())
            .map(|e| {
                e.eq_ignore_ascii_case(clean_ext)
                    || (clean_ext == "ipynb" && e.eq_ignore_ascii_case("json"))
            })
            .unwrap_or(false);
        if !has_valid_ext {
            let mut os_path = final_path.into_os_string();
            os_path.push(".");
            os_path.push(clean_ext);
            final_path = PathBuf::from(os_path);
        }
    }
    final_path
}

async fn pick_native_save_path(
    default_name: String,
    clean_ext: String,
    init_dir: Option<String>,
) -> Result<Option<PathBuf>, String> {
    let ext_for_dialog = clean_ext.clone();

    let picked = tokio::task::spawn_blocking(move || -> Result<Option<String>, String> {
        #[cfg(windows)]
        {
            Ok(win32_dialog::save_file_dialog(
                &default_name,
                &ext_for_dialog,
                init_dir.as_deref(),
            ))
        }

        #[cfg(target_os = "macos")]
        {
            let prompt = match ext_for_dialog.as_str() {
                "ipynb" => "เลือกตำแหน่งและชื่อไฟล์ Notebook (.ipynb)",
                "py" => "เลือกตำแหน่งและชื่อไฟล์ Python Script (.py)",
                "html" => "เลือกตำแหน่งและชื่อไฟล์ HTML / รายงาน (.html)",
                "csv" => "เลือกตำแหน่งและชื่อไฟล์ตาราง CSV (.csv)",
                "xlsx" => "เลือกตำแหน่งและชื่อไฟล์ตาราง Excel (.xlsx)",
                "parquet" => "เลือกตำแหน่งและชื่อไฟล์ตาราง Parquet (.parquet)",
                _ => "เลือกตำแหน่งและชื่อไฟล์สำหรับบันทึก",
            };
            let osa = r#"
on run argv
    set thePrompt to item 1 of argv
    set defName to item 2 of argv
    set hasInit to false
    set initFolder to missing value
    if (count of argv) > 2 and (item 3 of argv) is not "" then
        try
            set initFolder to POSIX file (item 3 of argv) as alias
            set hasInit to true
        end try
    end if
    tell application "System Events"
        activate
        if hasInit then
            set chosenFile to choose file name with prompt thePrompt default name defName default location initFolder
        else
            set chosenFile to choose file name with prompt thePrompt default name defName
        end if
        return POSIX path of chosenFile
    end tell
end run
"#;
            let mut cmd = std::process::Command::new("osascript");
            cmd.arg("-e")
                .arg(osa)
                .arg("--")
                .arg(prompt)
                .arg(&default_name);
            if let Some(ref dir) = init_dir {
                cmd.arg(dir);
            }
            let output = cmd
                .output()
                .map_err(|e| format!("เปิด macOS Save Dialog ไม่สำเร็จ: {e}"))?;
            if !output.status.success() {
                return Ok(None);
            }
            let path_str = String::from_utf8_lossy(&output.stdout).trim().to_string();
            Ok(if path_str.is_empty() {
                None
            } else {
                Some(path_str)
            })
        }

        #[cfg(all(unix, not(target_os = "macos")))]
        {
            if env::var_os("DISPLAY").is_none() && env::var_os("WAYLAND_DISPLAY").is_none() {
                return Err("NO_GUI".to_string());
            }

            let start_path = match &init_dir {
                Some(d) => Path::new(d)
                    .join(&default_name)
                    .to_string_lossy()
                    .to_string(),
                None => default_name.clone(),
            };

            let (title, z_filter, k_filter) = match ext_for_dialog.as_str() {
                "ipynb" => (
                    "บันทึกไฟล์ Notebook (.ipynb)",
                    "Jupyter Notebook | *.ipynb",
                    "*.ipynb|Jupyter Notebook",
                ),
                "py" => (
                    "ส่งออกเป็นไฟล์ Python Script (.py)",
                    "Python Script | *.py",
                    "*.py|Python Script",
                ),
                "html" => (
                    "บันทึกไฟล์ HTML / รายงาน (.html)",
                    "HTML File | *.html",
                    "*.html|HTML File",
                ),
                "csv" => (
                    "ส่งออกตารางเป็น CSV (.csv)",
                    "CSV File | *.csv",
                    "*.csv|CSV File",
                ),
                "xlsx" => (
                    "ส่งออกตารางเป็น Excel (.xlsx)",
                    "Excel Workbook | *.xlsx",
                    "*.xlsx|Excel Workbook",
                ),
                "parquet" => (
                    "ส่งออกตารางเป็น Parquet (.parquet)",
                    "Apache Parquet | *.parquet",
                    "*.parquet|Apache Parquet",
                ),
                _ => ("บันทึกไฟล์", "All Files | *", "*|All Files"),
            };

            let mut zenity_cmd = std::process::Command::new("zenity");
            zenity_cmd.args([
                "--file-selection",
                "--save",
                "--confirm-overwrite",
                &format!("--title={title}"),
                &format!("--filename={start_path}"),
                &format!("--file-filter={z_filter}"),
                "--file-filter=All Files | *",
            ]);
            if let Ok(output) = zenity_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            let mut kdialog_cmd = std::process::Command::new("kdialog");
            kdialog_cmd
                .arg("--getsavefilename")
                .arg(&start_path)
                .arg(k_filter);
            if let Ok(output) = kdialog_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            let mut yad_cmd = std::process::Command::new("yad");
            yad_cmd.args([
                "--file",
                "--save",
                "--confirm-overwrite",
                &format!("--title={title}"),
                &format!("--filename={start_path}"),
            ]);
            if let Ok(output) = yad_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            Err("NO_GUI".to_string())
        }
    })
    .await
    .map_err(|e| format!("Task join error: {e}"))??;

    Ok(picked.map(|p| ensure_save_extension(&p, &clean_ext)))
}

async fn native_save_file_handler(Json(req): Json<SaveFileRequest>) -> impl IntoResponse {
    let clean_ext: String = req
        .extension
        .trim()
        .trim_start_matches('.')
        .chars()
        .filter(|c| c.is_ascii_alphanumeric())
        .collect::<String>()
        .to_ascii_lowercase();

    let default_name = {
        let trimmed = req.default_name.trim();
        if trimmed.is_empty() {
            if clean_ext.is_empty() {
                "notebook.txt".to_string()
            } else {
                format!("notebook.{clean_ext}")
            }
        } else {
            trimmed.to_string()
        }
    };

    let init_dir = req
        .initial_dir
        .as_deref()
        .map(clean_user_path_input)
        .filter(|s| !s.is_empty() && Path::new(s).is_dir());

    match pick_native_save_path(default_name.clone(), clean_ext, init_dir).await {
        Ok(Some(final_path)) => {
            if let Err(e) = fs::write(&final_path, req.content.as_bytes()) {
                return (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    Json(json!({
                        "ok": false,
                        "error": format!("บันทึกไฟล์ไปยัง {} ไม่สำเร็จ: {e}", final_path.display())
                    })),
                );
            }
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
                    "path": saved_str,
                    "name": file_name,
                    "parent_dir": parent_dir
                })),
            )
        }
        Ok(None) => (
            StatusCode::OK,
            Json(json!({ "ok": true, "cancelled": true })),
        ),
        Err(ref err) if err == "NO_GUI" => (
            StatusCode::OK,
            Json(json!({
                "ok": false,
                "fallback_browser": true,
                "error": "ไม่พบหน้าต่าง GUI ของระบบ"
            })),
        ),
        Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

async fn native_save_file_direct_handler(
    Json(req): Json<DirectSaveFileRequest>,
) -> impl IntoResponse {
    let cleaned = clean_user_path_input(&req.path);
    if cleaned.is_empty() {
        return (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": "ไม่ได้ระบุตำแหน่งไฟล์สำหรับบันทึก" })),
        );
    }
    let target = PathBuf::from(&cleaned);
    if let Some(parent) = target.parent() {
        if !parent.as_os_str().is_empty() && !parent.exists() {
            return (
                StatusCode::BAD_REQUEST,
                Json(json!({
                    "ok": false,
                    "error": format!("ไม่พบโฟลเดอร์ปลายทาง: {}", parent.display())
                })),
            );
        }
    }

    if let Err(e) = fs::write(&target, req.content.as_bytes()) {
        return (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({
                "ok": false,
                "error": format!("บันทึกทับไฟล์ {} ไม่สำเร็จ: {e}", target.display())
            })),
        );
    }

    let saved_str = strip_windows_unc(&target);
    let file_name = target
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("notebook.ipynb")
        .to_string();
    let parent_dir = target.parent().map(strip_windows_unc);

    (
        StatusCode::OK,
        Json(json!({
            "ok": true,
            "path": saved_str,
            "name": file_name,
            "parent_dir": parent_dir
        })),
    )
}

async fn native_open_notebook_handler(body: Bytes) -> impl IntoResponse {
    let init_dir = serde_json::from_slice::<PickFileRequest>(&body)
        .ok()
        .and_then(|r| r.initial_dir)
        .map(|s| clean_user_path_input(&s))
        .filter(|s| !s.is_empty() && Path::new(s).is_dir());

    let picked = tokio::task::spawn_blocking(move || -> Result<Option<String>, String> {
        #[cfg(windows)]
        {
            Ok(win32_dialog::open_notebook_dialog(init_dir.as_deref()))
        }

        #[cfg(target_os = "macos")]
        {
            let osa = r#"
on run argv
    tell application "System Events"
        activate
        set thePrompt to "เปิดไฟล์ Notebook (.ipynb / .py / .json)"
        if (count of argv) > 0 and (item 1 of argv) is not "" then
            try
                set initFolder to POSIX file (item 1 of argv) as alias
                set chosenFile to choose file with prompt thePrompt default location initFolder
                return POSIX path of chosenFile
            end try
        end if
        set chosenFile to choose file with prompt thePrompt
        return POSIX path of chosenFile
    end tell
end run
"#;
            let mut cmd = std::process::Command::new("osascript");
            cmd.arg("-e").arg(osa);
            if let Some(ref dir) = init_dir {
                cmd.arg("--").arg(dir);
            }
            let output = cmd
                .output()
                .map_err(|e| format!("เปิด macOS Finder ไม่สำเร็จ: {e}"))?;
            if !output.status.success() {
                return Ok(None);
            }
            let path_str = String::from_utf8_lossy(&output.stdout).trim().to_string();
            Ok(if path_str.is_empty() { None } else { Some(path_str) })
        }

        #[cfg(all(unix, not(target_os = "macos")))]
        {
            if env::var_os("DISPLAY").is_none() && env::var_os("WAYLAND_DISPLAY").is_none() {
                return Err("NO_GUI".to_string());
            }

            let start_dir = init_dir
                .map(|d| if d.ends_with('/') { d } else { format!("{d}/") })
                .unwrap_or_default();

            let mut zenity_cmd = std::process::Command::new("zenity");
            zenity_cmd.args([
                "--file-selection",
                "--title=เปิดไฟล์ Notebook (.ipynb / .py / .json)",
                "--file-filter=Notebook & Python | *.ipynb *.json *.py",
                "--file-filter=All Files | *",
            ]);
            if !start_dir.is_empty() {
                zenity_cmd.arg(format!("--filename={start_dir}"));
            }
            if let Ok(output) = zenity_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            let mut kdialog_cmd = std::process::Command::new("kdialog");
            kdialog_cmd.arg("--getopenfilename");
            kdialog_cmd.arg(if start_dir.is_empty() { "." } else { &start_dir });
            kdialog_cmd.arg("*.ipynb *.json *.py|Notebook & Python");
            if let Ok(output) = kdialog_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            let mut yad_cmd = std::process::Command::new("yad");
            yad_cmd.args(["--file", "--title=เปิดไฟล์ Notebook (.ipynb / .py / .json)"]);
            if !start_dir.is_empty() {
                yad_cmd.arg(format!("--filename={start_dir}"));
            }
            if let Ok(output) = yad_cmd.output() {
                if !output.status.success() {
                    return Ok(None);
                }
                let p = String::from_utf8_lossy(&output.stdout).trim().to_string();
                return Ok(if p.is_empty() { None } else { Some(p) });
            }

            Err("NO_GUI".to_string())
        }
    })
    .await
    .map_err(|e| format!("Task join error: {e}"));

    match picked {
        Ok(Ok(Some(full_path))) => {
            let p = PathBuf::from(&full_path);
            match fs::read_to_string(&p) {
                Ok(content) => {
                    let clean_path = strip_windows_unc(&p);
                    let name = p
                        .file_name()
                        .and_then(|n| n.to_str())
                        .unwrap_or("notebook.ipynb")
                        .to_string();
                    let parent = p.parent().map(strip_windows_unc);
                    (
                        StatusCode::OK,
                        Json(json!({
                            "ok": true,
                            "cancelled": false,
                            "path": clean_path,
                            "name": name,
                            "parent_dir": parent,
                            "content": content
                        })),
                    )
                }
                Err(e) => (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    Json(json!({
                        "ok": false,
                        "error": format!("อ่านไฟล์ {} ไม่สำเร็จ: {e}", p.display())
                    })),
                ),
            }
        }
        Ok(Ok(None)) => (
            StatusCode::OK,
            Json(json!({ "ok": true, "cancelled": true })),
        ),
        Ok(Err(ref err)) if err == "NO_GUI" => (
            StatusCode::OK,
            Json(json!({
                "ok": false,
                "fallback_browser": true,
                "error": "ไม่พบหน้าต่าง GUI ของระบบ"
            })),
        ),
        Ok(Err(err)) | Err(err) => (
            StatusCode::INTERNAL_SERVER_ERROR,
            Json(json!({ "ok": false, "error": err })),
        ),
    }
}

async fn upload_file_handler(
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

async fn excel_sheets_handler(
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

async fn export_handler(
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

fn parse_requested_port() -> Option<u16> {
    let args: Vec<String> = env::args().collect();
    for i in 1..args.len() {
        if (args[i] == "--port" || args[i] == "-p") && i + 1 < args.len() {
            if let Ok(port) = args[i + 1].parse::<u16>() {
                return Some(port);
            }
        }
    }
    if let Ok(env_port) = env::var("PORT") {
        if let Ok(port) = env_port.parse::<u16>() {
            return Some(port);
        }
    }
    None
}

fn should_open_browser() -> bool {
    if env::args().any(|a| a == "--no-browser") {
        return false;
    }
    if env::var_os("CI").is_some() {
        return false;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        if env::var_os("DISPLAY").is_none() && env::var_os("WAYLAND_DISPLAY").is_none() {
            return false;
        }
    }
    true
}

fn open_browser_automatically(url: &str) {
    let url_owned = url.to_string();
    std::thread::spawn(move || {
        std::thread::sleep(std::time::Duration::from_millis(250));

        #[cfg(windows)]
        {
            use std::os::windows::process::CommandExt;
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            let _ = std::process::Command::new("rundll32.exe")
                .args(["url.dll,FileProtocolHandler", &url_owned])
                .creation_flags(CREATE_NO_WINDOW)
                .spawn();
        }

        #[cfg(target_os = "macos")]
        {
            let _ = std::process::Command::new("open").arg(&url_owned).spawn();
        }

        #[cfg(all(unix, not(target_os = "macos")))]
        {
            let _ = std::process::Command::new("xdg-open")
                .arg(&url_owned)
                .stdout(Stdio::null())
                .stderr(Stdio::null())
                .spawn();
        }
    });
}

async fn bind_local_server() -> Result<TcpListener, String> {
    if let Some(port) = parse_requested_port() {
        let addr = SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        return TcpListener::bind(addr)
            .await
            .map_err(|e| format!("ไม่สามารถเปิดพอร์ต 127.0.0.1:{port} ได้: {e}"));
    }

    let default_addr = SocketAddr::from((Ipv4Addr::LOCALHOST, 8765));
    match TcpListener::bind(default_addr).await {
        Ok(listener) => Ok(listener),
        Err(_) => {
            let fallback_addr = SocketAddr::from((Ipv4Addr::LOCALHOST, 0));
            TcpListener::bind(fallback_addr)
                .await
                .map_err(|e| format!("ไม่สามารถหาพอร์ตว่างบน 127.0.0.1 ได้: {e}"))
        }
    }
}

#[tokio::main]
async fn main() {
    let (runtime_dir, python_bin, worker_script) = match prepare_embedded_runtime() {
        Ok(paths) => paths,
        Err(err) => {
            eprintln!("เกิดข้อผิดพลาดในการเตรียม Runtime: {err}");
            std::process::exit(1);
        }
    };

    let workspace_dir = env::current_dir()
        .unwrap_or_else(|_| runtime_dir.clone())
        .join("workspace_data");
    let _ = fs::create_dir_all(&workspace_dir);

    let listener = match bind_local_server().await {
        Ok(l) => l,
        Err(err) => {
            eprintln!("{err}");
            std::process::exit(1);
        }
    };
    let local_addr = listener.local_addr().expect("อ่าน local_addr ไม่สำเร็จ");
    let bound_port = local_addr.port();

    let autosave_dir = cache_base_dir()
        .unwrap_or_else(|_| runtime_dir.clone())
        .join("polars-etl-notebook");
    let _ = fs::create_dir_all(&autosave_dir);
    let autosave_file = autosave_dir.join("autosave_draft.json");

    let initial_worker = match PythonWorker::spawn(&python_bin, &worker_script, &runtime_dir).await
    {
        Ok(worker) => {
            println!(
                "เริ่มต้น Persistent Python Kernel สำเร็จ (Polars v{})",
                worker.polars_version
            );
            Some(worker)
        }
        Err(err) => {
            eprintln!("เกิดข้อผิดพลาดในการเริ่ม Python Kernel: {err}");
            std::process::exit(1);
        }
    };

    let initial_pid = initial_worker.as_ref().and_then(|w| w.pid);
    let initial_interrupt_file = initial_worker.as_ref().map(|w| w.interrupt_file.clone());
    let session_token = generate_session_token();

    let mut sys = System::new_all().expect("ไม่สามารถเริ่มต้นระบบอ่านค่า CPU/RAM ได้");
    sys.refresh_cpu_all();
    sys.refresh_memory();

    let state = Arc::new(AppState {
        runtime_dir,
        workspace_dir,
        autosave_file,
        python_bin,
        worker_script,
        session_token,
        bound_port,
        worker: TokioMutex::new(initial_worker),
        active_pid: StdMutex::new(initial_pid),
        active_interrupt_file: StdMutex::new(initial_interrupt_file),
        interrupted: AtomicBool::new(false),
        sys: StdMutex::new(sys),
    });

    let app = Router::new()
        .route("/", get(index_handler))
        .route("/assets/codemirror.css", get(codemirror_css_handler))
        .route("/assets/codemirror.js", get(codemirror_js_handler))
        .route("/vendor/vega.js", get(vega_js_handler))
        .route("/vendor/vega-lite.js", get(vega_lite_js_handler))
        .route("/vendor/vega-embed.js", get(vega_embed_js_handler))
        .route("/vendor/leaflet.js", get(leaflet_js_handler))
        .route("/vendor/leaflet.css", get(leaflet_css_handler))
        .route("/vendor/leaflet-heat.js", get(leaflet_heat_js_handler))
        .route("/api/system", get(system_status_handler))
        .route(
            "/api/draft",
            get(get_draft_handler)
                .post(save_draft_handler)
                .layer(DefaultBodyLimit::max(32 * 1024 * 1024)),
        )
        .route("/api/run", post(run_handler))
        .route("/api/run-stream", post(run_stream_handler))
        .route("/api/table/query", post(table_query_handler))
        .route("/api/table/profile", post(table_profile_handler))
        .route("/api/interrupt", post(interrupt_handler))
        .route("/api/format", post(format_handler))
        .route("/api/complete", post(complete_handler))
        .route("/api/variables", get(variables_list_handler))
        .route("/api/variables/inspect", post(variables_inspect_handler))
        .route("/api/variables/delete", post(variables_delete_handler))
        .route("/api/variables/clear", post(variables_clear_handler))
        .route("/api/reset", post(reset_handler))
        .route("/api/fs", get(fs_list_handler))
        .route("/api/pick-file", post(native_pick_file_handler))
        .route("/api/open-notebook", post(native_open_notebook_handler))
        .route(
            "/api/save-file",
            post(native_save_file_handler).layer(DefaultBodyLimit::max(64 * 1024 * 1024)),
        )
        .route(
            "/api/save-file-direct",
            post(native_save_file_direct_handler).layer(DefaultBodyLimit::max(64 * 1024 * 1024)),
        )
        .route(
            "/api/upload",
            post(upload_file_handler).layer(DefaultBodyLimit::max(512 * 1024 * 1024)),
        )
        .route("/api/excel-sheets", post(excel_sheets_handler))
        .route("/api/export", post(export_handler))
        .layer(middleware::from_fn_with_state(
            state.clone(),
            security_guard_middleware,
        ))
        .with_state(state.clone());
    let url = format!("http://{local_addr}");
    println!("======================================================");
    println!("Polars ETL Notebook พร้อมใช้งานที่: {url}");
    println!("(กำลังเปิดเว็บเบราว์เซอร์อัตโนมัติ... กด Ctrl + C เพื่อปิดโปรแกรม)");
    println!("======================================================");

    if should_open_browser() {
        open_browser_automatically(&url);
    }

    let state_for_shutdown = state.clone();
    let shutdown_signal = async move {
        let _ = tokio::signal::ctrl_c().await;
        println!("\nกำลังปิด Python Kernel และหยุดเซิร์ฟเวอร์...");
        if let Some(mut worker) = state_for_shutdown.worker.lock().await.take() {
            worker.shutdown().await;
        }
    };

    if let Err(err) = axum::serve(listener, app)
        .with_graceful_shutdown(shutdown_signal)
        .await
    {
        eprintln!("เซิร์ฟเวอร์หยุดทำงานด้วยข้อผิดพลาด: {err}");
    }
}
