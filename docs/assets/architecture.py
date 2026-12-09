"""Draw docs/assets/architecture-light.svg and architecture-dark.svg.

One layout, two palettes. Run it after changing the picture:

    uv run python docs/assets/architecture.py
"""

from __future__ import annotations

from html import escape
from pathlib import Path

HERE = Path(__file__).parent
W, H = 1300, 780
SANS = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

# Kinds of box: Makker's own, a plugin, and what is outside Makker (dashed).
# Folders on disk are plain. A kind is (fill, line), or (fill, line, title
# colour, line colour) for a filled box. Fills are see-through, so a page's own
# background shows through.
PALETTES = {
    "light": {
        "text": "#0f172a",
        "sub": "#4b5868",
        "group": "rgba(15,23,42,0.02)",
        "group_line": "#d3dadf",
        "arrow": "#7b8794",
        "makker": ("#003c65", "#003c65", "#ffffff", "#c9d8e6"),
        "plugin": ("rgba(5,129,79,0.06)", "#05814f"),
        "outside": ("rgba(255,255,255,0.6)", "#8a96a3"),
        "disk": ("rgba(15,23,42,0.04)", "#8a96a3"),
    },
    "dark": {
        "text": "#e6edf3",
        "sub": "#9aa6b2",
        "group": "rgba(255,255,255,0.025)",
        "group_line": "rgba(255,255,255,0.13)",
        "arrow": "#7d8894",
        "makker": ("#13507e", "#3f78a8", "#ffffff", "#d2deea"),
        "plugin": ("rgba(20,185,120,0.08)", "#14b978"),
        "outside": ("rgba(255,255,255,0.02)", "#7d8894"),
        "disk": ("rgba(255,255,255,0.05)", "#7d8894"),
    },
}

# Columns: the model and what reads the trace; the session; the plugins.
LEFT, LEFT_W = 24, 184
MID, MID_W = 248, 780
RIGHT, RIGHT_W = 1092, 184
PAD = 18  # inside a group, around its boxes


class Svg:
    def __init__(self, palette: dict) -> None:
        self.p = palette
        self.parts: list[str] = []

    def group(self, x, y, w, h, label) -> None:
        p = self.p
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
            f'fill="{p["group"]}" stroke="{p["group_line"]}"/>'
        )
        self.text(x + PAD, y + 26, label, size=12.5, weight=600, color=p["sub"], spacing=0.2)

    def box(self, x, y, w, h, kind, title, sub="", mono=False) -> None:
        fill, line, *colours = self.p[kind]
        title_colour, sub_colour = colours or (self.p["text"], self.p["sub"])
        dash = ' stroke-dasharray="5 4"' if kind == "outside" else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="4" '
            f'fill="{fill}" stroke="{line}" stroke-width="1.3"{dash}/>'
        )
        cx = x + w / 2
        lines = sub.split("\n") if sub else []
        # Centre the title and its lines together in the box.
        top = y + h / 2 - (15 + 15 * len(lines)) / 2 + 12
        self.text(cx, top, title, size=15, weight=600, color=title_colour, anchor="middle")
        for i, line_text in enumerate(lines):
            self.text(
                cx,
                top + 19 + 15 * i,
                line_text,
                size=12 if mono else 12.5,
                color=sub_colour,
                anchor="middle",
                mono=mono,
            )

    def text(
        self,
        x,
        y,
        content,
        size=12,
        weight=400,
        color=None,
        anchor="start",
        mono=False,
        spacing=0.0,
    ) -> None:
        family = MONO if mono else SANS
        extra = f' letter-spacing="{spacing}"' if spacing else ""
        self.parts.append(
            f'<text x="{x:g}" y="{y:g}" font-family="{family}" font-size="{size}" '
            f'font-weight="{weight}" fill="{color or self.p["text"]}" '
            f'text-anchor="{anchor}"{extra}>{escape(content)}</text>'
        )

    def arrow(self, points, both=False, label="", label_at=None) -> None:
        """A line through `points` with rounded corners and a tip at its end."""
        r = 8
        d = f"M{points[0][0]:g},{points[0][1]:g}"
        for (x0, y0), (x1, y1), (x2, y2) in zip(points, points[1:], points[2:], strict=False):
            # Stop short of the corner, then curve round it.
            ax = x1 - r * _sign(x1 - x0)
            ay = y1 - r * _sign(y1 - y0)
            bx = x1 + r * _sign(x2 - x1)
            by = y1 + r * _sign(y2 - y1)
            d += f" L{ax:g},{ay:g} Q{x1:g},{y1:g} {bx:g},{by:g}"
        d += f" L{points[-1][0]:g},{points[-1][1]:g}"
        start = ' marker-start="url(#tip)"' if both else ""
        self.parts.append(
            f'<path d="{d}" fill="none" stroke="{self.p["arrow"]}" stroke-width="1.5"'
            f' stroke-linejoin="round"{start} marker-end="url(#tip)"/>'
        )
        if label:
            lx, ly = label_at
            self.text(lx, ly, label, size=12, color=self.p["sub"], anchor="middle")

    def render(self) -> str:
        tip = (
            '<marker id="tip" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6.5" '
            'markerHeight="6.5" orient="auto-start-reverse">'
            f'<path d="M1,1 L9,5 L1,9 z" fill="{self.p["arrow"]}"/></marker>'
        )
        body = "\n  ".join(self.parts)
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {H}" '
            f'width="{W}" height="{H}" role="img" aria-label="How Makker is put together">\n'
            f"  <defs>{tip}</defs>\n  {body}\n</svg>\n"
        )


def _sign(v: float) -> int:
    return (v > 0) - (v < 0)


def _row(n: int, gap: float = 12) -> tuple[float, list[float]]:
    """Width and left edges of `n` boxes across the session's column."""
    w = (MID_W - 2 * PAD - (n - 1) * gap) / n
    return w, [MID + PAD + i * (w + gap) for i in range(n)]


def draw(palette: dict) -> str:
    s = Svg(palette)

    # The interfaces a session is used through.
    s.group(MID, 16, MID_W, 116, "Interfaces")
    ends = [
        ("Web UI", "makker"),
        ("Terminal UI", "makker tui"),
        ("Command line", "makker run"),
        ("Other agents", "makker mcp serve"),
    ]
    bw, xs = _row(len(ends))
    for x, (title, cmd) in zip(xs, ends, strict=True):
        s.box(x, 56, bw, 60, "makker", title, cmd, mono=True)
        s.arrow([(x + bw / 2, 116), (x + bw / 2, 176)])

    # The session: the loop, what it writes down, and what it is told.
    s.group(MID, 176, MID_W, 130, "Session")
    third, (loop, trace, context) = _row(3)
    s.box(loop, 216, third, 70, "makker", "Agent loop", "deepagents on LangGraph")
    s.box(trace, 216, third, 70, "makker", "Trace", "every message and call")
    s.box(
        context, 216, third, 70, "makker", "Context", "ground rules, plugin\nguides, skills, memory"
    )

    # The model.
    s.box(LEFT, 216, LEFT_W, 70, "outside", "Model", "any provider,\nor your own server")
    s.arrow([(LEFT + LEFT_W, 251), (loop, 251)], both=True)

    # Tools, and what outside Makker they reach.
    s.arrow([(MID + MID_W / 2, 306), (MID + MID_W / 2, 346)])
    s.group(MID, 346, MID_W, 232, "Tools")
    tools = [
        ("REPLs", "Julia and Python;\nstate kept, packages\ncompiled ahead"),
        ("Live figures", "stay open in the REPL;\nyou and the agent\nturn the same one"),
        ("Shell, files", "commands, read,\nedit, search"),
        ("Jobs", "long runs, queued\nby cores, past\nthe turn"),
        ("MCP tools", "from servers you\nor plugins add"),
    ]
    tw, xs = _row(len(tools))
    for x, (title, sub) in zip(xs, tools, strict=True):
        s.box(x, 386, tw, 84, "makker", title, sub)
    _, _, shell, jobs, mcp = xs
    s.box(
        shell, 506, jobs + tw - shell, 54, "outside", "Programs", "simulators, solvers, any command"
    )
    s.arrow([(shell + tw / 2, 470), (shell + tw / 2, 506)])
    s.arrow([(jobs + tw / 2, 470), (jobs + tw / 2, 506)])
    s.box(mcp, 506, tw, 54, "outside", "MCP servers", "local or remote")
    s.arrow([(mcp + tw / 2, 470), (mcp + tw / 2, 506)])

    # On disk.
    half, (a, b) = _row(2)
    s.group(MID, 622, MID_W, 142, "On disk")
    s.box(
        a,
        662,
        half,
        84,
        "disk",
        "Makker's data folder",
        "sessions and their traces, memory\n"
        "for each project, settings, your\n"
        "skills and plugins, prepared environments",
    )
    s.box(
        b,
        662,
        half,
        84,
        "disk",
        "The project folder",
        "your files, and what sessions made:\n"
        "results, pictures, films, reports;\n"
        ".makker/: settings, environments, jobs",
    )
    s.arrow([(b + half / 2, 578), (b + half / 2, 662)])
    # What reads the trace.
    s.box(
        LEFT,
        662,
        LEFT_W,
        84,
        "makker",
        "From the trace",
        "transcripts, reports,\nreview, evaluation",
    )
    s.arrow([(a, 704), (LEFT + LEFT_W, 704)])

    # Plugins: where they come from, not each one, so the picture keeps.
    s.group(RIGHT, 176, RIGHT_W, 402, "Plugins")
    kinds = [
        ("With Makker", "simulators and\nguides for a field"),
        ("Other agents'", "Claude Code and\nAgent Plugins folders"),
        ("Your own", "a folder you write"),
    ]
    for i, (title, sub) in enumerate(kinds):
        s.box(RIGHT + PAD, 216 + i * 82, RIGHT_W - 2 * PAD, 70, "plugin", title, sub)
    for i, line_text in enumerate(
        (
            "Each is a folder of",
            "guides and what they",
            "need: packages,",
            "programs, MCP servers.",
        )
    ):
        s.text(
            RIGHT + RIGHT_W / 2,
            486 + 17 * i,
            line_text,
            size=12.5,
            color=palette["sub"],
            anchor="middle",
        )
    between = (MID + MID_W + RIGHT) / 2
    s.arrow([(RIGHT, 251), (context + third, 251)], label="guides", label_at=(between, 243))
    s.arrow([(RIGHT, 533), (MID + MID_W, 533)], label="needs", label_at=(between, 525))

    # Key, beside the folders.
    for i, (kind, word) in enumerate(
        (
            ("makker", "Makker"),
            ("plugin", "a plugin"),
            ("outside", "outside Makker"),
            ("disk", "a folder"),
        )
    ):
        fill, line, *_ = palette[kind]
        dash = ' stroke-dasharray="3 2"' if kind == "outside" else ""
        y = 666 + i * 22
        s.parts.append(
            f'<rect x="{RIGHT + PAD}" y="{y}" width="14" height="14" rx="2.5" fill="{fill}" '
            f'stroke="{line}" stroke-width="1.3"{dash}/>'
        )
        s.text(RIGHT + PAD + 24, y + 11.5, word, size=12.5, color=palette["sub"])
    return s.render()


if __name__ == "__main__":
    for name, palette in PALETTES.items():
        (HERE / f"architecture-{name}.svg").write_text(draw(palette), encoding="utf-8")
        print(f"wrote architecture-{name}.svg")
