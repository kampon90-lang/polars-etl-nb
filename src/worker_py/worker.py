import gc
import io
import json
import os
import pathlib
import sys

# Ensure isolated Python (-I) can import sibling package nb_worker/
_SCRIPT_DIR = str(pathlib.Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

# Redirect standard stdout -> stderr so user print()/C libs never corrupt protocol JSON
_out_fd = sys.stdout.fileno()
_err_fd = sys.stderr.fileno()
_proto_out_fd = os.dup(_out_fd)
os.dup2(_err_fd, _out_fd)

proto_in = sys.stdin
if hasattr(proto_in, "reconfigure"):
    proto_in.reconfigure(encoding="utf-8", errors="replace")
proto_out = os.fdopen(_proto_out_fd, "w", encoding="utf-8", buffering=1)
sys.stdin = io.StringIO("")

from nb_worker import state
from nb_worker.autocomplete import get_completions
from nb_worker.display import _install_ipython_display_shim
from nb_worker.execution import (
    PROTECTED_KEYS,
    execute_cell,
    list_user_variables,
    make_base_namespace,
    serialize_result,
)
from nb_worker.formatter import format_python_code
from nb_worker.state import pl, send_json, start_interrupt_watcher
from nb_worker.table_export import (
    export_dataframe_to_file,
    get_excel_sheets,
    preview_data_file,
    profile_dataframe,
    query_dataframe_table,
)

state.configure_proto_out(proto_out)
_install_ipython_display_shim()


def main() -> None:
    start_interrupt_watcher()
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
                    deleted_obj = namespace.pop(vname, None)
                    state.evict_display_exports_for_var(vname, deleted_obj)
                    for ref_key in ("__last_df__", "__last_lazy__", "_"):
                        if namespace.get(ref_key) is deleted_obj:
                            namespace.pop(ref_key, None)
                    del deleted_obj
                    gc.collect()
                send_json({"ok": True, "variables": list_user_variables(namespace)})
            elif action == "clear_vars":
                state.clear_display_exports()
                namespace.clear()
                namespace.update(make_base_namespace())
                gc.collect()
                send_json({"ok": True, "variables": list_user_variables(namespace)})
            elif action == "excel_sheets":
                send_json(get_excel_sheets(req.get("path", "")))
            elif action == "preview_file":
                send_json(
                    preview_data_file(
                        req.get("path", ""),
                        separator=req.get("separator", ","),
                        encoding=req.get("encoding", "utf8"),
                        sheet_name=req.get("sheet_name"),
                        limit=int(req.get("limit", 5)),
                    )
                )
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
