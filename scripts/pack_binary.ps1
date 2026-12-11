$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$RootDir = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot "..")).Path
$BaseExe = Join-Path $RootDir "target\release\polars-etl-notebook.exe"
$RuntimeZst = Join-Path $RootDir "assets\runtime.tar.zst"
$DistDir = Join-Path $RootDir "dist"
$OutExe = Join-Path $DistDir "polars-etl-notebook.exe"

if (-not (Test-Path -LiteralPath $BaseExe)) {
    throw "Missing $BaseExe - please run: cargo build --release"
}
if (-not (Test-Path -LiteralPath $RuntimeZst)) {
    throw "Missing $RuntimeZst - please run: .\scripts\setup_runtime.ps1"
}

New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

Write-Host "Calculating SHA-256 of runtime.tar.zst..."
$HashHex = (Get-FileHash -LiteralPath $RuntimeZst -Algorithm SHA256).Hash
$HashBytes = New-Object byte[] 32
for ($i = 0; $i -lt 32; $i++) {
    $HashBytes[$i] = [Convert]::ToByte($HashHex.Substring($i * 2, 2), 16)
}

$PayloadSize = (Get-Item -LiteralPath $RuntimeZst).Length
$SizeBytes = [BitConverter]::GetBytes([UInt64]$PayloadSize)
if (-not [BitConverter]::IsLittleEndian) {
    [Array]::Reverse($SizeBytes)
}
$MagicBytes = [System.Text.Encoding]::ASCII.GetBytes("PETLRT01")

Write-Host "Stopping any running polars-etl-notebook process..."
Stop-Process -Name "polars-etl-notebook" -Force -ErrorAction SilentlyContinue
Start-Sleep -Milliseconds 300

Write-Host "Packing single binary (streaming append) -> $OutExe ..."
$OutStream = [System.IO.File]::Open($OutExe, [System.IO.FileMode]::Create, [System.IO.FileAccess]::Write)
try {
    $ExeStream = [System.IO.File]::OpenRead($BaseExe)
    try { $ExeStream.CopyTo($OutStream) } finally { $ExeStream.Dispose() }

    $RtStream = [System.IO.File]::OpenRead($RuntimeZst)
    try { $RtStream.CopyTo($OutStream) } finally { $RtStream.Dispose() }

    # Trailer 48 bytes: [payload_size: u64 LE (8)][sha256: 32][MAGIC: "PETLRT01" (8)]
    $OutStream.Write($SizeBytes, 0, 8)
    $OutStream.Write($HashBytes, 0, 32)
    $OutStream.Write($MagicBytes, 0, 8)
}
finally {
    $OutStream.Dispose()
}

$FinalMB = [math]::Round((Get-Item -LiteralPath $OutExe).Length / 1MB, 2)
Write-Host "=== Done! Single Binary Ready: $OutExe ($FinalMB MB, SHA256: $($HashHex.Substring(0,16))...) ==="