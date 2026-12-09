cd polars-etl-notebook

# 1. ดาวน์โหลด Python 3.12 + ติดตั้ง Polars + สร้างไฟล์ assets/runtime.tar.zst
powershell -ExecutionPolicy Bypass -File .\scripts\setup_runtime.ps1

# 2. คอมไพล์เป็น Single Binary
cargo build --release



cd polars-etl-notebook

# 1. ให้สิทธิ์รันสคริปต์และเตรียม Python 3.12 + Polars Runtime
chmod +x scripts/setup_runtime.sh
./scripts/setup_runtime.sh

# 2. คอมไพล์เป็น Single Binary
cargo build --release
