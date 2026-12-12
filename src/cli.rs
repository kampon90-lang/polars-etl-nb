use serde_json::{Value, json};
use std::{
    fs,
    path::{Path, PathBuf},
};

use crate::{
    assets::{LEAFLET_CSS, LEAFLET_HEAT_JS, LEAFLET_JS, VEGA_EMBED_JS, VEGA_JS, VEGA_LITE_JS},
    runtime::prepare_embedded_runtime,
    worker::PythonWorker,
};

#[derive(Debug, PartialEq, Eq)]
pub(crate) enum CliCommand {
    Help,
    Version,
    Run(CliRunOptions),
    Serve,
}

#[derive(Debug, PartialEq, Eq)]
pub(crate) struct CliRunOptions {
    pub(crate) input: PathBuf,
    pub(crate) out_html: Option<PathBuf>,
    pub(crate) save_executed: Option<PathBuf>,
    pub(crate) show_code: bool,
    pub(crate) theme: String,
    pub(crate) continue_on_error: bool,
}

#[derive(Debug, Clone)]
struct ParsedCell {
    cell_type: String,
    sql_var: String,
    source: String,
    exec_count: Option<u64>,
    last_response: Option<Value>,
}

pub(crate) fn parse_cli_args(args: &[String]) -> Result<CliCommand, String> {
    let mut run_input: Option<PathBuf> = None;
    let mut out_html: Option<PathBuf> = None;
    let mut save_executed: Option<PathBuf> = None;
    let mut show_code = false;
    let mut theme = "light".to_string();
    let mut continue_on_error = false;

    let mut i = 1;
    while i < args.len() {
        match args[i].as_str() {
            "-h" | "--help" => return Ok(CliCommand::Help),
            "-V" | "--version" => return Ok(CliCommand::Version),
            "--run" => {
                i += 1;
                if i >= args.len() {
                    return Err("กรุณาระบุไฟล์หลัง --run เช่น --run pipeline.ipynb".to_string());
                }
                run_input = Some(PathBuf::from(&args[i]));
            }
            "--out" => {
                i += 1;
                if i >= args.len() {
                    return Err("กรุณาระบุไฟล์ปลายทางหลัง --out เช่น --out report.html".to_string());
                }
                out_html = Some(PathBuf::from(&args[i]));
            }
            "--save-executed" => {
                i += 1;
                if i >= args.len() {
                    return Err("กรุณาระบุไฟล์ปลายทางหลัง --save-executed".to_string());
                }
                save_executed = Some(PathBuf::from(&args[i]));
            }
            "--show-code" => show_code = true,
            "--continue-on-error" => continue_on_error = true,
            "--theme" => {
                i += 1;
                if i >= args.len() {
                    return Err("กรุณาระบุธีม (light หรือ dark) หลัง --theme".to_string());
                }
                let t = args[i].trim().to_ascii_lowercase();
                if t != "light" && t != "dark" {
                    return Err("--theme ต้องเป็น light หรือ dark".to_string());
                }
                theme = t;
            }
            _ => {}
        }
        i += 1;
    }

    if let Some(input) = run_input {
        Ok(CliCommand::Run(CliRunOptions {
            input,
            out_html,
            save_executed,
            show_code,
            theme,
            continue_on_error,
        }))
    } else {
        Ok(CliCommand::Serve)
    }
}

pub(crate) fn print_cli_help() {
    println!(
        "Polars ETL Notebook v{}\n\
\n\
วิธีใช้งาน:\n\
  polars-etl-notebook [ตัวเลือกเซิร์ฟเวอร์]\n\
  polars-etl-notebook --run <notebook.ipynb|script.py> [ตัวเลือก Headless]\n\
\n\
ตัวเลือกเซิร์ฟเวอร์:\n\
  -p, --port <PORT>          กำหนดพอร์ต localhost (ค่าเริ่มต้น 8765)\n\
      --no-browser           ไม่เปิดเบราว์เซอร์อัตโนมัติ\n\
\n\
ตัวเลือก Headless CLI Runner:\n\
      --run <FILE>           รันไฟล์ .ipynb หรือ .py แบบ Headless (ไม่เปิดเบราว์เซอร์)\n\
      --out <REPORT.html>    ส่งออกรายงาน Standalone HTML ออฟไลน์\n\
      --save-executed <FILE> บันทึกไฟล์ .ipynb พร้อมผลลัพธ์ (outputs) หลังรัน\n\
      --show-code            แสดงช่องโค้ด Python/SQL ในรายงาน HTML\n\
      --theme <light|dark>   ธีมรายงาน HTML (ค่าเริ่มต้น: light)\n\
      --continue-on-error    รัน Cell ถัดไปต่อแม้พบข้อผิดพลาด\n\
  -h, --help                 แสดงวิธีใช้งานนี้\n\
  -V, --version              แสดงเวอร์ชันโปรแกรม",
        env!("CARGO_PKG_VERSION")
    );
}

fn escape_html(s: &str) -> String {
    s.replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

fn split_nb_lines(s: &str) -> Vec<String> {
    if s.is_empty() {
        return Vec::new();
    }
    let parts: Vec<&str> = s.split('\n').collect();
    let len = parts.len();
    parts
        .into_iter()
        .enumerate()
        .map(|(idx, line)| {
            if idx + 1 < len {
                format!("{line}\n")
            } else {
                line.to_string()
            }
        })
        .collect()
}

fn parse_py_script_cells(text: &str) -> Vec<ParsedCell> {
    let mut cells = Vec::new();
    let mut cur_type: Option<String> = None;
    let mut buf: Vec<String> = Vec::new();

    for line in text.lines() {
        let trimmed = line.trim_start();
        if let Some(rest) = trimmed.strip_prefix('#') {
            let rest_trim = rest.trim_start();
            if let Some(header) = rest_trim.strip_prefix("%%") {
                if let Some(prev_type) = cur_type.take() {
                    let body = buf.join("\n").trim().to_string();
                    let source = if prev_type == "markdown" {
                        body.lines()
                            .map(|l| l.strip_prefix("# ").or_else(|| l.strip_prefix('#')).unwrap_or(l))
                            .collect::<Vec<_>>()
                            .join("\n")
                    } else {
                        body
                    };
                    cells.push(ParsedCell {
                        cell_type: prev_type,
                        sql_var: "sql_df".to_string(),
                        source,
                        exec_count: None,
                        last_response: None,
                    });
                    buf.clear();
                }
                let is_md = header.to_ascii_lowercase().contains("markdown");
                cur_type = Some(if is_md { "markdown" } else { "code" }.to_string());
                continue;
            }
        }
        buf.push(line.to_string());
    }

    if let Some(prev_type) = cur_type {
        let body = buf.join("\n").trim().to_string();
        let source = if prev_type == "markdown" {
            body.lines()
                .map(|l| l.strip_prefix("# ").or_else(|| l.strip_prefix('#')).unwrap_or(l))
                .collect::<Vec<_>>()
                .join("\n")
        } else {
            body
        };
        cells.push(ParsedCell {
            cell_type: prev_type,
            sql_var: "sql_df".to_string(),
            source,
            exec_count: None,
            last_response: None,
        });
    } else if !text.trim().is_empty() {
        cells.push(ParsedCell {
            cell_type: "code".to_string(),
            sql_var: "sql_df".to_string(),
            source: text.trim().to_string(),
            exec_count: None,
            last_response: None,
        });
    }

    cells
}

fn load_cells_from_file(path: &Path) -> Result<Vec<ParsedCell>, String> {
    let text = fs::read_to_string(path)
        .map_err(|e| format!("ไม่สามารถอ่านไฟล์ {} ได้: {e}", path.display()))?;
    let is_py = path
        .extension()
        .and_then(|e| e.to_str())
        .map(|e| e.eq_ignore_ascii_case("py"))
        .unwrap_or(false);

    if is_py {
        return Ok(parse_py_script_cells(&text));
    }

    let parsed: Value = serde_json::from_str(&text)
        .map_err(|e| format!("ไฟล์ {} ไม่ใช่ JSON / .ipynb ที่ถูกต้อง: {e}", path.display()))?;
    let raw_cells = parsed
        .get("cells")
        .and_then(|v| v.as_array())
        .ok_or_else(|| "ไม่พบโครงสร้าง cells[] ในไฟล์ .ipynb".to_string())?;

    let mut out = Vec::new();
    for item in raw_cells {
        let ctype = item
            .get("cell_type")
            .and_then(|v| v.as_str())
            .unwrap_or("code");
        if ctype != "code" && ctype != "markdown" {
            continue;
        }
        let source = match item.get("source") {
            Some(Value::Array(arr)) => arr
                .iter()
                .filter_map(|v| v.as_str())
                .collect::<Vec<_>>()
                .join(""),
            Some(Value::String(s)) => s.clone(),
            _ => String::new(),
        };
        let is_sql = ctype == "code"
            && item
                .get("metadata")
                .and_then(|m| m.get("polars_etl_type"))
                .and_then(|v| v.as_str())
                == Some("sql");
        let sql_var = item
            .get("metadata")
            .and_then(|m| m.get("sql_var"))
            .and_then(|v| v.as_str())
            .unwrap_or("sql_df")
            .to_string();

        out.push(ParsedCell {
            cell_type: if is_sql {
                "sql".to_string()
            } else {
                ctype.to_string()
            },
            sql_var,
            source,
            exec_count: None,
            last_response: None,
        });
    }
    Ok(out)
}

fn build_df_html_table(item: &Value) -> String {
    let cols = item
        .get("columns")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let dtypes = item
        .get("dtypes")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();
    let rows = item
        .get("rows")
        .and_then(|v| v.as_array())
        .cloned()
        .unwrap_or_default();

    let mut ths = String::new();
    for (i, c) in cols.iter().enumerate() {
        let cname = c.as_str().unwrap_or("");
        let dt = dtypes.get(i).and_then(|v| v.as_str()).unwrap_or("");
        ths.push_str(&format!(
            "<th><div>{}</div><small style=\"opacity:.7;font-family:monospace;\">{}</small></th>",
            escape_html(cname),
            escape_html(dt)
        ));
    }

    let mut trs = String::new();
    for r in &rows {
        let mut tds = String::new();
        if let Some(arr) = r.as_array() {
            for cell in arr {
                let cell_html = match cell {
                    Value::Null => "<em style=\"opacity:.55\">null</em>".to_string(),
                    Value::String(s) => escape_html(s),
                    other => escape_html(&other.to_string()),
                };
                tds.push_str(&format!("<td>{cell_html}</td>"));
            }
        }
        trs.push_str(&format!("<tr>{tds}</tr>"));
    }

    format!("<table><thead><tr>{ths}</tr></thead><tbody>{trs}</tbody></table>")
}

fn rich_item_to_nb_output(item: &Value, output_type: &str, exec_count: Option<u64>) -> Option<Value> {
    let kind = item.get("kind").and_then(|v| v.as_str())?;
    if kind == "none" {
        return None;
    }
    if kind == "stdout" {
        let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
        return Some(json!({
            "output_type": "stream",
            "name": "stdout",
            "text": split_nb_lines(text)
        }));
    }

    let mut data = serde_json::Map::new();
    match kind {
        "dataframe" => {
            data.insert(
                "application/vnd.polars-etl.dataframe+json".to_string(),
                item.clone(),
            );
            data.insert(
                "text/html".to_string(),
                json!(split_nb_lines(&build_df_html_table(item))),
            );
            data.insert("text/plain".to_string(), json!(["<DataFrame>"]));
        }
        "lazyframe" => {
            data.insert(
                "application/vnd.polars-etl.lazyframe+json".to_string(),
                item.clone(),
            );
            data.insert("text/plain".to_string(), json!(["<LazyFrame>"]));
        }
        "vegalite" => {
            data.insert(
                "application/vnd.vegalite.v5+json".to_string(),
                item.get("spec").cloned().unwrap_or(json!({})),
            );
            data.insert("text/plain".to_string(), json!(["<Vega-Lite Chart>"]));
        }
        "map" => {
            data.insert(
                "application/vnd.polars-etl.map+json".to_string(),
                item.clone(),
            );
            data.insert("text/plain".to_string(), json!(["<MapView>"]));
        }
        "image" => {
            let mime = item
                .get("mime")
                .and_then(|v| v.as_str())
                .unwrap_or("image/png");
            data.insert(
                mime.to_string(),
                json!(item.get("data").and_then(|v| v.as_str()).unwrap_or("")),
            );
            data.insert("text/plain".to_string(), json!([format!("<Image {mime}>")]));
        }
        "svg" => {
            let svg = item.get("svg").and_then(|v| v.as_str()).unwrap_or("");
            data.insert("image/svg+xml".to_string(), json!(split_nb_lines(svg)));
            data.insert("text/plain".to_string(), json!(["<SVG>"]));
        }
        "markdown" => {
            let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
            data.insert("text/markdown".to_string(), json!(split_nb_lines(text)));
            data.insert("text/plain".to_string(), json!(split_nb_lines(text)));
        }
        "html" => {
            let html = item.get("html").and_then(|v| v.as_str()).unwrap_or("");
            data.insert("text/html".to_string(), json!(split_nb_lines(html)));
            data.insert("text/plain".to_string(), json!(["<HTML>"]));
        }
        "text" => {
            let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
            data.insert("text/plain".to_string(), json!(split_nb_lines(text)));
        }
        _ => return None,
    }

    let mut out = serde_json::Map::new();
    out.insert("output_type".to_string(), json!(output_type));
    out.insert("data".to_string(), Value::Object(data));
    out.insert("metadata".to_string(), json!({}));
    if output_type == "execute_result" {
        out.insert("execution_count".to_string(), json!(exec_count));
    }
    Some(Value::Object(out))
}

fn build_executed_ipynb(cells: &[ParsedCell]) -> String {
    let nb_cells: Vec<Value> = cells
        .iter()
        .enumerate()
        .map(|(idx, c)| {
            if c.cell_type == "markdown" {
                json!({
                    "id": format!("cell_{idx}"),
                    "cell_type": "markdown",
                    "metadata": {},
                    "source": split_nb_lines(&c.source)
                })
            } else {
                let mut outputs = Vec::new();
                if let Some(ref resp) = c.last_response {
                    if let Some(disps) = resp.get("displays").and_then(|v| v.as_array()) {
                        for d in disps {
                            if let Some(o) = rich_item_to_nb_output(d, "display_data", c.exec_count) {
                                outputs.push(o);
                            }
                        }
                    }
                    if let Some(out) = resp.get("stdout").and_then(|v| v.as_str()) {
                        if !out.is_empty() {
                            outputs.push(json!({
                                "output_type": "stream",
                                "name": "stdout",
                                "text": split_nb_lines(out)
                            }));
                        }
                    }
                    if let Some(err) = resp.get("stderr").and_then(|v| v.as_str()) {
                        if !err.is_empty() {
                            outputs.push(json!({
                                "output_type": "stream",
                                "name": "stderr",
                                "text": split_nb_lines(err)
                            }));
                        }
                    }
                    if let Some(err_tb) = resp.get("error").and_then(|v| v.as_str()) {
                        if !err_tb.is_empty() {
                            outputs.push(json!({
                                "output_type": "error",
                                "ename": "Error",
                                "evalue": err_tb.lines().last().unwrap_or("Error"),
                                "traceback": split_nb_lines(err_tb)
                            }));
                        }
                    }
                    if let Some(res) = resp.get("result") {
                        if let Some(o) = rich_item_to_nb_output(res, "execute_result", c.exec_count) {
                            outputs.push(o);
                        }
                    }
                }
                let meta = if c.cell_type == "sql" {
                    json!({ "polars_etl_type": "sql", "sql_var": c.sql_var })
                } else {
                    json!({})
                };
                json!({
                    "id": format!("cell_{idx}"),
                    "cell_type": "code",
                    "execution_count": c.exec_count,
                    "metadata": meta,
                    "outputs": outputs,
                    "source": split_nb_lines(&c.source)
                })
            }
        })
        .collect();

    let nb = json!({
        "nbformat": 4,
        "nbformat_minor": 5,
        "metadata": {
            "kernelspec": { "display_name": "Python 3 (Polars ETL)", "language": "python", "name": "python3" },
            "language_info": { "name": "python", "version": "3.12" }
        },
        "cells": nb_cells
    });
    serde_json::to_string_pretty(&nb).unwrap_or_else(|_| "{}".to_string())
}

fn safe_script_embed(s: &str) -> String {
    s.replace("</script", "<\\/script")
        .replace("</SCRIPT", "<\\/SCRIPT")
}

fn render_cli_report_html(title: &str, cells: &[ParsedCell], opts: &CliRunOptions) -> String {
    let mut chart_jobs: Vec<Value> = Vec::new();
    let mut map_jobs: Vec<Value> = Vec::new();
    let mut sections: Vec<String> = Vec::new();

    let mut push_item = |item: &Value, parts: &mut Vec<String>| {
        let Some(kind) = item.get("kind").and_then(|v| v.as_str()) else {
            return;
        };
        match kind {
            "stdout" | "text" => {
                let txt = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
                if !txt.is_empty() {
                    parts.push(format!("<pre class=\"rpt-pre\">{}</pre>", escape_html(txt)));
                }
            }
            "dataframe" => {
                let shape = item.get("shape").and_then(|v| v.as_array());
                let rows_n = shape.and_then(|s| s.first()).and_then(|v| v.as_u64()).unwrap_or(0);
                let cols_n = shape.and_then(|s| s.get(1)).and_then(|v| v.as_u64()).unwrap_or(0);
                let engine = item.get("engine").and_then(|v| v.as_str()).unwrap_or("DataFrame");
                parts.push(format!(
                    "<div class=\"rpt-block\"><div class=\"rpt-caption\">{} — {} แถว × {} คอลัมน์</div><div class=\"rpt-table-wrap\">{}</div></div>",
                    escape_html(engine),
                    rows_n,
                    cols_n,
                    build_df_html_table(item)
                ));
            }
            "vegalite" => {
                let cid = format!("rpt_chart_{}", chart_jobs.len());
                chart_jobs.push(json!({ "id": cid, "spec": item.get("spec").cloned().unwrap_or(json!({})) }));
                parts.push(format!("<div class=\"rpt-block\"><div id=\"{cid}\" class=\"rpt-chart-host\"></div></div>"));
            }
            "map" => {
                let mid = format!("rpt_map_{}", map_jobs.len());
                let mtitle = item.get("title").and_then(|v| v.as_str()).unwrap_or("แผนที่พิกัดภูมิศาสตร์");
                map_jobs.push(json!({ "id": mid, "data": item }));
                parts.push(format!(
                    "<div class=\"rpt-block\"><div class=\"rpt-caption\">🗺 {}</div><div id=\"{mid}\" class=\"rpt-map-host\"></div></div>",
                    escape_html(mtitle)
                ));
            }
            "image" => {
                let mime = item.get("mime").and_then(|v| v.as_str()).unwrap_or("image/png");
                let b64 = item.get("data").and_then(|v| v.as_str()).unwrap_or("");
                parts.push(format!("<div class=\"rpt-block rpt-img-wrap\"><img src=\"data:{mime};base64,{b64}\" alt=\"Figure\" /></div>"));
            }
            "svg" => {
                let svg = item.get("svg").and_then(|v| v.as_str()).unwrap_or("");
                let b64 = base64_encode(svg.as_bytes());
                parts.push(format!("<div class=\"rpt-block rpt-img-wrap\"><img src=\"data:image/svg+xml;base64,{b64}\" alt=\"SVG\" /></div>"));
            }
            "markdown" => {
                let text = item.get("text").and_then(|v| v.as_str()).unwrap_or("");
                parts.push(format!("<div class=\"rpt-md\"><pre class=\"rpt-pre\">{}</pre></div>", escape_html(text)));
            }
            "html" => {
                let raw = item.get("html").and_then(|v| v.as_str()).unwrap_or("");
                parts.push(format!(
                    "<iframe class=\"rpt-html-frame\" sandbox=\"\" srcdoc=\"{}\"></iframe>",
                    escape_html(raw)
                ));
            }
            _ => {}
        }
    };

    for (idx, c) in cells.iter().enumerate() {
        if c.cell_type == "markdown" {
            if !c.source.trim().is_empty() {
                let mut md_html = String::new();
                for line in c.source.lines() {
                    let tr = line.trim();
                    if let Some(h) = tr.strip_prefix("### ") {
                        md_html.push_str(&format!("<h3>{}</h3>", escape_html(h)));
                    } else if let Some(h) = tr.strip_prefix("## ") {
                        md_html.push_str(&format!("<h2>{}</h2>", escape_html(h)));
                    } else if let Some(h) = tr.strip_prefix("# ") {
                        md_html.push_str(&format!("<h1>{}</h1>", escape_html(h)));
                    } else if !tr.is_empty() {
                        md_html.push_str(&format!("<p>{}</p>", escape_html(tr)));
                    }
                }
                sections.push(format!("<section class=\"rpt-section rpt-md\">{md_html}</section>"));
            }
            continue;
        }

        let mut parts = Vec::new();
        if opts.show_code && !c.source.trim().is_empty() {
            let lbl = if c.cell_type == "sql" {
                format!("SQL → {}", c.sql_var)
            } else {
                format!("Python [{}]", c.exec_count.unwrap_or((idx + 1) as u64))
            };
            parts.push(format!(
                "<div class=\"rpt-code-box\"><div class=\"rpt-code-label\">{}</div><pre class=\"rpt-code\"><code>{}</code></pre></div>",
                escape_html(&lbl),
                escape_html(&c.source)
            ));
        }

        if let Some(ref resp) = c.last_response {
            if let Some(disps) = resp.get("displays").and_then(|v| v.as_array()) {
                for d in disps {
                    push_item(d, &mut parts);
                }
            }
            if let Some(out) = resp.get("stdout").and_then(|v| v.as_str()) {
                if !out.is_empty() {
                    parts.push(format!("<pre class=\"rpt-pre\">{}</pre>", escape_html(out)));
                }
            }
            if let Some(err) = resp.get("error").and_then(|v| v.as_str()) {
                if !err.is_empty() {
                    parts.push(format!("<pre class=\"rpt-pre rpt-err\">{}</pre>", escape_html(err)));
                }
            }
            if let Some(res) = resp.get("result") {
                push_item(res, &mut parts);
            }
        }

        if !parts.is_empty() {
            sections.push(format!("<section class=\"rpt-section\">{}</section>", parts.join("\n")));
        }
    }

    let is_dark = opts.theme == "dark";
    let (bg, fg, muted, card_bg, border, th_bg) = if is_dark {
        ("#141517", "#e2e4e9", "#9398a3", "#1c1d21", "#32363f", "#23252a")
    } else {
        ("#ffffff", "#1f2937", "#64748b", "#f8fafc", "#cbd5e1", "#e2e8f0")
    };

    let mut head_vendor = String::new();
    let mut body_vendor = String::new();
    if !chart_jobs.is_empty() {
        body_vendor.push_str(&format!(
            "<script>{}</script>\n<script>{}</script>\n<script>{}</script>\n",
            safe_script_embed(VEGA_JS),
            safe_script_embed(VEGA_LITE_JS),
            safe_script_embed(VEGA_EMBED_JS)
        ));
    }
    if !map_jobs.is_empty() {
        head_vendor.push_str(&format!("<style>{LEAFLET_CSS}</style>"));
        body_vendor.push_str(&format!(
            "<script>{}</script>\n<script>{}</script>\n",
            safe_script_embed(LEAFLET_JS),
            safe_script_embed(LEAFLET_HEAT_JS)
        ));
    }

    let charts_json = safe_script_embed(&serde_json::to_string(&chart_jobs).unwrap_or_else(|_| "[]".to_string()));
    let maps_json = safe_script_embed(&serde_json::to_string(&map_jobs).unwrap_or_else(|_| "[]".to_string()));

    format!(
        r##"<!DOCTYPE html>
<html lang="th">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{title_esc}</title>
  {head_vendor}
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: {bg}; color: {fg}; font-family: "Sarabun", "Noto Sans Thai", -apple-system, sans-serif; line-height: 1.65; }}
    .rpt-container {{ max-width: 1080px; margin: 0 auto; padding: 30px 24px 60px; }}
    .rpt-header {{ border-bottom: 2px solid {border}; padding-bottom: 12px; margin-bottom: 22px; }}
    .rpt-header h1 {{ margin: 0; font-size: 1.65rem; }}
    .rpt-meta {{ font-size: 0.84rem; color: {muted}; margin-top: 4px; }}
    .rpt-section {{ margin-bottom: 20px; }}
    .rpt-code-box {{ margin-bottom: 10px; border: 1px solid {border}; border-radius: 7px; overflow: hidden; }}
    .rpt-code-label {{ font-family: monospace; font-size: 0.78rem; padding: 4px 10px; background: {th_bg}; color: {muted}; border-bottom: 1px solid {border}; }}
    .rpt-code, .rpt-pre {{ margin: 0; padding: 10px 12px; background: {card_bg}; font-family: "JetBrains Mono", Consolas, monospace; font-size: 0.83rem; white-space: pre-wrap; word-break: break-word; overflow-x: auto; }}
    .rpt-pre {{ border: 1px solid {border}; border-radius: 6px; margin: 6px 0; }}
    .rpt-err {{ border-color: #dc2626; color: #dc2626; }}
    .rpt-block {{ margin: 10px 0; }}
    .rpt-caption {{ font-size: 0.84rem; font-weight: 600; color: {muted}; margin-bottom: 6px; }}
    .rpt-table-wrap {{ overflow-x: auto; border: 1px solid {border}; border-radius: 6px; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.85rem; }}
    th, td {{ border: 1px solid {border}; padding: 6px 10px; text-align: left; }}
    th {{ background: {th_bg}; }}
    .rpt-img-wrap {{ text-align: center; }}
    .rpt-img-wrap img {{ max-width: 100%; height: auto; border-radius: 6px; border: 1px solid {border}; }}
    .rpt-html-frame {{ width: 100%; min-height: 160px; border: 1px solid {border}; border-radius: 6px; background: #fff; }}
    .rpt-map-host {{ width: 100%; height: 440px; border-radius: 7px; border: 1px solid {border}; background: #0f131a; }}
  </style>
</head>
<body>
  <div class="rpt-container">
    <header class="rpt-header">
      <h1>{title_esc}</h1>
      <div class="rpt-meta">สร้างโดย Polars ETL Notebook Headless CLI</div>
    </header>
    {sections_html}
  </div>
  {body_vendor}
  <script>
    const CHART_JOBS = {charts_json};
    const MAP_JOBS = {maps_json};
    if (typeof window.vegaEmbed === "function") {{
      CHART_JOBS.forEach((job) => {{
        const el = document.getElementById(job.id);
        if (el) window.vegaEmbed(el, job.spec || {{}}, {{ actions: {{ export: true, source: false, compiled: false, editor: false }}, renderer: "canvas" }}).catch(() => {{}});
      }});
    }}
    if (typeof window.L !== "undefined") {{
      MAP_JOBS.forEach((job) => {{
        const el = document.getElementById(job.id);
        if (!el) return;
        const mapData = job.data || {{}};
        const map = L.map(el, {{ preferCanvas: true }});
        L.tileLayer("https://{{s}}.tile.openstreetmap.org/{{z}}/{{x}}/{{y}}.png", {{ maxZoom: 19 }}).addTo(map);
        const bounds = L.latLngBounds([]);
        (mapData.geojson_layers || []).forEach((layer) => {{
          const gl = L.geoJSON(layer.geojson, {{ style: () => ({{ color: layer.color || "#38bdf8", fillOpacity: layer.fill_opacity ?? 0.18, weight: layer.weight ?? 2 }}) }}).addTo(map);
          try {{ const gb = gl.getBounds(); if (gb.isValid()) bounds.extend(gb); }} catch (_) {{}}
        }});
        (mapData.points || []).forEach((p) => {{
          L.circleMarker([p.lat, p.lon], {{ radius: 6, color: "#0b1220", weight: 1, fillColor: "#38bdf8", fillOpacity: 0.85 }}).addTo(map);
          bounds.extend([p.lat, p.lon]);
        }});
        if (bounds.isValid()) map.fitBounds(bounds, {{ padding: [24, 24], maxZoom: 15 }});
        else map.setView([13.75, 100.5], 6);
      }});
    }}
  </script>
</body>
</html>"##,
        title_esc = escape_html(title),
        sections_html = sections.join("\n"),
    )
}

fn base64_encode(input: &[u8]) -> String {
    const TABLE: &[u8; 64] = b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/";
    let mut out = String::with_capacity(input.len().div_ceil(3) * 4);
    for chunk in input.chunks(3) {
        let b0 = chunk[0] as u32;
        let b1 = *chunk.get(1).unwrap_or(&0) as u32;
        let b2 = *chunk.get(2).unwrap_or(&0) as u32;
        let triple = (b0 << 16) | (b1 << 8) | b2;
        out.push(TABLE[((triple >> 18) & 0x3f) as usize] as char);
        out.push(TABLE[((triple >> 12) & 0x3f) as usize] as char);
        out.push(if chunk.len() > 1 {
            TABLE[((triple >> 6) & 0x3f) as usize] as char
        } else {
            '='
        });
        out.push(if chunk.len() > 2 {
            TABLE[(triple & 0x3f) as usize] as char
        } else {
            '='
        });
    }
    out
}

pub(crate) async fn run_headless_cli(opts: CliRunOptions) -> i32 {
    let mut cells = match load_cells_from_file(&opts.input) {
        Ok(c) => c,
        Err(err) => {
            eprintln!("[CLI Error] {err}");
            return 1;
        }
    };

    let (runtime_dir, python_bin, worker_script) = match prepare_embedded_runtime() {
        Ok(paths) => paths,
        Err(err) => {
            eprintln!("[CLI Error] เตรียม Runtime ไม่สำเร็จ: {err}");
            return 1;
        }
    };

    let mut worker = match PythonWorker::spawn(&python_bin, &worker_script, &runtime_dir).await {
        Ok(w) => w,
        Err(err) => {
            eprintln!("[CLI Error] เริ่ม Python Kernel ไม่สำเร็จ: {err}");
            return 1;
        }
    };

    println!(
        "=== Headless Runner: {} ({} cells, Polars v{}) ===",
        opts.input.display(),
        cells.len(),
        worker.polars_version
    );

    let mut failed = false;
    let total = cells.len();
    for (idx, cell) in cells.iter_mut().enumerate() {
        if cell.cell_type == "markdown" || cell.source.trim().is_empty() {
            continue;
        }
        print!("[{}/{}] Running {} cell... ", idx + 1, total, cell.cell_type);
        let payload = json!({
            "action": "run",
            "code": cell.source,
            "cell_type": cell.cell_type,
            "sql_var": cell.sql_var,
            "stream": false
        });
        match worker.request(&payload).await {
            Ok(resp) => {
                let ok = resp.get("ok").and_then(|v| v.as_bool()).unwrap_or(false);
                let ms = resp.get("elapsed_ms").and_then(|v| v.as_f64()).unwrap_or(0.0);
                cell.exec_count = resp.get("execution_count").and_then(|v| v.as_u64());
                cell.last_response = Some(resp.clone());
                if ok {
                    println!("OK ({ms:.1} ms)");
                } else {
                    println!("FAILED ({ms:.1} ms)");
                    if let Some(err) = resp.get("error").and_then(|v| v.as_str()) {
                        eprintln!("{err}");
                    }
                    failed = true;
                    if !opts.continue_on_error {
                        break;
                    }
                }
            }
            Err(err) => {
                println!("WORKER ERROR");
                eprintln!("{err}");
                failed = true;
                break;
            }
        }
    }

    worker.shutdown().await;

    if let Some(ref nb_out) = opts.save_executed {
        let nb_str = build_executed_ipynb(&cells);
        if let Err(e) = fs::write(nb_out, nb_str.as_bytes()) {
            eprintln!("[CLI Error] บันทึก {} ไม่สำเร็จ: {e}", nb_out.display());
            return 1;
        }
        println!("บันทึก Executed Notebook: {}", nb_out.display());
    }

    if let Some(ref html_out) = opts.out_html {
        let title = opts
            .input
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("Polars ETL Report");
        let html = render_cli_report_html(title, &cells, &opts);
        if let Err(e) = fs::write(html_out, html.as_bytes()) {
            eprintln!("[CLI Error] บันทึกรายงาน {} ไม่สำเร็จ: {e}", html_out.display());
            return 1;
        }
        println!("ส่งออกรายงาน HTML สำเร็จ: {}", html_out.display());
    }

    if failed { 1 } else { 0 }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_cli_args_run_mode() {
        let args: Vec<String> = vec![
            "polars-etl-notebook",
            "--run",
            "etl.ipynb",
            "--out",
            "report.html",
            "--show-code",
            "--theme",
            "dark",
        ]
        .into_iter()
        .map(String::from)
        .collect();
        let cmd = parse_cli_args(&args).unwrap();
        assert_eq!(
            cmd,
            CliCommand::Run(CliRunOptions {
                input: PathBuf::from("etl.ipynb"),
                out_html: Some(PathBuf::from("report.html")),
                save_executed: None,
                show_code: true,
                theme: "dark".to_string(),
                continue_on_error: false,
            })
        );
    }

    #[test]
    fn parse_py_script_cells_splits_markdown_and_code() {
        let script = "# %% [markdown]\n# # Title\n# Body\n\n# %% [Cell 2]\nx = 1 + 2\nx\n";
        let cells = parse_py_script_cells(script);
        assert_eq!(cells.len(), 2);
        assert_eq!(cells[0].cell_type, "markdown");
        assert_eq!(cells[0].source, "# Title\nBody");
        assert_eq!(cells[1].cell_type, "code");
        assert_eq!(cells[1].source, "x = 1 + 2\nx");
    }

    #[test]
    fn base64_encode_matches_standard() {
        assert_eq!(base64_encode(b"hello"), "aGVsbG8=");
        assert_eq!(base64_encode(b""), "");
    }
}
