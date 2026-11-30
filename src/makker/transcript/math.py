"""Math in transcript and report prose, read the way the web UI reads it.

Models write ``$…$``, ``$$…$$``, ``\\(…\\)`` and ``\\[…\\]``. A single-dollar pair
counts as math by pandoc's rule: no space just inside either dollar and no digit
right after the closing one, so "$5 and $10" and ``$HOME`` stay prose. Math alone on
its lines is a display block; elsewhere it is inline. Code spans and fences are
markdown's, so math rules never see them.

The terminal UI shows math as code, as written, so markdown cannot mangle it. Elsewhere
the TeX renders with the same KaTeX the web UI ships (``katex/katex.min.js``), run
in dukpy, to MathML: the browser lays it out with no script or font, so the
transcript and report stay single offline files under their script-free CSPs.
KaTeX escapes what it emits and, untrusted, renders no links.
"""

from __future__ import annotations

import html
import re
import threading
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import dukpy
    from markdown_it import MarkdownIt
    from markdown_it.rules_block import StateBlock
    from markdown_it.rules_core import StateCore
    from markdown_it.rules_inline import StateInline

KATEX_JS = Path(__file__).with_name("katex") / "katex.min.js"

# Whether prose has something that may be math, so text with no other markdown
# still goes through the markdown renderer.
MATH_HINT = re.compile(r"\\\(|\\\[|\$\$|\$(?=\S)[^$\n]*(?<=\S)\$(?![\d$])")

_DISPLAY_CLOSE = {"$$": "$$", "\\[": "\\]"}
_CLOSE = {**_DISPLAY_CLOSE, "\\(": "\\)"}


def _find_close(src: str, start: int, close: str, *, one_line: bool = False) -> int:
    """Index of ``close`` from ``start``, skipping backslash pairs, or -1."""
    j = start
    while j < len(src):
        if src.startswith(close, j):
            return j
        if src[j] == "\\":
            j += 1
        elif src[j] == "\n" and one_line:
            return -1
        j += 1
    return -1


def _math_inline(state: StateInline, silent: bool) -> bool:
    src, pos = state.src, state.pos
    if close := _CLOSE.get(src[pos : pos + 2]):
        end = _find_close(src, pos + 2, close)
        if end == -1:
            if close != "$$":
                return False
            # A stray $$ is text, so neither dollar can open math with a later one.
            if not silent:
                state.pending += "$$"
            state.pos += 2
            return True
        tex, after = src[pos + 2 : end], end + 2
    elif src[pos] == "$":
        end = _find_close(src, pos + 1, "$", one_line=True)
        if (
            end <= pos + 1
            or src[pos + 1].isspace()
            or src[end - 1].isspace()
            or src[end + 1 : end + 2] in tuple("0123456789$")
        ):
            return False
        tex, after = src[pos + 1 : end], end + 1
    else:
        return False
    if not tex.strip():
        return False
    if not silent:
        token = state.push("math_inline", "math", 0)
        token.content = " ".join(tex.split("\n"))
        token.markup = src[pos : pos + (2 if close else 1)]
    state.pos = after
    return True


def _math_block(state: StateBlock, start: int, end_line: int, silent: bool) -> bool:
    """``$$…$$`` or ``\\[…\\]`` opening a line and closing one, with no blank line
    between and nothing after the close; anything else is left to the inline rule."""
    if state.sCount[start] - state.blkIndent >= 4:
        return False
    pos = state.bMarks[start] + state.tShift[start]
    close = _DISPLAY_CLOSE.get(state.src[pos : pos + 2])
    if close is None:
        return False
    text = state.src[pos + 2 : state.eMarks[start]]
    line, parts = start, []
    while (end := _find_close(text, 0, close)) == -1:
        parts.append(text)
        line += 1
        if line >= end_line or state.isEmpty(line):
            return False
        text = state.src[state.bMarks[line] + state.tShift[line] : state.eMarks[line]]
    if text[end + len(close) :].strip():
        return False
    parts.append(text[:end])
    tex = "\n".join(parts).strip()
    if not tex:
        return False
    if not silent:
        token = state.push("math_block", "math", 0)
        token.block = True
        token.content = tex
        token.map = [start, line + 1]
    state.line = line + 1
    return True


def _math_as_code(state: StateCore) -> None:
    for token in state.tokens:
        if token.type == "math_block":
            token.type, token.tag, token.info = "fence", "code", "latex"
            token.content += "\n"
        for child in token.children or ():
            if child.type == "math_inline":
                child.type, child.tag = "code_inline", "code"
                child.content = f"{child.markup}{child.content}{_CLOSE.get(child.markup, '$')}"


def math_plugin(md: MarkdownIt, *, as_code: bool = False) -> None:
    """Parse math; ``as_code`` hands it on as code instead, for a terminal."""
    if as_code:
        md.core.ruler.push("math_as_code", _math_as_code)
    md.inline.ruler.before("escape", "math_inline", _math_inline)
    md.block.ruler.before(
        "fence",
        "math_block",
        _math_block,
        {"alt": ["paragraph", "reference", "blockquote", "list"]},
    )
    md.add_render_rule(
        "math_inline", lambda self, tokens, idx, options, env: render_tex(tokens[idx].content)
    )
    md.add_render_rule(
        "math_block",
        lambda self, tokens, idx, options, env: (
            f'<div class="math-display">{render_tex(tokens[idx].content, display=True)}</div>\n'
        ),
    )


_lock = threading.Lock()


@lru_cache(maxsize=1)
def _katex() -> dukpy.JSInterpreter:
    import dukpy

    js = dukpy.JSInterpreter()
    js.evaljs(
        "var module = {exports: {}}, exports = module.exports;\n" + KATEX_JS.read_text("utf-8")
    )
    js.evaljs("var katex = module.exports;")
    return js


@lru_cache(maxsize=1024)
def render_tex(tex: str, display: bool = False) -> str:
    """MathML for ``tex``; the source, marked, when it does not parse."""
    with _lock:
        out = _katex().evaljs(
            "try { katex.renderToString(dukpy.tex, {displayMode: dukpy.display, output: 'mathml',"
            " strict: false, maxSize: 20, throwOnError: true}) } catch (e) { null }",
            tex=tex,
            display=display,
        )
    if out is None:
        return f'<span class="math-error">{html.escape(tex, quote=False)}</span>'
    return out
