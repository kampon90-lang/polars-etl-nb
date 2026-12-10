#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK_DIR="${ROOT_DIR}/.runtime_build"
ASSETS_DIR="${ROOT_DIR}/assets"
REQ_FILE="${ROOT_DIR}/scripts/requirements.txt"
FORCE_RUNTIME="${1:-}"

if [[ ! -f "${REQ_FILE}" ]]; then
  echo "Missing ${REQ_FILE} - please create scripts/requirements.txt first" >&2
  exit 1
fi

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
  Linux-aarch64|Linux-arm64)   TARGET="aarch64-unknown-linux-gnu" ;;
  *) echo "Unsupported platform: ${OS_NAME}-${ARCH_NAME}" >&2; exit 1 ;;
esac

echo "=== [1/6] Target Triple: ${TARGET} ==="
rm -rf "${WORK_DIR}"
mkdir -p "${WORK_DIR}"

echo "=== [2/6] Fetching latest Python 3.12 (install_only) from GitHub ==="
AUTH_ARGS=()
if [[ -n "${GITHUB_TOKEN:-}" ]]; then
  AUTH_ARGS=(-H "Authorization: Bearer ${GITHUB_TOKEN}")
fi

RELEASE_JSON="$(curl -fsSL \
  -H "Accept: application/vnd.github+json" \
  -H "User-Agent: polars-etl-notebook-builder" \
  ${AUTH_ARGS[@]+"${AUTH_ARGS[@]}"} \
  "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest")"

URL_PATTERN="https://github\.com/astral-sh/python-build-standalone/releases/download/[^\"]*cpython-3\.12\.[0-9]+(\+|%2B)[0-9]+-${TARGET}-install_only\.tar\.gz"
DOWNLOAD_URL="$(printf '%s' "${RELEASE_JSON}" | grep -Eo "${URL_PATTERN}" | head -n 1 || true)"

if [[ -z "${DOWNLOAD_URL}" ]]; then
  RELEASE_ID="$(printf '%s' "${RELEASE_JSON}" | grep -m 1 -Eo '"id":[[:space:]]*[0-9]+' | grep -Eo '[0-9]+' || true)"
  if [[ -n "${RELEASE_ID}" ]]; then
    for page in $(seq 1 15); do
      PAGE_JSON="$(curl -fsSL \
        -H "Accept: application/vnd.github+json" \
        -H "User-Agent: polars-etl-notebook-builder" \
        ${AUTH_ARGS[@]+"${AUTH_ARGS[@]}"} \
        "https://api.github.com/repos/astral-sh/python-build-standalone/releases/${RELEASE_ID}/assets?per_page=100&page=${page}")"
      if [[ "${PAGE_JSON}" == "[]" || -z "${PAGE_JSON}" ]]; then
        break
      fi
      DOWNLOAD_URL="$(printf '%s' "${PAGE_JSON}" | grep -Eo "${URL_PATTERN}" | head -n 1 || true)"
      if [[ -n "${DOWNLOAD_URL}" ]]; then
        break
      fi
    done
  fi
fi

if [[ -z "${DOWNLOAD_URL}" ]]; then
  echo "Could not find Python 3.12 (${TARGET}) asset in latest release" >&2
  exit 1
fi

echo "Downloading: ${DOWNLOAD_URL}"
ARCHIVE_PATH="${WORK_DIR}/python-runtime.tar.gz"
curl -fL --retry 3 -o "${ARCHIVE_PATH}" "${DOWNLOAD_URL}"
tar -xzf "${ARCHIVE_PATH}" -C "${WORK_DIR}"
rm -f "${ARCHIVE_PATH}"

PYTHON_DIR="${WORK_DIR}/python"
PYTHON_BIN="${PYTHON_DIR}/bin/python3"
chmod +x "${PYTHON_BIN}"

echo "=== [3/6] Installing packages from scripts/requirements.txt ==="
env -i PATH="/usr/bin:/bin" HOME="${WORK_DIR}" PYTHONUTF8=1 PYTHONIOENCODING=utf-8 PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -m pip install --no-cache-dir --disable-pip-version-check -r "${REQ_FILE}"

# Bundle requirements.txt into python/ so worker.py can auto-import aliases at startup
cp "${REQ_FILE}" "${PYTHON_DIR}/requirements.txt"

BUILD_TOOLS_DIR="${WORK_DIR}/build_tools"
env -i PATH="/usr/bin:/bin" HOME="${WORK_DIR}" PYTHONUTF8=1 PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -m pip install --no-cache-dir --disable-pip-version-check --target "${BUILD_TOOLS_DIR}" zstandard

echo "=== [4/6] Pruning stdlib and cache files (keeping site-packages tests intact) ==="
STDLIB_DIR="$("${PYTHON_BIN}" -I -c "import sysconfig; print(sysconfig.get_path('stdlib'))")"
rm -rf "${STDLIB_DIR}/test" "${STDLIB_DIR}/tests" "${STDLIB_DIR}/tkinter" "${STDLIB_DIR}/idlelib" "${STDLIB_DIR}/turtledemo" "${STDLIB_DIR}/ensurepip" "${PYTHON_DIR}/share"
find "${PYTHON_DIR}" -type d -name "__pycache__" -prune -exec rm -rf {} +
find "${PYTHON_DIR}" -type f \( -name "*.pyc" -o -name "*.pyo" -o -name "*.a" \) -delete

echo "=== [5/6] Verifying all auto-imports in requirements.txt + Polars/GIS/PyArrow ==="
env -i PATH="/usr/bin:/bin" HOME="${WORK_DIR}" PYTHONUTF8=1 PYTHONNOUSERSITE=1 \
  "${PYTHON_BIN}" -I -B -X utf8 -c '
import ast
import pathlib
import sys

req_path = pathlib.Path(sys.argv[1])
ns = {}
loaded = []

for raw_line in req_path.read_text(encoding="utf-8").splitlines():
    stripped = raw_line.strip()
    if not stripped or stripped.startswith("#") or "#" not in raw_line:
        continue
    _, comment = raw_line.split("#", 1)
    stmt = comment.strip()
    if not (stmt.startswith("import ") or stmt.startswith("from ")):
        continue
    tree = ast.parse(stmt, mode="exec")
    assert tree.body and all(isinstance(n, (ast.Import, ast.ImportFrom)) for n in tree.body), f"Invalid preload statement: {stmt}"
    exec(compile(tree, "<verify-preload>", "exec"), ns)
    loaded.append(stmt)

print("Verified preloads:", ", ".join(loaded))

import polars as pl
col_dept = "\u0e15\u0e33\u0e1a\u0e25"
col_qty = "\u0e08\u0e33\u0e19\u0e27\u0e19\u0e2a\u0e31\u0e15\u0e27\u0e4c"
df = pl.DataFrame({col_dept: ["\u0e14\u0e2d\u0e19\u0e22\u0e32\u0e22\u0e2b\u0e19\u0e39", "\u0e01\u0e38\u0e22\u0e1a\u0e38\u0e23\u0e35"], col_qty: [120, 230]})
assert df[col_qty].sum() == 350

if "pd" in ns and "pa" in ns:
    pdf = df.to_pandas()
    assert pl.from_pandas(pdf).height == 2

if "gpd" in ns:
    gpd = ns["gpd"]
    gdf = gpd.GeoDataFrame(
        {"name": ["test"]},
        geometry=gpd.points_from_xy([99.937], [12.1438]),
        crs="EPSG:4326",
    )
    assert len(gdf.to_crs("EPSG:32647").buffer(5000)) == 1

print("Verification passed! Polars version:", pl.__version__)
' "${REQ_FILE}"

echo "=== [6/6] Compressing runtime to assets/runtime.tar.zst ==="
"${PYTHON_BIN}" -I -B -X utf8 -c '
import hashlib
import pathlib
import sys
import tarfile

sys.path.insert(0, sys.argv[4])
import zstandard as zstd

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
print(f"Created {out_zst} ({out_zst.stat().st_size / (1024 * 1024):.1f} MB, SHA-256: {digest[:16]}...)")
' "${PYTHON_DIR}" "${OUTPUT_ZST}" "${OUTPUT_HASH}" "${BUILD_TOOLS_DIR}"

rm -rf "${WORK_DIR}"
echo "=== Runtime ready! Next: cargo build --release && ./scripts/pack_binary.sh ==="
