import ast
import builtins
import datetime
import inspect
import keyword
import re

from .execution import PRELOADED_HINTS, list_user_variables
from .state import (
    _is_altair_chart,
    _is_pandas_df,
    alt,
    gpd,
    np,
    pd,
    pl,
)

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


