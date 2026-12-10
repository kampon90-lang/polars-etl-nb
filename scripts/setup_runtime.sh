#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_DIR="${ROOT_DIR}/.runtime_build"
ASSETS_DIR="${ROOT_DIR}/assets"
FORCE_RUNTIME="${1:-}"

mkdir -p "${ASSETS_DIR}"

OUTPUT_ZST="${ASSETS_DIR}/runtime.tar.zst"
OUTPUT_HASH="${ASSETS_DIR}/runtime.sha256"

if [[ "${FORCE_RUNTIME}" != "--force-runtime" && -f "${OUTPUT_ZST}" && -f "${OUTPUT_HASH}" ]]; then
  echo "=== Existing assets/runtime.tar.zst found! Skipping Python rebuild (pass --force-runtime to rebuild) ==="
  exit 0
fi

OS_NAME="$(uname -s)"
ARCH_NAME="$(uname -m)"
case "${OS_NAME}-${ARCH_NAME}" in
  Darwin-arm64|Darwin-aarch64) TARGET="aarch64-apple-darwin" ;;
  Darwin-x86_64)               TARGET="x86_64-apple-darwin" ;;
  Linux-x86_64)                TARGET="x86_64-unknown-linux-gnu" ;;
  *) echo "Unsupported platform: ${OS_NAME}-${ARCH_NAME}" >&2; exit 1 ;;
esac

echo "=== [1/6] Target Triple: ${TARGET} ==="
rm -rf "${WORK_DIR}"
mkdir -p "${WORK_DIR}"

echo "=== [2/6] Fetching latest Python 3.12 (install_only) from GitHub ==="
RELEASE_JSON="$(curl -fsSL -H "Accept: application/vnd.github+json" -H "User-Agent: polars-etl-notebook-builder" \
  "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest")"
DOWNLOAD_URL="$(printf '%s' "${RELEASE_JSON}" \
  | grep -Eo "https://github\.com/astral-sh/python-build-standalone/releases/download/[^\"]*cpython-3\.12\.[0-9]+\+[0-9]+-${TARGET}-install_only\.tar\.gz" \
  | head -n 1 || true)"

if [[ -z "${DOWNLOAD_URL}" ]]; then
  echo "Could not find Python 3.12 (${TARGET}) asset in latest release" >&2
  exit 1
fi

ARCHIVE_PATH="${WORK_DIR}/python-runtime.tar.gz"
curl -fL --retry 3 -o "${ARCHIVE_PATH}" "${DOWNLOAD_URL}"
tar -xzf "${ARCHIVE_PATH}" -C "${WORK_DIR}"
rm -f "${ARCHIVE_PATH}"

PYTHON_DIR="${WORK_DIR}/python"
PYTHON_BIN="${PYTHON_DIR}/bin/python3"
chmod +x "${PYTHON_BIN}"

echo "=== [3/6] Installing polars, fastexcel, openpyxl, black, altair, geopandas, scipy, scikit-learn ==="
env -i PATH="/usr/bin:/bin" HOME="${WORK_DIR}" PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -m pip install --no-cache-dir --disable-pip-version-check \
  polars fastexcel openpyxl black altair geopandas scipy scikit-learn

BUILD_TOOLS_DIR="${WORK_DIR}/build_tools"
env -i PATH="/usr/bin:/bin" HOME="${WORK_DIR}" PYTHONUTF8=1 PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -m pip install --no-cache-dir --disable-pip-version-check --target "${BUILD_TOOLS_DIR}" zstandard

echo "=== [4/6] Pruning stdlib and cache files (keeping site-packages tests intact) ==="
STDLIB_DIR="$("${PYTHON_BIN}" -I -c "import sysconfig; print(sysconfig.get_path('stdlib'))")"
rm -rf "${STDLIB_DIR}/test" "${STDLIB_DIR}/tests" "${STDLIB_DIR}/tkinter" "${STDLIB_DIR}/idlelib" "${STDLIB_DIR}/turtledemo" "${STDLIB_DIR}/ensurepip" "${PYTHON_DIR}/share"
find "${PYTHON_DIR}" -type d -name "__pycache__" -prune -exec rm -rf {} +
find "${PYTHON_DIR}" -type f \( -name "*.pyc" -o -name "*.pyo" -o -name "*.a" \) -delete

echo "=== [5/6] Verifying installed packages ==="
env -i PATH="/usr/bin:/bin" HOME="${WORK_DIR}" PYTHONUTF8=1 PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -B -X utf8 -c '
import polars as pl, pandas as pd, numpy as np, geopandas as gpd, altair as alt, scipy, sklearn, fastexcel, openpyxl
gdf = gpd.GeoDataFrame({"name": ["test"]}, geometry=gpd.points_from_xy([99.937], [12.1438]), crs="EPSG:4326")
assert len(gdf.to_crs("EPSG:32647").buffer(5000)) == 1
print(f"OK: polars={pl.__version__}, geopandas={gpd.__version__}, scipy={scipy.__version__}, sklearn={sklearn.__version__}, altair={alt.__version__}")
'

echo "=== [6/6] Compressing runtime to assets/runtime.tar.zst ==="
PYTHONPATH="${BUILD_TOOLS_DIR}" "${PYTHON_BIN}" -E -s -B -c '
import hashlib, pathlib, sys, tarfile, zstandard as zstd
python_dir = pathlib.Path(sys.argv[1])
out_zst = pathlib.Path(sys.argv[2])
out_hash = pathlib.Path(sys.argv[3])
cctx = zstd.ZstdCompressor(level=10, threads=-1)
with open(out_zst, "wb") as raw_fh:
    with cctx.stream_writer(raw_fh) as zst_writer:
        with tarfile.open(mode="w|", fileobj=zst_writer) as tar:
            tar.add(python_dir, arcname="python")
h = hashlib.sha256()
with open(out_zst, "rb") as fh:
    while True:
        chunk = fh.read(1024 * 1024)
        if not chunk:
            break
        h.update(chunk)
digest = h.hexdigest()
out_hash.write_text(digest, encoding="ascii")
print(f"Created {out_zst} ({out_zst.stat().st_size / (1024*1024):.1f} MB, SHA-256: {digest[:16]}...)")
' "${PYTHON_DIR}" "${OUTPUT_ZST}" "${OUTPUT_HASH}"

rm -rf "${WORK_DIR}"
echo "=== Runtime ready! Next: cargo build --release && ./scripts/pack_binary.sh ==="
