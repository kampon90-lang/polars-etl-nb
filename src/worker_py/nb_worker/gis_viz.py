import json

from .display import MapView
from .state import (
    _is_geo_df,
    _is_pandas_df,
    _pl_to_pandas,
    _resolve_col_name,
    _to_float_safe,
    alt,
    gpd,
    pd,
    pl,
    sanitize_scalar,
)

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


