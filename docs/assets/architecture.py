"""Draw docs/assets/architecture-light.svg and architecture-dark.svg.

One layout, two palettes. Run it after changing the picture:

    uv run python docs/assets/architecture.py
"""

from __future__ import annotations

from html import escape
from pathlib import Path

HERE = Path(__file__).parent
W, H = 1240, 846
SANS = "Inter, -apple-system, 'Segoe UI', Helvetica, Arial, sans-serif"
MONO = "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace"

# Three kinds of box: Makker's own, a plugin, and what is outside Makker (dashed).
# Folders on disk are plain. Fills are see-through, so a page's own background
# shows through.
PALETTES = {
    "light": {
        "text": "#0f172a",
        "sub": "#526072",
        "group": "rgba(15,23,42,0.028)",
        "group_line": "rgba(15,23,42,0.12)",
        "arrow": "#7b8794",
        "makker": ("rgba(15,118,140,0.08)", "#1f8299"),
        "plugin": ("rgba(217,119,6,0.09)", "#d07a1c"),
        "outside": ("rgba(255,255,255,0.6)", "#8a96a3"),
        "disk": ("rgba(15,23,42,0.04)", "#8a96a3"),
    },
    "dark": {
        "text": "#e6edf3",
        "sub": "#9aa6b2",
        "group": "rgba(255,255,255,0.03)",
        "group_line": "rgba(255,255,255,0.11)",
        "arrow": "#7d8894",
        "makker": ("rgba(79,179,200,0.11)", "#4fb3c8"),
        "plugin": ("rgba(240,160,80,0.11)", "#e9a15a"),
        "outside": ("rgba(255,255,255,0.02)", "#7d8894"),
        "disk": ("rgba(255,255,255,0.05)", "#7d8894"),
    },
}

# Columns: the model and what reads the trace; the session; the plugins.
LEFT, LEFT_W = 24, 184
MID, MID_W = 248, 720
RIGHT, RIGHT_W = 1032, 184
PAD = 18  # inside a group, around its boxes


class Svg:
    def __init__(self, palette: dict) -> None:
        self.p = palette
        self.parts: list[str] = []

    def group(self, x, y, w, h, label) -> None:
        p = self.p
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="12" '
            f'fill="{p["group"]}" stroke="{p["group_line"]}"/>'
        )
        self.text(x + PAD, y + 26, label, size=12.5, weight=600, color=p["sub"], spacing=0.2)

    def box(self, x, y, w, h, kind, title, sub="", mono=False) -> None:
        fill, line = self.p[kind]
        dash = ' stroke-dasharray="5 4"' if kind == "outside" else ""
        self.parts.append(
            f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="8" '
            f'fill="{fill}" stroke="{line}" stroke-width="1.3"{dash}/>'
        )
        cx = x + w / 2
        lines = sub.split("\n") if sub else []
        # Centre the title and its lines together in the box.
        top = y + h / 2 - (15 + 15 * len(lines)) / 2 + 12
        self.text(cx, top, title, size=15, weight=600, anchor="middle")
        for i, line_text in enumerate(lines):
            self.text(
                cx,
                top + 19 + 15 * i,
                line_text,
                size=12 if mono else 12.5,
                color=self.p["sub"],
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

    # The session.
    s.group(MID, 176, MID_W, 196, "Session")
    half, (a, b) = _row(2)
    s.box(a, 216, half, 70, "makker", "Agent loop", "deepagents on LangGraph")
    s.box(b, 216, half, 70, "makker", "Context", "ground rules, plugin guides,\nskills, memory")
    third, xs = _row(3)
    small = [
        ("Trace", "every message and call"),
        ("Approval", "asks before it acts"),
        ("Checkpoints", "resume, switch model"),
    ]
    for x, (title, sub) in zip(xs, small, strict=True):
        s.box(x, 298, third, 58, "makker", title, sub)

    # The model.
    s.box(LEFT, 216, LEFT_W, 70, "outside", "Model", "any provider,\nor your own server")
    s.arrow([(LEFT + LEFT_W, 251), (a, 251)], both=True)

    # Tools, and what outside Makker they reach.
    s.arrow([(MID + MID_W / 2, 372), (MID + MID_W / 2, 412)])
    s.group(MID, 412, MID_W, 228, "Tools")
    tools = [
        ("REPLs", "Julia, Python,\nkept per session"),
        ("Shell, files", "commands, read,\nedit, search"),
        ("Jobs", "commands and long\nREPL calls"),
        ("MCP tools", "from servers you\nor plugins add"),
        ("Pictures", "plots, films and\npages for the user"),
    ]
    tw, xs = _row(len(tools))
    for x, (title, sub) in zip(xs, tools, strict=True):
        s.box(x, 452, tw, 76, "makker", title, sub)
    # Programs run from the shell and as jobs; MCP tools call their servers.
    shell, jobs, mcp = xs[1], xs[2], xs[3]
    s.box(
        shell, 564, jobs + tw - shell, 58, "outside", "Programs", "simulators, solvers, any command"
    )
    s.arrow([(shell + tw / 2, 528), (shell + tw / 2, 564)])
    s.arrow([(jobs + tw / 2, 528), (jobs + tw / 2, 564)])
    s.box(mcp, 564, tw, 58, "outside", "MCP servers", "local or remote")
    s.arrow([(mcp + tw / 2, 528), (mcp + tw / 2, 564)])

    # On disk.
    s.group(MID, 684, MID_W, 146, "On disk")
    s.box(
        a,
        724,
        half,
        88,
        "disk",
        "Makker's data folder",
        "sessions, memory for each project,\n"
        "settings, your skills and plugins,\n"
        "prepared environments",
    )
    s.box(
        b,
        724,
        half,
        88,
        "disk",
        "The project folder",
        "your files and what sessions made;\n"
        ".makker/: the project's settings,\n"
        "environments and jobs",
    )
    s.arrow([(b + half / 2, 640), (b + half / 2, 724)])
    # The trace, down the session's left side into the data folder.
    gutter = MID - 20
    s.arrow([(a, 327), (gutter, 327), (gutter, 752), (a, 752)])
    # What reads the trace.
    s.box(
        LEFT,
        724,
        LEFT_W,
        88,
        "makker",
        "From the trace",
        "transcripts, reports,\nreview, evaluation",
    )
    s.arrow([(a, 790), (LEFT + LEFT_W, 790)])

    # Plugins: where they come from, not each one, so the picture keeps.
    s.group(RIGHT, 176, RIGHT_W, 464, "Plugins")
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
    s.arrow([(RIGHT, 251), (b + half, 251)], label="guides", label_at=(between, 243))
    s.arrow([(RIGHT, 593), (MID + MID_W, 593)], label="needs", label_at=(between, 585))

    # Key, below the plugins.
    for i, (kind, word) in enumerate(
        (
            ("makker", "Makker"),
            ("plugin", "a plugin"),
            ("outside", "outside Makker"),
            ("disk", "a folder"),
        )
    ):
        fill, line = palette[kind]
        dash = ' stroke-dasharray="3 2"' if kind == "outside" else ""
        y = 728 + i * 22
        s.parts.append(
            f'<rect x="{RIGHT + PAD}" y="{y}" width="14" height="14" rx="3.5" fill="{fill}" '
            f'stroke="{line}" stroke-width="1.3"{dash}/>'
        )
        s.text(RIGHT + PAD + 24, y + 11.5, word, size=12.5, color=palette["sub"])
    return s.render()


if __name__ == "__main__":
    for name, palette in PALETTES.items():
        (HERE / f"architecture-{name}.svg").write_text(draw(palette), encoding="utf-8")
        print(f"wrote architecture-{name}.svg")
