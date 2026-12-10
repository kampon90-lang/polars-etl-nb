use std::{env, fs, path::PathBuf, process::Command};

fn download_url(url: &str) -> String {
    let curl_bin = if cfg!(windows) { "curl.exe" } else { "curl" };
    let output = Command::new(curl_bin)
        .args(["-fsSL", "--retry", "3", url])
        .output()
        .unwrap_or_else(|e| panic!("ไม่สามารถเรียกใช้งาน {curl_bin} เพื่อโหลด {url}: {e}"));

    if !output.status.success() {
        let err = String::from_utf8_lossy(&output.stderr);
        panic!("ดาวน์โหลด {url} ล้มเหลว: {err}");
    }

    String::from_utf8(output.stdout).unwrap_or_else(|e| panic!("ข้อมูลจาก {url} ไม่ใช่ UTF-8: {e}"))
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=src/index.html");
    println!("cargo:rerun-if-changed=src/worker.py");
    println!("cargo:rerun-if-changed=assets/runtime.tar.zst");

    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let assets_dir = manifest_dir.join("assets");
    fs::create_dir_all(&assets_dir).expect("สร้างโฟลเดอร์ assets ไม่สำเร็จ");

    let runtime_zst = assets_dir.join("runtime.tar.zst");
    if !runtime_zst.exists() {
        panic!(
            "ไม่พบไฟล์ assets/runtime.tar.zst กรุณารันสคริปต์ scripts/setup_runtime ก่อนสั่ง cargo build"
        );
    }

    let out_css = assets_dir.join("codemirror.css");
    let out_js = assets_dir.join("codemirror.js");

    let css_ready = out_css.metadata().map(|m| m.len() > 1000).unwrap_or(false);
    let js_ready = out_js.metadata().map(|m| m.len() > 1000).unwrap_or(false);

    let base_url = "https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16";

    if !css_ready {
        let css_files = [
            "codemirror.min.css",
            "theme/dracula.min.css",
            "addon/hint/show-hint.min.css",
        ];
        let mut bundled_css = String::new();
        for rel in css_files {
            bundled_css.push_str(&format!("/* === {rel} === */\n"));
            bundled_css.push_str(&download_url(&format!("{base_url}/{rel}")));
            bundled_css.push('\n');
        }
        fs::write(&out_css, bundled_css).expect("เขียนไฟล์ assets/codemirror.css ไม่สำเร็จ");
    }

    if !js_ready {
        let js_files = [
            "codemirror.min.js",
            "mode/python/python.min.js",
            "addon/hint/show-hint.min.js",
            "addon/edit/matchbrackets.min.js",
            "addon/edit/closebrackets.min.js",
            "addon/comment/comment.min.js",
        ];
        let mut bundled_js = String::new();
        for rel in js_files {
            bundled_js.push_str(&format!("/* === {rel} === */\n"));
            bundled_js.push_str(&download_url(&format!("{base_url}/{rel}")));
            bundled_js.push_str("\n;\n");
        }
        fs::write(&out_js, bundled_js).expect("เขียนไฟล์ assets/codemirror.js ไม่สำเร็จ");
    }
}
