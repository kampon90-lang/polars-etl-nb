import ast
import base64
import contextlib
import io
import pathlib
import re
import sys
import time
import traceback
import types

from . import state
from .display import (
    HTML,
    Image,
    MapView,
    Markdown,
    SVG,
    _StreamingTextWriter,
    clear_output,
    display,
)
from .epi import epi_2x2, epi_diagnostic, epi_prevalence, plot_epicurve
from .gis_viz import plot_chart, plot_map, to_geodf
from .state import (
    PREVIEW_ROWS,
    _is_altair_chart,
    _is_geo_df,
    _is_pandas_df,
    _pandas_to_pl,
    alt,
    cleanup_interrupt_file,
    clip_stream_text,
    estimate_object_bytes,
    gpd,
    human_bytes,
    np,
    pd,
    pl,
    read_csv_encoded,
    register_display_export,
    sanitize_scalar,
    scipy,
    scipy_stats,
    send_json,
    sklearn,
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
            register_display_export(obj, sv)
        return serialize_dataframe(obj, sv, preview_limit=limit)

    if isinstance(obj, pl.Series):
        as_df = obj.to_frame()
        namespace["__last_df__"] = as_df
        sv = source_var or "__last_df__"
        if register_export and sv.startswith("__display_"):
            register_display_export(as_df, sv)
        return serialize_dataframe(as_df, sv, preview_limit=limit)

    if isinstance(obj, pl.LazyFrame):
        schema = obj.collect_schema()
        sv = source_var or "__last_lazy__"
        if register_export and sv.startswith("__display_"):
            register_display_export(obj, sv)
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
            register_display_export(obj, sv)
        return serialize_pandas_dataframe(obj, sv, preview_limit=limit)

    if pd is not None and isinstance(obj, pd.Series):
        as_df = obj.to_frame()
        namespace["__last_df__"] = as_df
        sv = source_var or "__last_df__"
        if register_export and sv.startswith("__display_"):
            register_display_export(as_df, sv)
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

    cleanup_interrupt_file()
    state.IS_EXECUTING = True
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
        state.IS_EXECUTING = False
        cleanup_interrupt_file()


def execute_cell(
    code: str,
    namespace: dict,
    execution_count: int,
    cell_type: str = "code",
    sql_var: str = "sql_df",
    stream: bool = False,
) -> dict:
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

    state.ACTIVE_DISPLAY_CTX = {
        "stdout_buf": stdout_buf,
        "stdout_writer": stdout_target if stream else None,
        "emit_fn": emit_fn,
        "outputs": display_outputs,
        "namespace": namespace,
        "execution_count": execution_count,
        "seq": 0,
    }

    cleanup_interrupt_file()
    state.IS_EXECUTING = True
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
        state.IS_EXECUTING = False
        cleanup_interrupt_file()
        state.ACTIVE_DISPLAY_CTX = None


