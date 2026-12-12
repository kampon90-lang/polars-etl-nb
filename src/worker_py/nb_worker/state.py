import _thread
import datetime
import decimal
import io
import json
import math
import os
import signal
import sys
import threading
import time

import polars as pl

try:
    import numpy as np
except ImportError:
    np = None

try:
    import pandas as pd
except ImportError:
    pd = None

try:
    import geopandas as gpd
except ImportError:
    gpd = None

try:
    import altair as alt

    try:
        alt.data_transformers.enable("default", max_rows=50000)
    except Exception:
        pass
except ImportError:
    alt = None

try:
    import scipy
    from scipy import stats as scipy_stats
except ImportError:
    scipy = None
    scipy_stats = None

try:
    import sklearn
except ImportError:
    sklearn = None

PROTO_PREFIX = "__NB_JSON__:"
PREVIEW_ROWS = 100
MAX_STREAM_CHARS = 150_000
MAX_DISPLAY_EXPORTS = 80
MAX_DISPLAY_EXPORT_BYTES = 512 * 1024 * 1024  # 512 MB cap for cached table snapshots

# Shared mutable state (access via state.<attr> across modules)
PROTO_OUT = sys.stdout
DISPLAY_EXPORT_CACHE = {}
DISPLAY_EXPORT_META = {}  # key -> {"bytes": int, "var_name": str}
ACTIVE_DISPLAY_CTX = None
IS_EXECUTING = False

_INTERRUPT_FILE = os.environ.get("NB_INTERRUPT_FILE", "").strip()


def configure_proto_out(stream) -> None:
    global PROTO_OUT
    PROTO_OUT = stream


def send_json(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    PROTO_OUT.write(f"{PROTO_PREFIX}{line}\n")
    PROTO_OUT.flush()


def _extract_var_from_display_key(key: str) -> str:
    if key.startswith("__display_") and "__" in key[len("__display_"):]:
        return key[len("__display_"):].split("__", 1)[1]
    return ""


def _cached_export_total_bytes() -> int:
    return sum(meta.get("bytes", 0) for meta in DISPLAY_EXPORT_META.values())


def register_display_export(obj, key: str) -> str:
    var_name = _extract_var_from_display_key(key)
    # Re-running the same variable replaces its previous snapshot instead of leaking duplicate copies
    if var_name and var_name not in ("result", ""):
        stale_keys = [
            k for k, meta in DISPLAY_EXPORT_META.items()
            if k != key and meta.get("var_name") == var_name
        ]
        for sk in stale_keys:
            DISPLAY_EXPORT_CACHE.pop(sk, None)
            DISPLAY_EXPORT_META.pop(sk, None)

    obj_bytes = estimate_object_bytes(obj)
    DISPLAY_EXPORT_CACHE[key] = obj
    DISPLAY_EXPORT_META[key] = {"bytes": obj_bytes, "var_name": var_name}

    while len(DISPLAY_EXPORT_CACHE) > 1 and (
        len(DISPLAY_EXPORT_CACHE) > MAX_DISPLAY_EXPORTS
        or _cached_export_total_bytes() > MAX_DISPLAY_EXPORT_BYTES
    ):
        oldest_key = next(iter(DISPLAY_EXPORT_CACHE))
        if oldest_key == key:
            break
        DISPLAY_EXPORT_CACHE.pop(oldest_key, None)
        DISPLAY_EXPORT_META.pop(oldest_key, None)
    return key


def evict_display_exports_for_var(var_name: str, deleted_obj=None) -> int:
    removed = 0
    for k in list(DISPLAY_EXPORT_CACHE.keys()):
        meta = DISPLAY_EXPORT_META.get(k, {})
        obj = DISPLAY_EXPORT_CACHE.get(k)
        if (var_name and meta.get("var_name") == var_name) or (
            deleted_obj is not None and obj is deleted_obj
        ):
            DISPLAY_EXPORT_CACHE.pop(k, None)
            DISPLAY_EXPORT_META.pop(k, None)
            removed += 1
    return removed


def clear_display_exports() -> None:
    DISPLAY_EXPORT_CACHE.clear()
    DISPLAY_EXPORT_META.clear()


def cleanup_interrupt_file() -> None:
    if _INTERRUPT_FILE and os.path.exists(_INTERRUPT_FILE):
        try:
            os.remove(_INTERRUPT_FILE)
        except OSError:
            pass


def _handle_sigint(signum, frame):
    if IS_EXECUTING:
        raise KeyboardInterrupt("หยุดการประมวลผลตามคำสั่งผู้ใช้ (Soft Interrupt)")


try:
    signal.signal(signal.SIGINT, _handle_sigint)
except Exception:
    pass


def start_interrupt_watcher() -> None:
    if not _INTERRUPT_FILE:
        return

    def _watch_loop():
        while True:
            time.sleep(0.05)
            if not IS_EXECUTING:
                continue
            if os.path.exists(_INTERRUPT_FILE):
                cleanup_interrupt_file()
                try:
                    if os.name != "nt":
                        os.kill(os.getpid(), signal.SIGINT)
                    else:
                        _thread.interrupt_main()
                except Exception:
                    try:
                        _thread.interrupt_main()
                    except Exception:
                        pass

    t = threading.Thread(target=_watch_loop, name="nb-interrupt-watcher", daemon=True)
    t.start()


def clip_stream_text(text: str) -> str:
    if len(text) <= MAX_STREAM_CHARS:
        return text
    head = text[:100_000]
    tail = text[-40_000:]
    omitted = len(text) - 140_000
    return f"{head}\n\n... [ตัดข้อความออก {omitted:,} ตัวอักษรเพื่อป้องกันหน้าเว็บค้าง] ...\n\n{tail}"


def read_csv_encoded(path: str, encoding: str = "cp874", **kwargs) -> pl.DataFrame:
    """อ่านไฟล์ CSV รหัสภาษาไทย (เช่น cp874 / tis-620) แปลงเป็น UTF-8 เข้า Polars"""
    with open(path, "r", encoding=encoding, errors="replace") as fh:
        raw_bytes = fh.read().encode("utf-8")
    return pl.read_csv(io.BytesIO(raw_bytes), **kwargs)


def _resolve_col_name(columns: list, target: str):
    if target in columns:
        return target
    target_lower = target.lower()
    for col in columns:
        if str(col).lower() == target_lower:
            return col
    return None


def _to_float_safe(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    if np is not None and isinstance(val, (np.integer, np.floating)):
        f = float(val)
        return None if (math.isnan(f) or math.isinf(f)) else f
    try:
        s = str(val).strip()
        if not s:
            return None
        f = float(s)
        return None if (math.isnan(f) or math.isinf(f)) else f
    except Exception:
        return None


def _is_pandas_df(obj) -> bool:
    return pd is not None and isinstance(obj, pd.DataFrame)


def _is_geo_df(obj) -> bool:
    return gpd is not None and isinstance(obj, gpd.GeoDataFrame)


def _is_altair_chart(obj) -> bool:
    return alt is not None and isinstance(obj, alt.TopLevelMixin)


def _pl_to_pandas(df: pl.DataFrame):
    try:
        return df.to_pandas()
    except ModuleNotFoundError:
        return pd.DataFrame(df.to_dict(as_series=False))


def _pandas_to_pl(pdf) -> pl.DataFrame:
    try:
        return pl.from_pandas(pdf)
    except ModuleNotFoundError:
        return pl.DataFrame(pdf.to_dict(orient="list"), strict=False)



def human_bytes(num_bytes: int) -> str:
    val = float(max(0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if val < 1024.0 or unit == "TB":
            return f"{int(val)} B" if unit == "B" else f"{val:.2f} {unit}"
        val /= 1024.0
    return f"{val:.2f} TB"


def estimate_object_bytes(obj) -> int:
    try:
        if isinstance(obj, (pl.DataFrame, pl.Series)):
            return int(obj.estimated_size())
        if _is_pandas_df(obj):
            return int(obj.memory_usage(deep=False).sum())
        if np is not None and isinstance(obj, np.ndarray):
            return int(obj.nbytes)
        if isinstance(obj, (bytes, bytearray, memoryview)):
            return len(obj)
        if isinstance(obj, str):
            return sys.getsizeof(obj)
        if isinstance(obj, dict):
            total = sys.getsizeof(obj)
            for k, v in list(obj.items())[:500]:
                total += sys.getsizeof(k) + sys.getsizeof(v)
            return total
        if isinstance(obj, (list, tuple, set)):
            total = sys.getsizeof(obj)
            for item in list(obj)[:500]:
                total += sys.getsizeof(item)
            return total
        return sys.getsizeof(obj)
    except Exception:
        return 0



def sanitize_scalar(val):
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        return val
    if np is not None:
        if isinstance(val, np.bool_):
            return bool(val)
        if isinstance(val, np.integer):
            return int(val)
        if isinstance(val, np.floating):
            f = float(val)
            return None if (math.isnan(f) or math.isinf(f)) else f
        if isinstance(val, np.ndarray):
            return [sanitize_scalar(x) for x in val.tolist()[:50]]
    if pd is not None:
        try:
            if val is pd.NA or val is pd.NaT:
                return None
            if isinstance(val, pd.Timestamp):
                return val.isoformat()
        except Exception:
            pass
    if isinstance(val, (datetime.datetime, datetime.date, datetime.time)):
        return val.isoformat()
    if isinstance(val, datetime.timedelta):
        return str(val)
    if isinstance(val, decimal.Decimal):
        return str(val)
    if isinstance(val, (bytes, bytearray, memoryview)):
        raw = bytes(val)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"<bytes: {len(raw)} B>"
    if hasattr(val, "wkt") and hasattr(val, "geom_type"):
        try:
            wkt = str(val.wkt)
            return wkt if len(wkt) <= 72 else wkt[:69] + "..."
        except Exception:
            return f"<{getattr(val, 'geom_type', 'Geometry')}>"
    if isinstance(val, (list, tuple)):
        return [sanitize_scalar(x) for x in val]
    if isinstance(val, dict):
        return {str(k): sanitize_scalar(v) for k, v in val.items()}
    return str(val)


