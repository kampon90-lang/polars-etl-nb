import io
import os
import pathlib
import sys
import tempfile
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKER_ROOT = ROOT / "src" / "worker_py"
if str(WORKER_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKER_ROOT))

# Allow tests to run even in environments without polars installed, while using real polars whenever available
HAS_REAL_POLARS = True
try:
    import polars as pl  # noqa: F401
except ImportError:
    HAS_REAL_POLARS = False
    stub = types.ModuleType("polars")
    stub.__version__ = "0.0.0-stub"

    class _Plot:
        pass

    class _Expr:
        _pyexpr = True

    class _Series:
        _s = True
        dtype = "Int64"

        def __init__(self, name="", values=None):
            self.name = name
            self._v = list(values or [])
            self.plot = _Plot()

        def len(self):
            return len(self._v)

        def estimated_size(self):
            return len(self._v) * 8

        def to_frame(self):
            return _DataFrame({self.name: self._v})

    class _DataFrame:
        def __init__(self, data=None, strict=False):
            if isinstance(data, list) and data and isinstance(data[0], dict):
                cols = list(data[0].keys())
                self._d = {c: [r.get(c) for r in data] for c in cols}
            elif isinstance(data, dict):
                self._d = {k: list(v) for k, v in data.items()}
            else:
                self._d = {}
            self.columns = list(self._d.keys())
            self.dtypes = ["Int64"] * len(self.columns)
            self.height = len(next(iter(self._d.values()), []))
            self.width = len(self.columns)
            self.shape = (self.height, self.width)
            self.plot = _Plot()

        def head(self, n=5):
            return _DataFrame({k: v[:n] for k, v in self._d.items()})

        def rows(self):
            return [tuple(self._d[c][i] for c in self.columns) for i in range(self.height)]

        def iter_rows(self, named=False):
            for i in range(self.height):
                if named:
                    yield {c: self._d[c][i] for c in self.columns}
                else:
                    yield tuple(self._d[c][i] for c in self.columns)

        def group_by(self, *a):
            return object()

        def estimated_size(self):
            return max(16, self.height * max(1, self.width) * 16)

        def write_csv(self, file=None, include_bom=False):
            lines = [",".join(self.columns)]
            for r in self.rows():
                lines.append(",".join("" if v is None else str(v) for v in r))
            text = "\n".join(lines) + "\n"
            if file is None:
                return text
            raw = (b"\xef\xbb\xbf" if include_bom else b"") + text.encode("utf-8")
            if isinstance(file, (str, os.PathLike)):
                pathlib.Path(file).write_bytes(raw)
            else:
                file.write(raw)

        def to_dict(self, as_series=False):
            return dict(self._d)

    class _LazyFrame:
        def __init__(self, data=None):
            self._df = _DataFrame(data)

        def group_by(self, *a):
            return object()

        def collect_schema(self):
            class _S:
                def names(_self):
                    return list(self._df.columns)

                def dtypes(_self):
                    return list(self._df.dtypes)

            return _S()

        def collect(self):
            return self._df

        def head(self, n=5):
            return _LazyFrame(self._df.head(n).to_dict())

        def explain(self, optimized=True):
            return "STUB PLAN"

    class _When:
        def then(self, x):
            return self

    class _SQLContext:
        def register(self, name, df):
            pass

        def execute(self, q, eager=True):
            return _DataFrame({"ok": [1]})

    def _read_csv(path, separator=",", encoding="utf8", n_rows=None, ignore_errors=True, **kwargs):
        if isinstance(path, io.BytesIO):
            text = path.getvalue().decode("utf-8", errors="replace")
        else:
            text = pathlib.Path(path).read_text(encoding="utf-8", errors="replace")
        lines = [l for l in text.splitlines() if l.strip()]
        if not lines:
            return _DataFrame({})
        cols = lines[0].split(separator)
        body = lines[1 : (1 + n_rows) if n_rows else None]
        data = {c: [] for c in cols}
        for line in body:
            parts = line.split(separator)
            for idx, c in enumerate(cols):
                data[c].append(parts[idx] if idx < len(parts) else None)
        return _DataFrame(data)

    stub.DataFrame = _DataFrame
    stub.LazyFrame = _LazyFrame
    stub.Series = _Series
    stub.Expr = _Expr
    stub.SQLContext = _SQLContext
    stub.col = lambda x: _Expr()
    stub.lit = lambda x: _Expr()
    stub.when = lambda x: _When()
    stub.read_csv = _read_csv
    stub.String = "String"
    stub.List = tuple
    stub.Struct = dict
    stub.Array = list
    stub.Binary = bytes
    stub.Object = object
    sys.modules["polars"] = stub

from nb_worker import state
from nb_worker.autocomplete import get_completions
from nb_worker.display import HTML, Image, Markdown, SVG, _StreamingTextWriter
from nb_worker.epi import epi_2x2, epi_diagnostic, epi_prevalence
from nb_worker.execution import execute_cell, make_base_namespace
from nb_worker.formatter import format_python_code
from nb_worker.table_export import (
    EXCEL_MAX_DATA_ROWS,
    export_dataframe_to_file,
    preview_data_file,
)


class TestWorkerModules(unittest.TestCase):
    def setUp(self):
        state.clear_display_exports()

    def test_display_export_cache_dedup_and_eviction(self):
        obj1 = {"a": "x" * 100}
        obj2 = {"a": "y" * 100}
        state.register_display_export(obj1, "__display_1_0__df_sales")
        state.register_display_export(obj2, "__display_2_0__df_sales")
        # Older snapshot for same variable name should be evicted immediately
        self.assertNotIn("__display_1_0__df_sales", state.DISPLAY_EXPORT_CACHE)
        self.assertIn("__display_2_0__df_sales", state.DISPLAY_EXPORT_CACHE)

        removed = state.evict_display_exports_for_var("df_sales")
        self.assertEqual(removed, 1)
        self.assertEqual(len(state.DISPLAY_EXPORT_CACHE), 0)

    def test_streaming_writer_and_rich_objects(self):
        emitted = []
        buf = io.StringIO()
        writer = _StreamingTextWriter("stdout", buf, emitted.append)
        writer.write("line1\n")
        writer.write("line2")
        writer.flush()
        self.assertEqual(buf.getvalue(), "line1\nline2")
        self.assertEqual(len(emitted), 2)
        self.assertEqual(emitted[0]["stream"], "stdout")

        img = Image(b"\x89PNG\r\n\x1a\n", format="png")
        self.assertTrue(len(img._repr_png_()) > 4)
        svg = SVG("<svg><rect width='10' height='10'/></svg>")
        self.assertIn("<svg>", svg._repr_svg_())
        self.assertEqual(HTML("<b>hi</b>")._repr_html_(), "<b>hi</b>")
        self.assertEqual(Markdown("# Title")._repr_markdown_(), "# Title")

    def test_epidemiology_helpers(self):
        prev_df = epi_prevalence(25, 100)
        self.assertGreaterEqual(prev_df.height, 1)
        first_row = prev_df.rows()[0]
        self.assertIn(25.0, first_row)

        t2x2 = epi_2x2(20, 30, 5, 45)
        self.assertGreaterEqual(t2x2.height, 6)

        diag = epi_diagnostic(45, 5, 5, 45)
        self.assertGreaterEqual(diag.height, 7)

    def test_code_formatter(self):
        res = format_python_code("x=1+2\nprint(x)")
        self.assertTrue(res["ok"])
        self.assertIn("x = 1 + 2", res["formatted"])

        bad = format_python_code("def broken(:\n  pass")
        self.assertFalse(bad["ok"])

    def test_execute_python_and_sql_cells(self):
        ns = make_base_namespace()
        r1 = execute_cell("a = 10\nb = 32\na + b", ns, 1)
        self.assertTrue(r1["ok"])
        self.assertEqual(r1["result"]["text"], "42")

        r2 = execute_cell("SELECT 1", ns, 2, cell_type="sql", sql_var="res_sql")
        self.assertTrue(r2["ok"])
        self.assertIn("res_sql", ns)

    def test_autocomplete_python_and_sql(self):
        ns = make_base_namespace()
        ns["farm_count"] = 123
        c_py = get_completions("farm_", 0, 5, ns, cell_type="code")
        self.assertTrue(c_py["ok"])
        self.assertTrue(any(it["text"] == "farm_count" for it in c_py["items"]))

        c_sql = get_completions("SEL", 0, 3, ns, cell_type="sql")
        self.assertTrue(c_sql["ok"])
        self.assertTrue(any(it["text"] == "SELECT" for it in c_sql["items"]))

    def test_csv_streaming_export_and_file_preview_glob(self):
        with tempfile.TemporaryDirectory() as tmp:
            p1 = pathlib.Path(tmp) / "part_1.csv"
            p2 = pathlib.Path(tmp) / "part_2.csv"
            p1.write_text("id,name\n1,Alice\n2,Bob\n", encoding="utf-8")
            p2.write_text("id,name\n3,Charlie\n", encoding="utf-8")

            prev = preview_data_file(str(pathlib.Path(tmp) / "part_*.csv"), separator=",", encoding="utf8", limit=5)
            self.assertTrue(prev["ok"], prev)
            self.assertEqual(prev["matched_count"], 2)
            self.assertEqual(prev["columns"], ["id", "name"])
            self.assertEqual(len(prev["rows"]), 2)

            # Test CSV export with UTF-8 BOM
            out_csv = pathlib.Path(tmp) / "out.csv"
            ns = {"sample": state.pl.DataFrame({"a": [1, 2], "b": ["x", "y"]})}
            exp = export_dataframe_to_file(ns, "sample", "csv", str(out_csv))
            self.assertTrue(exp["ok"], exp)
            raw = out_csv.read_bytes()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))

    def test_excel_row_limit_guard(self):
        class HugeFakeDF(state.pl.DataFrame):
            def __init__(self):
                super().__init__({"a": [1]})
                self.height = EXCEL_MAX_DATA_ROWS + 1
                self.shape = (self.height, 1)

        ns = {"huge": HugeFakeDF()}
        res = export_dataframe_to_file(ns, "huge", "xlsx", "unused.xlsx")
        self.assertFalse(res["ok"])
        self.assertIn("เกินขีดจำกัดของ Excel", res["error"])


if __name__ == "__main__":
    unittest.main()
