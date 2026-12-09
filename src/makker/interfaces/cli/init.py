"""``makker init`` (and ``makker setup --sim``, once its alias), which is gone: it says what
to do instead."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from makker.workspace import toml_basic_string

# What it did for a folder, and where each of its options is now.
INSTEAD = (
    ("makker", 'Start in a folder (or `makker tui`, `makker run "<prompt>"`).'),
    ("makker plugins add {sim}", "Give the folder a plugin; a session can be asked too."),
    ("makker setup --with {sim}", "Compile its Julia packages ahead. Otherwise that happens"),
    ("", "behind the first session that uses them."),
)
OPTIONS = {
    "sysimage": "--sysimage: `makker sysimage build` builds the folder's system image.",
    "force": (
        "--force: delete the folder's .makker/julia-env; the next session makes its "
        "Julia environment anew."
    ),
    "source_path": (
        "--source-path: name the checkout in the folder's .makker/config.toml and "
        "agree to it with `makker plugins trust {sim}`; the next session develops "
        "it:\n\n      [plugin.{sim}]\n      source_path = {source_path}\n"
    ),
    "python": "--python: every session has a Python REPL.",
}


def run(argv: Sequence[str], command: str = "makker init") -> int:
    """Say what replaced ``makker init``. An error, so a script that calls it stops."""
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--sim")
    parser.add_argument("--source-path")
    for flag in ("--sysimage", "--force", "--python"):
        parser.add_argument(flag, action="store_true")
    args, _ = parser.parse_known_args(argv)
    # As a TOML string: a Windows path between double quotes needs its backslashes doubled.
    checkout = toml_basic_string(args.source_path or "<checkout>")
    named = {"sim": args.sim or "<name>", "source_path": checkout}
    rows = [(instead.format(**named), what) for instead, what in INSTEAD]
    width = max(len(instead) for instead, _ in rows)
    lines = [f"`{command}` is gone: a folder needs no step before a session.", ""]
    lines += [f"  {instead:<{width}}  {what}" for instead, what in rows]
    lines += [""] + [f"  {OPTIONS[o].format(**named)}" for o in OPTIONS if getattr(args, o)]
    print("\n".join(lines).rstrip(), file=sys.stderr)
    return 2
