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

fn ensure_vendor_file(vendor_dir: &PathBuf, filename: &str, url: &str) {
    let dest = vendor_dir.join(filename);
    let ready = dest.metadata().map(|m| m.len() > 500).unwrap_or(false);
    if !ready {
        let content = download_url(url);
        fs::write(&dest, content)
            .unwrap_or_else(|e| panic!("เขียนไฟล์ assets/vendor/{filename} ไม่สำเร็จ: {e}"));
    }
}

fn main() {
    println!("cargo:rerun-if-changed=build.rs");
    println!("cargo:rerun-if-changed=src/index.html");
    println!("cargo:rerun-if-changed=src/worker.py");

    let manifest_dir = PathBuf::from(env::var("CARGO_MANIFEST_DIR").unwrap());
    let assets_dir = manifest_dir.join("assets");
    let vendor_dir = assets_dir.join("vendor");
    fs::create_dir_all(&vendor_dir).expect("สร้างโฟลเดอร์ assets/vendor ไม่สำเร็จ");

    // 1) CodeMirror 5.65.16 (ของเดิม)
    let out_css = assets_dir.join("codemirror.css");
    let out_js = assets_dir.join("codemirror.js");

    let css_ready = out_css.metadata().map(|m| m.len() > 1000).unwrap_or(false);
    let js_ready = fs::read_to_string(&out_js)
        .map(|s| s.len() > 1000 && s.contains("mode/sql/sql.min.js"))
        .unwrap_or(false);

    let cm_base = "https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.65.16";

    if !css_ready {
        let css_files = [
            "codemirror.min.css",
            "theme/dracula.min.css",
            "addon/hint/show-hint.min.css",
        ];
        let mut bundled_css = String::new();
        for rel in css_files {
            bundled_css.push_str(&format!("/* === {rel} === */\n"));
            bundled_css.push_str(&download_url(&format!("{cm_base}/{rel}")));
            bundled_css.push('\n');
        }
        fs::write(&out_css, bundled_css).expect("เขียนไฟล์ assets/codemirror.css ไม่สำเร็จ");
    }

    if !js_ready {
        let js_files = [
            "codemirror.min.js",
            "mode/python/python.min.js",
            "mode/sql/sql.min.js",
            "addon/hint/show-hint.min.js",
            "addon/edit/matchbrackets.min.js",
            "addon/edit/closebrackets.min.js",
            "addon/comment/comment.min.js",
        ];
        let mut bundled_js = String::new();
        for rel in js_files {
            bundled_js.push_str(&format!("/* === {rel} === */\n"));
            bundled_js.push_str(&download_url(&format!("{cm_base}/{rel}")));
            bundled_js.push_str("\n;\n");
        }
        fs::write(&out_js, bundled_js).expect("เขียนไฟล์ assets/codemirror.js ไม่สำเร็จ");
    }

    // 2) Vega-Lite + Leaflet + Leaflet.heat (ส่วนที่ 5 แบบ Offline 100%)
    let vendor_assets = [
        (
            "vega.min.js",
            "https://cdn.jsdelivr.net/npm/vega@5.30.0/build/vega.min.js",
        ),
        (
            "vega-lite.min.js",
            "https://cdn.jsdelivr.net/npm/vega-lite@5.21.0/build/vega-lite.min.js",
        ),
        (
            "vega-embed.min.js",
            "https://cdn.jsdelivr.net/npm/vega-embed@6.26.0/build/vega-embed.min.js",
        ),
        (
            "leaflet.js",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.js",
        ),
        (
            "leaflet.css",
            "https://cdn.jsdelivr.net/npm/leaflet@1.9.4/dist/leaflet.css",
        ),
        (
            "leaflet-heat.js",
            "https://cdn.jsdelivr.net/npm/leaflet.heat@0.2.0/dist/leaflet-heat.js",
        ),
    ];

    for (filename, url) in vendor_assets {
        ensure_vendor_file(&vendor_dir, filename, url);
    }
}
