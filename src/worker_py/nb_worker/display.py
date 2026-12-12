import base64
import importlib.util
import io
import pathlib
import sys
import time
import types

from . import state
from .state import (
    MAX_STREAM_CHARS,
    _is_pandas_df,
    clip_stream_text,
    pd,
    pl,
    register_display_export,
)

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


def clear_output(wait: bool = False) -> None:
    """ล้างผลลัพธ์ที่สั่ง display() หรือ print() ก่อนหน้าใน Cell ปัจจุบัน"""
    ctx = state.ACTIVE_DISPLAY_CTX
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
    ctx = state.ACTIVE_DISPLAY_CTX
    if ctx is None:
        for obj in objs:
            print(repr(obj))
        return

    from .execution import PROTECTED_KEYS, serialize_result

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



