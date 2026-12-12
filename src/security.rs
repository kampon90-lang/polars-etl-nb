use axum::{
    Json,
    extract::{Request, State},
    http::{HeaderValue, StatusCode, header},
    middleware::Next,
    response::{IntoResponse, Response},
};
use serde_json::json;
use std::{
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};

use crate::{runtime::bytes_to_hex, worker::AppState};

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
    use std::fs::File;
    use std::io::Read;
    if let Ok(mut fh) = File::open("/dev/urandom") {
        if fh.read_exact(buf).is_ok() {
            return true;
        }
    }
    false
}

#[cfg(unix)]
pub(crate) fn send_unix_sigint(pid: u32) {
    unsafe extern "C" {
        fn kill(pid: i32, sig: i32) -> i32;
    }
    const SIGINT: i32 = 2;
    unsafe {
        let _ = kill(pid as i32, SIGINT);
    }
}

pub(crate) fn generate_session_token() -> String {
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

pub(crate) async fn security_guard_middleware(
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
    if path == "/"
        || path.starts_with("/api/")
        || matches!(
            path.as_str(),
            "/assets/app.css"
                | "/assets/core.js"
                | "/assets/renderers.js"
                | "/assets/cells.js"
                | "/assets/loader.js"
                | "/assets/notebook_io.js"
                | "/assets/report.js"
        )
    {
        resp.headers_mut()
            .insert(header::CACHE_CONTROL, HeaderValue::from_static("no-store"));
    }
    resp
}

