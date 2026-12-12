use std::{
    env,
    fs::{self, File},
    io::{Read, Seek, SeekFrom},
    path::{Path, PathBuf},
};

const TRAILER_MAGIC: &[u8; 8] = b"PETLRT01";
const TRAILER_LEN: u64 = 48; // 8 bytes payload_size (u64 LE) + 32 bytes sha256 + 8 bytes magic

pub(crate) fn cache_base_dir() -> Result<PathBuf, String> {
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

pub(crate) fn bytes_to_hex(bytes: &[u8]) -> String {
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

pub(crate) fn prepare_embedded_runtime() -> Result<(PathBuf, PathBuf, PathBuf), String> {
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

    for (rel_path, content) in crate::assets::WORKER_FILES {
        let dest = runtime_dir.join(rel_path);
        if let Some(parent) = dest.parent() {
            fs::create_dir_all(parent)
                .map_err(|e| format!("สร้างโฟลเดอร์สำหรับ {rel_path} ไม่สำเร็จ: {e}"))?;
        }
        fs::write(&dest, content.as_bytes())
            .map_err(|e| format!("เขียนไฟล์ {rel_path} ไม่สำเร็จ: {e}"))?;
    }
    let worker_script = runtime_dir.join("worker.py");

    Ok((runtime_dir, python_bin, worker_script))
}

