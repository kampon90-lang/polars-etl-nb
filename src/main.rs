mod assets;
mod dialogs;
mod handlers;
mod models;
mod runtime;
mod security;
mod worker;

use axum::{
    Router,
    extract::DefaultBodyLimit,
    middleware,
    routing::{get, post},
};
use std::{
    env, fs,
    net::{Ipv4Addr, SocketAddr},
    sync::{Arc, Mutex as StdMutex, atomic::AtomicBool},
};
use sysinfo::System;
use tokio::{net::TcpListener, sync::Mutex as TokioMutex};

use crate::{
    runtime::{cache_base_dir, prepare_embedded_runtime},
    security::{generate_session_token, security_guard_middleware},
    worker::{AppState, PythonWorker},
};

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
            use std::process::Stdio;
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
        .route("/", get(assets::index_handler))
        .route("/assets/app.css", get(assets::app_css_handler))
        .route("/assets/core.js", get(assets::core_js_handler))
        .route("/assets/renderers.js", get(assets::renderers_js_handler))
        .route("/assets/cells.js", get(assets::cells_js_handler))
        .route("/assets/loader.js", get(assets::loader_js_handler))
        .route("/assets/notebook_io.js", get(assets::notebook_io_js_handler))
        .route("/assets/report.js", get(assets::report_js_handler))
        .route("/assets/codemirror.css", get(assets::codemirror_css_handler))
        .route("/assets/codemirror.js", get(assets::codemirror_js_handler))
        .route("/vendor/vega.js", get(assets::vega_js_handler))
        .route("/vendor/vega-lite.js", get(assets::vega_lite_js_handler))
        .route("/vendor/vega-embed.js", get(assets::vega_embed_js_handler))
        .route("/vendor/leaflet.js", get(assets::leaflet_js_handler))
        .route("/vendor/leaflet.css", get(assets::leaflet_css_handler))
        .route("/vendor/leaflet-heat.js", get(assets::leaflet_heat_js_handler))
        .route("/api/system", get(handlers::system_status_handler))
        .route(
            "/api/draft",
            get(handlers::get_draft_handler)
                .post(handlers::save_draft_handler)
                .layer(DefaultBodyLimit::max(32 * 1024 * 1024)),
        )
        .route("/api/run", post(handlers::run_handler))
        .route("/api/run-stream", post(handlers::run_stream_handler))
        .route("/api/table/query", post(handlers::table_query_handler))
        .route("/api/table/profile", post(handlers::table_profile_handler))
        .route("/api/interrupt", post(handlers::interrupt_handler))
        .route("/api/format", post(handlers::format_handler))
        .route("/api/complete", post(handlers::complete_handler))
        .route("/api/variables", get(handlers::variables_list_handler))
        .route("/api/variables/inspect", post(handlers::variables_inspect_handler))
        .route("/api/variables/delete", post(handlers::variables_delete_handler))
        .route("/api/variables/clear", post(handlers::variables_clear_handler))
        .route("/api/reset", post(handlers::reset_handler))
        .route("/api/fs", get(handlers::fs_list_handler))
        .route("/api/pick-file", post(dialogs::native_pick_file_handler))
        .route("/api/open-notebook", post(dialogs::native_open_notebook_handler))
        .route(
            "/api/save-file",
            post(dialogs::native_save_file_handler).layer(DefaultBodyLimit::max(64 * 1024 * 1024)),
        )
        .route(
            "/api/save-file-direct",
            post(dialogs::native_save_file_direct_handler)
                .layer(DefaultBodyLimit::max(64 * 1024 * 1024)),
        )
        .route(
            "/api/upload",
            post(handlers::upload_file_handler).layer(DefaultBodyLimit::max(512 * 1024 * 1024)),
        )
        .route("/api/excel-sheets", post(handlers::excel_sheets_handler))
        .route("/api/export", post(handlers::export_handler))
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
