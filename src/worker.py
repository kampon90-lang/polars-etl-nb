import ast
import base64
import builtins
import contextlib
import datetime
import decimal
import gc
import importlib.util
import inspect
import io
import json
import keyword
import math
import os
import pathlib
import re
import signal
import sys
import _thread
import threading
import time
import tokenize
import traceback
import types

_in_fd = sys.stdin.fileno()
_out_fd = sys.stdout.fileno()
_err_fd = sys.stderr.fileno()
_proto_out_fd = os.dup(_out_fd)
os.dup2(_err_fd, _out_fd)

proto_in = sys.stdin
if hasattr(proto_in, "reconfigure"):
    proto_in.reconfigure(encoding="utf-8", errors="replace")
proto_out = os.fdopen(_proto_out_fd, "w", encoding="utf-8", buffering=1)
sys.stdin = io.StringIO("")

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

_INTERRUPT_FILE = os.environ.get("NB_INTERRUPT_FILE", "").strip()
_IS_EXECUTING = False


def _cleanup_interrupt_file() -> None:
    if _INTERRUPT_FILE and os.path.exists(_INTERRUPT_FILE):
        try:
            os.remove(_INTERRUPT_FILE)
        except OSError:
            pass


def _handle_sigint(signum, frame):
    if _IS_EXECUTING:
        raise KeyboardInterrupt("หยุดการประมวลผลตามคำสั่งผู้ใช้ (Soft Interrupt)")


try:
    signal.signal(signal.SIGINT, _handle_sigint)
except Exception:
    pass


def _start_interrupt_watcher() -> None:
    if not _INTERRUPT_FILE:
        return

    def _watch_loop():
        while True:
            time.sleep(0.05)
            if not _IS_EXECUTING:
                continue
            if os.path.exists(_INTERRUPT_FILE):
                _cleanup_interrupt_file()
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


class MapView:
    """อ็อบเจกต์ผลลัพธ์แผนที่สำหรับส่งไปวาดด้วย Leaflet ในหน้าเว็บ"""

    def __init__(self, payload: dict):
        self.payload = payload

    def __repr__(self) -> str:
        pts = len(self.payload.get("points", []))
        layers = len(self.payload.get("geojson_layers", []))
        return f"<MapView points={pts}, geojson_layers={layers}>"


class HTML:
    """อ็อบเจกต์แสดงผล HTML ใน Cell (คล้าย IPython.display.HTML)"""

    def __init__(self, data: str = ""):
        self.data = "" if data is None else str(data)

    def _repr_html_(self) -> str:
        return self.data

    def __repr__(self) -> str:
        return f"<HTML len={len(self.data)}>"


class Markdown:
    """อ็อบเจกต์แสดงผล Markdown ใน Cell (คล้าย IPython.display.Markdown)"""

    def __init__(self, data: str = ""):
        self.data = "" if data is None else str(data)

    def _repr_markdown_(self) -> str:
        return self.data

    def __repr__(self) -> str:
        return f"<Markdown len={len(self.data)}>"


class Image:
    """อ็อบเจกต์แสดงผลรูปภาพ PNG/JPEG/WebP ใน Cell (คล้าย IPython.display.Image)"""

    def __init__(self, data=None, filename: str = None, format: str = "png"):
        self.format = (format or "png").strip().lower()
        if filename is not None:
            p = pathlib.Path(filename)
            self.data = p.read_bytes()
            ext = p.suffix.lstrip(".").lower()
            if ext in ("jpg", "jpeg"):
                self.format = "jpeg"
            elif ext in ("png", "svg", "webp", "gif"):
                self.format = ext
        else:
            self.data = data

    def _to_base64(self) -> str:
        if isinstance(self.data, (bytes, bytearray, memoryview)):
            return base64.b64encode(bytes(self.data)).decode("ascii")
        if isinstance(self.data, str):
            s = self.data.strip()
            if s.startswith("data:") and "," in s:
                return s.split(",", 1)[1]
            return s
        raise TypeError("Image data ต้องเป็น bytes หรือ base64 string")

    def _repr_png_(self):
        return self._to_base64() if self.format == "png" else None

    def _repr_jpeg_(self):
        return self._to_base64() if self.format in ("jpg", "jpeg") else None

    def __repr__(self) -> str:
        return f"<Image format={self.format}>"


class SVG:
    """อ็อบเจกต์แสดงผลภาพเวกเตอร์ SVG ใน Cell (คล้าย IPython.display.SVG)"""

    def __init__(self, data=None, filename: str = None):
        if filename is not None:
            self.data = pathlib.Path(filename).read_text(encoding="utf-8", errors="replace")
        else:
            self.data = "" if data is None else str(data)

    def _repr_svg_(self) -> str:
        return self.data

    def __repr__(self) -> str:
        return f"<SVG len={len(self.data)}>"


MAX_DISPLAY_EXPORTS = 80
_DISPLAY_EXPORT_CACHE = {}
_ACTIVE_DISPLAY_CTX = None


class _StreamingTextWriter(io.TextIOBase):
    """ดัก stdout/stderr แล้วทยอยส่ง chunk ผ่าน protocol แบบเรียลไทม์พร้อม throttle"""

    def __init__(self, stream_name: str, backing_buf: io.StringIO, emit_fn):
        self.stream_name = stream_name
        self.backing_buf = backing_buf
        self.emit_fn = emit_fn
        self._pending = []
        self._pending_len = 0
        self._total_emitted = 0
        self._truncated_notified = False
        self._last_flush = time.perf_counter()

    def writable(self) -> bool:
        return True

    def write(self, s):
        if not s:
            return 0
        text = str(s)
        self.backing_buf.write(text)
        if self._total_emitted < MAX_STREAM_CHARS:
            remaining = MAX_STREAM_CHARS - self._total_emitted
            chunk = text[:remaining]
            if chunk:
                self._pending.append(chunk)
                self._pending_len += len(chunk)
                self._total_emitted += len(chunk)
            if len(text) > remaining and not self._truncated_notified:
                self._pending.append(
                    "\n... [ตัดข้อความบางส่วนระหว่างสตรีมเพื่อป้องกันหน้าเว็บค้าง] ...\n"
                )
                self._truncated_notified = True
            now = time.perf_counter()
            if "\n" in chunk or self._pending_len >= 2048 or (now - self._last_flush) >= 0.06:
                self.flush()
        return len(text)

    def flush(self):
        if self._pending:
            joined = "".join(self._pending)
            self._pending.clear()
            self._pending_len = 0
            self._last_flush = time.perf_counter()
            self.emit_fn({
                "event": "stream",
                "stream": self.stream_name,
                "text": joined,
            })

    def reset_pending(self):
        self._pending.clear()
        self._pending_len = 0
        self._total_emitted = 0
        self._truncated_notified = False


def _register_display_export(obj, key: str) -> str:
    _DISPLAY_EXPORT_CACHE[key] = obj
    while len(_DISPLAY_EXPORT_CACHE) > MAX_DISPLAY_EXPORTS:
        oldest_key = next(iter(_DISPLAY_EXPORT_CACHE))
        _DISPLAY_EXPORT_CACHE.pop(oldest_key, None)
    return key


def clear_output(wait: bool = False) -> None:
    """ล้างผลลัพธ์ที่สั่ง display() หรือ print() ก่อนหน้าใน Cell ปัจจุบัน"""
    ctx = _ACTIVE_DISPLAY_CTX
    if ctx is None:
        return
    ctx["outputs"].clear()
    stdout_buf = ctx.get("stdout_buf")
    if stdout_buf is not None:
        stdout_buf.seek(0)
        stdout_buf.truncate(0)
    stdout_writer = ctx.get("stdout_writer")
    if stdout_writer is not None:
        stdout_writer.reset_pending()
    emit_fn = ctx.get("emit_fn")
    if emit_fn is not None:
        emit_fn({"event": "clear_output"})


def display(*objs, max_rows: int = None) -> None:
    """แสดงผลตาราง DataFrame, กราฟ Altair, แผนที่ MapView, รูปภาพ PNG/SVG, HTML หรือ Markdown หลายรายการใน Cell เดียว"""
    ctx = _ACTIVE_DISPLAY_CTX
    if ctx is None:
        for obj in objs:
            print(repr(obj))
        return

    stdout_buf = ctx.get("stdout_buf")
    stdout_writer = ctx.get("stdout_writer")
    emit_fn = ctx.get("emit_fn")
    outputs = ctx["outputs"]
    namespace = ctx["namespace"]
    exec_count = ctx["execution_count"]

    if stdout_writer is not None:
        stdout_writer.flush()

    if stdout_buf is not None and stdout_buf.tell() > 0:
        pending = stdout_buf.getvalue()
        stdout_buf.seek(0)
        stdout_buf.truncate(0)
        if pending:
            outputs.append({"kind": "stdout", "text": clip_stream_text(pending)})

    for obj in objs:
        ctx["seq"] += 1
        seq = ctx["seq"]

        if obj is None:
            item = {"kind": "text", "text": "None"}
            outputs.append(item)
            if emit_fn is not None:
                emit_fn({"event": "display", "item": item})
            continue

        matched_var = None
        for k, v in namespace.items():
            if not k.startswith("_") and k not in PROTECTED_KEYS and v is obj:
                matched_var = k
                break

        export_key = None
        if (
            isinstance(obj, (pl.DataFrame, pl.Series, pl.LazyFrame))
            or _is_pandas_df(obj)
            or (pd is not None and isinstance(obj, pd.Series))
        ):
            suffix = matched_var or ""
            export_key = f"__display_{exec_count}_{seq}__{suffix}"

        item = serialize_result(
            obj,
            namespace,
            source_var=export_key,
            preview_limit=max_rows,
            register_export=True,
        )
        if item.get("kind") != "none":
            outputs.append(item)
            if emit_fn is not None:
                emit_fn({"event": "display", "item": item})


def _install_ipython_display_shim() -> None:
    """ลงทะเบียนโมดูลจำลอง IPython.display เมื่อไม่ได้ติดตั้ง IPython เพื่อรองรับโค้ดจาก Jupyter (.ipynb)"""
    if "IPython" in sys.modules or importlib.util.find_spec("IPython") is not None:
        return
    ipy_mod = types.ModuleType("IPython")
    ipy_disp = types.ModuleType("IPython.display")
    ipy_disp.display = display
    ipy_disp.HTML = HTML
    ipy_disp.Markdown = Markdown
    ipy_disp.Image = Image
    ipy_disp.SVG = SVG
    ipy_disp.clear_output = clear_output
    ipy_mod.display = ipy_disp
    sys.modules["IPython"] = ipy_mod
    sys.modules["IPython.display"] = ipy_disp


_install_ipython_display_shim()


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


# ======================== GIS & VISUALIZATION HELPERS ========================

def to_geodf(
    df,
    lat_col: str = "LAT",
    lon_col: str = "LONG",
    crs: str = "EPSG:4326",
):
    """แปลง Polars/Pandas DataFrame ที่มีพิกัด LAT/LONG เป็น GeoPandas GeoDataFrame"""
    if gpd is None or pd is None:
        raise RuntimeError(
            "ไม่พบไลบรารี geopandas/pandas ใน Python Runtime กรุณารัน scripts/setup_runtime ใหม่"
        )

    if isinstance(df, pl.LazyFrame):
        df = df.collect()
    if isinstance(df, pl.DataFrame):
        pdf = _pl_to_pandas(df)
    elif isinstance(df, gpd.GeoDataFrame):
        return df.copy()
    elif isinstance(df, pd.DataFrame):
        pdf = df.copy()
    else:
        raise TypeError("to_geodf() รองรับเฉพาะ Polars DataFrame/LazyFrame หรือ Pandas DataFrame")

    cols = list(pdf.columns)
    actual_lat = _resolve_col_name(cols, lat_col)
    actual_lon = _resolve_col_name(cols, lon_col)
    if actual_lat is None or actual_lon is None:
        raise KeyError(
            f"ไม่พบคอลัมน์พิกัด '{lat_col}' หรือ '{lon_col}' ในตาราง (คอลัมน์ที่มี: {cols})"
        )

    lat_num = pd.to_numeric(pdf[actual_lat].astype(str).str.strip(), errors="coerce")
    lon_num = pd.to_numeric(pdf[actual_lon].astype(str).str.strip(), errors="coerce")
    valid_mask = (
        lat_num.notna()
        & lon_num.notna()
        & (lat_num >= -90.0)
        & (lat_num <= 90.0)
        & (lon_num >= -180.0)
        & (lon_num <= 180.0)
    )
    clean_pdf = pdf.loc[valid_mask].copy()
    clean_pdf[actual_lat] = lat_num.loc[valid_mask]
    clean_pdf[actual_lon] = lon_num.loc[valid_mask]

    return gpd.GeoDataFrame(
        clean_pdf,
        geometry=gpd.points_from_xy(clean_pdf[actual_lon], clean_pdf[actual_lat]),
        crs=crs,
    )


def plot_chart(
    df,
    chart_type: str = "bar",
    x: str = None,
    y: str = None,
    color: str = None,
    tooltip: list = None,
    title: str = "",
    width: int = 640,
    height: int = 380,
):
    """สร้างกราฟ Interactive (bar, line, scatter, area, heatmap) ด้วย Altair / Vega-Lite"""
    if alt is None:
        raise RuntimeError(
            "ไม่พบไลบรารี altair ใน Python Runtime กรุณารัน scripts/setup_runtime ใหม่"
        )

    if isinstance(df, pl.LazyFrame):
        df = df.collect()

    if _is_geo_df(df):
        geom_name = df.geometry.name
        chart_df = pd.DataFrame(df.drop(columns=[geom_name], errors="ignore"))
    elif isinstance(df, pl.DataFrame):
        chart_df = _pl_to_pandas(df) if pd is not None else df
    elif _is_pandas_df(df):
        chart_df = df.copy()
    else:
        raise TypeError("plot_chart() รองรับ Polars DataFrame/LazyFrame หรือ Pandas/GeoDataFrame")

    cols = list(chart_df.columns)
    if not cols:
        raise ValueError("ตารางข้อมูลว่างเปล่า ไม่มีคอลัมน์สำหรับสร้างกราฟ")

    x_col = x or cols[0]
    y_col = y or (cols[1] if len(cols) > 1 else cols[0])
    ctype = (chart_type or "bar").strip().lower()

    if tooltip is None:
        tooltip_cols = [c for c in [x_col, y_col, color] if c and c in cols]
    else:
        tooltip_cols = list(tooltip)

    base = alt.Chart(chart_df)
    if ctype == "bar":
        mark_chart = base.mark_bar()
    elif ctype == "line":
        mark_chart = base.mark_line(point=True)
    elif ctype in ("scatter", "point"):
        mark_chart = base.mark_circle(size=70)
    elif ctype == "area":
        mark_chart = base.mark_area(opacity=0.7)
    elif ctype in ("heatmap", "rect"):
        mark_chart = base.mark_rect()
    else:
        raise ValueError(
            f"ไม่รองรับ chart_type='{chart_type}' (รองรับ: bar, line, scatter, area, heatmap)"
        )

    enc = {"x": x_col, "y": y_col}
    if color:
        enc["color"] = color
    elif ctype in ("heatmap", "rect"):
        numeric_candidates = [c for c in cols if c not in (x_col, y_col)]
        if numeric_candidates:
            enc["color"] = alt.Color(numeric_candidates[0], scale=alt.Scale(scheme="viridis"))
    if tooltip_cols:
        enc["tooltip"] = tooltip_cols

    chart = mark_chart.encode(**enc).properties(width=width, height=height)
    if title:
        chart = chart.properties(title=title)
    if ctype not in ("heatmap", "rect"):
        chart = chart.interactive()
    return chart


def _serialize_gdf_layer(layer_spec, index: int) -> dict:
    if gpd is None or pd is None:
        raise RuntimeError("ไม่พบ geopandas สำหรับแปลงชั้นข้อมูลแผนที่")

    default_colors = [
        "#38bdf8",
        "#f97316",
        "#22c55e",
        "#eab308",
        "#a855f7",
        "#ec4899",
        "#14b8a6",
    ]

    if _is_geo_df(layer_spec):
        gdf = layer_spec
        name = f"ชั้นข้อมูลพื้นที่ {index + 1}"
        color = default_colors[index % len(default_colors)]
        fill_color = color
        fill_opacity = 0.18
        weight = 2
        popup_cols = None
    elif isinstance(layer_spec, dict):
        gdf = layer_spec.get("gdf")
        if not _is_geo_df(gdf):
            raise TypeError("ค่า 'gdf' ใน gdf_layers ต้องเป็น geopandas.GeoDataFrame")
        name = str(layer_spec.get("name") or f"ชั้นข้อมูลพื้นที่ {index + 1}")
        color = str(layer_spec.get("color") or default_colors[index % len(default_colors)])
        fill_color = str(layer_spec.get("fill_color") or color)
        fill_opacity = float(layer_spec.get("fill_opacity", 0.18))
        weight = float(layer_spec.get("weight", 2))
        popup_cols = layer_spec.get("popup_cols")
    else:
        raise TypeError("gdf_layers ต้องเป็น GeoDataFrame หรือ list ของ GeoDataFrame / dict")

    work = gdf.copy()
    if work.crs is not None:
        try:
            if str(work.crs).upper() != "EPSG:4326":
                work = work.to_crs("EPSG:4326")
        except Exception:
            pass

    geom_col = work.geometry.name
    work = work[work[geom_col].notna() & (~work[geom_col].is_empty)].copy()

    non_geom_cols = [c for c in work.columns if c != geom_col]
    if popup_cols is not None:
        keep_cols = [c for c in popup_cols if c in non_geom_cols]
    else:
        keep_cols = non_geom_cols[:8]

    clean_data = {}
    for col in keep_cols:
        clean_data[str(col)] = [sanitize_scalar(v) for v in work[col].tolist()]

    clean_gdf = gpd.GeoDataFrame(clean_data, geometry=work[geom_col].values, crs="EPSG:4326")
    geojson_obj = json.loads(clean_gdf.to_json())

    return {
        "name": name,
        "color": color,
        "fill_color": fill_color,
        "fill_opacity": fill_opacity,
        "weight": weight,
        "feature_count": len(clean_gdf),
        "geojson": geojson_obj,
    }


def plot_map(
    df=None,
    lat_col: str = "LAT",
    lon_col: str = "LONG",
    popup_cols: list = None,
    color_col: str = None,
    size_col: str = None,
    heatmap: bool = False,
    gdf_layers=None,
    title: str = "",
) -> MapView:
    """วาดแผนที่พิกัด Interactive ด้วย Leaflet (รองรับจุด LAT/LONG, Heatmap และ GeoDataFrame/.shp ซ้อนทับ)"""
    points = []
    serialized_layers = []

    if gdf_layers is not None:
        layer_list = gdf_layers if isinstance(gdf_layers, list) else [gdf_layers]
        for idx, spec in enumerate(layer_list):
            serialized_layers.append(_serialize_gdf_layer(spec, idx))

    if df is not None:
        if isinstance(df, pl.LazyFrame):
            df = df.collect()

        if _is_geo_df(df):
            cols = [str(c) for c in df.columns]
            has_lat_lon = (
                _resolve_col_name(cols, lat_col) is not None
                and _resolve_col_name(cols, lon_col) is not None
            )
            geom_types = set(df.geometry.dropna().geom_type.unique().tolist())
            if not has_lat_lon and not geom_types.issubset({"Point"}):
                serialized_layers.insert(
                    0,
                    _serialize_gdf_layer(
                        {"name": title or "ชั้นข้อมูลพื้นที่", "gdf": df, "popup_cols": popup_cols},
                        len(serialized_layers),
                    ),
                )
                df = None
            elif not has_lat_lon and geom_types.issubset({"Point"}):
                work_pts = df.copy()
                if work_pts.crs is not None and str(work_pts.crs).upper() != "EPSG:4326":
                    work_pts = work_pts.to_crs("EPSG:4326")
                work_pts = work_pts[work_pts.geometry.notna() & (~work_pts.geometry.is_empty)].copy()
                work_pts["__auto_lat__"] = work_pts.geometry.y
                work_pts["__auto_lon__"] = work_pts.geometry.x
                geom_name = work_pts.geometry.name
                df = pd.DataFrame(work_pts.drop(columns=[geom_name], errors="ignore"))
                lat_col = "__auto_lat__"
                lon_col = "__auto_lon__"

    if df is not None:
        if isinstance(df, pl.DataFrame):
            cols = list(df.columns)
            records_iter = df.iter_rows(named=True)
        elif _is_pandas_df(df):
            work_df = df.drop(columns=[df.geometry.name], errors="ignore") if _is_geo_df(df) else df
            cols = [str(c) for c in work_df.columns]
            records_iter = work_df.to_dict(orient="records")
        else:
            raise TypeError(
                "plot_map() รองรับ df แบบ Polars DataFrame/LazyFrame, Pandas DataFrame หรือ GeoDataFrame"
            )

        actual_lat = _resolve_col_name(cols, lat_col)
        actual_lon = _resolve_col_name(cols, lon_col)
        if actual_lat is None or actual_lon is None:
            raise KeyError(
                f"ไม่พบคอลัมน์พิกัด '{lat_col}' หรือ '{lon_col}' ในข้อมูล (คอลัมน์ที่มี: {cols})"
            )

        actual_color = _resolve_col_name(cols, color_col) if color_col else None
        actual_size = _resolve_col_name(cols, size_col) if size_col else None

        if popup_cols is None:
            auto_popup = [
                c
                for c in cols
                if c not in (actual_lat, actual_lon, "__auto_lat__", "__auto_lon__")
            ][:6]
        else:
            auto_popup = [
                resolved
                for c in popup_cols
                if (resolved := _resolve_col_name(cols, c)) is not None
            ]

        for row in records_iter:
            lat_val = _to_float_safe(row.get(actual_lat))
            lon_val = _to_float_safe(row.get(actual_lon))
            if lat_val is None or lon_val is None:
                continue
            if not (-90.0 <= lat_val <= 90.0 and -180.0 <= lon_val <= 180.0):
                continue

            popup_dict = {str(col): sanitize_scalar(row.get(col)) for col in auto_popup}
            pt = {
                "lat": lat_val,
                "lon": lon_val,
                "popup": popup_dict,
            }
            if actual_color is not None:
                c_val = sanitize_scalar(row.get(actual_color))
                pt["color_val"] = "null" if c_val is None else str(c_val)
            if actual_size is not None:
                pt["size_val"] = _to_float_safe(row.get(actual_size))
            points.append(pt)

    payload = {
        "kind": "map",
        "title": title or "",
        "points": points,
        "geojson_layers": serialized_layers,
        "config": {
            "lat_col": lat_col,
            "lon_col": lon_col,
            "color_col": color_col,
            "size_col": size_col,
            "heatmap": bool(heatmap),
        },
    }
    return MapView(payload)


# ======================== EPIDEMIOLOGY HELPERS (epiR-STYLE) ========================

def _z_score(conf: float) -> float:
    if not (0.0 < conf < 1.0):
        raise ValueError("ค่า conf ต้องอยู่ระหว่าง 0 ถึง 1 เช่น 0.95")
    if scipy_stats is not None:
        return float(scipy_stats.norm.ppf(1.0 - (1.0 - conf) / 2.0))
    if abs(conf - 0.95) < 1e-6:
        return 1.959963984540054
    if abs(conf - 0.99) < 1e-6:
        return 2.5758293035489004
    return 1.6448536269514722


def _wilson_ci(k: int, n: int, conf: float = 0.95):
    if n <= 0:
        return None, None
    z = _z_score(conf)
    p = k / n
    z2 = z * z
    denom = 1.0 + z2 / n
    center = (p + z2 / (2.0 * n)) / denom
    margin = (z / denom) * math.sqrt((p * (1.0 - p) / n) + (z2 / (4.0 * n * n)))
    return max(0.0, center - margin), min(1.0, center + margin)


def epi_prevalence(cases: int, total: int, conf: float = 0.95) -> pl.DataFrame:
    """คำนวณความชุก (Prevalence / Attack Rate) พร้อมช่วงเชื่อมั่น Wilson และ Clopper-Pearson Exact CI"""
    k, n = int(cases), int(total)
    if n <= 0 or k < 0 or k > n:
        raise ValueError("ต้องระบุ total > 0 และ 0 <= cases <= total")

    p = k / n
    w_lo, w_hi = _wilson_ci(k, n, conf)
    ci_pct = int(round(conf * 100))

    rows = [
        {
            "วิธีคำนวณ": "Wilson Score (แนะนำ)",
            "จำนวนป่วย/บวก": k,
            "กลุ่มตัวอย่าง": n,
            "ความชุก (%)": round(p * 100.0, 2),
            f"{ci_pct}% CI ล่าง (%)": round(w_lo * 100.0, 2),
            f"{ci_pct}% CI บน (%)": round(w_hi * 100.0, 2),
        }
    ]

    if scipy_stats is not None:
        alpha = 1.0 - conf
        e_lo = 0.0 if k == 0 else float(scipy_stats.beta.ppf(alpha / 2.0, k, n - k + 1))
        e_hi = 1.0 if k == n else float(scipy_stats.beta.ppf(1.0 - alpha / 2.0, k + 1, n - k))
        rows.append(
            {
                "วิธีคำนวณ": "Clopper-Pearson (Exact)",
                "จำนวนป่วย/บวก": k,
                "กลุ่มตัวอย่าง": n,
                "ความชุก (%)": round(p * 100.0, 2),
                f"{ci_pct}% CI ล่าง (%)": round(e_lo * 100.0, 2),
                f"{ci_pct}% CI บน (%)": round(e_hi * 100.0, 2),
            }
        )

    return pl.DataFrame(rows)


def epi_2x2(a: int, b: int, c: int, d: int, conf: float = 0.95) -> pl.DataFrame:
    """
    วิเคราะห์ตาราง 2x2 ทางระบาดวิทยา (สไตล์ epiR::epi.2by2)
    a = สัมผัสปัจจัย & ป่วย,   b = สัมผัสปัจจัย & ไม่ป่วย
    c = ไม่สัมผัสปัจจัย & ป่วย, d = ไม่สัมผัสปัจจัย & ไม่ป่วย
    """
    a, b, c, d = int(a), int(b), int(c), int(d)
    if min(a, b, c, d) < 0 or (a + b) == 0 or (c + d) == 0:
        raise ValueError("ค่าในตาราง 2x2 ต้อง >= 0 และผลรวมแต่ละแถว (a+b), (c+d) ต้อง > 0")

    z = _z_score(conf)
    ci_pct = int(round(conf * 100))
    has_zero = min(a, b, c, d) == 0
    aa, bb, cc, dd = (a + 0.5, b + 0.5, c + 0.5, d + 0.5) if has_zero else (float(a), float(b), float(c), float(d))

    r1 = a / (a + b)
    r0 = c / (c + d)
    r1_lo, r1_hi = _wilson_ci(a, a + b, conf)
    r0_lo, r0_hi = _wilson_ci(c, c + d, conf)

    rr = (aa / (aa + bb)) / (cc / (cc + dd))
    se_ln_rr = math.sqrt((1.0 / aa) - (1.0 / (aa + bb)) + (1.0 / cc) - (1.0 / (cc + dd)))
    rr_lo, rr_hi = math.exp(math.log(rr) - z * se_ln_rr), math.exp(math.log(rr) + z * se_ln_rr)

    or_val = (aa * dd) / (bb * cc)
    se_ln_or = math.sqrt((1.0 / aa) + (1.0 / bb) + (1.0 / cc) + (1.0 / dd))
    or_lo, or_hi = math.exp(math.log(or_val) - z * se_ln_or), math.exp(math.log(or_val) + z * se_ln_or)

    rd = r1 - r0
    se_rd = math.sqrt((r1 * (1.0 - r1) / (a + b)) + (r0 * (1.0 - r0) / (c + d)))
    rd_lo, rd_hi = rd - z * se_rd, rd + z * se_rd

    afe = ((rr - 1.0) / rr) * 100.0 if rr > 0 else None
    note_zero = "ปรับ Haldane +0.5 (มีช่องเป็น 0)" if has_zero else ""

    rows = [
        {"ตัวชี้วัด": "Attack Rate กลุ่มสัมผัส (%)", "ค่าประมาณ": round(r1 * 100.0, 2), f"{ci_pct}% CI ล่าง": round(r1_lo * 100.0, 2), f"{ci_pct}% CI บน": round(r1_hi * 100.0, 2), "p-value": None, "หมายเหตุ": f"{a}/{a+b}"},
        {"ตัวชี้วัด": "Attack Rate กลุ่มไม่สัมผัส (%)", "ค่าประมาณ": round(r0 * 100.0, 2), f"{ci_pct}% CI ล่าง": round(r0_lo * 100.0, 2), f"{ci_pct}% CI บน": round(r0_hi * 100.0, 2), "p-value": None, "หมายเหตุ": f"{c}/{c+d}"},
        {"ตัวชี้วัด": "Relative Risk (RR)", "ค่าประมาณ": round(rr, 4), f"{ci_pct}% CI ล่าง": round(rr_lo, 4), f"{ci_pct}% CI บน": round(rr_hi, 4), "p-value": None, "หมายเหตุ": note_zero},
        {"ตัวชี้วัด": "Odds Ratio (OR)", "ค่าประมาณ": round(or_val, 4), f"{ci_pct}% CI ล่าง": round(or_lo, 4), f"{ci_pct}% CI บน": round(or_hi, 4), "p-value": None, "หมายเหตุ": note_zero},
        {"ตัวชี้วัด": "Risk Difference / AR (%)", "ค่าประมาณ": round(rd * 100.0, 2), f"{ci_pct}% CI ล่าง": round(rd_lo * 100.0, 2), f"{ci_pct}% CI บน": round(rd_hi * 100.0, 2), "p-value": None, "หมายเหตุ": "R1 - R0"},
        {"ตัวชี้วัด": "Attributable Fraction (AFe %)", "ค่าประมาณ": round(afe, 2) if afe is not None else None, f"{ci_pct}% CI ล่าง": None, f"{ci_pct}% CI บน": None, "p-value": None, "หมายเหตุ": "(RR - 1) / RR"},
    ]

    if scipy_stats is not None:
        table = [[a, b], [c, d]]
        try:
            chi2_stat, chi2_p, _, _ = scipy_stats.chi2_contingency(table, correction=False)
            rows.append({"ตัวชี้วัด": "Pearson Chi-Square", "ค่าประมาณ": round(float(chi2_stat), 4), f"{ci_pct}% CI ล่าง": None, f"{ci_pct}% CI บน": None, "p-value": round(float(chi2_p), 6), "หมายเหตุ": "Uncorrected"})
        except Exception:
            pass
        try:
            _, fisher_p = scipy_stats.fisher_exact(table)
            rows.append({"ตัวชี้วัด": "Fisher's Exact Test", "ค่าประมาณ": None, f"{ci_pct}% CI ล่าง": None, f"{ci_pct}% CI บน": None, "p-value": round(float(fisher_p), 6), "หมายเหตุ": "Two-sided"})
        except Exception:
            pass

    return pl.DataFrame(rows, strict=False)


def epi_diagnostic(tp: int, fp: int, fn: int, tn: int, conf: float = 0.95) -> pl.DataFrame:
    """ประเมินประสิทธิภาพชุดตรวจวินิจฉัย (Sensitivity, Specificity, PPV, NPV, Accuracy, LR+, LR-)"""
    tp, fp, fn, tn = int(tp), int(fp), int(fn), int(tn)
    n = tp + fp + fn + tn
    if min(tp, fp, fn, tn) < 0 or n == 0:
        raise ValueError("ค่า tp, fp, fn, tn ต้อง >= 0 และผลรวมต้อง > 0")

    ci_pct = int(round(conf * 100))

    def _pct_row(label: str, num: int, den: int):
        if den <= 0:
            return {"ตัวชี้วัด": label, "ค่าประมาณ": None, f"{ci_pct}% CI ล่าง": None, f"{ci_pct}% CI บน": None, "สัดส่วน": f"{num}/{den}"}
        lo, hi = _wilson_ci(num, den, conf)
        return {
            "ตัวชี้วัด": label,
            "ค่าประมาณ": round((num / den) * 100.0, 2),
            f"{ci_pct}% CI ล่าง": round(lo * 100.0, 2),
            f"{ci_pct}% CI บน": round(hi * 100.0, 2),
            "สัดส่วน": f"{num}/{den}",
        }

    se = tp / (tp + fn) if (tp + fn) > 0 else None
    sp = tn / (tn + fp) if (tn + fp) > 0 else None
    lr_pos = (se / (1.0 - sp)) if (se is not None and sp is not None and sp < 1.0) else None
    lr_neg = ((1.0 - se) / sp) if (se is not None and sp is not None and sp > 0.0) else None

    rows = [
        _pct_row("Sensitivity (%)", tp, tp + fn),
        _pct_row("Specificity (%)", tn, tn + fp),
        _pct_row("PPV — ค่าทำนายผลบวก (%)", tp, tp + fp),
        _pct_row("NPV — ค่าทำนายผลลบ (%)", tn, tn + fn),
        _pct_row("Accuracy (%)", tp + tn, n),
        _pct_row("Apparent Prevalence (%)", tp + fp, n),
        _pct_row("True Prevalence (%)", tp + fn, n),
        {"ตัวชี้วัด": "Positive Likelihood Ratio (LR+)", "ค่าประมาณ": round(lr_pos, 4) if lr_pos is not None else None, f"{ci_pct}% CI ล่าง": None, f"{ci_pct}% CI บน": None, "สัดส่วน": "Se / (1 - Sp)"},
        {"ตัวชี้วัด": "Negative Likelihood Ratio (LR-)", "ค่าประมาณ": round(lr_neg, 4) if lr_neg is not None else None, f"{ci_pct}% CI ล่าง": None, f"{ci_pct}% CI บน": None, "สัดส่วน": "(1 - Se) / Sp"},
    ]
    return pl.DataFrame(rows, strict=False)


def plot_epicurve(
    df,
    date_col: str,
    group_col: str = None,
    freq: str = "W",
    title: str = "Epidemic Curve (กราฟการระบาด)",
    width: int = 680,
    height: int = 380,
):
    """สร้างกราฟการระบาด (Epidemic Curve) รายวัน ('D'), รายสัปดาห์ระบาดวิทยา ('W'), หรือรายเดือน ('M')"""
    if alt is None or pd is None:
        raise RuntimeError("ต้องมีไลบรารี altair และ pandas สำหรับสร้างกราฟ Epidemic Curve")

    if isinstance(df, pl.LazyFrame):
        df = df.collect()
    if isinstance(df, pl.DataFrame):
        pdf = _pl_to_pandas(df)
    elif _is_pandas_df(df):
        pdf = df.copy()
    else:
        raise TypeError("plot_epicurve() รองรับ Polars DataFrame/LazyFrame หรือ Pandas DataFrame")

    cols = list(pdf.columns)
    actual_date = _resolve_col_name(cols, date_col)
    if actual_date is None:
        raise KeyError(f"ไม่พบคอลัมน์วันที่ '{date_col}' (คอลัมน์ที่มี: {cols})")
    actual_group = _resolve_col_name(cols, group_col) if group_col else None

    dates = pd.to_datetime(pdf[actual_date], errors="coerce")
    valid = pdf.loc[dates.notna()].copy()
    valid_dates = dates.loc[dates.notna()]
    if len(valid) == 0:
        raise ValueError(f"ไม่พบค่าวันที่ที่ถูกต้องในคอลัมน์ '{actual_date}'")

    mode = (freq or "W").strip().upper()
    if mode == "D":
        period_labels = valid_dates.dt.strftime("%Y-%m-%d")
        x_title = "วันที่"
    elif mode == "M":
        period_labels = valid_dates.dt.strftime("%Y-%m")
        x_title = "เดือน"
    elif mode == "W":
        try:
            from epiweeks import Week

            period_labels = valid_dates.dt.date.map(lambda d: f"{Week.fromdate(d).year}-W{Week.fromdate(d).week:02d}")
            x_title = "สัปดาห์ระบาดวิทยา (Epi Week)"
        except ImportError:
            period_labels = valid_dates.dt.date.map(lambda d: f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}")
            x_title = "สัปดาห์ (ISO Week)"
    else:
        raise ValueError("ค่า freq ต้องเป็น 'D' (รายวัน), 'W' (รายสัปดาห์ระบาดวิทยา) หรือ 'M' (รายเดือน)")

    valid["__period__"] = period_labels
    if actual_group:
        valid[actual_group] = valid[actual_group].fillna("ไม่ระบุ").astype(str)
        agg = valid.groupby(["__period__", actual_group], as_index=False).size().rename(columns={"size": "จำนวนเคส"})
        agg = agg.sort_values("__period__")
        enc = {
            "x": alt.X("__period__:O", title=x_title, sort=None),
            "y": alt.Y("จำนวนเคส:Q", title="จำนวนเคส"),
            "color": alt.Color(f"{actual_group}:N", title=actual_group),
            "tooltip": [
                alt.Tooltip("__period__:O", title=x_title),
                alt.Tooltip(f"{actual_group}:N", title=actual_group),
                alt.Tooltip("จำนวนเคส:Q", title="จำนวนเคส"),
            ],
        }
    else:
        agg = valid.groupby("__period__", as_index=False).size().rename(columns={"size": "จำนวนเคส"})
        agg = agg.sort_values("__period__")
        enc = {
            "x": alt.X("__period__:O", title=x_title, sort=None),
            "y": alt.Y("จำนวนเคส:Q", title="จำนวนเคส"),
            "tooltip": [
                alt.Tooltip("__period__:O", title=x_title),
                alt.Tooltip("จำนวนเคส:Q", title="จำนวนเคส"),
            ],
        }

    return (
        alt.Chart(agg)
        .mark_bar(cornerRadiusTopLeft=2, cornerRadiusTopRight=2)
        .encode(**enc)
        .properties(title=title, width=width, height=height)
        .interactive()
    )


# ======================== AUTO-PRELOAD FROM requirements.txt ========================

def load_preload_imports():
    """อ่านบรรทัด '# import ...' หรือ '# from ... import ...' จาก python/requirements.txt มาโหลดอัตโนมัติ"""
    loaded = {}
    helper_hints = []
    req_path = pathlib.Path(sys.prefix) / "requirements.txt"
    if not req_path.is_file():
        return loaded, helper_hints

    try:
        lines = req_path.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return loaded, helper_hints

    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#") or "#" not in raw_line:
            continue
        _, comment_part = raw_line.split("#", 1)
        stmt = comment_part.strip()
        if not (stmt.startswith("import ") or stmt.startswith("from ")):
            continue
        try:
            tree = ast.parse(stmt, mode="exec")
            if not tree.body or not all(
                isinstance(node, (ast.Import, ast.ImportFrom)) for node in tree.body
            ):
                continue
            tmp_ns = {}
            exec(compile(tree, "<requirements-preload>", "exec"), {}, tmp_ns)
            for k, v in tmp_ns.items():
                if k.startswith("_"):
                    continue
                loaded[k] = v
                if isinstance(v, types.ModuleType):
                    helper_hints.append((k, f"module {v.__name__}"))
                else:
                    helper_hints.append((k, f"preload {type(v).__name__}"))
        except Exception:
            continue

    return loaded, helper_hints


PRELOADED_IMPORTS, PRELOADED_HINTS = load_preload_imports()

PROTECTED_KEYS = {
    "__name__",
    "__builtins__",
    "re",
    "pl",
    "pd",
    "np",
    "gpd",
    "alt",
    "scipy",
    "stats",
    "sklearn",
    "read_csv_encoded",
    "to_geodf",
    "plot_chart",
    "plot_map",
    "epi_2x2",
    "epi_prevalence",
    "epi_diagnostic",
    "plot_epicurve",
    "display",
    "HTML",
    "Markdown",
    "Image",
    "SVG",
    "clear_output",
    *PRELOADED_IMPORTS.keys(),
}


def make_base_namespace() -> dict:
    ns = {
        "__name__": "__main__",
        "re": re,
        "pl": pl,
        "read_csv_encoded": read_csv_encoded,
        "to_geodf": to_geodf,
        "plot_chart": plot_chart,
        "plot_map": plot_map,
        "epi_2x2": epi_2x2,
        "epi_prevalence": epi_prevalence,
        "epi_diagnostic": epi_diagnostic,
        "plot_epicurve": plot_epicurve,
        "display": display,
        "HTML": HTML,
        "Markdown": Markdown,
        "Image": Image,
        "SVG": SVG,
        "clear_output": clear_output,
    }
    if pd is not None:
        ns["pd"] = pd
    if np is not None:
        ns["np"] = np
    if gpd is not None:
        ns["gpd"] = gpd
    if alt is not None:
        ns["alt"] = alt
    if scipy is not None:
        ns["scipy"] = scipy
    if scipy_stats is not None:
        ns["stats"] = scipy_stats
    if sklearn is not None:
        ns["sklearn"] = sklearn
    ns.update(PRELOADED_IMPORTS)
    return ns


def send_json(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    proto_out.write(f"{PROTO_PREFIX}{line}\n")
    proto_out.flush()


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


def list_user_variables(namespace: dict) -> list:
    items = []
    for name, val in namespace.items():
        if name in PROTECTED_KEYS or name.startswith("_"):
            continue
        if isinstance(val, (types.ModuleType, types.FunctionType, types.BuiltinFunctionType, type)):
            continue

        mem_bytes = estimate_object_bytes(val)
        if isinstance(val, pl.DataFrame):
            r, c = val.shape
            type_name = "DataFrame"
            detail = f"{r:,} × {c:,}"
        elif isinstance(val, pl.LazyFrame):
            try:
                cols = len(val.collect_schema().names())
                detail = f"Lazy ({cols} cols)"
            except Exception:
                detail = "Lazy (Schema Error)"
            type_name = "LazyFrame"
        elif isinstance(val, pl.Series):
            type_name = f"Series[{val.dtype}]"
            detail = f"{val.len():,} แถว"
        elif _is_geo_df(val):
            r, c = val.shape
            crs_label = str(val.crs) if val.crs else "No CRS"
            type_name = "GeoDataFrame"
            detail = f"{r:,} × {c:,} ({crs_label})"
        elif _is_pandas_df(val):
            r, c = val.shape
            type_name = "pd.DataFrame"
            detail = f"{r:,} × {c:,}"
        elif np is not None and isinstance(val, np.ndarray):
            type_name = f"ndarray[{val.dtype}]"
            detail = f"shape {val.shape}"
        elif _is_altair_chart(val):
            type_name = "AltairChart"
            detail = "Vega-Lite"
        elif isinstance(val, MapView):
            type_name = "MapView"
            detail = f"{len(val.payload.get('points', []))} pts, {len(val.payload.get('geojson_layers', []))} layers"
        elif isinstance(val, (list, tuple, set, dict)):
            type_name = type(val).__name__
            detail = f"{len(val):,} รายการ"
        elif isinstance(val, str):
            type_name = "str"
            preview = val if len(val) <= 28 else val[:25] + "..."
            detail = repr(preview)
        else:
            type_name = type(val).__name__
            text = repr(val)
            detail = text if len(text) <= 32 else text[:29] + "..."

        items.append({
            "name": name,
            "type": type_name,
            "detail": detail,
            "bytes": mem_bytes,
            "size_human": human_bytes(mem_bytes),
            "inspectable": True,
        })

    items.sort(key=lambda x: (-x["bytes"], x["name"]))
    return items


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


def serialize_dataframe(
    df: pl.DataFrame,
    source_var: str = None,
    preview_limit: int = PREVIEW_ROWS,
) -> dict:
    total_rows, total_cols = df.shape
    limit = max(1, int(preview_limit))
    preview = df.head(limit)
    rows = [[sanitize_scalar(cell) for cell in row] for row in preview.rows()]
    return {
        "kind": "dataframe",
        "engine": "Polars DataFrame",
        "shape": [total_rows, total_cols],
        "columns": list(df.columns),
        "dtypes": [str(dt) for dt in df.dtypes],
        "rows": rows,
        "truncated": total_rows > limit,
        "preview_limit": limit,
        "source_var": source_var,
    }


def serialize_pandas_dataframe(
    df,
    source_var: str = None,
    preview_limit: int = PREVIEW_ROWS,
) -> dict:
    total_rows, total_cols = df.shape
    limit = max(1, int(preview_limit))
    preview = df.head(limit)
    cols = [str(c) for c in df.columns]
    dtypes = [str(dt) for dt in df.dtypes]
    rows = []
    for row in preview.itertuples(index=False, name=None):
        rows.append([sanitize_scalar(cell) for cell in row])

    if _is_geo_df(df):
        crs_info = f" ({df.crs})" if df.crs else ""
        engine_label = f"GeoDataFrame{crs_info}"
    else:
        engine_label = "Pandas DataFrame"

    return {
        "kind": "dataframe",
        "engine": engine_label,
        "shape": [int(total_rows), int(total_cols)],
        "columns": cols,
        "dtypes": dtypes,
        "rows": rows,
        "truncated": total_rows > limit,
        "preview_limit": limit,
        "source_var": source_var,
    }


def _encode_image_data(raw_val):
    if raw_val is None:
        return None
    if isinstance(raw_val, (bytes, bytearray, memoryview)):
        return base64.b64encode(bytes(raw_val)).decode("ascii")
    if isinstance(raw_val, str):
        s = raw_val.strip()
        if not s:
            return None
        if s.startswith("data:") and "," in s:
            return s.split(",", 1)[1]
        return s
    return None


def _render_matplotlib_obj(obj):
    cls_mod = getattr(type(obj), "__module__", "") or ""
    if not cls_mod.startswith("matplotlib."):
        return None
    fig = None
    if hasattr(obj, "savefig"):
        fig = obj
    elif hasattr(obj, "figure") and hasattr(obj.figure, "savefig"):
        fig = obj.figure
    if fig is None:
        return None
    try:
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {"kind": "image", "mime": "image/png", "data": b64}
    except Exception:
        return None


def _capture_matplotlib_figures(display_outputs: list, emit_fn=None) -> None:
    plt_mod = sys.modules.get("matplotlib.pyplot")
    if plt_mod is None:
        return
    try:
        fig_nums = list(plt_mod.get_fignums())
        if not fig_nums:
            return
        for fnum in fig_nums:
            fig = plt_mod.figure(fnum)
            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=130, bbox_inches="tight")
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
            item = {"kind": "image", "mime": "image/png", "data": b64}
            display_outputs.append(item)
            if emit_fn is not None:
                emit_fn({"event": "display", "item": item})
        plt_mod.close("all")
    except Exception:
        pass


def serialize_result(
    obj,
    namespace: dict,
    source_var: str = None,
    preview_limit: int = None,
    register_export: bool = False,
) -> dict:
    limit = (
        PREVIEW_ROWS
        if (preview_limit is None or int(preview_limit) <= 0)
        else min(int(preview_limit), 5000)
    )

    if obj is None:
        return {"kind": "none"}

    if isinstance(obj, MapView):
        return obj.payload

    if _is_altair_chart(obj):
        spec = obj.to_dict()
        return {
            "kind": "vegalite",
            "spec": sanitize_scalar(spec),
        }

    if isinstance(obj, Image):
        if obj.format == "svg":
            svg_text = obj.data.decode("utf-8", errors="replace") if isinstance(obj.data, (bytes, bytearray)) else str(obj.data or "")
            return {"kind": "svg", "svg": svg_text}
        mime_map = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "gif": "image/gif"}
        mime = mime_map.get(obj.format, "image/png")
        b64 = obj._to_base64()
        return {"kind": "image", "mime": mime, "data": b64}

    if isinstance(obj, SVG):
        return {"kind": "svg", "svg": obj.data}

    if isinstance(obj, pl.DataFrame):
        namespace["__last_df__"] = obj
        sv = source_var or "__last_df__"
        if register_export and sv.startswith("__display_"):
            _register_display_export(obj, sv)
        return serialize_dataframe(obj, sv, preview_limit=limit)

    if isinstance(obj, pl.Series):
        as_df = obj.to_frame()
        namespace["__last_df__"] = as_df
        sv = source_var or "__last_df__"
        if register_export and sv.startswith("__display_"):
            _register_display_export(as_df, sv)
        return serialize_dataframe(as_df, sv, preview_limit=limit)

    if isinstance(obj, pl.LazyFrame):
        schema = obj.collect_schema()
        sv = source_var or "__last_lazy__"
        if register_export and sv.startswith("__display_"):
            _register_display_export(obj, sv)
        else:
            namespace["__last_lazy__"] = obj
        try:
            plan_text = obj.explain(optimized=True)
        except Exception as exc:
            plan_text = f"(ไม่สามารถสร้าง Execution Plan ได้: {exc})"
        return {
            "kind": "lazyframe",
            "columns": list(schema.names()),
            "dtypes": [str(dt) for dt in schema.dtypes()],
            "plan": plan_text,
            "source_var": sv,
            "warning": (
                "ผลลัพธ์เป็น pl.LazyFrame ซึ่งยังไม่ได้ประมวลผลจริง "
                "สามารถกดปุ่ม Preview 100 แถว หรือต่อท้ายด้วย .collect() เพื่อแสดงตารางข้อมูล"
            ),
        }

    if _is_pandas_df(obj):
        namespace["__last_df__"] = obj
        sv = source_var or "__last_df__"
        if register_export and sv.startswith("__display_"):
            _register_display_export(obj, sv)
        return serialize_pandas_dataframe(obj, sv, preview_limit=limit)

    if pd is not None and isinstance(obj, pd.Series):
        as_df = obj.to_frame()
        namespace["__last_df__"] = as_df
        sv = source_var or "__last_df__"
        if register_export and sv.startswith("__display_"):
            _register_display_export(as_df, sv)
        return serialize_pandas_dataframe(as_df, sv, preview_limit=limit)

    mpl_item = _render_matplotlib_obj(obj)
    if mpl_item is not None:
        return mpl_item

    repr_svg = getattr(obj, "_repr_svg_", None)
    if callable(repr_svg):
        try:
            svg_text = repr_svg()
            if isinstance(svg_text, str) and svg_text.strip():
                return {"kind": "svg", "svg": svg_text}
        except Exception:
            pass

    repr_png = getattr(obj, "_repr_png_", None)
    if callable(repr_png):
        try:
            b64 = _encode_image_data(repr_png())
            if b64:
                return {"kind": "image", "mime": "image/png", "data": b64}
        except Exception:
            pass

    repr_jpeg = getattr(obj, "_repr_jpeg_", None)
    if callable(repr_jpeg):
        try:
            b64 = _encode_image_data(repr_jpeg())
            if b64:
                return {"kind": "image", "mime": "image/jpeg", "data": b64}
        except Exception:
            pass

    if isinstance(obj, Markdown):
        return {"kind": "markdown", "text": obj.data}

    repr_md = getattr(obj, "_repr_markdown_", None)
    if callable(repr_md):
        try:
            md_text = repr_md()
            if isinstance(md_text, str):
                return {"kind": "markdown", "text": md_text}
        except Exception:
            pass

    if isinstance(obj, HTML):
        return {"kind": "html", "html": obj.data}

    repr_html = getattr(obj, "_repr_html_", None)
    if callable(repr_html):
        try:
            html_text = repr_html()
            if isinstance(html_text, str):
                return {"kind": "html", "html": html_text}
        except Exception:
            pass

    return {
        "kind": "text",
        "text": repr(obj),
    }


def _execute_sql_cell(
    code: str,
    namespace: dict,
    execution_count: int,
    sql_var: str = "sql_df",
    started: float = None,
) -> dict:
    if started is None:
        started = time.perf_counter()

    sql_text = (code or "").strip()
    if not sql_text:
        return {
            "ok": True,
            "execution_count": execution_count,
            "elapsed_ms": 0.0,
            "stdout": "",
            "stderr": "",
            "error": None,
            "displays": [],
            "result": {"kind": "none"},
            "variables": list_user_variables(namespace),
        }

    target_var = (sql_var or "sql_df").strip()
    var_directive = re.search(r"^\s*--\s*@var\s+([A-Za-z_]\w*)\b", sql_text, flags=re.MULTILINE)
    if var_directive:
        target_var = var_directive.group(1)
    if not re.match(r"^[A-Za-z_]\w*$", target_var) or target_var in PROTECTED_KEYS:
        target_var = "sql_df"

    global _IS_EXECUTING
    _cleanup_interrupt_file()
    _IS_EXECUTING = True
    try:
        ctx = pl.SQLContext()
        registered_tables = []
        for name, val in namespace.items():
            if name.startswith("_") or name in PROTECTED_KEYS:
                continue
            if isinstance(val, (pl.DataFrame, pl.LazyFrame)):
                ctx.register(name, val)
                registered_tables.append(name)
            elif _is_geo_df(val):
                try:
                    tmp = val.copy()
                    gcol = tmp.geometry.name
                    tmp[gcol] = tmp[gcol].apply(lambda g: g.wkt if g is not None else None)
                    ctx.register(name, _pandas_to_pl(pd.DataFrame(tmp)))
                    registered_tables.append(name)
                except Exception:
                    pass
            elif _is_pandas_df(val):
                try:
                    ctx.register(name, _pandas_to_pl(val))
                    registered_tables.append(name)
                except Exception:
                    pass

        res_df = ctx.execute(sql_text, eager=True)
        namespace[target_var] = res_df
        namespace["_"] = res_df
        namespace["__last_df__"] = res_df

        snap_key = f"__display_{execution_count}_0__{target_var}"
        serialized = serialize_result(
            res_df,
            namespace,
            source_var=snap_key,
            register_export=True,
        )
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        tables_label = ", ".join(registered_tables) if registered_tables else "-"
        return {
            "ok": True,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": f"SQL → บันทึกผลลัพธ์ลงตัวแปร '{target_var}' ({res_df.height:,} แถว × {res_df.width:,} คอลัมน์ | ตารางที่ลงทะเบียน: {tables_label})",
            "stderr": "",
            "error": None,
            "displays": [],
            "result": serialized,
            "sql_var": target_var,
            "variables": list_user_variables(namespace),
        }
    except KeyboardInterrupt:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "ok": False,
            "interrupted": True,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": "",
            "stderr": "",
            "error": "⏹ หยุดการประมวลผล SQL แล้ว (Soft Interrupt — ตัวแปรทั้งหมดในหน่วยความจำยังคงอยู่ครบ)",
            "displays": [],
            "result": {"kind": "none"},
            "variables": list_user_variables(namespace),
        }
    except BaseException:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        tb_lines = traceback.format_exception(*sys.exc_info())
        cleaned_tb = "".join([tb_lines[:1][0]] + tb_lines[2:]) if len(tb_lines) > 2 else "".join(tb_lines)
        return {
            "ok": False,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": "",
            "stderr": "",
            "error": cleaned_tb,
            "displays": [],
            "result": {"kind": "none"},
            "variables": list_user_variables(namespace),
        }
    finally:
        _IS_EXECUTING = False
        _cleanup_interrupt_file()


def execute_cell(
    code: str,
    namespace: dict,
    execution_count: int,
    cell_type: str = "code",
    sql_var: str = "sql_df",
    stream: bool = False,
) -> dict:
    global _ACTIVE_DISPLAY_CTX, _IS_EXECUTING
    started = time.perf_counter()

    if (cell_type or "code").strip().lower() == "sql":
        res = _execute_sql_cell(code, namespace, execution_count, sql_var=sql_var, started=started)
        if stream:
            send_json({"event": "done", "payload": res})
        return res

    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    display_outputs = []
    emit_fn = send_json if stream else None
    stdout_target = _StreamingTextWriter("stdout", stdout_buf, emit_fn) if stream else stdout_buf
    stderr_target = _StreamingTextWriter("stderr", stderr_buf, emit_fn) if stream else stderr_buf

    _ACTIVE_DISPLAY_CTX = {
        "stdout_buf": stdout_buf,
        "stdout_writer": stdout_target if stream else None,
        "emit_fn": emit_fn,
        "outputs": display_outputs,
        "namespace": namespace,
        "execution_count": execution_count,
        "seq": 0,
    }

    _cleanup_interrupt_file()
    _IS_EXECUTING = True
    try:
        with contextlib.redirect_stdout(stdout_target), contextlib.redirect_stderr(stderr_target):
            tree = ast.parse(code, filename=f"<cell-{execution_count}>", mode="exec")
            last_expr = None
            source_var = None

            if tree.body and isinstance(tree.body[-1], ast.Expr):
                expr_node = tree.body.pop()
                if isinstance(expr_node.value, ast.Name):
                    source_var = expr_node.value.id
                last_expr = ast.Expression(body=expr_node.value)
                ast.fix_missing_locations(tree)
                ast.fix_missing_locations(last_expr)

            if tree.body:
                compiled_stmt = compile(tree, filename=f"<cell-{execution_count}>", mode="exec")
                exec(compiled_stmt, namespace)

            result_obj = None
            if last_expr is not None:
                compiled_expr = compile(last_expr, filename=f"<cell-{execution_count}>", mode="eval")
                result_obj = eval(compiled_expr, namespace)
                if result_obj is not None:
                    namespace["_"] = result_obj

            if stream:
                stdout_target.flush()
                stderr_target.flush()

            snap_var = None
            reg_export = False
            if (
                isinstance(result_obj, (pl.DataFrame, pl.Series, pl.LazyFrame))
                or _is_pandas_df(result_obj)
                or (pd is not None and isinstance(result_obj, pd.Series))
            ):
                suffix = source_var or "result"
                snap_var = f"__display_{execution_count}_0__{suffix}"
                reg_export = True
            else:
                snap_var = source_var

            serialized = serialize_result(
                result_obj,
                namespace,
                source_var=snap_var,
                register_export=reg_export,
            )

            if serialized.get("kind") != "image":
                _capture_matplotlib_figures(display_outputs, emit_fn=emit_fn)

        if stream:
            stdout_target.flush()
            stderr_target.flush()

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        final_payload = {
            "ok": True,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": clip_stream_text(stdout_buf.getvalue()),
            "stderr": clip_stream_text(stderr_buf.getvalue()),
            "error": None,
            "displays": display_outputs,
            "result": serialized,
            "variables": list_user_variables(namespace),
        }
        if stream:
            send_json({"event": "done", "payload": final_payload})
        return final_payload
    except KeyboardInterrupt:
        if stream:
            try:
                stdout_target.flush()
                stderr_target.flush()
            except Exception:
                pass
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        final_payload = {
            "ok": False,
            "interrupted": True,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": clip_stream_text(stdout_buf.getvalue()),
            "stderr": clip_stream_text(stderr_buf.getvalue()),
            "error": "⏹ หยุดการประมวลผลแล้ว (Soft Interrupt — ตัวแปรทั้งหมดในหน่วยความจำยังคงอยู่ครบ)",
            "displays": display_outputs,
            "result": {"kind": "none"},
            "variables": list_user_variables(namespace),
        }
        if stream:
            send_json({"event": "done", "payload": final_payload})
        return final_payload
    except BaseException:
        if stream:
            try:
                stdout_target.flush()
                stderr_target.flush()
            except Exception:
                pass
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        tb_lines = traceback.format_exception(*sys.exc_info())
        cleaned_tb = "".join([tb_lines[:1][0]] + tb_lines[2:]) if len(tb_lines) > 2 else "".join(tb_lines)
        final_payload = {
            "ok": False,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": clip_stream_text(stdout_buf.getvalue()),
            "stderr": clip_stream_text(stderr_buf.getvalue()),
            "error": cleaned_tb,
            "displays": display_outputs,
            "result": {"kind": "none"},
            "variables": list_user_variables(namespace),
        }
        if stream:
            send_json({"event": "done", "payload": final_payload})
        return final_payload
    finally:
        _IS_EXECUTING = False
        _cleanup_interrupt_file()
        _ACTIVE_DISPLAY_CTX = None


# ======================== CODE FORMATTER (Alt + F) ========================

BINARY_SPACE_OPS = {
    "==", "!=", "<=", ">=", "<", ">",
    "+=", "-=", "*=", "/=", "//=", "%=", "**=", "&=", "|=", "^=", ":=",
    "->", "//", "<<", ">>", "&", "|", "^", "+", "-", "*", "/", "%",
}

UNARY_PREDECESSORS = {
    "(", "[", "{", ",", ":", "=", ":=",
    "==", "!=", "<=", ">=", "<", ">",
    "+", "-", "*", "/", "//", "%", "**", "&", "|", "^", "~",
    "+=", "-=", "*=", "/=",
    "return", "in", "not", "and", "or", "if", "else", "elif", "yield", "assert", "lambda",
}


def _space_between(prev_tok, cur_tok, prev_prev_tok, bracket_stack, state: dict) -> str:
    pt, pv = prev_tok.type, prev_tok.string
    ct, cv = cur_tok.type, cur_tok.string
    inner_bracket = bracket_stack[-1] if bracket_stack else None

    if pv in ("(", "[", "{", "~", "@"):
        return ""
    if cv in (")", "]", "}", ",", ";", ":"):
        return ""
    if pv == "." or cv == ".":
        return ""

    if pv == ":":
        return "" if inner_bracket == "[" else " "

    if pv == ",":
        return " "

    if cv in ("(", "["):
        if pt == tokenize.NAME and keyword.iskeyword(pv) and pv not in ("True", "False", "None"):
            return " "
        if pv in BINARY_SPACE_OPS or pv == "=":
            return " "
        return ""

    if pv in ("+", "-", "*", "**"):
        prev2_val = prev_prev_tok.string if prev_prev_tok is not None else None
        if prev2_val is None or prev2_val in UNARY_PREDECESSORS:
            return ""

    if cv == "=":
        is_tight_kwarg = (
            inner_bracket == "("
            and pt == tokenize.NAME
            and (prev_prev_tok is None or prev_prev_tok.string in ("(", ",", "*", "**"))
        )
        state["tight_eq"] = is_tight_kwarg
        return "" if is_tight_kwarg else " "

    if pv == "=":
        return "" if state.pop("tight_eq", False) else " "

    if cv in BINARY_SPACE_OPS or pv in BINARY_SPACE_OPS:
        return " "

    if cv == "**" or pv == "**":
        return ""

    if (pt in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) or pv in (")", "]", "}")) and (
        ct in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) or cv == "{"
    ):
        return " "

    return ""


def format_line_tokens(line_tokens: list, base_indent: int, bracket_stack: list) -> str:
    if not line_tokens:
        return ""

    first_val = line_tokens[0].string
    effective_depth = len(bracket_stack)
    if first_val in (")", "]", "}") and effective_depth > 0:
        effective_depth -= 1

    indent_spaces = " " * ((base_indent + effective_depth) * 4)
    parts = []
    fstring_depth = 0
    prev_tok = None
    prev_prev_tok = None
    state = {}

    FSTRING_START = getattr(tokenize, "FSTRING_START", -1)
    FSTRING_END = getattr(tokenize, "FSTRING_END", -3)

    for tok in line_tokens:
        ttype = tok.type
        tval = tok.string
        srow, scol = tok.start
        raw_line = tok.line

        if ttype == FSTRING_START:
            if fstring_depth == 0 and prev_tok is not None:
                parts.append(_space_between(prev_tok, tok, prev_prev_tok, bracket_stack, state))
            fstring_depth += 1
            parts.append(tval)
            prev_prev_tok, prev_tok = prev_tok, tok
            continue

        if fstring_depth > 0:
            if prev_tok is not None:
                prev_erow, prev_ecol = prev_tok.end
                if prev_erow == srow:
                    parts.append(raw_line[prev_ecol:scol])
            parts.append(tval)
            if ttype == FSTRING_END:
                fstring_depth -= 1
            prev_prev_tok, prev_tok = prev_tok, tok
            continue

        if ttype == tokenize.COMMENT:
            if prev_tok is not None:
                parts.append("  ")
            comment_body = tval.lstrip("#").strip()
            parts.append(f"# {comment_body}" if comment_body else "#")
            prev_prev_tok, prev_tok = prev_tok, tok
            continue

        if prev_tok is not None:
            parts.append(_space_between(prev_tok, tok, prev_prev_tok, bracket_stack, state))

        parts.append(tval)

        if tval in ("(", "[", "{"):
            bracket_stack.append(tval)
        elif tval in (")", "]", "}") and bracket_stack:
            bracket_stack.pop()

        prev_prev_tok, prev_tok = prev_tok, tok

    return (indent_spaces + "".join(parts)).rstrip()


def format_python_code(code: str) -> dict:
    if not code.strip():
        return {"ok": True, "formatted": "", "engine": "built-in"}

    try:
        ast.parse(code)
    except SyntaxError as exc:
        return {
            "ok": False,
            "error": f"จัดรูปแบบไม่ได้เนื่องจากมี SyntaxError (บรรทัด {exc.lineno}): {exc.msg}",
        }

    try:
        import black  # type: ignore

        formatted = black.format_str(code, mode=black.FileMode(line_length=88))
        return {"ok": True, "formatted": formatted.rstrip() + "\n", "engine": "black"}
    except ImportError:
        pass

    try:
        raw_lines = code.splitlines(keepends=True)
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))

        indent_level = 0
        bracket_stack = []
        current_line_tokens = []
        formatted_map = {}

        skip_types = {tokenize.ENCODING, tokenize.ENDMARKER}

        for tok in tokens:
            ttype = tok.type
            srow, _ = tok.start
            if ttype in skip_types:
                continue
            if ttype == tokenize.INDENT:
                indent_level += 1
                continue
            if ttype == tokenize.DEDENT:
                indent_level = max(0, indent_level - 1)
                continue
            if ttype in (tokenize.NEWLINE, tokenize.NL):
                if current_line_tokens:
                    line_no = current_line_tokens[0].start[0]
                    formatted_map[line_no] = format_line_tokens(
                        current_line_tokens, indent_level, bracket_stack
                    )
                    current_line_tokens = []
                continue

            if current_line_tokens and srow != current_line_tokens[-1].start[0]:
                line_no = current_line_tokens[0].start[0]
                formatted_map[line_no] = (
                    format_line_tokens(current_line_tokens, indent_level, bracket_stack) + " \\"
                )
                current_line_tokens = []

            current_line_tokens.append(tok)

        if current_line_tokens:
            line_no = current_line_tokens[0].start[0]
            formatted_map[line_no] = format_line_tokens(
                current_line_tokens, indent_level, bracket_stack
            )

        out_lines = []
        blank_streak = 0
        for idx in range(1, len(raw_lines) + 1):
            if idx in formatted_map:
                blank_streak = 0
                out_lines.append(formatted_map[idx])
            elif not raw_lines[idx - 1].strip():
                blank_streak += 1
                if blank_streak <= 2:
                    out_lines.append("")
            else:
                blank_streak = 0
                out_lines.append(raw_lines[idx - 1].rstrip("\r\n"))

        result_text = "\n".join(out_lines).strip() + "\n"
        ast.parse(result_text)
        return {"ok": True, "formatted": result_text, "engine": "built-in-pep8"}
    except Exception as exc:
        return {"ok": False, "error": f"เกิดข้อผิดพลาดขณะจัดรูปแบบ: {exc}"}


# ======================== SMART AUTOCOMPLETE & SIGNATURE HINT ========================

def _make_polars_samples():
    samples = {}
    try:
        samples["df"] = pl.DataFrame({"_a": [1]})
    except Exception:
        samples["df"] = pl.DataFrame
    try:
        samples["lf"] = pl.LazyFrame({"_a": [1]})
    except Exception:
        samples["lf"] = pl.LazyFrame
    try:
        samples["expr"] = pl.col("_a")
    except Exception:
        samples["expr"] = pl.Expr
    try:
        samples["series"] = pl.Series("_a", [1])
    except Exception:
        samples["series"] = pl.Series
    try:
        samples["str_series"] = pl.Series("_s", ["2026-01-01"])
    except Exception:
        samples["str_series"] = None
    try:
        samples["dt_series"] = pl.Series("_d", [datetime.datetime(2026, 1, 1)])
    except Exception:
        samples["dt_series"] = None
    try:
        samples["gb"] = pl.DataFrame({"_a": [1]}).group_by("_a")
    except Exception:
        samples["gb"] = None
    try:
        samples["lgb"] = pl.LazyFrame({"_a": [1]}).group_by("_a")
    except Exception:
        samples["lgb"] = None
    try:
        samples["when"] = pl.when(pl.lit(True))
        samples["then"] = samples["when"].then(pl.lit(1))
    except Exception:
        samples["when"] = None
        samples["then"] = None
    try:
        samples["plot"] = pl.DataFrame({"_a": [1]}).plot
    except Exception:
        samples["plot"] = None
    try:
        samples["splot"] = pl.Series("_a", [1]).plot
    except Exception:
        samples["splot"] = None
    return samples


def _make_pandas_samples():
    samples = {"df": None, "series": None, "str_series": None, "dt_series": None, "gb": None}
    if pd is None:
        return samples
    try:
        samples["df"] = pd.DataFrame({"_a": [1]})
        samples["series"] = pd.Series([1])
        samples["str_series"] = pd.Series(["2026-01-01"])
        samples["dt_series"] = pd.Series(pd.to_datetime(["2026-01-01"]))
        samples["gb"] = samples["df"].groupby("_a")
    except Exception:
        pass
    return samples


_PL_SAMPLES = _make_polars_samples()
_PD_SAMPLES = _make_pandas_samples()

_PL_GB_TYPE = type(_PL_SAMPLES["gb"]) if _PL_SAMPLES["gb"] is not None else None
_PL_LGB_TYPE = type(_PL_SAMPLES["lgb"]) if _PL_SAMPLES["lgb"] is not None else None
_PL_WHEN_TYPE = type(_PL_SAMPLES["when"]) if _PL_SAMPLES["when"] is not None else None
_PL_THEN_TYPE = type(_PL_SAMPLES["then"]) if _PL_SAMPLES["then"] is not None else None
_PL_PLOT_TYPE = type(_PL_SAMPLES["plot"]) if _PL_SAMPLES["plot"] is not None else None
_PL_SPLOT_TYPE = type(_PL_SAMPLES["splot"]) if _PL_SAMPLES["splot"] is not None else None
_PD_GB_TYPE = type(_PD_SAMPLES["gb"]) if _PD_SAMPLES["gb"] is not None else None

try:
    _ALT_SAMPLE_CHART = alt.Chart(_PD_SAMPLES["df"]) if (alt is not None and _PD_SAMPLES["df"] is not None) else (alt.Chart if alt is not None else None)
except Exception:
    _ALT_SAMPLE_CHART = alt.Chart if alt is not None else None

_PL_DF_PLOT_MARKS = [
    ("bar", "mark_bar() -> Altair Chart"),
    ("line", "mark_line() -> Altair Chart"),
    ("point", "mark_point() -> Altair Chart"),
    ("scatter", "alias of point() -> Altair Chart"),
    ("area", "mark_area() -> Altair Chart"),
    ("boxplot", "mark_boxplot() -> Altair Chart"),
    ("circle", "mark_circle() -> Altair Chart"),
    ("rect", "mark_rect() / heatmap -> Altair Chart"),
    ("arc", "mark_arc() / pie -> Altair Chart"),
    ("rule", "mark_rule() -> Altair Chart"),
    ("tick", "mark_tick() -> Altair Chart"),
    ("text", "mark_text() -> Altair Chart"),
    ("square", "mark_square() -> Altair Chart"),
    ("trail", "mark_trail() -> Altair Chart"),
    ("errorbar", "mark_errorbar() -> Altair Chart"),
    ("errorband", "mark_errorband() -> Altair Chart"),
]

_PL_SERIES_PLOT_MARKS = [
    ("hist", "histogram -> Altair Chart"),
    ("kde", "density plot -> Altair Chart"),
    ("line", "mark_line() -> Altair Chart"),
    ("bar", "mark_bar() -> Altair Chart"),
    ("point", "mark_point() -> Altair Chart"),
    ("area", "mark_area() -> Altair Chart"),
    ("boxplot", "mark_boxplot() -> Altair Chart"),
]

_PL_PLOT_KWARGS = [
    {"text": "x=", "display": "x=", "meta": "column / alt.X"},
    {"text": "y=", "display": "y=", "meta": "column / alt.Y"},
    {"text": "color=", "display": "color=", "meta": "group / color column"},
    {"text": "size=", "display": "size=", "meta": "size column"},
    {"text": "tooltip=", "display": "tooltip=", "meta": "list of columns"},
    {"text": "xOffset=", "display": "xOffset=", "meta": "grouped bar offset"},
    {"text": "yOffset=", "display": "yOffset=", "meta": "horizontal offset"},
    {"text": "column=", "display": "column=", "meta": "facet columns"},
    {"text": "row=", "display": "row=", "meta": "facet rows"},
    {"text": "shape=", "display": "shape=", "meta": "point shape column"},
    {"text": "opacity=", "display": "opacity=", "meta": "opacity column / value"},
    {"text": "text=", "display": "text=", "meta": "label column"},
    {"text": "order=", "display": "order=", "meta": "stack/line order"},
    {"text": "detail=", "display": "detail=", "meta": "grouping column"},
]

_DF_COL_HINT_METHODS = {
    "select", "with_columns", "group_by", "group_by_dynamic", "rolling",
    "pivot", "unpivot", "melt", "sort", "drop", "drop_nulls", "fill_null",
    "unique", "explode", "filter", "join", "partition_by", "col",
    "by_name", "exclude",
    "plot", "plot_chart", "plot_map", "plot_epicurve", "to_geodf",
    "bar", "barh", "line", "point", "scatter", "area", "boxplot", "box",
    "circle", "rect", "arc", "rule", "tick", "text", "hist", "kde", "pie",
    "encode", "X", "Y", "Color", "Size", "Tooltip",
}


def _is_polars_df_plot(obj) -> bool:
    if obj is None:
        return False
    if _PL_PLOT_TYPE is not None and (isinstance(obj, _PL_PLOT_TYPE) or obj is _PL_PLOT_TYPE):
        return True
    return type(obj).__name__ == "DataFramePlot"


def _is_polars_series_plot(obj) -> bool:
    if obj is None:
        return False
    if _PL_SPLOT_TYPE is not None and (isinstance(obj, _PL_SPLOT_TYPE) or obj is _PL_SPLOT_TYPE):
        return True
    return type(obj).__name__ == "SeriesPlot"


def collect_dataframe_columns(namespace: dict, target_var: str = None) -> list:
    seen = {}
    candidates = (
        [(target_var, namespace.get(target_var))]
        if target_var and target_var in namespace
        else list(namespace.items())
    )

    for vname, obj in candidates:
        if not vname or vname.startswith("_"):
            continue
        if isinstance(obj, pl.DataFrame):
            for col, dtype in zip(obj.columns, obj.dtypes):
                seen.setdefault(col, f"{dtype} · {vname}")
        elif isinstance(obj, pl.LazyFrame):
            try:
                schema = obj.collect_schema()
                for col, dtype in zip(schema.names(), schema.dtypes()):
                    seen.setdefault(col, f"{dtype} · {vname}")
            except Exception:
                pass
        elif _is_pandas_df(obj):
            for col, dtype in zip(obj.columns, obj.dtypes):
                seen.setdefault(str(col), f"{dtype} · {vname}")
    return [{"text": col, "display": col, "meta": meta} for col, meta in seen.items()]


def _strip_comments_and_check_string(text: str):
    """ลบคอมเมนต์ # นอกสตริง และตรวจว่าท้ายข้อความอยู่ภายในสตริงที่ยังไม่ปิดหรือไม่"""
    out = []
    i = 0
    n = len(text)
    quote = None
    while i < n:
        c = text[i]
        if quote is not None:
            out.append(c)
            if c == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if text.startswith(quote, i):
                if len(quote) == 3:
                    out.append(text[i + 1 : i + 3])
                    i += 3
                else:
                    i += 1
                quote = None
                continue
            i += 1
            continue

        if c == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if text.startswith('"""', i) or text.startswith("'''", i):
            quote = text[i : i + 3]
            out.append(quote)
            i += 3
            continue
        if c in ("'", '"'):
            quote = c
            out.append(c)
            i += 1
            continue
        out.append(c)
        i += 1

    return "".join(out), (quote is not None)


def _find_open_quote_in_line(prefix_line: str):
    """หาตำแหน่งเครื่องหมายคำพูดเปิดที่ยังไม่ถูกปิดในบรรทัดปัจจุบัน (คืน (quote_idx, typed) หรือ None)"""
    i = 0
    n = len(prefix_line)
    quote = None
    open_idx = None
    while i < n:
        c = prefix_line[i]
        if quote is not None:
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if prefix_line.startswith(quote, i):
                i += len(quote)
                quote = None
                open_idx = None
                continue
            i += 1
            continue

        if c == "#":
            break
        if prefix_line.startswith('"""', i) or prefix_line.startswith("'''", i):
            quote = prefix_line[i : i + 3]
            open_idx = i
            i += 3
            continue
        if c in ("'", '"'):
            quote = c
            open_idx = i
            i += 1
            continue
        i += 1

    if quote is not None and open_idx is not None:
        return open_idx, prefix_line[open_idx + len(quote) :]
    return None


def _skip_balanced_backward(text: str, close_idx: int) -> int:
    pairs = {")": "(", "]": "[", "}": "{"}
    stack = [pairs[text[close_idx]]]
    i = close_idx - 1
    in_str = None
    while i >= 0 and stack:
        c = text[i]
        if in_str:
            if c == in_str:
                bs = 0
                k = i - 1
                while k >= 0 and text[k] == "\\":
                    bs += 1
                    k -= 1
                if bs % 2 == 0:
                    in_str = None
            i -= 1
            continue
        if c in ("'", '"'):
            in_str = c
            i -= 1
            continue
        if c in (")", "]", "}"):
            stack.append(pairs[c])
        elif c in ("(", "[", "{"):
            if stack and stack[-1] == c:
                stack.pop()
                if not stack:
                    return i
            else:
                return -1
        i -= 1
    return -1


def _extract_chain_at_end(text: str) -> str:
    """ดึงนิพจน์แบบต่อสาย (Method Chaining / Multi-line) ที่อยู่ท้ายข้อความ"""
    i = len(text) - 1
    while i >= 0 and text[i] in " \t\r\n\\":
        i -= 1
    if i < 0:
        return ""
    end_pos = i + 1
    start_pos = end_pos

    while i >= 0:
        consumed_any = False
        while i >= 0 and text[i] in (")", "]"):
            open_idx = _skip_balanced_backward(text, i)
            if open_idx < 0:
                return text[start_pos:end_pos].strip()
            i = open_idx - 1
            start_pos = open_idx
            consumed_any = True
            while i >= 0 and text[i] in " \t":
                i -= 1

        if i >= 0 and (text[i].isalnum() or text[i] == "_"):
            while i >= 0 and (text[i].isalnum() or text[i] == "_"):
                i -= 1
            start_pos = i + 1
            consumed_any = True

        if not consumed_any:
            break

        j = i
        while j >= 0 and text[j] in " \t\r\n\\":
            j -= 1
        if j >= 0 and text[j] == ".":
            j -= 1
            while j >= 0 and text[j] in " \t\r\n\\":
                j -= 1
            i = j
            continue
        break

    return text[start_pos:end_pos].strip()


def _infer_call_return(recv, method_name: str):
    """เดาชนิดอ็อบเจกต์ผลลัพธ์จากการเรียกเมธอดในสาย Method Chaining โดยไม่รันโค้ดจริง"""
    if recv is None:
        return None

    # 1. Polars DataFrame.plot.<mark>(...) / Series.plot.<mark>(...) -> Altair Chart
    if _is_polars_df_plot(recv) or _is_polars_series_plot(recv):
        return _ALT_SAMPLE_CHART

    # 2. Polars DataFrame
    if isinstance(recv, pl.DataFrame) or recv is pl.DataFrame:
        if method_name in ("group_by", "group_by_dynamic", "rolling"):
            return _PL_SAMPLES["gb"]
        if method_name == "lazy":
            return _PL_SAMPLES["lf"]
        if method_name == "to_pandas" and pd is not None:
            return _PD_SAMPLES["df"] or pd.DataFrame
        if method_name in ("get_column", "to_series"):
            return _PL_SAMPLES["series"]
        if method_name == "to_dict":
            return dict
        if method_name in ("rows", "to_dicts"):
            return list
        return _PL_SAMPLES["df"]

    # 3. Polars LazyFrame
    if isinstance(recv, pl.LazyFrame) or recv is pl.LazyFrame:
        if method_name in ("group_by", "group_by_dynamic", "rolling"):
            return _PL_SAMPLES["lgb"]
        if method_name == "collect":
            return _PL_SAMPLES["df"]
        return _PL_SAMPLES["lf"]

    # 4. Polars GroupBy -> DataFrame / LazyGroupBy -> LazyFrame
    if _PL_GB_TYPE is not None and (isinstance(recv, _PL_GB_TYPE) or recv is _PL_GB_TYPE):
        return _PL_SAMPLES["df"]
    if _PL_LGB_TYPE is not None and (isinstance(recv, _PL_LGB_TYPE) or recv is _PL_LGB_TYPE):
        return _PL_SAMPLES["lf"]

    # 5. Polars when / then / otherwise
    if _PL_WHEN_TYPE is not None and (isinstance(recv, _PL_WHEN_TYPE) or recv is _PL_WHEN_TYPE):
        if method_name == "then":
            return _PL_SAMPLES["then"]
        return _PL_SAMPLES["expr"]
    if _PL_THEN_TYPE is not None and (isinstance(recv, _PL_THEN_TYPE) or recv is _PL_THEN_TYPE):
        if method_name == "when":
            return _PL_SAMPLES["when"]
        if method_name == "otherwise":
            return _PL_SAMPLES["expr"]
        return _PL_SAMPLES["then"]

    # 6. Polars Expr, Selectors และ sub-namespaces (.str, .dt, .list, .struct, .arr, .cat, .bin, .name, .meta)
    recv_mod = getattr(type(recv), "__module__", "") or ""
    if (
        isinstance(recv, pl.Expr)
        or recv is pl.Expr
        or recv_mod.startswith("polars.expr")
        or recv_mod.startswith("polars.selectors")
        or getattr(recv, "__name__", "") == "polars.selectors"
        or hasattr(recv, "_pyexpr")
    ):
        return _PL_SAMPLES["expr"]

    # 7. Polars Series และ sub-namespaces (.str, .dt, .list, .struct, .arr, .cat, .bin)
    if (
        isinstance(recv, pl.Series)
        or recv is pl.Series
        or recv_mod.startswith("polars.series")
        or hasattr(recv, "_s")
    ):
        if method_name == "to_frame":
            return _PL_SAMPLES["df"]
        if method_name == "to_list":
            return list
        if method_name == "to_numpy" and np is not None:
            return np.ndarray
        if method_name == "to_pandas" and pd is not None:
            return _PD_SAMPLES["series"] or pd.Series
        if method_name in ("to_datetime", "to_date", "to_time", "strptime") and _PL_SAMPLES["dt_series"] is not None:
            return _PL_SAMPLES["dt_series"]
        return _PL_SAMPLES["series"]

    # 8. โมดูล polars (pl.*)
    if recv is pl:
        if method_name == "when":
            return _PL_SAMPLES["when"]
        if method_name in (
            "col", "lit", "all", "exclude", "first", "last", "len", "count",
            "sum", "mean", "median", "min", "max", "std", "var", "n_unique",
            "concat_str", "concat_list", "struct", "coalesce", "format",
            "any_horizontal", "all_horizontal", "sum_horizontal",
            "mean_horizontal", "min_horizontal", "max_horizontal",
            "datetime", "date", "time", "duration", "from_epoch",
            "datetime_range", "date_range", "time_range",
            "datetime_ranges", "date_ranges", "time_ranges",
            "element", "field", "nth", "int_range", "int_ranges",
            "arange", "linear_space", "repeat", "sql_expr",
        ):
            return _PL_SAMPLES["expr"]
        if method_name in (
            "DataFrame", "read_csv", "read_parquet", "read_excel", "read_json",
            "read_ndjson", "read_ipc", "from_pandas", "from_dict", "from_dicts", "concat",
        ):
            return _PL_SAMPLES["df"]
        if method_name in ("LazyFrame", "scan_csv", "scan_parquet", "scan_ndjson", "scan_ipc"):
            return _PL_SAMPLES["lf"]
        if method_name == "Series":
            return _PL_SAMPLES["series"]
        return None

    # 9. GeoPandas / Pandas / Altair
    if gpd is not None and (isinstance(recv, gpd.GeoDataFrame) or recv is gpd.GeoDataFrame):
        if method_name in ("buffer", "centroid", "envelope"):
            return gpd.GeoSeries
        return gpd.GeoDataFrame
    if gpd is not None and recv is gpd and method_name == "read_file":
        return gpd.GeoDataFrame
    if pd is not None and recv is pd:
        if method_name in ("to_datetime", "date_range", "bdate_range", "timedelta_range"):
            return _PD_SAMPLES["dt_series"] or _PD_SAMPLES["series"]
        if method_name in ("DataFrame", "read_csv", "read_excel", "read_parquet", "concat", "merge"):
            return _PD_SAMPLES["df"] or pd.DataFrame
        if method_name == "Series":
            return _PD_SAMPLES["series"] or pd.Series
    if pd is not None and (isinstance(recv, pd.DataFrame) or recv is pd.DataFrame):
        if method_name == "groupby":
            return _PD_SAMPLES["gb"]
        return _PD_SAMPLES["df"] or pd.DataFrame
    if pd is not None and (isinstance(recv, pd.Series) or recv is pd.Series):
        return _PD_SAMPLES["series"] or pd.Series
    if _PD_GB_TYPE is not None and (isinstance(recv, _PD_GB_TYPE) or recv is _PD_GB_TYPE):
        return _PD_SAMPLES["df"] or pd.DataFrame
    if alt is not None and (_is_altair_chart(recv) or recv is alt.Chart):
        return _ALT_SAMPLE_CHART
    if alt is not None and recv is alt and method_name == "Chart":
        return _ALT_SAMPLE_CHART
    if isinstance(recv, str) or recv is str:
        return list if method_name == "split" else str

    return None


def _resolve_ast_node(node, namespace: dict):
    if isinstance(node, ast.Name):
        if node.id in namespace:
            return namespace[node.id]
        if hasattr(builtins, node.id):
            return getattr(builtins, node.id)
        return None

    if isinstance(node, ast.Constant):
        return node.value

    if isinstance(node, ast.BinOp):
        left = _resolve_ast_node(node.left, namespace)
        if left is not None:
            return left
        return _resolve_ast_node(node.right, namespace)

    if isinstance(node, ast.UnaryOp):
        return _resolve_ast_node(node.operand, namespace)

    if isinstance(node, ast.Subscript):
        base = _resolve_ast_node(node.value, namespace)
        if isinstance(base, pl.DataFrame) or base is pl.DataFrame:
            return _PL_SAMPLES["series"]
        if pd is not None and (_is_pandas_df(base) or base is pd.DataFrame):
            return _PD_SAMPLES["series"] or pd.Series
        return base

    if isinstance(node, ast.Attribute):
        base = _resolve_ast_node(node.value, namespace)
        if base is None:
            return None
        if isinstance(base, pl.Series) or base is pl.Series:
            if node.attr == "str" and _PL_SAMPLES["str_series"] is not None:
                return _PL_SAMPLES["str_series"].str
            if node.attr == "dt" and _PL_SAMPLES["dt_series"] is not None:
                return _PL_SAMPLES["dt_series"].dt
        if pd is not None and (isinstance(base, pd.Series) or base is pd.Series):
            if node.attr == "str" and _PD_SAMPLES["str_series"] is not None:
                return _PD_SAMPLES["str_series"].str
            if node.attr == "dt" and _PD_SAMPLES["dt_series"] is not None:
                return _PD_SAMPLES["dt_series"].dt
        try:
            return getattr(base, node.attr, None)
        except Exception:
            return None

    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute):
            recv = _resolve_ast_node(node.func.value, namespace)
            return _infer_call_return(recv, node.func.attr)
        if isinstance(node.func, ast.Name):
            fn_name = node.func.id
            if fn_name in ("col", "lit", "when"):
                return _PL_SAMPLES["when"] if fn_name == "when" else _PL_SAMPLES["expr"]
            if fn_name == "to_geodf" and gpd is not None:
                return gpd.GeoDataFrame
            if fn_name in ("read_csv_encoded", "epi_2x2", "epi_prevalence", "epi_diagnostic"):
                return _PL_SAMPLES["df"]
            if fn_name in ("plot_chart", "plot_epicurve") and alt is not None:
                return _ALT_SAMPLE_CHART
        return None

    return None


def resolve_dotted_object(expr_text: str, namespace: dict):
    expr_clean = expr_text.strip()
    if not expr_clean:
        return None
    try:
        tree = ast.parse(f"({expr_clean})", mode="eval")
        return _resolve_ast_node(tree.body, namespace)
    except Exception:
        pass

    parts = expr_clean.split(".")
    first_part = parts[0].strip()
    if not first_part:
        return None
    if first_part in namespace:
        cur = namespace[first_part]
    elif hasattr(builtins, first_part):
        cur = getattr(builtins, first_part)
    else:
        return None

    for attr in parts[1:]:
        attr = attr.strip()
        if not attr:
            return None
        try:
            cur = getattr(cur, attr, None)
        except Exception:
            return None
        if cur is None:
            return None
    return cur


def _scan_enclosing_brackets(prefix_code: str):
    """เดินหน้าจากซ้ายไปขวา หาตำแหน่งวงเล็บเปิดที่ครอบเคอร์เซอร์อยู่จริง (ไม่พังเมื่ออยู่ในสตริงที่ยังไม่ปิด)"""
    i = 0
    n = len(prefix_code)
    quote = None
    stack = []

    while i < n:
        c = prefix_code[i]
        if quote is not None:
            if c == "\\" and i + 1 < n:
                i += 2
                continue
            if prefix_code.startswith(quote, i):
                i += len(quote)
                quote = None
                continue
            i += 1
            continue

        if c == "#":
            while i < n and prefix_code[i] != "\n":
                i += 1
            continue
        if prefix_code.startswith('"""', i) or prefix_code.startswith("'''", i):
            quote = prefix_code[i : i + 3]
            i += 3
            continue
        if c in ("'", '"'):
            quote = c
            i += 1
            continue

        if c in ("(", "[", "{"):
            stack.append((c, i))
        elif c in (")", "]", "}"):
            match_open = {")": "(", "]": "[", "}": "{"}[c]
            while stack:
                top_c, _ = stack.pop()
                if top_c == match_open:
                    break
        i += 1

    return stack, (quote is not None)


def find_enclosing_call(prefix_code: str):
    """ค้นหาชื่อฟังก์ชันหรือเมธอดในสาย Chaining ที่เคอร์เซอร์กำลังพิมพ์พารามิเตอร์อยู่ข้างในวงเล็บ (...)"""
    stack, _ = _scan_enclosing_brackets(prefix_code)
    for ch_open, idx in reversed(stack):
        if ch_open == "(":
            before, _ = _strip_comments_and_check_string(prefix_code[:idx])
            fn_expr = _extract_chain_at_end(before)
            if fn_expr:
                return fn_expr, prefix_code[idx + 1 :]
    return None, None


def find_enclosing_bracket_expr(prefix_code: str):
    """ค้นหานิพจน์ก่อนวงเล็บก้ามปู '[' สำหรับ df["..."] หรือ df[["..."]]"""
    stack, _ = _scan_enclosing_brackets(prefix_code)
    for ch_open, idx in reversed(stack):
        if ch_open == "[":
            before, _ = _strip_comments_and_check_string(prefix_code[:idx])
            expr = _extract_chain_at_end(before)
            if expr:
                return expr
    return None


def extract_callable_signature(fn_obj, fn_name: str):
    try:
        sig = inspect.signature(fn_obj)
    except Exception:
        return None, []

    params_display = []
    kw_items = []
    for pname, param in sig.parameters.items():
        if pname in ("self", "cls"):
            continue
        if param.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            prefix = "*" if param.kind == inspect.Parameter.VAR_POSITIONAL else "**"
            params_display.append(f"{prefix}{pname}")
            continue

        if param.default is inspect.Parameter.empty:
            params_display.append(pname)
            meta_str = "param (required)"
        else:
            def_repr = repr(param.default)
            if len(def_repr) > 18:
                def_repr = def_repr[:15] + "..."
            params_display.append(f"{pname}={def_repr}")
            meta_str = f"default={def_repr}"

        if param.kind in (inspect.Parameter.POSITIONAL_OR_KEYWORD, inspect.Parameter.KEYWORD_ONLY):
            kw_items.append({
                "text": f"{pname}=",
                "display": f"{pname}=",
                "meta": meta_str,
            })

    shown = ", ".join(params_display[:10])
    if len(params_display) > 10:
        shown += ", ..."
    doc_first_line = ""
    try:
        doc = inspect.getdoc(fn_obj) or ""
        if doc:
            doc_first_line = doc.splitlines()[0].strip()
    except Exception:
        pass

    display_name = fn_name.rsplit(".", 1)[-1] if ("\n" in fn_name or len(fn_name) > 40) else fn_name
    sig_text = f"{display_name}({shown})"
    if doc_first_line:
        sig_text += f"  —  {doc_first_line[:90]}"
    return sig_text, kw_items


def rank_match(candidate: str, typed: str):
    """จัดลำดับคำใบ้: ตรงตัวพิมพ์ใหญ่เล็ก -> ขึ้นต้นด้วยคำที่พิมพ์ -> มีคำนั้นเป็นส่วนประกอบ"""
    if not typed:
        return (1, candidate.lower())
    cl = candidate.lower()
    tl = typed.lower()
    if candidate.startswith(typed):
        return (0, cl)
    if cl.startswith(tl):
        return (1, cl)
    if f"_{tl}" in cl:
        return (2, cl)
    if tl in cl:
        return (3, cl)
    return None


def _find_nearest_df_var(prefix_full: str, namespace: dict):
    """หาชื่อตัวแปร DataFrame/LazyFrame ที่อยู่ใกล้เคอร์เซอร์ที่สุดใน cell"""
    cleaned, _ = _strip_comments_and_check_string(prefix_full)
    tokens = re.findall(r"\b([A-Za-z_]\w*)\b", cleaned)
    for tok in reversed(tokens):
        if tok in namespace:
            cand = namespace[tok]
            if isinstance(cand, (pl.DataFrame, pl.LazyFrame)) or _is_pandas_df(cand):
                return tok
    return None


_SQL_KEYWORDS = [
    ("SELECT", "SQL keyword"), ("FROM", "SQL keyword"), ("WHERE", "SQL keyword"),
    ("GROUP BY", "SQL keyword"), ("ORDER BY", "SQL keyword"), ("HAVING", "SQL keyword"),
    ("LIMIT", "SQL keyword"), ("OFFSET", "SQL keyword"), ("JOIN", "SQL keyword"),
    ("LEFT JOIN", "SQL keyword"), ("INNER JOIN", "SQL keyword"), ("RIGHT JOIN", "SQL keyword"),
    ("FULL OUTER JOIN", "SQL keyword"), ("ON", "SQL keyword"), ("AS", "SQL keyword"),
    ("DISTINCT", "SQL keyword"), ("WITH", "CTE keyword"), ("UNION", "SQL keyword"),
    ("UNION ALL", "SQL keyword"), ("CASE WHEN", "SQL expr"), ("THEN", "SQL expr"),
    ("ELSE", "SQL expr"), ("END", "SQL expr"), ("AND", "SQL op"), ("OR", "SQL op"),
    ("NOT", "SQL op"), ("IN", "SQL op"), ("IS NULL", "SQL op"), ("IS NOT NULL", "SQL op"),
    ("LIKE", "SQL op"), ("ILIKE", "SQL op"), ("BETWEEN", "SQL op"), ("CAST(", "SQL fn"),
    ("COALESCE(", "SQL fn"), ("COUNT(*)", "SQL agg"), ("SUM(", "SQL agg"),
    ("AVG(", "SQL agg"), ("MIN(", "SQL agg"), ("MAX(", "SQL agg"),
    ("ASC", "SQL sort"), ("DESC", "SQL sort"), ("SHOW TABLES", "Polars SQL"),
]


def _get_sql_completions(code: str, line: int, ch: int, namespace: dict) -> dict:
    lines = code.split("\n")
    if line < 0 or line >= len(lines):
        return {"ok": True, "from_ch": ch, "to_ch": ch, "items": [], "signature": None}
    prefix_line = lines[line][:ch]
    m = re.search(r"([A-Za-z_\u0e00-\u0e7f][\w\u0e00-\u0e7f]*)$", prefix_line)
    typed = m.group(1) if m else ""

    scored = []
    seen = set()

    for v in list_user_variables(namespace):
        if v["type"] in ("DataFrame", "LazyFrame", "pd.DataFrame", "GeoDataFrame"):
            rk = rank_match(v["name"], typed)
            if rk is not None:
                scored.append(((0, rk[0], rk[1]), {"text": v["name"], "display": v["name"], "meta": f"table · {v['detail']}"}))
                seen.add(v["name"])

    for col_item in collect_dataframe_columns(namespace, None):
        cname = col_item["text"]
        if cname in seen:
            continue
        rk = rank_match(cname, typed)
        if rk is not None:
            scored.append(((1, rk[0], rk[1]), col_item))
            seen.add(cname)

    for kw, meta in _SQL_KEYWORDS:
        if kw in seen:
            continue
        rk = rank_match(kw, typed)
        if rk is not None:
            scored.append(((2, rk[0], rk[1]), {"text": kw, "display": kw, "meta": meta}))
            seen.add(kw)

    scored.sort(key=lambda p: p[0])
    return {
        "ok": True,
        "from_ch": ch - len(typed),
        "to_ch": ch,
        "items": [p[1] for p in scored[:80]],
        "signature": "Polars SQLContext — ใช้ชื่อตัวแปร DataFrame/LazyFrame เป็นชื่อตารางใน FROM ได้โดยตรง",
    }


def get_completions(code: str, line: int, ch: int, namespace: dict, cell_type: str = "code") -> dict:
    if (cell_type or "code").strip().lower() == "sql":
        return _get_sql_completions(code, line, ch, namespace)
    lines = code.split("\n")
    if line < 0 or line >= len(lines):
        return {"ok": True, "from_ch": ch, "to_ch": ch, "items": [], "signature": None}

    cur_line = lines[line]
    prefix_line = cur_line[:ch]
    prefix_full = "\n".join(lines[:line] + [prefix_line])

    signature_hint = None
    call_kw_candidates = []
    fn_expr, _ = find_enclosing_call(prefix_full)
    if fn_expr:
        is_polars_plot_call = False
        if "." in fn_expr:
            parent_expr, method_name = fn_expr.rsplit(".", 1)
            parent_obj = resolve_dotted_object(parent_expr, namespace)
            if _is_polars_df_plot(parent_obj) or _is_polars_series_plot(parent_obj):
                is_polars_plot_call = True
                signature_hint = (
                    f"{method_name}(x=, y=, color=, size=, tooltip=, xOffset=, column=, row=, ...)"
                    "  —  สร้างกราฟ Altair (ต่อด้วย .properties(width=, height=, title=) ได้)"
                )
                call_kw_candidates = list(_PL_PLOT_KWARGS)

        if not is_polars_plot_call:
            fn_obj = resolve_dotted_object(fn_expr, namespace)
            if fn_obj is not None and callable(fn_obj):
                signature_hint, call_kw_candidates = extract_callable_signature(fn_obj, fn_expr)

    # 1. บริบทชื่อคอลัมน์ใน DataFrame (ทำงานเฉพาะตอนเคอร์เซอร์อยู่ในสตริงที่ยังไม่ปิดเท่านั้น)
    _, inside_full_str = _strip_comments_and_check_string(prefix_full)
    open_quote = _find_open_quote_in_line(prefix_line) if inside_full_str else None
    if open_quote is not None:
        _, typed = open_quote
        bracket_expr = find_enclosing_bracket_expr(prefix_full)
        enclosing_method = fn_expr.rsplit(".", 1)[-1] if fn_expr else ""
        is_col_context = (
            (enclosing_method in _DF_COL_HINT_METHODS)
            or (bracket_expr is not None)
        )
        if is_col_context:
            target_var = None
            src_expr = fn_expr if (enclosing_method in _DF_COL_HINT_METHODS and fn_expr) else bracket_expr
            if src_expr:
                root_m = re.match(r"^([A-Za-z_]\w*)", src_expr.lstrip("(").strip())
                if root_m and root_m.group(1) in namespace:
                    cand = namespace[root_m.group(1)]
                    if isinstance(cand, (pl.DataFrame, pl.LazyFrame)) or _is_pandas_df(cand):
                        target_var = root_m.group(1)
            if target_var is None:
                target_var = _find_nearest_df_var(prefix_full, namespace)
            cols = collect_dataframe_columns(namespace, target_var) or collect_dataframe_columns(namespace, None)
            scored_cols = []
            for c in cols:
                rk = rank_match(c["text"], typed)
                if rk is not None:
                    scored_cols.append((rk, c))
            scored_cols.sort(key=lambda pair: pair[0])
            return {
                "ok": True,
                "from_ch": ch - len(typed),
                "to_ch": ch,
                "items": [pair[1] for pair in scored_cols[:120]],
                "signature": signature_hint,
            }

    # 2. บริบท Attribute / Method (รองรับ .str.to_datetime, .dt.replace_time_zone, .plot. และ Chaining หลายบรรทัด)
    dot_match = re.search(r"\.([A-Za-z_]\w*)?$", prefix_line)
    if dot_match and not inside_full_str:
        typed = dot_match.group(1) or ""
        dot_pos = dot_match.start()
        before_dot_full = "\n".join(lines[:line] + [prefix_line[:dot_pos]])
        cleaned_before, before_inside_str = _strip_comments_and_check_string(before_dot_full)
        if not before_inside_str:
            base_expr = _extract_chain_at_end(cleaned_before)
            if base_expr and not base_expr.isdigit():
                target_obj = resolve_dotted_object(base_expr, namespace)
                if target_obj is not None:
                    scored = []
                    seen_attrs = set()

                    extra_marks = []
                    if _is_polars_df_plot(target_obj):
                        extra_marks = _PL_DF_PLOT_MARKS
                    elif _is_polars_series_plot(target_obj):
                        extra_marks = _PL_SERIES_PLOT_MARKS

                    for mname, mmeta in extra_marks:
                        rk = rank_match(mname, typed)
                        if rk is not None:
                            scored.append(((0, rk[0], rk[1]), {"text": mname, "display": mname, "meta": mmeta}))
                            seen_attrs.add(mname)

                    for name in dir(target_obj):
                        if name in seen_attrs:
                            continue
                        if name.startswith("_") and not typed.startswith("_"):
                            continue
                        rk = rank_match(name, typed)
                        if rk is None:
                            continue
                        try:
                            attr_val = getattr(target_obj, name)
                            if isinstance(attr_val, type):
                                meta = "class"
                            elif callable(attr_val):
                                meta = "fn()"
                            else:
                                meta = type(attr_val).__name__
                        except Exception:
                            meta = "property"
                        scored.append(((1, rk[0], rk[1]), {"text": name, "display": name, "meta": meta}))
                        seen_attrs.add(name)

                    scored.sort(key=lambda pair: pair[0])
                    items = [pair[1] for pair in scored[:500]]

                    if typed and hasattr(target_obj, typed):
                        try:
                            exact_attr = getattr(target_obj, typed, None)
                            if callable(exact_attr):
                                sig_str, _ = extract_callable_signature(exact_attr, f"{base_expr}.{typed}")
                                if sig_str:
                                    signature_hint = sig_str
                        except Exception:
                            pass

                    return {
                        "ok": True,
                        "from_ch": ch - len(typed),
                        "to_ch": ch,
                        "items": items,
                        "signature": signature_hint,
                    }

    # 3. เพิ่งพิมพ์ "(" หรือ "," ในวงเล็บฟังก์ชัน
    if call_kw_candidates and not inside_full_str and re.search(r"(?:\(|,)\s*$", prefix_line):
        return {
            "ok": True,
            "from_ch": ch,
            "to_ch": ch,
            "items": call_kw_candidates[:80],
            "signature": signature_hint,
        }

    # 4. พิมพ์ชื่อตัวแปร / keyword / helper
    if inside_full_str:
        return {"ok": True, "from_ch": ch, "to_ch": ch, "items": [], "signature": signature_hint}

    ident_match = re.search(r"([A-Za-z_\u0e00-\u0e7f][\w\u0e00-\u0e7f]*)$", prefix_line)
    typed = ident_match.group(1) if ident_match else ""
    if not typed:
        return {"ok": True, "from_ch": ch, "to_ch": ch, "items": [], "signature": signature_hint}

    scored = []
    seen_names = set()

    if call_kw_candidates:
        before_ident = prefix_line[: ch - len(typed)].rstrip()
        if before_ident.endswith(("(", ",")):
            for kw_item in call_kw_candidates:
                raw_param = kw_item["text"].rstrip("=")
                rk = rank_match(raw_param, typed)
                if rk is not None:
                    scored.append(((0, rk[0], rk[1]), kw_item))
                    seen_names.add(kw_item["text"])

    for v in list_user_variables(namespace):
        rk = rank_match(v["name"], typed)
        if rk is not None:
            scored.append((
                (1, rk[0], rk[1]),
                {"text": v["name"], "display": v["name"], "meta": f"{v['type']} ({v['detail']})"},
            ))
            seen_names.add(v["name"])

    helpers = [
        ("re", "module regex"),
        ("pl", "module polars"),
        ("pd", "module pandas"),
        ("np", "module numpy"),
        ("gpd", "module geopandas"),
        ("alt", "module altair"),
        ("scipy", "module scipy"),
        ("stats", "module scipy.stats"),
        ("sklearn", "module scikit-learn"),
        *PRELOADED_HINTS,
        ("read_csv_encoded", "fn(path, encoding='cp874')"),
        ("to_geodf", "fn(df, lat_col='LAT', lon_col='LONG')"),
        ("plot_chart", "fn(df, chart_type, x, y, color)"),
        ("plot_map", "fn(df, lat_col, lon_col, gdf_layers)"),
        ("epi_2x2", "fn(a, b, c, d, conf=0.95) -> OR, RR, Chi2, Fisher"),
        ("epi_prevalence", "fn(cases, total, conf=0.95) -> Wilson/Exact CI"),
        ("epi_diagnostic", "fn(tp, fp, fn, tn, conf=0.95) -> Se, Sp, PPV, NPV"),
        ("plot_epicurve", "fn(df, date_col, group_col, freq='W')"),
        ("display", "fn(*objs, max_rows=None) -> แสดงผลแบบ Jupyter"),
        ("HTML", "class HTML(html_str) -> แสดงผล HTML"),
        ("Markdown", "class Markdown(md_str) -> แสดงผล Markdown"),
        ("Image", "class Image(data, filename=) -> แสดงผลรูปภาพ PNG/JPEG"),
        ("SVG", "class SVG(data, filename=) -> แสดงผลภาพเวกเตอร์ SVG"),
        ("clear_output", "fn(wait=False) -> ล้างผลลัพธ์ก่อนหน้าใน Cell"),
    ]
    for helper_name, meta in helpers:
        if helper_name not in namespace or helper_name in seen_names:
            continue
        rk = rank_match(helper_name, typed)
        if rk is not None:
            scored.append(((1, rk[0], rk[1]), {"text": helper_name, "display": helper_name, "meta": meta}))
            seen_names.add(helper_name)

    for kw in keyword.kwlist:
        rk = rank_match(kw, typed)
        if rk is not None and kw not in seen_names:
            scored.append(((2, rk[0], rk[1]), {"text": kw, "display": kw, "meta": "keyword"}))
            seen_names.add(kw)

    for bname in dir(builtins):
        if bname.startswith("_") or bname in seen_names:
            continue
        rk = rank_match(bname, typed)
        if rk is not None:
            scored.append(((3, rk[0], rk[1]), {"text": bname, "display": bname, "meta": "builtin"}))
            seen_names.add(bname)

    scored.sort(key=lambda pair: pair[0])
    return {
        "ok": True,
        "from_ch": ch - len(typed),
        "to_ch": ch,
        "items": [pair[1] for pair in scored[:80]],
        "signature": signature_hint,
    }


# ======================== INTERACTIVE TABLE QUERY & PROFILING ========================

def _resolve_dataframe_for_grid(namespace: dict, var_name: str, lazy_preview_cap: int = 5000):
    obj = _DISPLAY_EXPORT_CACHE.get(var_name)
    if obj is None:
        obj = namespace.get(var_name)
    if obj is None and var_name == "__last_lazy__":
        obj = namespace.get("__last_lazy__")
    if obj is None and "__last_df__" in namespace:
        obj = namespace["__last_df__"]
    if obj is None:
        return None, None, f"ไม่พบข้อมูลตาราง '{var_name}' ในหน่วยความจำ (อาจถูกล้างหรือเป็นผลลัพธ์ที่เปิดจากไฟล์เดิม)"

    if isinstance(obj, pl.DataFrame):
        return obj, "Polars DataFrame", None
    if isinstance(obj, pl.Series):
        return obj.to_frame(), "Polars Series", None
    if isinstance(obj, pl.LazyFrame):
        try:
            collected = obj.head(lazy_preview_cap).collect()
            return collected, f"Polars LazyFrame (Preview สูงสุด {lazy_preview_cap:,} แถว)", None
        except Exception as exc:
            return None, None, f"ไม่สามารถ collect() LazyFrame ได้: {exc}"
    if _is_geo_df(obj):
        crs_info = f" ({obj.crs})" if obj.crs else ""
        tmp = obj.copy()
        geom_col = tmp.geometry.name
        tmp[geom_col] = tmp[geom_col].apply(
            lambda g: (str(g.wkt)[:72] + "..." if len(str(g.wkt)) > 72 else str(g.wkt)) if g is not None else None
        )
        return _pandas_to_pl(pd.DataFrame(tmp)), f"GeoDataFrame{crs_info}", None
    if _is_pandas_df(obj):
        return _pandas_to_pl(obj), "Pandas DataFrame", None
    if pd is not None and isinstance(obj, pd.Series):
        return _pandas_to_pl(obj.to_frame()), "Pandas Series", None
    return None, None, f"ตัวแปร '{var_name}' ไม่ใช่ตารางข้อมูล"


def query_dataframe_table(
    namespace: dict,
    var_name: str,
    offset: int = 0,
    limit: int = 100,
    sort_col: str = None,
    sort_desc: bool = False,
    search: str = None,
) -> dict:
    df, engine_label, err = _resolve_dataframe_for_grid(namespace, var_name)
    if err is not None:
        return {"ok": False, "error": err}

    try:
        total_rows, total_cols = df.shape
        lim = max(1, min(int(limit or 100), 500))
        off = max(0, int(offset or 0))
        work = df

        needle = (search or "").strip().lower()
        if needle and work.width > 0:
            exprs = []
            for col_name, dt in zip(work.columns, work.dtypes):
                if isinstance(dt, (pl.List, pl.Struct, pl.Array, pl.Binary, pl.Object)):
                    continue
                exprs.append(
                    pl.col(col_name)
                    .cast(pl.String, strict=False)
                    .str.to_lowercase()
                    .str.contains(needle, literal=True)
                    .fill_null(False)
                )
            if exprs:
                work = work.filter(pl.any_horizontal(exprs))

        filtered_rows = work.height

        if sort_col and sort_col in work.columns:
            try:
                work = work.sort(sort_col, descending=bool(sort_desc), nulls_last=True)
            except Exception as sort_exc:
                return {"ok": False, "error": f"ไม่สามารถเรียงลำดับคอลัมน์ '{sort_col}' ได้: {sort_exc}"}

        if off >= filtered_rows and filtered_rows > 0:
            off = max(0, ((filtered_rows - 1) // lim) * lim)

        page = work.slice(off, lim)
        rows = [[sanitize_scalar(cell) for cell in row] for row in page.rows()]

        return {
            "ok": True,
            "engine": engine_label,
            "total_rows": total_rows,
            "filtered_rows": filtered_rows,
            "total_cols": total_cols,
            "offset": off,
            "limit": lim,
            "columns": list(work.columns),
            "dtypes": [str(dt) for dt in work.dtypes],
            "rows": rows,
            "source_var": var_name,
        }
    except Exception as exc:
        return {"ok": False, "error": f"ค้นหา/เรียงข้อมูลตารางล้มเหลว: {exc}"}


def profile_dataframe(namespace: dict, var_name: str) -> dict:
    df, engine_label, err = _resolve_dataframe_for_grid(namespace, var_name)
    if err is not None:
        return {"ok": False, "error": err}

    try:
        n_rows, n_cols = df.shape
        profiles = []
        for col in df.columns:
            s = df[col]
            dt = s.dtype
            null_count = int(s.null_count())
            non_null = n_rows - null_count
            null_pct = round((null_count / n_rows) * 100.0, 2) if n_rows > 0 else 0.0

            try:
                n_unique = int(s.n_unique())
            except Exception:
                n_unique = None

            min_val = mean_val = median_val = max_val = None
            try:
                if dt.is_numeric():
                    mv = s.min()
                    xv = s.max()
                    av = s.mean()
                    md = s.median()
                    min_val = round(float(mv), 4) if isinstance(mv, float) else sanitize_scalar(mv)
                    max_val = round(float(xv), 4) if isinstance(xv, float) else sanitize_scalar(xv)
                    mean_val = round(float(av), 4) if av is not None else None
                    median_val = round(float(md), 4) if md is not None else None
                elif dt.is_temporal() or dt == pl.String:
                    min_val = sanitize_scalar(s.min())
                    max_val = sanitize_scalar(s.max())
            except Exception:
                pass

            sample_val = None
            try:
                non_null_head = s.drop_nulls().head(1)
                if non_null_head.len() > 0:
                    sv = sanitize_scalar(non_null_head[0])
                    sv_str = str(sv)
                    sample_val = sv_str if len(sv_str) <= 36 else sv_str[:33] + "..."
            except Exception:
                pass

            profiles.append({
                "column": col,
                "dtype": str(dt),
                "count": non_null,
                "null_count": null_count,
                "null_pct": null_pct,
                "n_unique": n_unique,
                "min": min_val,
                "mean": mean_val,
                "median": median_val,
                "max": max_val,
                "sample": sample_val,
            })

        return {
            "ok": True,
            "engine": engine_label,
            "shape": [n_rows, n_cols],
            "memory_human": human_bytes(estimate_object_bytes(df)),
            "profiles": profiles,
        }
    except Exception as exc:
        return {"ok": False, "error": f"สร้าง Profile ตารางล้มเหลว: {exc}"}


# ======================== EXCEL SHEETS & EXPORT ========================

def get_excel_sheets(path_str: str) -> dict:
    p = pathlib.Path(path_str)
    if not p.exists():
        return {"ok": False, "error": f"ไม่พบไฟล์: {path_str}", "sheets": []}
    try:
        import fastexcel

        reader = fastexcel.read_excel(str(p))
        return {"ok": True, "sheets": list(reader.sheet_names)}
    except Exception:
        try:
            import openpyxl

            wb = openpyxl.load_workbook(str(p), read_only=True)
            names = list(wb.sheetnames)
            wb.close()
            return {"ok": True, "sheets": names}
        except Exception as exc:
            return {"ok": False, "error": f"อ่านรายชื่อ Sheet ไม่สำเร็จ: {exc}", "sheets": []}


def export_dataframe_to_file(namespace: dict, var_name: str, fmt: str, out_path: str) -> dict:
    obj = namespace.get(var_name)
    if obj is None:
        obj = _DISPLAY_EXPORT_CACHE.get(var_name)
    if obj is None and "__last_df__" in namespace:
        obj = namespace["__last_df__"]

    if obj is None:
        return {"ok": False, "error": f"ไม่พบตัวแปร '{var_name}' ในหน่วยความจำ"}

    try:
        if isinstance(obj, pl.Series):
            df = obj.to_frame()
        elif isinstance(obj, pl.LazyFrame):
            df = obj.collect()
        elif isinstance(obj, pl.DataFrame):
            df = obj
        elif _is_geo_df(obj):
            tmp = obj.copy()
            geom_col = tmp.geometry.name
            tmp[geom_col] = tmp[geom_col].apply(lambda g: g.wkt if g is not None else None)
            df = _pandas_to_pl(pd.DataFrame(tmp))
        elif _is_pandas_df(obj):
            df = _pandas_to_pl(obj)
        else:
            return {"ok": False, "error": f"ตัวแปร '{var_name}' ไม่ใช่ตาราง DataFrame"}
        if fmt == "csv":
            try:
                df.write_csv(out_path, include_bom=True)
            except TypeError:
                with open(out_path, "wb") as fh:
                    fh.write(b"\xef\xbb\xbf")
                    df.write_csv(fh)
        elif fmt == "parquet":
            df.write_parquet(out_path)
        elif fmt == "xlsx":
            import openpyxl

            wb = openpyxl.Workbook(write_only=True)
            ws = wb.create_sheet(title="Data")
            ws.append(list(df.columns))
            for row in df.rows():
                ws.append([
                    val.replace(tzinfo=None)
                    if isinstance(val, datetime.datetime) and val.tzinfo is not None
                    else val.isoformat()
                    if isinstance(val, datetime.time) and hasattr(val, "isoformat")
                    else str(val)
                    if isinstance(val, (list, dict, datetime.timedelta))
                    else val
                    for val in row
                ])
            wb.save(out_path)
        else:
            return {"ok": False, "error": f"ไม่รองรับรูปแบบไฟล์ส่งออก: {fmt}"}

        return {"ok": True, "rows": df.height, "cols": df.width}
    except Exception as exc:
        return {"ok": False, "error": f"ส่งออกไฟล์ล้มเหลว: {exc}"}


def main() -> None:
    _start_interrupt_watcher()
    namespace = make_base_namespace()
    execution_count = 0

    send_json({
        "status": "ready",
        "python_version": sys.version.split()[0],
        "polars_version": pl.__version__,
    })

    for raw_line in proto_in:
        line = raw_line.strip()
        if not line:
            continue

        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            send_json({"ok": False, "error": f"Invalid JSON request: {exc}"})
            continue

        action = req.get("action", "run")

        try:
            if action == "run":
                execution_count += 1
                is_stream = bool(req.get("stream", False))
                res = execute_cell(
                    req.get("code", ""),
                    namespace,
                    execution_count,
                    cell_type=req.get("cell_type", "code"),
                    sql_var=req.get("sql_var", "sql_df"),
                    stream=is_stream,
                )
                if not is_stream:
                    send_json(res)
            elif action == "format":
                send_json(format_python_code(req.get("code", "")))
            elif action == "complete":
                send_json(
                    get_completions(
                        req.get("code", ""),
                        int(req.get("line", 0)),
                        int(req.get("ch", 0)),
                        namespace,
                        cell_type=req.get("cell_type", "code"),
                    )
                )
            elif action == "table_query":
                send_json(
                    query_dataframe_table(
                        namespace,
                        req.get("var_name", "__last_df__"),
                        offset=int(req.get("offset", 0)),
                        limit=int(req.get("limit", 100)),
                        sort_col=req.get("sort_col"),
                        sort_desc=bool(req.get("sort_desc", False)),
                        search=req.get("search"),
                    )
                )
            elif action == "profile_df":
                send_json(profile_dataframe(namespace, req.get("var_name", "__last_df__")))
            elif action == "variables":
                send_json({"ok": True, "variables": list_user_variables(namespace)})
            elif action == "inspect":
                vname = req.get("name", "")
                if vname not in namespace:
                    send_json({"ok": False, "error": f"ไม่พบตัวแปร '{vname}'"})
                else:
                    try:
                        res_obj = serialize_result(namespace[vname], namespace, vname)
                        send_json({
                            "ok": True,
                            "name": vname,
                            "result": res_obj,
                        })
                    except Exception as exc:
                        send_json({
                            "ok": False,
                            "error": f"ไม่สามารถดูข้อมูลตัวแปร '{vname}' ได้ ({type(exc).__name__}): {exc}",
                        })
            elif action == "delete_var":
                vname = req.get("name", "")
                if vname in namespace and vname not in PROTECTED_KEYS:
                    del namespace[vname]
                    gc.collect()
                send_json({"ok": True, "variables": list_user_variables(namespace)})
            elif action == "clear_vars":
                _DISPLAY_EXPORT_CACHE.clear()
                namespace.clear()
                namespace.update(make_base_namespace())
                gc.collect()
                send_json({"ok": True, "variables": list_user_variables(namespace)})
            elif action == "excel_sheets":
                send_json(get_excel_sheets(req.get("path", "")))
            elif action == "export":
                send_json(
                    export_dataframe_to_file(
                        namespace,
                        req.get("var_name", "__last_df__"),
                        req.get("format", "csv"),
                        req.get("out_path", ""),
                    )
                )
            else:
                send_json({"ok": False, "error": f"ไม่รู้จัก action: {action}"})
        except Exception as exc:
            send_json({
                "ok": False,
                "error": f"เกิดข้อผิดพลาดใน Worker ({action}): {type(exc).__name__}: {exc}",
            })


if __name__ == "__main__":
    main()
