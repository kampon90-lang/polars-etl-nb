import ast
import contextlib
import datetime
import decimal
import io
import json
import math
import os
import sys
import time
import traceback

# แยกช่องทางส่ง JSON-lines ออกจาก stdout ปกติในระดับ File Descriptor
_in_fd = sys.stdin.fileno()
_out_fd = sys.stdout.fileno()
_err_fd = sys.stderr.fileno()
_proto_out_fd = os.dup(_out_fd)
os.dup2(_err_fd, _out_fd)

proto_in = sys.stdin
if hasattr(proto_in, "reconfigure"):
    proto_in.reconfigure(encoding="utf-8", errors="replace")
proto_out = os.fdopen(_proto_out_fd, "w", encoding="utf-8", buffering=1)

# ป้องกันกรณีโค้ดผู้ใช้เผลอเรียก input() แล้วทำให้ Worker ค้างรอ stdin
sys.stdin = io.StringIO("")

import polars as pl

PROTO_PREFIX = "__NB_JSON__:"
PREVIEW_ROWS = 100


def send_json(payload: dict) -> None:
    line = json.dumps(payload, ensure_ascii=False, allow_nan=False)
    proto_out.write(f"{PROTO_PREFIX}{line}\n")
    proto_out.flush()


def sanitize_scalar(val):
    if val is None or isinstance(val, (bool, int, str)):
        return val
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return str(val)
        return val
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
    if isinstance(val, (list, tuple)):
        return [sanitize_scalar(x) for x in val]
    if isinstance(val, dict):
        return {str(k): sanitize_scalar(v) for k, v in val.items()}
    return str(val)


def serialize_dataframe(df: pl.DataFrame) -> dict:
    total_rows, total_cols = df.shape
    preview = df.head(PREVIEW_ROWS)
    rows = [
        [sanitize_scalar(cell) for cell in row]
        for row in preview.rows()
    ]
    return {
        "kind": "dataframe",
        "shape": [total_rows, total_cols],
        "columns": list(df.columns),
        "dtypes": [str(dt) for dt in df.dtypes],
        "rows": rows,
        "truncated": total_rows > PREVIEW_ROWS,
        "preview_limit": PREVIEW_ROWS,
    }


def serialize_result(obj) -> dict:
    if obj is None:
        return {"kind": "none"}

    if isinstance(obj, pl.DataFrame):
        return serialize_dataframe(obj)

    if isinstance(obj, pl.Series):
        return serialize_dataframe(obj.to_frame())

    if isinstance(obj, pl.LazyFrame):
        schema = obj.collect_schema()
        return {
            "kind": "lazyframe",
            "columns": list(schema.names()),
            "dtypes": [str(dt) for dt in schema.dtypes()],
            "warning": (
                "ผลลัพธ์เป็น pl.LazyFrame ซึ่งยังไม่ได้ประมวลผลจริง "
                "กรุณาต่อท้ายด้วย .collect() (หรือ .head(100).collect()) เพื่อแสดงตารางข้อมูล"
            ),
        }

    return {
        "kind": "text",
        "text": repr(obj),
    }


def execute_cell(code: str, namespace: dict, execution_count: int) -> dict:
    stdout_buf = io.StringIO()
    stderr_buf = io.StringIO()
    started = time.perf_counter()

    try:
        with contextlib.redirect_stdout(stdout_buf), contextlib.redirect_stderr(stderr_buf):
            tree = ast.parse(code, filename=f"<cell-{execution_count}>", mode="exec")
            last_expr = None

            if tree.body and isinstance(tree.body[-1], ast.Expr):
                expr_node = tree.body.pop()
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

            serialized = serialize_result(result_obj)

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return {
            "ok": True,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": stdout_buf.getvalue(),
            "stderr": stderr_buf.getvalue(),
            "error": None,
            "result": serialized,
        }
    except BaseException:
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        tb_lines = traceback.format_exception(*sys.exc_info())
        # ตัด frame ชั้นของ worker.py ออกเพื่อให้ Traceback อ่านง่ายเหมือน Jupyter
        cleaned_tb = "".join([tb_lines[0]] + tb_lines[2:]) if len(tb_lines) > 2 else "".join(tb_lines)
        return {
            "ok": False,
            "execution_count": execution_count,
            "elapsed_ms": elapsed_ms,
            "stdout": stdout_buf.getvalue(),
            "stderr": stderr_buf.getvalue(),
            "error": cleaned_tb,
            "result": {"kind": "none"},
        }


def main() -> None:
    namespace = {
        "__name__": "__main__",
        "pl": pl,
    }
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
            send_json({
                "ok": False,
                "execution_count": execution_count,
                "elapsed_ms": 0.0,
                "stdout": "",
                "stderr": "",
                "error": f"Invalid JSON request: {exc}",
                "result": {"kind": "none"},
            })
            continue

        code = req.get("code", "")
        execution_count += 1
        resp = execute_cell(code, namespace, execution_count)
        send_json(resp)


if __name__ == "__main__":
    main()
