#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_DIR="${ROOT_DIR}/.runtime_build"
ASSETS_DIR="${ROOT_DIR}/assets"

echo "=== [1/6] ตรวจสอบ OS และ CPU Architecture ==="
OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"

case "${OS_NAME}-${ARCH_NAME}" in
  Darwin-arm64|Darwin-aarch64)
    TARGET="aarch64-apple-darwin"
    ;;
  Darwin-x86_64)
    TARGET="x86_64-apple-darwin"
    ;;
  Linux-x86_64)
    TARGET="x86_64-unknown-linux-gnu"
    ;;
  *)
    echo "Error: ไม่รองรับแพลตฟอร์ม ${OS_NAME}-${ARCH_NAME}" >&2
    exit 1
    ;;
esac
echo "Target Triple: ${TARGET}"

rm -rf "${WORK_DIR}"
mkdir -p "${WORK_DIR}" "${ASSETS_DIR}"

echo "=== [2/6] ดึงลิงก์ดาวน์โหลด Python 3.12 (install_only) ล่าสุดจาก GitHub ==="
RELEASE_JSON="$(curl -fsSL \
  -H "Accept: application/vnd.github+json" \
  -H "User-Agent: polars-etl-notebook-builder" \
  "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest")"

DOWNLOAD_URL="$(printf '%s' "${RELEASE_JSON}" \
  | grep -Eo "https://github\.com/astral-sh/python-build-standalone/releases/download/[^\"]*cpython-3\.12\.[0-9]+\+[0-9]+-${TARGET}-install_only\.tar\.gz" \
  | head -n 1 || true)"

if [[ -z "${DOWNLOAD_URL}" ]]; then
  echo "Error: ไม่พบไฟล์ cpython-3.12 สำหรับ ${TARGET} ใน Release ล่าสุด" >&2
  exit 1
fi

ARCHIVE_PATH="${WORK_DIR}/python-runtime.tar.gz"
echo "กำลังดาวน์โหลด: ${DOWNLOAD_URL}"
curl -fL --retry 3 -o "${ARCHIVE_PATH}" "${DOWNLOAD_URL}"

echo "กำลังแตกไฟล์ Python Runtime..."
tar -xzf "${ARCHIVE_PATH}" -C "${WORK_DIR}"
rm -f "${ARCHIVE_PATH}"

PYTHON_DIR="${WORK_DIR}/python"
PYTHON_BIN="${PYTHON_DIR}/bin/python3"
chmod +x "${PYTHON_BIN}"

echo "=== [3/6] ติดตั้ง polars, fastexcel, openpyxl แบบ Isolated ==="
env -i \
  PATH="/usr/bin:/bin" \
  HOME="${WORK_DIR}" \
  PYTHONUTF8=1 \
  PYTHONIOENCODING=utf-8 \
  PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -m pip install --no-cache-dir --disable-pip-version-check \
  polars fastexcel openpyxl

# ติดตั้ง zstandard แยกไว้ในโฟลเดอร์ชั่วคราวสำหรับบีบอัด .tar.zst โดยไม่ปะปนใน runtime จริง
BUILD_TOOLS_DIR="${WORK_DIR}/build_tools"
env -i \
  PATH="/usr/bin:/bin" \
  HOME="${WORK_DIR}" \
  PYTHONUTF8=1 \
  PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -m pip install --no-cache-dir --disable-pip-version-check \
  --target "${BUILD_TOOLS_DIR}" zstandard

echo "=== [4/6] ลบไฟล์ที่ไม่จำเป็นใน Runtime เพื่อลดขนาด ==="
STDLIB_DIR="$("${PYTHON_BIN}" -I -c "import sysconfig; print(sysconfig.get_path('stdlib'))")"
rm -rf \
  "${STDLIB_DIR}/test" \
  "${STDLIB_DIR}/tests" \
  "${STDLIB_DIR}/tkinter" \
  "${STDLIB_DIR}/idlelib" \
  "${STDLIB_DIR}/turtledemo" \
  "${STDLIB_DIR}/ensurepip" \
  "${PYTHON_DIR}/share"

find "${PYTHON_DIR}" -type d -name "__pycache__" -prune -exec rm -rf {} +
find "${PYTHON_DIR}" -type f \( -name "*.pyc" -o -name "*.pyo" -o -name "*.a" \) -delete

echo "=== [5/6] บีบอัดเป็น assets/runtime.tar.zst และสร้างไฟล์ Hash ==="
OUTPUT_ZST="${ASSETS_DIR}/runtime.tar.zst"
OUTPUT_HASH="${ASSETS_DIR}/runtime.sha256"

PYTHONPATH="${BUILD_TOOLS_DIR}" "${PYTHON_BIN}" -E -s -c '
import hashlib
import pathlib
import sys
import tarfile
import zstandard as zstd

python_dir = pathlib.Path(sys.argv[1])
out_zst = pathlib.Path(sys.argv[2])
out_hash = pathlib.Path(sys.argv[3])

cctx = zstd.ZstdCompressor(level=10, threads=-1)
with open(out_zst, "wb") as raw_fh:
    with cctx.stream_writer(raw_fh) as zst_writer:
        with tarfile.open(mode="w|", fileobj=zst_writer) as tar:
            tar.add(python_dir, arcname="python")

digest = hashlib.sha256(out_zst.read_bytes()).hexdigest()
out_hash.write_text(digest, encoding="ascii")
print(f"สร้างไฟล์ {out_zst} สำเร็จ (SHA-256: {digest[:16]}...)")
' "${PYTHON_DIR}" "${OUTPUT_ZST}" "${OUTPUT_HASH}"

echo "=== [6/6] ทดสอบรัน Polars + UTF-8 ภาษาไทยจาก Runtime ที่เตรียมไว้ ==="
env -i \
  PYTHONUTF8=1 \
  PYTHONIOENCODING=utf-8 \
  PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -X utf8 -c '
import polars as pl
import fastexcel
import openpyxl

df = pl.DataFrame({"แผนก": ["วิศวกรรมข้อมูล", "การเงิน"], "ยอดขาย": [150000, 230000]})
assert df["ยอดขาย"].sum() == 380000
print("ทดสอบสำเร็จ! Polars version:", pl.__version__)
print(df)
'

rm -rf "${WORK_DIR}"
echo "พร้อมสำหรับรัน: cargo build --release"
