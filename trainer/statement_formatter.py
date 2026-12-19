from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from django.utils.html import escape
from django.utils.safestring import SafeString, mark_safe

from trainer.models import SourceProblem

ALLOWED_IMAGE_HOSTS: frozenset[str] = frozenset(
    {
        "espresso.codeforces.com",
        "codeforces.com",
        "img.atcoder.jp",
        "atcoder.jp",
    }
)

_TIME_LIMIT_RE = re.compile(r"(?:^|\n)Time limit:\s*([^\n]+)", re.IGNORECASE)
_MEMORY_LIMIT_RE = re.compile(r"(?:^|\n)Memory limit:\s*([^\n]+)", re.IGNORECASE)
_OUTPUT_FORMAT_SPLIT_RE = re.compile(r"(?:^|\n)Output format:\s*\n", re.IGNORECASE)
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_MD_IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_UNRECOVERED_IMAGE_TAG_RE = re.compile(r"<image\s*/?>", re.IGNORECASE)
_BULLET_LINE_RE = re.compile(r"^\s*[-*•]\s+(.*)$")
_ATCODER_SECTION_RE = re.compile(
    r"(?:^|\n)(Problem Statement|Constraints|Input|Output|Examples|Sample Input(?:\s*\d+)?)\s*\n",
    re.IGNORECASE,
)
_BARE_LATEX_SYMBOL_REGEXES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\\+\{\{([^{}]*)\}\\+\}"), r"{\1}"),
    (re.compile(r"\\+\{"), "{"),
    (re.compile(r"\\+\}"), "}"),
    (re.compile(r"\^\{\\circ\}|\\circ(?![A-Za-z])"), "°"),
    (re.compile(r"\\not\s*="), "≠"),
    (re.compile(r"\\not\s*\\in(?![A-Za-z])"), "∉"),
    (re.compile(r"\\leq(?![A-Za-z])|\\le(?![A-Za-z])"), "≤"),
    (re.compile(r"\\geq(?![A-Za-z])|\\ge(?![A-Za-z])"), "≥"),
    (re.compile(r"\\neq(?![A-Za-z])|\\ne(?![A-Za-z])"), "≠"),
    (re.compile(r"\\equiv(?![A-Za-z])"), "≡"),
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
    (re.compile(r"\\infty(?![A-Za-z])"), "∞"),
    (re.compile(r"\\alpha(?![A-Za-z])"), "α"),
    (re.compile(r"\\beta(?![A-Za-z])"), "β"),
    (re.compile(r"\\gamma(?![A-Za-z])"), "γ"),
    (re.compile(r"\\delta(?![A-Za-z])"), "δ"),
    (re.compile(r"\\epsilon(?![A-Za-z])"), "ε"),
    (re.compile(r"\\theta(?![A-Za-z])"), "θ"),
    (re.compile(r"\\lambda(?![A-Za-z])"), "λ"),
    (re.compile(r"\\mu(?![A-Za-z])"), "μ"),
    (re.compile(r"\\pi(?![A-Za-z])"), "π"),
    (re.compile(r"\\sigma(?![A-Za-z])"), "σ"),
    (re.compile(r"\\phi(?![A-Za-z])"), "φ"),
    (re.compile(r"\\omega(?![A-Za-z])"), "ω"),
    (re.compile(r"\\(gcd|lcm|max|min|log|ln|exp|sin|cos|tan|det|lim|arg)(?![A-Za-z])"), r"\1"),
    (re.compile(r"\\(?:bmod|mod)(?![A-Za-z])"), "mod"),
    (re.compile(r"\\(?:qquad|quad)(?![A-Za-z])"), " "),
    (re.compile(r"\\displaystyle\s*"), ""),
    (re.compile(r"\\%"), "%"),
    (re.compile(r"\\[,; ]"), " "),
    (re.compile(r"\\!"), ""),
)
_BARE_LATEX_COLOR_WRAPPED_RE = re.compile(r"\\color\{[^{}]+\}\{([^{}]*)\}")
_BARE_LATEX_BF_COLOR_RE = re.compile(r"\{\\bf\s*\\color\{[^{}]+\}\s*([^{}]+)\}")
_BARE_LATEX_COLOR_BARE_RE = re.compile(r"\\color\{[^{}]+\}\s*")
_BARE_LATEX_RM_RE = re.compile(r"\{\\rm\s+([^{}]+)\}")
_BARE_LATEX_TEXT_CMD_RE = re.compile(
    r"\\(?:text|mathrm|textrm|mbox|operatorname|mathbf|mathit|texttt|textbf|underline|bf)\{([^{}]*)\}"
)
_BARE_LATEX_TEXTBF_BARE_RE = re.compile(r"\\textbf\s+([^\s,\])\}]+)")
_BARE_LATEX_FRAC_BRACED_RE = re.compile(r"\\frac\{([^{}]+)\}\{([^{}]+)\}")
_BARE_LATEX_FRAC_BARE_RE = re.compile(r"\\frac\s+([A-Za-z0-9_]+)\s+([A-Za-z0-9_]+)")
_BARE_LATEX_BINOM_RE = re.compile(r"\\binom\{([^{}]+)\}\{([^{}]+)\}")
_BARE_LATEX_SQRT_RE = re.compile(r"\\sqrt\{([^{}]+)\}")
_BARE_LATEX_PMOD_RE = re.compile(r"\\pmod\{([^{}]+)\}")
_BARE_LATEX_PMOD_BARE_RE = re.compile(r"\\pmod\s+([A-Za-z0-9_]+)")
_BARE_LATEX_XRIGHTARROW_RE = re.compile(r"\\xrightarrow(?:\[[^\[\]]*\])?\{([^{}]*)\}")
_BARE_LATEX_XRIGHTARROW_BARE_RE = re.compile(r"\\xrightarrow(?![A-Za-z])")
_BARE_LATEX_HSPACE_RE = re.compile(r"\\hspace\{[^{}]*\}")
_BARE_LATEX_SIZING_RE = re.compile(r"\\(?:left|right|Bigg|bigg|Big|big)(?=[()\[\]|⌈⌉⌊⌋{}⟨⟩.\s])")
_BARE_LATEX_CASES_RE = re.compile(r"\\begin\{cases\}(.*?)\\end\{cases\}", re.DOTALL)
_BARE_LATEX_ENV_WRAPPER_RE = re.compile(r"\\(?:begin|end)\{(?:eqnarray\*?|align\*?|equation\*?)\}")
_BARE_LATEX_SINGLE_TILDE_RE = re.compile(r"(?<![\s~])~(?![\s~])")
_DOUBLE_ESCAPED_KATEX_PAREN_RE = re.compile(r"\\\\\((.+?)\\\\\)", re.DOTALL)
_BRACED_SUB_RE = re.compile(r"([A-Za-z0-9)\]|∑∏]|</su[bp]>)_\{([^{}]+)\}")
_BRACED_SUP_RE = re.compile(r"([A-Za-z0-9)\]|∑∏]|</su[bp]>)\^\{([^{}]+)\}")
_SIMPLE_SUB_RE = re.compile(
    r"(?<![A-Za-z0-9_])([A-Za-z]+)_(?:(\d+)(?![0-9_])|([A-Za-z])(?![A-Za-z0-9_]))"
)
_SIMPLE_SUP_RE = re.compile(
    r"([A-Za-z0-9)\]|]|</sub>)\^(?:(\d+)(?![0-9_])|([A-Za-z])(?![A-Za-z0-9_]))"
)
_SIMPLE_FRAC_TOKEN_RE = re.compile(r"^[A-Za-z0-9_]+$")
_PICTURE_NOTE_LINE_RE = re.compile(
    r"^\s*(?:(?:(?:the\s+)?picture\s+(?:for|from)|here\s+is\s+the\s+picture|and\s+here\s+is\s+the\s+picture|"
    r"see\s+the\s+(?:picture|figure|image)|illustration\s+for)\b.*|"
    r".*?\b(?:shown\s+(?:on\s+the\s+pictures?|in\s+the\s+figures?|below)|depicted\s+in\s+the\s+figure|pictured\s+in\s+the\s+statement)\b.*)\s*$",
    re.IGNORECASE,
)


def is_allowed_image_url(url: str) -> bool:
    """Return True iff url is a clean HTTPS link on an allowlisted CF/AtCoder diagram host."""
    cleaned = (url or "").strip()
    if not cleaned or any(ch.isspace() or ch in "\"'<>" for ch in cleaned):
        return False
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_IMAGE_HOSTS:
        return False
    return bool(parsed.path and parsed.path != "/")


def _has_allowed_markdown_image(text: str) -> bool:
    return any(is_allowed_image_url(m.group(2)) for m in _MD_IMAGE_RE.finditer(text or ""))


def _strip_unrecovered_image_placeholders(text: str) -> str:
    """Drop broken literal <image> lines and any immediately preceding dangling intro/caption lines."""
    if not text or not _UNRECOVERED_IMAGE_TAG_RE.search(text):
        return text
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    kept: list[str] = []
    for line in lines:
        if _UNRECOVERED_IMAGE_TAG_RE.search(line):
            while kept and not kept[-1].strip():
                kept.pop()
            if kept and (
                kept[-1].strip().endswith(":")
                or _PICTURE_NOTE_LINE_RE.match(kept[-1].strip())
            ):
                kept.pop()
            continue
        kept.append(line)
    while kept and not kept[-1].strip():
        kept.pop()
    while kept and (
        kept[-1].strip().endswith(":") and _PICTURE_NOTE_LINE_RE.match(kept[-1].strip())
    ):
        kept.pop()
        while kept and not kept[-1].strip():
            kept.pop()
    non_empty = [ln.strip() for ln in kept if ln.strip()]
    if len(non_empty) == 1 and non_empty[0].endswith(":"):
        return ""
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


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
    """Return True if a sample note only contains broken picture captions with no real text or diagrams."""
    if not text or not text.strip():
        return True
    if _has_allowed_markdown_image(text):
        return False
    cleaned = _strip_unrecovered_image_placeholders(text)
    if not cleaned or not cleaned.strip():
        return True
    non_empty_lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
    if not non_empty_lines:
        return True
    remaining = [line for line in non_empty_lines if not _PICTURE_NOTE_LINE_RE.match(line)]
    return len(remaining) == 0


def _has_katex_delimiters(text: str) -> bool:
    return any(delim in text for delim in ("$$$", "$$", "\\(", "\\["))


def _normalize_katex_delimiters(text: str) -> str:
    if "\\\\(" in text and "\\\\)" in text:
        return _DOUBLE_ESCAPED_KATEX_PAREN_RE.sub(r"\\(\1\\)", text)
    return text


def _format_frac_match(match: re.Match[str]) -> str:
    num = match.group(1).strip()
    den = match.group(2).strip()
    num_fmt = num if _SIMPLE_FRAC_TOKEN_RE.match(num) else f"({num})"
    den_fmt = den if _SIMPLE_FRAC_TOKEN_RE.match(den) else f"({den})"
    return f"{num_fmt}/{den_fmt}"


def _format_sqrt_match(match: re.Match[str]) -> str:
    body = match.group(1).strip()
    if _SIMPLE_FRAC_TOKEN_RE.match(body):
        return f"√{body}"
    return f"√({body})"


def _format_cases_match(match: re.Match[str]) -> str:
    rows = [
        re.sub(r"\s*&\s*", " ", row.strip())
        for row in re.split(r"\\{2,}", match.group(1).strip())
        if row.strip()
    ]
    return "{ " + "; ".join(rows) + " }"


def _format_xrightarrow_match(match: re.Match[str]) -> str:
    label = match.group(1).replace("~", " ").strip()
    return f"→({label})→" if label else "→"


def _clean_bare_latex(text: str) -> str:
    """Convert bare LaTeX macros (without KaTeX delimiters) into clean readable Unicode/text."""
    if not text:
        return text
    normalized = _normalize_katex_delimiters(text)
    if _has_katex_delimiters(normalized):
        return normalized

    cleaned = _BARE_LATEX_ENV_WRAPPER_RE.sub("", normalized)
    cleaned = _BARE_LATEX_CASES_RE.sub(_format_cases_match, cleaned)

    for pattern, replacement in _BARE_LATEX_SYMBOL_REGEXES:
        cleaned = pattern.sub(replacement, cleaned)

    # Iteratively unwrap nested style/color/text/frac/binom/sqrt macros
    for _ in range(4):
        prev = cleaned
        cleaned = _BARE_LATEX_SIZING_RE.sub("", cleaned)
        cleaned = _BARE_LATEX_BF_COLOR_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_COLOR_WRAPPED_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_COLOR_BARE_RE.sub("", cleaned)
        cleaned = _BARE_LATEX_RM_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_TEXT_CMD_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_TEXTBF_BARE_RE.sub(r"\1", cleaned)
        cleaned = _BARE_LATEX_FRAC_BRACED_RE.sub(_format_frac_match, cleaned)
        cleaned = _BARE_LATEX_BINOM_RE.sub(r"C(\1, \2)", cleaned)
        cleaned = _BARE_LATEX_SQRT_RE.sub(_format_sqrt_match, cleaned)
        if cleaned == prev:
            break

    cleaned = _BARE_LATEX_FRAC_BARE_RE.sub(r"\1/\2", cleaned)
    cleaned = _BARE_LATEX_PMOD_RE.sub(r" (mod \1)", cleaned)
    cleaned = _BARE_LATEX_PMOD_BARE_RE.sub(r" (mod \1)", cleaned)
    cleaned = _BARE_LATEX_XRIGHTARROW_RE.sub(_format_xrightarrow_match, cleaned)
    cleaned = _BARE_LATEX_XRIGHTARROW_BARE_RE.sub("→", cleaned)
    cleaned = _BARE_LATEX_HSPACE_RE.sub(" ", cleaned)
    cleaned = _BARE_LATEX_SIZING_RE.sub("", cleaned)
    cleaned = _BARE_LATEX_SINGLE_TILDE_RE.sub(" ", cleaned)
    cleaned = re.sub(r"(?<=\S)[ \t]{2,}", " ", cleaned)
    return cleaned


def _format_bare_scripts_escaped(escaped: str) -> str:
    """Render bare math subscripts/superscripts as <sub>/<sup> on already HTML-escaped text."""
    if "_" not in escaped and "^" not in escaped:
        return escaped
    text = escaped
    for _ in range(2):
        prev = text
        text = _BRACED_SUB_RE.sub(r"\1<sub>\2</sub>", text)
        text = _BRACED_SUP_RE.sub(r"\1<sup>\2</sup>", text)
        if text == prev:
            break
    text = _SIMPLE_SUB_RE.sub(lambda m: f"{m.group(1)}<sub>{m.group(2) or m.group(3)}</sub>", text)
    text = _SIMPLE_SUP_RE.sub(lambda m: f"{m.group(1)}<sup>{m.group(2) or m.group(3)}</sup>", text)
    return text


def _format_inline_safe(raw_line: str, *, format_scripts: bool = False) -> str:
    """HTML-escape a line safely, converting inline `code` spans and optional bare math scripts."""
    escaped = escape(raw_line)
    parts = _INLINE_CODE_RE.split(escaped)
    out: list[str] = []
    for idx, part in enumerate(parts):
        if idx % 2 == 1:
            out.append(f"<code>{part}</code>")
        elif format_scripts:
            out.append(_format_bare_scripts_escaped(part))
        else:
            out.append(part)
    return "".join(out)


def _render_figure_html(url: str, alt: str) -> str:
    safe_url = escape(url.strip())
    cleaned_alt = " ".join((alt or "").strip().split())
    if not cleaned_alt or cleaned_alt.lower() in {"image", "diagram"}:
        cleaned_alt = "Problem diagram"
    safe_alt = escape(cleaned_alt)
    return (
        '<figure class="problem-figure">'
        f'<img src="{safe_url}" alt="{safe_alt}" loading="lazy" decoding="async" referrerpolicy="no-referrer">'
        "</figure>"
    )


def _split_line_segments(raw_line: str) -> list[tuple[str, str, str]]:
    """Split a line into ('text', text, '') and ('img', url, alt) segments for allowlisted images only."""
    segments: list[tuple[str, str, str]] = []
    cursor = 0
    for match in _MD_IMAGE_RE.finditer(raw_line):
        alt, url = match.group(1), match.group(2)
        if not is_allowed_image_url(url):
            continue
        before = raw_line[cursor : match.start()].strip()
        if before:
            segments.append(("text", before, ""))
        segments.append(("img", url.strip(), alt))
        cursor = match.end()
    tail = raw_line[cursor:].strip()
    if tail:
        segments.append(("text", tail, ""))
    return segments


def _format_bullet_item_safe(raw_item: str, *, format_scripts: bool = False) -> str:
    segments = _split_line_segments(raw_item)
    if not any(kind == "img" for kind, _, _ in segments):
        return _format_inline_safe(raw_item, format_scripts=format_scripts)
    parts: list[str] = []
    for kind, val, alt in segments:
        if kind == "img":
            parts.append(_render_figure_html(val, alt))
        else:
            parts.append(_format_inline_safe(val, format_scripts=format_scripts))
    return " ".join(parts)


def render_prose_html(raw_text: str) -> SafeString:
    """Safely render contest prose, bullet lists, and allowlisted diagrams into HTML (XSS-safe)."""
    if not raw_text or not raw_text.strip():
        return mark_safe("")
    normalized = raw_text.replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").strip()
    format_scripts = not _has_katex_delimiters(normalized)
    lines = normalized.split("\n")

    html_parts: list[str] = []
    paragraph_lines: list[str] = []
    bullet_items: list[str] = []

    def flush_paragraph() -> None:
        if paragraph_lines:
            joined = "<br>".join(
                _format_inline_safe(ln, format_scripts=format_scripts) for ln in paragraph_lines
            )
            html_parts.append(f"<p>{joined}</p>")
            paragraph_lines.clear()

    def flush_bullets() -> None:
        if bullet_items:
            items_html = "".join(
                f"<li>{_format_bullet_item_safe(item, format_scripts=format_scripts)}</li>"
                for item in bullet_items
            )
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
            continue

        flush_bullets()
        segments = _split_line_segments(stripped)
        if any(kind == "img" for kind, _, _ in segments):
            for kind, val, alt in segments:
                if kind == "img":
                    flush_paragraph()
                    html_parts.append(_render_figure_html(val, alt))
                else:
                    paragraph_lines.append(val)
        else:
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
    plain = _MD_IMAGE_RE.sub(" ", raw_statement or "")
    plain = _UNRECOVERED_IMAGE_TAG_RE.sub(" ", plain)
    plain = plain.replace("$$$", "").replace("\n", " ")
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

    stmt_raw = _strip_unrecovered_image_placeholders(_clean_bare_latex(stmt_raw))
    constraints_raw = _strip_unrecovered_image_placeholders(_clean_bare_latex(constraints_raw))
    input_raw = _strip_unrecovered_image_placeholders(_clean_bare_latex(input_raw))
    output_raw = _strip_unrecovered_image_placeholders(_clean_bare_latex(output_raw))

    raw_note = _clean_bare_latex((source.sample_note or "").strip())
    cleaned_note = _strip_unrecovered_image_placeholders(raw_note)
    sample_note_html = (
        mark_safe("")
        if is_picture_only_note(cleaned_note)
        else render_prose_html(cleaned_note)
    )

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
