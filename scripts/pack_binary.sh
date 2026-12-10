#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BASE_BIN="${ROOT_DIR}/target/release/polars-etl-notebook"
RUNTIME_ZST="${ROOT_DIR}/assets/runtime.tar.zst"
RUNTIME_SHA="${ROOT_DIR}/assets/runtime.sha256"
DIST_DIR="${ROOT_DIR}/dist"
OUT_BIN="${DIST_DIR}/polars-etl-notebook"

if [[ ! -f "${BASE_BIN}" ]]; then
  echo "ไม่พบ ${BASE_BIN} กรุณารัน cargo build --release ก่อน" >&2
  exit 1
fi
if [[ ! -f "${RUNTIME_ZST}" ]]; then
  echo "ไม่พบ ${RUNTIME_ZST} กรุณารัน ./scripts/setup_runtime.sh ก่อน" >&2
  exit 1
fi

mkdir -p "${DIST_DIR}"

if [[ "$(uname -s)" == "Darwin" ]]; then
  echo "=== macOS detected: Mach-O binary ไม่อนุญาตให้ต่อท้ายหลัง ad-hoc signature บน Apple Silicon ==="
  echo "กำลังจัดชุดพกพาแบบ Sidecar (dist/polars-etl-notebook + dist/assets/runtime.tar.zst) แทน..."
  mkdir -p "${DIST_DIR}/assets"
  cp "${BASE_BIN}" "${OUT_BIN}"
  cp "${RUNTIME_ZST}" "${DIST_DIR}/assets/runtime.tar.zst"
  if [[ -f "${RUNTIME_SHA}" ]]; then
    cp "${RUNTIME_SHA}" "${DIST_DIR}/assets/runtime.sha256"
  else
    shasum -a 256 "${RUNTIME_ZST}" | awk '{print $1}' > "${DIST_DIR}/assets/runtime.sha256"
  fi
  chmod +x "${OUT_BIN}"
  echo "=== Done! พร้อมรัน: ${OUT_BIN} ==="
  exit 0
fi

python3 - "${BASE_BIN}" "${RUNTIME_ZST}" "${OUT_BIN}" <<'PY'
import hashlib, pathlib, shutil, struct, sys

base_bin = pathlib.Path(sys.argv[1])
runtime_zst = pathlib.Path(sys.argv[2])
out_bin = pathlib.Path(sys.argv[3])

h = hashlib.sha256()
with open(runtime_zst, "rb") as fh:
    while chunk := fh.read(1024 * 1024):
        h.update(chunk)
digest_bytes = h.digest()
payload_size = runtime_zst.stat().st_size

with open(out_bin, "wb") as out_fh:
    with open(base_bin, "rb") as in_fh:
        shutil.copyfileobj(in_fh, out_fh, length=1024 * 1024)
    with open(runtime_zst, "rb") as rt_fh:
        shutil.copyfileobj(rt_fh, out_fh, length=1024 * 1024)
    out_fh.write(struct.pack("<Q", payload_size))
    out_fh.write(digest_bytes)
    out_fh.write(b"PETLRT01")

size_mb = out_bin.stat().st_size / (1024 * 1024)
print(f"=== Done! Single Binary Ready: {out_bin} ({size_mb:.2f} MB, SHA256: {h.hexdigest()[:16]}...) ===")
PY

chmod +x "${OUT_BIN}"
