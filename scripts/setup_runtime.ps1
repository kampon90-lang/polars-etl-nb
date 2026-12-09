$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RootDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$WorkDir = Join-Path $RootDir ".runtime_build"
$AssetsDir = Join-Path $RootDir "assets"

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
New-Item -ItemType Directory -Force -Path $AssetsDir | Out-Null

Write-Host "=== [2/6] Fetching latest Python 3.12 (install_only) from GitHub ==="
$Headers = @{
    "Accept"     = "application/vnd.github+json"
    "User-Agent" = "polars-etl-notebook-builder"
}
$Release = Invoke-RestMethod -Uri "https://api.github.com/repos/astral-sh/python-build-standalone/releases/latest" -Headers $Headers

$Pattern = "^cpython-3\.12\.\d+\+\d+-$Target(?:-shared)?-install_only\.tar\.gz$"
$Asset = $null

for ($Page = 1; $Page -le 10; $Page++) {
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

Write-Host "=== [3/6] Installing polars, fastexcel, openpyxl (Isolated) ==="
$OldPythonPath = $env:PYTHONPATH
$OldPythonHome = $env:PYTHONHOME
try {
    Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue
    Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue
    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    $env:PYTHONNOUSERSITE = "1"

    & "$PythonBin" -I -m pip install --no-cache-dir --disable-pip-version-check polars fastexcel openpyxl
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install Python packages"
    }

    $BuildToolsDir = Join-Path $WorkDir "build_tools"
    & "$PythonBin" -I -m pip install --no-cache-dir --disable-pip-version-check --target "$BuildToolsDir" zstandard
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to install zstandard build helper"
    }

    Write-Host "=== [4/6] Pruning unnecessary stdlib and cache files ==="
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

removed_files = 0
removed_dirs = 0
for root, dirs, files in os.walk(python_dir, topdown=True):
    root_path = pathlib.Path(root)
    for d in list(dirs):
        if d == "__pycache__":
            shutil.rmtree(root_path / d, ignore_errors=True)
            dirs.remove(d)
            removed_dirs += 1
    for f in files:
        if f.endswith((".pyc", ".pyo", ".pdb")):
            try:
                (root_path / f).unlink()
                removed_files += 1
            except OSError:
                pass

print(f"Pruned {removed_dirs} __pycache__ dirs and {removed_files} cache/debug files")
'@
    [System.IO.File]::WriteAllText($PruneScript, $PrunePyCode, [System.Text.UTF8Encoding]::new($false))

    & "$PythonBin" -I -B -X utf8 "$PruneScript" "$PythonDir"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to prune runtime files"
    }

    if (-not (Test-Path -LiteralPath $PythonBin)) {
        throw "python.exe is missing at $PythonBin"
    }

    Write-Host "=== [5/6] Compressing runtime to assets/runtime.tar.zst ==="
    $OutputZst = Join-Path $AssetsDir "runtime.tar.zst"
    $OutputHash = Join-Path $AssetsDir "runtime.sha256"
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

digest = hashlib.sha256(out_zst.read_bytes()).hexdigest()
out_hash.write_text(digest, encoding="ascii")
size_mb = out_zst.stat().st_size / (1024 * 1024)
print(f"Created {out_zst} ({size_mb:.1f} MB, SHA-256: {digest[:16]}...)")
'@
    [System.IO.File]::WriteAllText($PackScript, $PackPyCode, [System.Text.UTF8Encoding]::new($false))

    & "$PythonBin" -I -B -X utf8 "$PackScript" "$PythonDir" "$OutputZst" "$OutputHash" "$BuildToolsDir"
    if ($LASTEXITCODE -ne 0) {
        throw "Failed to compress runtime.tar.zst"
    }

    Write-Host "=== [6/6] Verifying Polars + Thai UTF-8 support ==="
    $VerifyScript = Join-Path $WorkDir "verify_runtime.py"
    $VerifyPyCode = @'
import polars as pl
import fastexcel
import openpyxl

col_dept = "\u0e41\u0e1c\u0e19\u0e01"
col_sales = "\u0e22\u0e2d\u0e14\u0e02\u0e32\u0e22"
val_de = "\u0e27\u0e34\u0e28\u0e27\u0e01\u0e23\u0e23\u0e21\u0e02\u0e49\u0e2d\u0e21\u0e39\u0e25"
val_fin = "\u0e01\u0e32\u0e23\u0e40\u0e07\u0e34\u0e19"

df = pl.DataFrame({col_dept: [val_de, val_fin], col_sales: [150000, 230000]})
assert df[col_sales].sum() == 380000
print("Verification passed! Polars version:", pl.__version__)
print(df)
'@
    [System.IO.File]::WriteAllText($VerifyScript, $VerifyPyCode, [System.Text.UTF8Encoding]::new($false))

    & "$PythonBin" -I -B -X utf8 "$VerifyScript"
    if ($LASTEXITCODE -ne 0) {
        throw "Polars verification failed"
    }
}
finally {
    if ($null -ne $OldPythonPath) { $env:PYTHONPATH = $OldPythonPath } else { Remove-Item Env:PYTHONPATH -ErrorAction SilentlyContinue }
    if ($null -ne $OldPythonHome) { $env:PYTHONHOME = $OldPythonHome } else { Remove-Item Env:PYTHONHOME -ErrorAction SilentlyContinue }
}

Remove-Item -LiteralPath $WorkDir -Recurse -Force
Write-Host "=== Done! Ready to run: cargo build --release ==="
