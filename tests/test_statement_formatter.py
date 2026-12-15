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
