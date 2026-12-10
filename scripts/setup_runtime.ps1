param(
    [switch]$ForceRuntime
)

$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RootDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$WorkDir = Join-Path $RootDir ".runtime_build"
$AssetsDir = Join-Path $RootDir "assets"
$ReqFile = Join-Path $PSScriptRoot "requirements.txt"

if (-not (Test-Path -LiteralPath $ReqFile)) {
    throw "Missing $ReqFile - please create scripts/requirements.txt first"
}

New-Item -ItemType Directory -Force -Path $AssetsDir | Out-Null

$OutputZst = Join-Path $AssetsDir "runtime.tar.zst"
$OutputHash = Join-Path $AssetsDir "runtime.sha256"

if ((-not $ForceRuntime) -and (Test-Path -LiteralPath $OutputZst) -and (Test-Path -LiteralPath $OutputHash)) {
    Write-Host "=== Existing assets/runtime.tar.zst found! Skipping Python rebuild (pass -ForceRuntime to rebuild) ==="
    exit 0
}

Write-Host "=== [1/6] Checking OS and CPU Architecture ==="
$Arch = $env:PROCESSOR_ARCHITECTURE
if ($env:PROCESSOR_ARCHITEW6432) {
    $Arch = $env:PROCESSOR_ARCHITEW6432
}
if ($Arch -ne "AMD64") {
    throw "Unsupported architecture: $Arch (only x86_64 / AMD64 is supported on Windows)"
}
$Target = "x86_64-pc-windows-msvc"
Write-Host "Target Triple: $Target"

if (Test-Path -LiteralPath $WorkDir) {
    Remove-Item -LiteralPath $WorkDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $WorkDir | Out-Null

Write-Host "=== [2/6] Fetching latest Python 3.12 (install_only) from GitHub ==="
$Headers = @{
    "Accept"     = "application/vnd.github+json"
    "User-Agent" = "polars-etl-notebook-builder"
}
if ($env:GITHUB_TOKEN) {
    $Headers["Authorization"] = "Bearer $($env:GITHUB_TOKEN)"
}

$Release = Invoke-RestMethod -Uri "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest" -Headers $Headers

$Pattern = "^cpython-3\.12\.\d+\+\d+-$Target(?:-shared)?-install_only\.tar\.gz$"
$Asset = $null

for ($Page = 1; $Page -le 15; $Page++) {
    $AssetsUrl = "https://api.github.com/repos/astral-sh/python-build-standalone/releases/$($Release.id)/assets?per_page=100&page=$Page"
    $PageAssets = Invoke-RestMethod -Uri $AssetsUrl -Headers $Headers
    if (-not $PageAssets -or $PageAssets.Count -eq 0) {
        break
    }
    $Asset = $PageAssets | Where-Object { $_.name -match $Pattern } | Select-Object -First 1
    if ($Asset) {
        break
    }
}

if (-not $Asset) {
    throw "Could not find Python 3.12 ($Target) asset in release $($Release.tag_name)"
}

$ArchivePath = Join-Path $WorkDir "python-runtime.tar.gz"
Write-Host "Downloading: $($Asset.name)"
& curl.exe -fL --retry 3 -o "$ArchivePath" "$($Asset.browser_download_url)"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to download Python runtime archive"
}

Write-Host "Extracting Python runtime..."
& tar.exe -xzf "$ArchivePath" -C "$WorkDir"
if ($LASTEXITCODE -ne 0) {
    throw "Failed to extract .tar.gz archive"
}
Remove-Item -LiteralPath $ArchivePath -Force

$PythonDir = Join-Path $WorkDir "python"
$PythonBin = Join-Path $PythonDir "python.exe"

Write-Host "=== [3/6] Installing packages from scripts/requirements.txt (Isolated) ==="
$OldPythonPath = $env:PYTHONPATH
$OldPythonHome = $env:PYTHONHOME
try {
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    $env:PYTHONNOUSERSITE = "1"

    & "$PythonBin" -I -m pip install --no-cache-dir --disable-pip-version-check -r "$ReqFile"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install Python packages from $ReqFile"
    }

    # Bundle requirements.txt into python/ so worker.py can auto-import aliases at startup
    Copy-Item -LiteralPath $ReqFile -Destination (Join-Path $PythonDir "requirements.txt") -Force

    $BuildToolsDir = Join-Path $WorkDir "build_tools"
    & "$PythonBin" -I -m pip install --no-cache-dir --disable-pip-version-check --target "$BuildToolsDir" zstandard
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install zstandard build helper"
    }

    Write-Host "=== [4/6] Pruning unnecessary stdlib and cache files (keeping site-packages tests intact) ==="
    $PruneScript = Join-Path $WorkDir "prune_runtime.py"
    $PrunePyCode = @'
import os
import pathlib
import shutil
import sys

python_dir = pathlib.Path(sys.argv[1])
lib_dir = python_dir / "Lib"

for folder in ("test", "tests", "tkinter", "idlelib", "turtledemo", "ensurepip"):
    target = lib_dir / folder
    if target.exists():
        shutil.rmtree(target, ignore_errors=True)

for root, dirs, files in os.walk(python_dir, topdown=True):
    root_path = pathlib.Path(root)
    for d in list(dirs):
        if d == "__pycache__":
            shutil.rmtree(root_path / d, ignore_errors=True)
            dirs.remove(d)
    for f in files:
        if f.endswith((".pyc", ".pyo", ".pdb")):
            try:
                (root_path / f).unlink()
            except OSError:
                pass
'@
    [System.IO.File]::WriteAllText($PruneScript, $PrunePyCode, [System.Text.UTF8Encoding]::new($false))
    & "$PythonBin" -I -B -X utf8 "$PruneScript" "$PythonDir"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to prune runtime files"
    }

    Write-Host "=== [5/6] Verifying all auto-imports in requirements.txt + Polars/GIS/PyArrow ==="
    $VerifyScript = Join-Path $WorkDir "verify_runtime.py"
    $VerifyPyCode = @'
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
'@
    [System.IO.File]::WriteAllText($VerifyScript, $VerifyPyCode, [System.Text.UTF8Encoding]::new($false))
    & "$PythonBin" -I -B -X utf8 "$VerifyScript" "$ReqFile"
    if ($LASTEXITCODE -ne 0) {
        throw "Runtime package verification failed"
    }

    Write-Host "=== [6/6] Compressing runtime to assets/runtime.tar.zst ==="
    $PackScript = Join-Path $WorkDir "pack_runtime.py"
    $PackPyCode = @'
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
size_mb = out_zst.stat().st_size / (1024 * 1024)
print(f"Created {out_zst} ({size_mb:.1f} MB, SHA-256: {digest[:16]}...)")
'@
    [System.IO.File]::WriteAllText($PackScript, $PackPyCode, [System.Text.UTF8Encoding]::new($false))
    & "$PythonBin" -I -B -X utf8 "$PackScript" "$PythonDir" "$OutputZst" "$OutputHash" "$BuildToolsDir"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to compress runtime.tar.zst"
    }
}
finally {
    if ($null -ne $OldPythonPath) { $env:PYTHONPATH = $OldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    if ($null -ne $OldPythonHome) { $env:PYTHONHOME = $OldPythonHome } else { Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue }
}

Remove-Item -LiteralPath $WorkDir -Recurse -Force
Write-Host "=== Runtime ready! Next: cargo build --release && .\scripts\pack_binary.ps1 ==="
