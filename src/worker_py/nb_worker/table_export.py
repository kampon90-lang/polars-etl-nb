import datetime
import pathlib

from . import state
from .state import (
    _is_geo_df,
    _is_pandas_df,
    _pandas_to_pl,
    estimate_object_bytes,
    human_bytes,
    pd,
    pl,
    sanitize_scalar,
)

# ======================== INTERACTIVE TABLE QUERY & PROFILING ========================

def _resolve_dataframe_for_grid(namespace: dict, var_name: str, lazy_preview_cap: int = 5000):
    obj = state.DISPLAY_EXPORT_CACHE.get(var_name)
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
        obj = state.DISPLAY_EXPORT_CACHE.get(var_name)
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


