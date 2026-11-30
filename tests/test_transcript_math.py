"""Math in transcript and report prose (makker.transcript.math)."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from makker.transcript import html as transcript_html
from makker.transcript import report
from makker.transcript.markdown_html import render_markdown_html
from makker.transcript.math import KATEX_JS

WEBAPP = Path(__file__).resolve().parents[1] / "src/makker/interfaces/server/webapp"


def maths(out: str) -> list[str]:
    """Each rendered formula as "block" or "inline", in order."""
    return [
        "block" if 'display="block"' in m else "inline" for m in re.findall(r"<math[^>]*>", out)
    ]


@pytest.mark.parametrize(
    "md",
    [
        r"so \( x = \frac{\pi}{2} \approx 1.5708 \) here",
        "with $a_1 + b_1$.",
        r"so \[x\] holds",
        "$$x$$ and more",
        "a \\(x\nover lines\\) b",
    ],
)
def test_inline_math(md: str) -> None:
    assert maths(render_markdown_html(md)) == ["inline"]


@pytest.mark.parametrize(
    "md",
    [
        "Darcy:\n\\[ q = -\\frac{k}{\\mu}\\nabla p \\]\nwhere",
        "\\[\nE = mc^2\n\\]",
        "$$E = mc^2$$",
        "We have\n$$\n\\begin{aligned} a &= b \\\\[2pt] c &= \\$5 \\end{aligned}\n$$",
        r"\[ a \\ b \]",
        "1. Darcy:\n   \\[ q = -k \\nabla p \\]",
        "> \\[\n> a = b\n> \\]",
    ],
)
def test_display_math(md: str) -> None:
    out = render_markdown_html(md)
    assert maths(out) == ["block"]
    assert "math-error" not in out


def test_display_math_splits_its_paragraph() -> None:
    out = render_markdown_html("Darcy:\n\\[ q \\]\nwhere")
    assert out.startswith('<p>Darcy:</p>\n<div class="math-display">')
    assert out.endswith("</div>\n<p>where</p>\n")


@pytest.mark.parametrize(
    "md",
    [
        "It costs $5 and $10.",
        "Between $1,000-$2,000 a month.",
        "Pay $5/month or $50/year",
        "Set $HOME and $PATH first.",
        "Prices: $5, $6",
        "A lone $ sign",
        "Escaped \\$5 and \\$x\\$",
        "Not math: \\(unclosed",
        "Arrays \\[ start\n\nhere \\]",
        "a $$ b c$ d",
        "Use `$x$`, `\\(y\\)` and ``a ` $z$``",
        '```julia\nprintln("$x and $y$")\ns = "\\(a\\) \\[b\\]"\n```',
        "~~~sh\necho $HOME$PATH\n~~~",
    ],
)
def test_not_math(md: str) -> None:
    assert maths(render_markdown_html(md)) == []


def test_math_is_not_markdown() -> None:
    out = render_markdown_html("$a_1 + b_1 = c_1$ and \\(x_*\\)")
    assert maths(out) == ["inline", "inline"]
    assert "<em>" not in out


def test_tex_that_does_not_parse_shows_as_source() -> None:
    out = render_markdown_html(r"see \(\frac{a}{\) here")
    assert '<span class="math-error">\\frac{a}{</span>' in out


def test_tex_cannot_inject_markup() -> None:
    out = render_markdown_html(
        r"\(\text{<img src=x onerror=alert(1)>}\) and \(\href{javascript:alert(1)}{x}\)"
    )
    assert "<img" not in out
    assert "href=" not in out


def test_transcript_renders_math_in_plain_prose() -> None:
    out = transcript_html._render_prose(r"so \( x = \frac{\pi}{2} \) here")
    assert maths(out) == ["inline"]
    assert transcript_html._render_prose("It costs $5 and $10.").startswith(
        '<div class="prose-plain">'
    )


def test_report_narrative_renders_math() -> None:
    assert maths(report._render_narrative("Darcy:\n\\[ q = -k \\nabla p \\]")) == ["block"]


def test_katex_matches_the_web_ui() -> None:
    lock = json.loads((WEBAPP / "package-lock.json").read_text())
    web = lock["packages"]["node_modules/katex"]["version"]
    assert f'version:"{web}"' in KATEX_JS.read_text("utf-8"), (
        f"copy node_modules/katex/dist/katex.min.js {web} to {KATEX_JS.parent}"
    )


def test_terminal_shows_math_as_code() -> None:
    from makker.interfaces.tui.widgets import _link_friendly_parser

    md = "with $a_1 + b_1$, \\(x_*\\) and $5\n\n\\[\nq = -k \\nabla p\n\\]"
    tokens = _link_friendly_parser().parse(md)
    inline = [c for t in tokens for c in t.children or () if c.type == "code_inline"]
    assert [c.content for c in inline] == ["$a_1 + b_1$", "\\(x_*\\)"]
    fence = next(t for t in tokens if t.type == "fence")
    assert (fence.info, fence.content) == ("latex", "q = -k \\nabla p\n")
