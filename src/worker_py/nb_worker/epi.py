import math

from .state import (
    _is_pandas_df,
    _pl_to_pandas,
    _resolve_col_name,
    alt,
    pd,
    pl,
    scipy_stats,
)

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


