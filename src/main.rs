use axum::{
    extract::State,
    http::StatusCode,
    response::{Html, IntoResponse},
    routing::{get, post},
    Json, Router,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{
    env, fs,
    io::Cursor,
    net::SocketAddr,
    path::{Path, PathBuf},
    process::Stdio,
    sync::Arc,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncWriteExt, BufReader, Lines},
    net::TcpListener,
    process::{Child, ChildStdin, ChildStdout, Command},
    sync::Mutex,
};

const RUNTIME_TAR_ZST: &[u8] = include_bytes!("../assets/runtime.tar.zst");
const RUNTIME_HASH: &str = include_str!("../assets/runtime.sha256");
const WORKER_PY: &str = include_str!("worker.py");
const INDEX_HTML: &str = include_str!("index.html");
const PROTO_PREFIX: &str = "__NB_JSON__:";

struct PythonWorker {
    child: Child,
    stdin: ChildStdin,
    stdout_lines: Lines<BufReader<ChildStdout>>,
    polars_version: String,
}

impl PythonWorker {
    async fn spawn(python_bin: &Path, worker_script: &Path) -> Result<Self, String> {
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
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .kill_on_drop(true);

        #[cfg(windows)]
        {
            // ป้องกันไม่ให้เด้งหน้าต่าง Console ซ้อนบน Windows
            const CREATE_NO_WINDOW: u32 = 0x0800_0000;
            cmd.creation_flags(CREATE_NO_WINDOW);
        }

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("ไม่สามารถเปิดโปรเซส Python ได้: {e}"))?;

        let stdin = child
            .stdin
            .take()
            .ok_or_else(|| "ไม่สามารถเชื่อมต่อ stdin ของ Python Worker".to_string())?;
        let stdout = child
            .stdout
            .take()
            .ok_or_else(|| "ไม่สามารถเชื่อมต่อ stdout ของ Python Worker".to_string())?;

        // อ่าน stderr ของระดับ OS ทิ้งใน background เพื่อไม่ให้ buffer 64KB เต็มจนค้าง
        if let Some(stderr) = child.stderr.take() {
            tokio::spawn(async move {
                let mut reader = BufReader::new(stderr).lines();
                while let Ok(Some(line)) = reader.next_line().await {
                    eprintln!("[python-worker] {line}");
                }
            });
        }

        let mut stdout_lines = BufReader::new(stdout).lines();

        // รอรับสัญญาณ ready ตอนเริ่มต้นเพื่อยืนยันว่า Polars โหลดสำเร็จ
        let ready_payload = read_protocol_json(&mut stdout_lines).await?;
        let status = ready_payload
            .get("status")
            .and_then(|v| v.as_str())
            .unwrap_or("");
        if status != "ready" {
            return Err(format!("Worker ส่งสถานะเริ่มต้นผิดปกติ: {ready_payload}"));
        }

        let polars_version = ready_payload
            .get("polars_version")
            .and_then(|v| v.as_str())
            .unwrap_or("unknown")
            .to_string();

        Ok(Self {
            child,
            stdin,
            stdout_lines,
            polars_version,
        })
    }

    async fn execute(&mut self, code: &str) -> Result<Value, String> {
        let payload = serde_json::to_string(&json!({ "code": code }))
            .map_err(|e| format!("แปลงคำสั่งเป็น JSON ไม่สำเร็จ: {e}"))?;

        self.stdin
            .write_all(payload.as_bytes())
            .await
            .map_err(|e| format!("ส่งโค้ดไปยัง Python Worker ล้มเหลว: {e}"))?;
        self.stdin
            .write_all(b"\n")
            .await
            .map_err(|e| format!("ส่ง newline ไปยัง Python Worker ล้มเหลว: {e}"))?;
        self.stdin
            .flush()
            .await
            .map_err(|e| format!("flush ข้อมูลไปยัง Python Worker ล้มเหลว: {e}"))?;

        read_protocol_json(&mut self.stdout_lines).await
    }

    async fn shutdown(&mut self) {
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
    Err("Python Worker ปิดตัวลงกะทันหัน (เช่น เรียก os._exit หรือหน่วยความจำเต็ม)".to_string())
}

struct AppState {
    python_bin: PathBuf,
    worker_script: PathBuf,
    worker: Mutex<Option<PythonWorker>>,
}

#[derive(Deserialize)]
struct RunRequest {
    code: String,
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
        let entries = fs::read_dir(&bin_dir)
            .map_err(|e| format!("อ่านโฟลเดอร์ python/bin ไม่สำเร็จ: {e}"))?;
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

fn prepare_embedded_runtime() -> Result<(PathBuf, PathBuf), String> {
    let hash = RUNTIME_HASH.trim();
    let short_hash = &hash[..hash.len().min(16)];
    let runtime_dir = cache_base_dir()?
        .join("polars-etl-notebook")
        .join(short_hash);

    let ready_marker = runtime_dir.join(".ready");
    let python_bin = python_binary_path(&runtime_dir);

    if !ready_marker.exists() || !python_bin.exists() {
        println!(
            "กำลังเตรียม Python + Polars Runtime ครั้งแรกไปยัง: {}",
            runtime_dir.display()
        );

        if runtime_dir.exists() {
            fs::remove_dir_all(&runtime_dir)
                .map_err(|e| format!("ล้างโฟลเดอร์ Cache เดิมที่ไม่สมบูรณ์ล้มเหลว: {e}"))?;
        }
        fs::create_dir_all(&runtime_dir)
            .map_err(|e| format!("สร้างโฟลเดอร์ Cache ไม่สำเร็จ: {e}"))?;

        let cursor = Cursor::new(RUNTIME_TAR_ZST);
        let decoder = zstd::stream::read::Decoder::new(cursor)
            .map_err(|e| format!("สร้างตัวถอดรหัส zstd ไม่สำเร็จ: {e}"))?;
        let mut archive = tar::Archive::new(decoder);
        archive
            .unpack(&runtime_dir)
            .map_err(|e| format!("แตกไฟล์ runtime.tar.zst ไม่สำเร็จ: {e}"))?;

        #[cfg(unix)]
        ensure_unix_executable_permissions(&runtime_dir)?;

        fs::write(&ready_marker, hash)
            .map_err(|e| format!("บันทึกไฟล์สถานะ .ready ไม่สำเร็จ: {e}"))?;
        println!("แตกไฟล์ Runtime เสร็จสมบูรณ์!");
    } else {
        println!(
            "พบ Runtime ใน Cache พร้อมใช้งานทันที: {}",
            runtime_dir.display()
        );
    }

    let worker_script = runtime_dir.join("worker.py");
    fs::write(&worker_script, WORKER_PY.as_bytes())
        .map_err(|e| format!("เขียนไฟล์ worker.py ไม่สำเร็จ: {e}"))?;

    Ok((python_bin, worker_script))
}

async fn index_handler() -> impl IntoResponse {
    Html(INDEX_HTML)
}

async fn run_handler(
    State(state): State<Arc<AppState>>,
    Json(req): Json<RunRequest>,
) -> impl IntoResponse {
    let mut guard = state.worker.lock().await;

    // หาก Worker ยังไม่มีหรือเคยแครชไปก่อนหน้า ให้สร้างใหม่อัตโนมัติ
    if guard.is_none() {
        match PythonWorker::spawn(&state.python_bin, &state.worker_script).await {
            Ok(w) => *guard = Some(w),
            Err(err) => {
                return (
                    StatusCode::INTERNAL_SERVER_ERROR,
                    Json(json!({
                        "ok": false,
                        "execution_count": 0,
                        "elapsed_ms": 0.0,
                        "stdout": "",
                        "stderr": "",
                        "error": err,
                        "result": { "kind": "none" }
                    })),
                );
            }
        }
    }

    let exec_result = if let Some(worker) = guard.as_mut() {
        worker.execute(&req.code).await
    } else {
        unreachable!()
    };

    match exec_result {
        Ok(val) => (StatusCode::OK, Json(val)),
        Err(err) => {
            // หากโปรเซสแครชระหว่างรัน ให้ล้างทิ้งเพื่อสร้างใหม่ในรอบถัดไป
            if let Some(mut dead_worker) = guard.take() {
                dead_worker.shutdown().await;
            }
            (
                StatusCode::OK,
                Json(json!({
                    "ok": false,
                    "execution_count": 0,
                    "elapsed_ms": 0.0,
                    "stdout": "",
                    "stderr": "",
                    "error": format!("{err}\n(ระบบได้เตรียมรีเซ็ต Kernel ใหม่ให้แล้ว สามารถกดรันอีกครั้งได้ทันที)"),
                    "result": { "kind": "none" }
                })),
            )
        }
    }
}

async fn reset_handler(State(state): State<Arc<AppState>>) -> impl IntoResponse {
    let mut guard = state.worker.lock().await;

    if let Some(mut existing) = guard.take() {
        existing.shutdown().await;
    }

    match PythonWorker::spawn(&state.python_bin, &state.worker_script).await {
        Ok(new_worker) => {
            let ver = new_worker.polars_version.clone();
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

async fn bind_local_server() -> Result<TcpListener, String> {
    if let Some(port) = parse_requested_port() {
        let addr = SocketAddr::from(([127, 0, 0, 1], port));
        return TcpListener::bind(addr)
            .await
            .map_err(|e| format!("ไม่สามารถเปิดพอร์ต 127.0.0.1:{port} ได้: {e}"));
    }

    // ลองพอร์ตมาตรฐาน 8765 ก่อน หากไม่ว่างให้ขอพอร์ตว่างจาก OS อัตโนมัติ
    let default_addr = SocketAddr::from(([127, 0, 0, 1], 8765));
    match TcpListener::bind(default_addr).await {
        Ok(listener) => Ok(listener),
        Err(_) => {
            let fallback_addr = SocketAddr::from(([127, 0, 0, 1], 0));
            TcpListener::bind(fallback_addr)
                .await
                .map_err(|e| format!("ไม่สามารถหาพอร์ตว่างบน 127.0.0.1 ได้: {e}"))
        }
    }
}

#[tokio::main]
async fn main() {
    let (python_bin, worker_script) = match prepare_embedded_runtime() {
        Ok(paths) => paths,
        Err(err) => {
            eprintln!("เกิดข้อผิดพลาดในการเตรียม Runtime: {err}");
            std::process::exit(1);
        }
    };

    let initial_worker = match PythonWorker::spawn(&python_bin, &worker_script).await {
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

    let state = Arc::new(AppState {
        python_bin,
        worker_script,
        worker: Mutex::new(initial_worker),
    });

    let app = Router::new()
        .route("/", get(index_handler))
        .route("/api/run", post(run_handler))
        .route("/api/reset", post(reset_handler))
        .with_state(state.clone());

    let listener = match bind_local_server().await {
        Ok(l) => l,
        Err(err) => {
            eprintln!("{err}");
            std::process::exit(1);
        }
    };

    let local_addr = listener.local_addr().expect("อ่าน local_addr ไม่สำเร็จ");
    println!("======================================================");
    println!("Polars ETL Notebook พร้อมใช้งานที่: http://{local_addr}");
    println!("กด Ctrl + C เพื่อปิดโปรแกรม");
    println!("======================================================");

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
