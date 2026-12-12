import ast
import io
import keyword
import tokenize

# ======================== CODE FORMATTER (Alt + F) ========================

BINARY_SPACE_OPS = {
    "==", "!=", "<=", ">=", "<", ">",
    "+=", "-=", "*=", "/=", "//=", "%=", "**=", "&=", "|=", "^=", ":=",
    "->", "//", "<<", ">>", "&", "|", "^", "+", "-", "*", "/", "%",
}

UNARY_PREDECESSORS = {
    "(", "[", "{", ",", ":", "=", ":=",
    "==", "!=", "<=", ">=", "<", ">",
    "+", "-", "*", "/", "//", "%", "**", "&", "|", "^", "~",
    "+=", "-=", "*=", "/=",
    "return", "in", "not", "and", "or", "if", "else", "elif", "yield", "assert", "lambda",
}


def _space_between(prev_tok, cur_tok, prev_prev_tok, bracket_stack, state: dict) -> str:
    pt, pv = prev_tok.type, prev_tok.string
    ct, cv = cur_tok.type, cur_tok.string
    inner_bracket = bracket_stack[-1] if bracket_stack else None

    if pv in ("(", "[", "{", "~", "@"):
        return ""
    if cv in (")", "]", "}", ",", ";", ":"):
        return ""
    if pv == "." or cv == ".":
        return ""

    if pv == ":":
        return "" if inner_bracket == "[" else " "

    if pv == ",":
        return " "

    if cv in ("(", "["):
        if pt == tokenize.NAME and keyword.iskeyword(pv) and pv not in ("True", "False", "None"):
            return " "
        if pv in BINARY_SPACE_OPS or pv == "=":
            return " "
        return ""

    if pv in ("+", "-", "*", "**"):
        prev2_val = prev_prev_tok.string if prev_prev_tok is not None else None
        if prev2_val is None or prev2_val in UNARY_PREDECESSORS:
            return ""

    if cv == "=":
        is_tight_kwarg = (
            inner_bracket == "("
            and pt == tokenize.NAME
            and (prev_prev_tok is None or prev_prev_tok.string in ("(", ",", "*", "**"))
        )
        state["tight_eq"] = is_tight_kwarg
        return "" if is_tight_kwarg else " "

    if pv == "=":
        return "" if state.pop("tight_eq", False) else " "

    if cv in BINARY_SPACE_OPS or pv in BINARY_SPACE_OPS:
        return " "

    if cv == "**" or pv == "**":
        return ""

    if (pt in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) or pv in (")", "]", "}")) and (
        ct in (tokenize.NAME, tokenize.NUMBER, tokenize.STRING) or cv == "{"
    ):
        return " "

    return ""


def format_line_tokens(line_tokens: list, base_indent: int, bracket_stack: list) -> str:
    if not line_tokens:
        return ""

    first_val = line_tokens[0].string
    effective_depth = len(bracket_stack)
    if first_val in (")", "]", "}") and effective_depth > 0:
        effective_depth -= 1

    indent_spaces = " " * ((base_indent + effective_depth) * 4)
    parts = []
    fstring_depth = 0
    prev_tok = None
    prev_prev_tok = None
    state = {}

    FSTRING_START = getattr(tokenize, "FSTRING_START", -1)
    FSTRING_END = getattr(tokenize, "FSTRING_END", -3)

    for tok in line_tokens:
        ttype = tok.type
        tval = tok.string
        srow, scol = tok.start
        raw_line = tok.line

        if ttype == FSTRING_START:
            if fstring_depth == 0 and prev_tok is not None:
                parts.append(_space_between(prev_tok, tok, prev_prev_tok, bracket_stack, state))
            fstring_depth += 1
            parts.append(tval)
            prev_prev_tok, prev_tok = prev_tok, tok
            continue

        if fstring_depth > 0:
            if prev_tok is not None:
                prev_erow, prev_ecol = prev_tok.end
                if prev_erow == srow:
                    parts.append(raw_line[prev_ecol:scol])
            parts.append(tval)
            if ttype == FSTRING_END:
                fstring_depth -= 1
            prev_prev_tok, prev_tok = prev_tok, tok
            continue

        if ttype == tokenize.COMMENT:
            if prev_tok is not None:
                parts.append("  ")
            comment_body = tval.lstrip("#").strip()
            parts.append(f"# {comment_body}" if comment_body else "#")
            prev_prev_tok, prev_tok = prev_tok, tok
            continue

        if prev_tok is not None:
            parts.append(_space_between(prev_tok, tok, prev_prev_tok, bracket_stack, state))

        parts.append(tval)

        if tval in ("(", "[", "{"):
            bracket_stack.append(tval)
        elif tval in (")", "]", "}") and bracket_stack:
            bracket_stack.pop()

        prev_prev_tok, prev_tok = prev_tok, tok

    return (indent_spaces + "".join(parts)).rstrip()


def format_python_code(code: str) -> dict:
    if not code.strip():
        return {"ok": True, "formatted": "", "engine": "built-in"}

    try:
        ast.parse(code)
    except SyntaxError as exc:
        return {
            "ok": False,
            "error": f"จัดรูปแบบไม่ได้เนื่องจากมี SyntaxError (บรรทัด {exc.lineno}): {exc.msg}",
        }

    try:
        import black  # type: ignore

        formatted = black.format_str(code, mode=black.FileMode(line_length=88))
        return {"ok": True, "formatted": formatted.rstrip() + "\n", "engine": "black"}
    except ImportError:
        pass

    try:
        raw_lines = code.splitlines(keepends=True)
        tokens = list(tokenize.generate_tokens(io.StringIO(code).readline))

        indent_level = 0
        bracket_stack = []
        current_line_tokens = []
        formatted_map = {}

        skip_types = {tokenize.ENCODING, tokenize.ENDMARKER}

        for tok in tokens:
            ttype = tok.type
            srow, _ = tok.start
            if ttype in skip_types:
                continue
            if ttype == tokenize.INDENT:
                indent_level += 1
                continue
            if ttype == tokenize.DEDENT:
                indent_level = max(0, indent_level - 1)
                continue
            if ttype in (tokenize.NEWLINE, tokenize.NL):
                if current_line_tokens:
                    line_no = current_line_tokens[0].start[0]
                    formatted_map[line_no] = format_line_tokens(
                        current_line_tokens, indent_level, bracket_stack
                    )
                    current_line_tokens = []
                continue

            if current_line_tokens and srow != current_line_tokens[-1].start[0]:
                line_no = current_line_tokens[0].start[0]
                formatted_map[line_no] = (
                    format_line_tokens(current_line_tokens, indent_level, bracket_stack) + " \\"
                )
                current_line_tokens = []

            current_line_tokens.append(tok)

        if current_line_tokens:
            line_no = current_line_tokens[0].start[0]
            formatted_map[line_no] = format_line_tokens(
                current_line_tokens, indent_level, bracket_stack
            )

        out_lines = []
        blank_streak = 0
        for idx in range(1, len(raw_lines) + 1):
            if idx in formatted_map:
                blank_streak = 0
                out_lines.append(formatted_map[idx])
            elif not raw_lines[idx - 1].strip():
                blank_streak += 1
                if blank_streak <= 2:
                    out_lines.append("")
            else:
                blank_streak = 0
                out_lines.append(raw_lines[idx - 1].rstrip("\r\n"))

        result_text = "\n".join(out_lines).strip() + "\n"
        ast.parse(result_text)
        return {"ok": True, "formatted": result_text, "engine": "built-in-pep8"}
    except Exception as exc:
        return {"ok": False, "error": f"เกิดข้อผิดพลาดขณะจัดรูปแบบ: {exc}"}


