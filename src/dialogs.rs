use axum::{Json, body::Bytes, http::StatusCode, response::IntoResponse};
use serde_json::json;
#[cfg(all(unix, not(target_os = "macos")))]
use std::env;
use std::{
    fs,
    path::{Path, PathBuf},
};

use crate::models::{DirectSaveFileRequest, PickFileRequest, SaveFileRequest};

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


pub(crate) fn clean_user_path_input(raw: &str) -> String {
    let mut s = raw.trim();
    if let Some(rest) = s.strip_prefix("r\"").or_else(|| s.strip_prefix("r'")) {
        s = rest;
    }
    s.trim_matches(|c| c == '"' || c == '\'').trim().to_string()
}

pub(crate) fn strip_windows_unc(p: &Path) -> String {
    let raw = p.to_string_lossy().to_string();
    raw.strip_prefix(r"\\?\").unwrap_or(&raw).to_string()
}


pub(crate) async fn native_pick_file_handler(body: Bytes) -> impl IntoResponse {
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

pub(crate) async fn pick_native_save_path(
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

pub(crate) async fn native_save_file_handler(Json(req): Json<SaveFileRequest>) -> impl IntoResponse {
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

pub(crate) async fn native_save_file_direct_handler(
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

pub(crate) async fn native_open_notebook_handler(body: Bytes) -> impl IntoResponse {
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

