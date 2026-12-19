from __future__ import annotations

from trainer.models import SourceProblem
from trainer.statement_formatter import format_source_problem, is_picture_only_note, render_prose_html


def test_render_prose_html_escapes_html_preserves_katex_and_formats_bullets():
    raw = (
        "Two cats move around $$$n$$$ spots (<script>alert(1)</script>).\n\n"
        "If $$$n = 3$$$ then:\n"
        "- Cat A starts at $$$n$$$ and uses `mod n`;\n"
        "- Cat B starts at $$$1$$$ and won't return.\n"
    )
    html = str(render_prose_html(raw))
    assert "<script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "$$$n$$$" in html
    assert "<p>If $$$n = 3$$$ then:</p>" in html
    assert "<ul><li>Cat A starts at $$$n$$$ and uses <code>mod n</code>;</li>" in html
    assert "<li>Cat B starts at $$$1$$$ and won&#x27;t return.</li></ul>" in html


def test_format_codeforces_source_splits_input_output_limits_and_filters_picture_only_note():
    sp = SourceProblem(
        external_id="cf:1487B",
        platform=SourceProblem.Platform.CODEFORCES,
        title="Cat Cycle",
        url="https://codeforces.com/problemset/problem/1487/B",
        statement=(
            "Suppose you are living with two cats: A and B.\n\n"
            "- Cat A starts at $$$n$$$.\n"
            "- Cat B starts at $$$1$$$ and won't return to skipped spot $$$x$$$."
        ),
        constraints_text=(
            "The first line contains $$$t$$$ ($$$1 \\le t \\le 10^4$$$).\n\n"
            "Each test case contains $$$n$$$ and $$$k$$$.\n"
            "Output format:\n"
            "Print one integer — spot of cat B at hour $$$k$$$.\n"
            "Time limit: 1.0s\n"
            "Memory limit: 256.0MB"
        ),
        sample_note="In the first case n = 2:\n\n  * hour 1: A=2, B=1\n\nIf n = 3 then:\n  * hour 1: A=3, B=1",
        reference_solution="Editorial",
        normalized_difficulty=1200,
    )
    formatted = format_source_problem(sp)
    assert formatted.time_limit == "1s"
    assert formatted.memory_limit == "256 MB"
    assert "won&#x27;t return to skipped spot $$$x$$$" in str(formatted.statement_html)
    assert "The first line contains $$$t$$$" in str(formatted.input_html)
    assert "spot of cat B at hour $$$k$$$" in str(formatted.output_html)
    assert "<p>If n = 3 then:</p>" in str(formatted.sample_note_html)
    assert "<li>hour 1: A=3, B=1</li>" in str(formatted.sample_note_html)


def test_format_atcoder_source_strips_examples_splits_sections_and_cleans_bare_latex():
    sp = SourceProblem(
        external_id="ac:abc144_a",
        platform=SourceProblem.Platform.ATCODER,
        title="A. 9x9",
        url="https://atcoder.jp/contests/abc144/tasks/abc144_a",
        statement=(
            "Given are two integers A and B.\n\n"
            "Compute A \\times B or print `-1`.\n\n"
            "Constraints\n\n"
            "* 1 \\leq A \\leq 20\n"
            "* A \\neq 0\n\n"
            "Input\n\n"
            "A B\n\n"
            "Output\n\n"
            "Print {\\rm min}(A, B).\n\n"
            "Examples\n\n"
            "Input\n\n2 5\n\nOutput\n\n10\n"
        ),
        constraints_text="",
        reference_solution="C++ AC",
        normalized_difficulty=800,
    )
    formatted = format_source_problem(sp)
    assert "A × B" in str(formatted.statement_html)
    assert "<code>-1</code>" in str(formatted.statement_html)
    assert "Examples" not in str(formatted.statement_html)
    assert "2 5" not in str(formatted.output_html)
    assert "1 ≤ A ≤ 20" in str(formatted.constraints_html)
    assert "A ≠ 0" in str(formatted.constraints_html)
    assert "A B" in str(formatted.input_html)
    assert "Print min(A, B)." in str(formatted.output_html)


def test_is_picture_only_note_filters_broken_cf_image_captions():
    assert is_picture_only_note("") is True
    assert is_picture_only_note(
        "The picture for the first example is in the problem statement.\n\n"
        "Here is the picture for the second example:\n\n"
        "And here is the picture for the third example:"
    ) is True
    assert is_picture_only_note("Picture from examples\n\nIn the first case, answer is 3.") is False


def test_format_codeforces_sample_note_cleans_bare_latex_braces_and_macros():
    sp = SourceProblem(
        external_id="cf:1221A",
        platform=SourceProblem.Platform.CODEFORCES,
        title="2048 Game",
        url="https://codeforces.com/problemset/problem/1221/A",
        statement="You are playing a variation of game 2048.",
        constraints_text="",
        sample_note=(
            "In the first query you can win as follows: choose 512 and 512, "
            "and s turns into \\{1024, 64, 1024\\}. Then choose 1024 and 1024, "
            "and s turns into \\{2048, 64\\} and you win.\n\n"
            "Extras: [\\underline{3}, \\mathbf{\\color{blue}{2}}], prob \\frac 1 4 or \\frac{2}{3}, "
            "\\{{2, 3}\\}, \\left⌈ x \\right⌉, \"abba\" \\xrightarrow{inc} \"acca\", "
            "4\\pmod{998244353}, \\gcd(6,10)=2, 90^{\\circ}."
        ),
        reference_solution="Editorial",
        normalized_difficulty=1000,
    )
    html = str(format_source_problem(sp).sample_note_html)
    assert "s turns into {1024, 64, 1024}." in html
    assert "s turns into {2048, 64}" in html
    assert "\\{" not in html
    assert "\\}" not in html
    assert "[3, 2]" in html
    assert "prob 1/4 or 2/3" in html
    assert "{2, 3}" in html
    assert "⌈ x ⌉" in html
    assert "→(inc)→" in html
    assert "4 (mod 998244353)" in html
    assert "gcd(6,10)=2" in html
    assert "90°" in html

    # Delimited KaTeX sample_note must stay untouched for KaTeX auto-render
    sp_katex = SourceProblem(
        external_id="cf:1734C",
        platform=SourceProblem.Platform.CODEFORCES,
        title="Removing Smallest Multiples",
        url="https://codeforces.com/problemset/problem/1734/C",
        statement="Statement",
        constraints_text="",
        sample_note="Initially $$$S = \\{1, 2, 3\\}$$$.",
        reference_solution="Editorial",
        normalized_difficulty=1200,
    )
    katex_html = str(format_source_problem(sp_katex).sample_note_html)
    assert "$$$S = \\{1, 2, 3\\}$$$" in katex_html


def test_format_atcoder_cleans_thin_spaces_sizing_nested_frac_and_extra_macros():
    sp = SourceProblem(
        external_id="ac:abc100_c",
        platform=SourceProblem.Platform.ATCODER,
        title="C. *3 or /2",
        url="https://atcoder.jp/contests/abc100/tasks/abc100_c",
        statement=(
            "Compute \\frac{1}{\\frac{1}{A_1} + \\ldots + \\frac{1}{A_N}} and "
            "\\binom{N}{a_1} \\times \\sqrt{p^2+q^2} + \\sqrt{a}.\n\n"
            "Use x_1~\\textrm{xor}~x_2, A_i \\mbox{ XOR } A_j, "
            "(i = 1, 2, \\cdots, M\\right), \\left\\lfloor N/2 \\right\\rfloor, "
            "\\max \\\\{ x :\\ 1 \\leq x \\leq |S|\\\\}, "
            "(\\cos(2\\pi T_i), \\sin(\\alpha)), "
            "f(i) \\equiv a_i \\pmod p, (i+j) \\% 3, S \\not= T, "
            "\\displaystyle \\sum x \\quad y, and pattern /\\/\\/\\/.\n\n"
            "Piecewise: \\begin{eqnarray} a_j = \\begin{cases} x_i & (j = 0) \\\\\\ "
            "a_{j-1} & (0 < j \\leq n_i - 1) \\end{cases}\\end{eqnarray}\n\n"
            "Constraints\n\n"
            "* N is an integer between 1 and 10 \\ 000 (inclusive).\n"
            "* a_i is an integer between 1 and 1 \\ 000 \\ 000 \\ 000 (inclusive).\n"
            "* ~~1~~ 2 \\leq K \\leq 100\n"
        ),
        constraints_text="",
        reference_solution="C++ AC",
        normalized_difficulty=900,
    )
    formatted = format_source_problem(sp)
    stmt = str(formatted.statement_html)
    cons = str(formatted.constraints_html)

    assert "10 000 (inclusive)." in cons
    assert "1 000 000 000 (inclusive)." in cons
    assert "\\" not in cons
    assert "~~1~~" in cons

    assert "1/(1/A_1 + … + 1/A_N)" in stmt
    assert "C(N, a_1) × √(p^2+q^2) + √a" in stmt
    assert "x_1 xor x_2" in stmt
    assert "A_i XOR A_j" in stmt
    assert "(i = 1, 2, ⋯, M)" in stmt
    assert "⌊ N/2 ⌋" in stmt
    assert "max { x : 1 ≤ x ≤ |S|}" in stmt
    assert "(cos(2π T_i), sin(α))" in stmt
    assert "f(i) ≡ a_i (mod p)" in stmt
    assert "(i+j) % 3" in stmt
    assert "S ≠ T" in stmt
    assert "/\\/\\/\\/" in stmt
    assert "\\begin" not in stmt
    assert "\\end" not in stmt
    assert "\\displaystyle" not in stmt
    assert "\\quad" not in stmt
    assert "\\right" not in stmt
    assert "\\left" not in stmt


def test_format_atcoder_unescapes_double_backslash_katex_delimiters():
    sp = SourceProblem(
        external_id="ac:dwacon5th_prelims_e",
        platform=SourceProblem.Platform.ATCODER,
        title="E. Cyclic GCDs",
        url="https://atcoder.jp/contests/dwacon5th-prelims/tasks/dwacon5th_prelims_e",
        statement=(
            "Niwango-kun has \\\\(N\\\\) chickens. "
            "Let \\\\(b_i \\ (1 \\leq i \\leq N)\\\\) be the sum.\n\n"
            "Input\n\n\\(N\\)\n"
        ),
        constraints_text="",
        reference_solution="C++ AC",
        normalized_difficulty=1800,
    )
    formatted = format_source_problem(sp)
    stmt = str(formatted.statement_html)
    assert "\\(N\\)" in stmt
    assert "\\(b_i \\ (1 \\leq i \\leq N)\\)" in stmt
    assert "\\\\(" not in stmt
    assert "\\\\)" not in stmt
