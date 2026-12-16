from __future__ import annotations

import re
from dataclasses import dataclass

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

from trainer.models import SourceProblem

_TIME_LIMIT_RE = re.compile(r"(?:^|\n)Time limit:\s*([^\n]+)", re.IGNORECASE)
_MEMORY_LIMIT_RE = re.compile(r"(?:^|\n)Memory limit:\s*([^\n]+)", re.IGNORECASE)
_OUTPUT_FORMAT_SPLIT_RE = re.compile(r"(?:^|\n)Output format:\s*\n", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BULLET_LINE_RE = re.compile(r"^\s*[-*•]\s+(.*)$")
_ATCODER_SECTION_RE = re.compile(
    r"(?:^|\n)(Problem Statement|Constraints|Input|Output|Examples|Sample Input(?:\s*\d+)?)\s*\n",
    re.IGNORECASE,
)
_BARE_LATEX_SYMBOL_REGEXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\\\{\{([^{}]*)\}\\\}"), r"{\1}"),
    (re.compile(r"\\\{"), "{"),
    (re.compile(r"\\\}"), "}"),
    (re.compile(r"\^\{\\circ\}|\\circ(?![A-Za-z])"), "°"),
    (re.compile(r"\\leq(?![A-Za-z])|\\le(?![A-Za-z])"), "≤"),
    (re.compile(r"\\geq(?![A-Za-z])|\\ge(?![A-Za-z])"), "≥"),
    (re.compile(r"\\neq(?![A-Za-z])|\\ne(?![A-Za-z])"), "≠"),
    (re.compile(r"\\lt(?![A-Za-z])"), "<"),
    (re.compile(r"\\gt(?![A-Za-z])"), ">"),
    (re.compile(r"\\times(?![A-Za-z])"), "×"),
    (re.compile(r"\\cdot(?![A-Za-z])"), "·"),
    (re.compile(r"\\cdots(?![A-Za-z])"), "⋯"),
    (re.compile(r"\\ldots(?![A-Za-z])|\\dots(?![A-Za-z])"), "…"),
    (re.compile(r"\\vdots(?![A-Za-z])"), "⋮"),
    (re.compile(r"\\lfloor(?![A-Za-z])"), "⌊"),
    (re.compile(r"\\rfloor(?![A-Za-z])"), "⌋"),
    (re.compile(r"\\lceil(?![A-Za-z])"), "⌈"),
    (re.compile(r"\\rceil(?![A-Za-z])"), "⌉"),
    (re.compile(r"\\rightarrow(?![A-Za-z])|\\to(?![A-Za-z])"), "→"),
    (re.compile(r"\\leftarrow(?![A-Za-z])"), "←"),
    (re.compile(r"\\notin(?![A-Za-z])"), "∉"),
    (re.compile(r"\\in(?![A-Za-z])"), "∈"),
    (re.compile(r"\\oplus(?![A-Za-z])"), "⊕"),
    (re.compile(r"\\sum(?![A-Za-z])"), "∑"),
    (re.compile(r"\\prod(?![A-Za-z])"), "∏"),
    (re.compile(r"\\(gcd|max|min|log)(?![A-Za-z])"), r"\1"),
    (re.compile(r"\\(?:bmod|mod)(?![A-Za-z])"), "mod"),
    (re.compile(r"\\[,;]"), " "),
    (re.compile(r"\\!"), ""),
)
_BARE_LATEX_COLOR_WRAPPED_RE = re.compile(r"\\color\{[^{}]+\}\{([^{}]*)\}")
_BARE_LATEX_BF_COLOR_RE = re.compile(r"\{\\bf\s*\\color\{[^{}]+\}\s*([^{}]+)\}")
_BARE_LATEX_COLOR_BARE_RE = re.compile(r"\\color\{[^{}]+\}\s*")
_BARE_LATEX_RM_RE = re.compile(r"\{\\rm\s+([^{}]+)\}")
_BARE_LATEX_TEXT_CMD_RE = re.compile(
    r"\\(?:text|mathrm|operatorname|mathbf|mathit|texttt|textbf|underline|bf)\{([^{}]*)\}"
)
_BARE_LATEX_TEXTBF_BARE_RE = re.compile(r"\\textbf\s+([^\s,\])\}]+)")
_BARE_LATEX_FRAC_BRACED_RE = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
_BARE_LATEX_FRAC_BARE_RE = re.compile(r"\\frac\s+([A-Za-z0-9_]+)\s+([A-Za-z0-9_]+)")
_BARE_LATEX_PMOD_RE = re.compile(r"\\pmod\{([^{}]+)\}")
_BARE_LATEX_XRIGHTARROW_RE = re.compile(r"\\xrightarrow(?:\[[^\[\]]*\])?\{([^{}]*)\}")
_BARE_LATEX_XRIGHTARROW_BARE_RE = re.compile(r"\\xrightarrow(?![A-Za-z])")
_BARE_LATEX_HSPACE_RE = re.compile(r"\\hspace\{[^{}]*\}")
_BARE_LATEX_SIZING_RE = re.compile(r"\\(?:left|right|Bigg|bigg|Big|big)(?=[(\[\]|⌈⌉⌊⌋{}⟨⟩.\s])")
_SIMPLE_FRAC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_]+$")
_PICTURE_NOTE_LINE_RE = re.compile(
    r"^\s*(?:(?:the\s+)?picture\s+(?:for|from)|here\s+is\s+the\s+picture|and\s+here\s+is\s+the\s+picture|"
    r"see\s+the\s+(?:picture|figure|image)|illustration\s+for)\b.*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FormattedProblemContent:
    time_limit: str
    memory_limit: str
    statement_html: SafeString
    constraints_html: SafeString
    input_html: SafeString
    output_html: SafeString
    sample_note_html: SafeString
    preview_text: str


def is_picture_only_note(text: str) -> bool:
    """Return True if a sample note only contains broken picture captions with no text explanation."""
    if not text or not text.strip():
        return True
    non_empty_lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not non_empty_lines:
        return True
    remaining = [line for line in non_empty_lines if not _PICTURE_NOTE_LINE_RE.match(line)]
    return len(remaining) == 0


def _format_frac_match(match: re.Match[str]) -> str:
    num = match.group(1).strip()
    den = match.group(2).strip()
    if _SIMPLE_FRAC_TOKEN_RE.match(num) and _SIMPLE_FRAC_TOKEN_RE.match(den):
        return f"{num}/{den}"
    return f"({num})/({den})"


def _format_xrightarrow_match(match: re.Match[str]) -> str:
    label = match.group(1).replace("~", " ").strip()
    return f"→({label})→" if label else "→"


def _clean_bare_latex(text: str) -> str:
    """Convert bare LaTeX macros (without KaTeX delimiters) into clean readable Unicode/text."""
    if not text or any(delim in text for delim in ("$$$", "$$", "\\(", "\\[")):
        return text

    cleaned = text
    # Iteratively unwrap nested style/color/text macros (e.g. \mathbf{\color{blue}{2}})
    for _ in range(3):
        prev = cleaned
        cleaned = _BARE_LATEX_BF_COLOR_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_COLOR_WRAPPED_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_COLOR_BARE_RE.sub("", cleaned)
        cleaned = _BARE_LATEX_RM_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_TEXT_CMD_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_TEXTBF_BARE_RE.sub(r"\1", cleaned)
        if cleaned == prev:
            break

    cleaned = _BARE_LATEX_FRAC_BRACED_RE.sub(_format_frac_match, cleaned)
    cleaned = _BARE_LATEX_FRAC_BARE_RE.sub(r"\1/\2", cleaned)
    cleaned = _BARE_LATEX_PMOD_RE.sub(r" (mod \1)", cleaned)
    cleaned = _BARE_LATEX_XRIGHTARROW_RE.sub(_format_xrightarrow_match, cleaned)
    cleaned = _BARE_LATEX_XRIGHTARROW_BARE_RE.sub("→", cleaned)
    cleaned = _BARE_LATEX_HSPACE_RE.sub(" ", cleaned)
    cleaned = _BARE_LATEX_SIZING_RE.sub("", cleaned)

    for pattern, replacement in _BARE_LATEX_SYMBOL_REGEXES:
        cleaned = pattern.sub(replacement, cleaned)
    return cleaned


def _format_inline_safe(raw_line: str) -> str:
    """HTML-escape a line safely, converting inline `code` spans while leaving $$$ math intact."""
    escaped = escape(raw_line)
    # Only convert backtick spans that do not span math delimiters
    return _INLINE_CODE_RE.sub(lambda m: f"<code>{m.group(1)}</code>", escaped)


def render_prose_html(raw_text: str) -> SafeString:
    """Safely render contest prose with paragraphs and bullet lists into HTML (XSS-safe)."""
    if not raw_text or not raw_text.strip():
        return mark_safe("")
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").strip()
    lines = normalized.split("\n")

    html_parts: list[str] = []
    paragraph_lines: list[str] = []
    bullet_items: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_lines:
            joined = "<br>".join(_format_inline_safe(ln) for ln in paragraph_lines)
            html_parts.append(f"<p>{joined}</p>")
            paragraph_lines.clear()

    def flush_bullets() -> None:
        if bullet_items:
            items_html = "".join(f"<li>{_format_inline_safe(item)}</li>" for item in bullet_items)
            html_parts.append(f"<ul>{items_html}</ul>")
            bullet_items.clear()

    for line in lines:
        stripped = line.strip()
        if not stripped:
            flush_paragraph()
            flush_bullets()
            continue
        bullet_match = _BULLET_LINE_RE.match(line)
        if bullet_match:
            flush_paragraph()
            bullet_items.append(bullet_match.group(1).strip())
        else:
            flush_bullets()
            paragraph_lines.append(stripped)

    flush_paragraph()
    flush_bullets()
    return mark_safe("\n".join(html_parts))


def _format_memory_limit(raw_val: str) -> str:
    cleaned = raw_val.strip()
    cleaned = re.sub(r"\.0+\s*MB$", " MB", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"(\d)MB$", r"\1 MB", cleaned, flags=re.IGNORECASE)
    return cleaned


def _format_time_limit(raw_val: str) -> str:
    cleaned = raw_val.strip()
    cleaned = re.sub(r"\.0+s$", "s", cleaned, flags=re.IGNORECASE)
    return cleaned


def _extract_limits_and_body(constraints_text: str) -> tuple[str, str, str]:
    text = (constraints_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    time_limit = ""
    memory_limit = ""

    tl_match = _TIME_LIMIT_RE.search(text)
    if tl_match:
        time_limit = _format_time_limit(tl_match.group(1))
        text = text[: tl_match.start()] + text[tl_match.end() :]

    ml_match = _MEMORY_LIMIT_RE.search(text)
    if ml_match:
        memory_limit = _format_memory_limit(ml_match.group(1))
        text = text[: ml_match.start()] + text[ml_match.end() :]

    # Handle starter-seed single-line format: "1 <= w <= 100, Time limit: 1s"
    if not time_limit:
        inline_tl = re.search(r",?\s*Time limit:\s*([^\n,]+)", text, flags=re.IGNORECASE)
        if inline_tl:
            time_limit = _format_time_limit(inline_tl.group(1))
            text = (text[: inline_tl.start()] + text[inline_tl.end() :]).strip(" ,")

    return time_limit, memory_limit, text.strip()


def _split_atcoder_sections(statement: str) -> tuple[str, str, str, str]:
    """Split an AtCoder code_contests description into (body, constraints, input_spec, output_spec), dropping Examples."""
    text = (statement or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    matches = list(_ATCODER_SECTION_RE.finditer(text))
    if not matches:
        return text, "", "", ""

    body = text[: matches[0].start()].strip()
    constraints = ""
    input_spec = ""
    output_spec = ""

    for idx, match in enumerate(matches):
        heading = match.group(1).strip().lower()
        start = match.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        section_body = text[start:end].strip()

        if heading.startswith("example") or heading.startswith("sample input"):
            break
        elif heading == "problem statement":
            body = (f"{body}\n\n{section_body}" if body else section_body).strip()
        elif heading == "constraints":
            constraints = section_body
        elif heading == "input":
            input_spec = section_body
        elif heading == "output":
            output_spec = section_body

    return body, constraints, input_spec, output_spec


def _build_preview_text(title: str, raw_statement: str) -> str:
    plain = (raw_statement or "").replace("$$$", "").replace("\n", " ")
    plain = re.sub(r"\s+", " ", plain).strip()
    if len(plain) > 160:
        plain = plain[:157].rstrip() + "..."
    return f"{title}: {plain}" if title and title.lower() not in plain.lower()[:40] else plain


def format_source_problem(source: SourceProblem) -> FormattedProblemContent:
    """Format a SourceProblem's verbatim official statement, I/O, limits, and note safely for HTML + KaTeX."""
    time_limit, memory_limit, remaining_constraints = _extract_limits_and_body(source.constraints_text)
    constraints_raw = ""
    input_raw = ""
    output_raw = ""

    if source.platform == SourceProblem.Platform.ATCODER:
        stmt_raw, ac_cons, ac_in, ac_out = _split_atcoder_sections(source.statement)
        constraints_raw = ac_cons or remaining_constraints
        input_raw = ac_in
        output_raw = ac_out
    else:
        stmt_raw = (source.statement or "").strip()
        parts = _OUTPUT_FORMAT_SPLIT_RE.split(remaining_constraints, maxsplit=1)
        if len(parts) == 2:
            input_raw = parts[0].strip()
            output_raw = parts[1].strip()
        elif remaining_constraints:
            # Starter seed problems put compact bounds in constraints_text without Output format
            if "\n" not in remaining_constraints and len(remaining_constraints) <= 120:
                constraints_raw = remaining_constraints
            else:
                input_raw = remaining_constraints

    stmt_raw = _clean_bare_latex(stmt_raw)
    constraints_raw = _clean_bare_latex(constraints_raw)
    input_raw = _clean_bare_latex(input_raw)
    output_raw = _clean_bare_latex(output_raw)

    raw_note = _clean_bare_latex((source.sample_note or "").strip())
    sample_note_html = mark_safe("") if is_picture_only_note(raw_note) else render_prose_html(raw_note)

    return FormattedProblemContent(
        time_limit=time_limit,
        memory_limit=memory_limit,
        statement_html=render_prose_html(stmt_raw),
        constraints_html=render_prose_html(constraints_raw),
        input_html=render_prose_html(input_raw),
        output_html=render_prose_html(output_raw),
        sample_note_html=sample_note_html,
        preview_text=_build_preview_text(source.title, stmt_raw),
    )
