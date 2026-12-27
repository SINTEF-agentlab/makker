"""The steps in which Julia gets ready, and how what it prints tells of them."""

from __future__ import annotations

import re

from makker.progress import Progress

INSTALLING = "Installing Julia packages"
COMPILING = "Compiling Julia packages"
# Both, by whoever does it first for all on the machine: another session, or Makker
# itself behind the window.
PREPARING = "Preparing Julia packages"
STARTING = "Starting Julia"
LOADING = "Loading Julia packages"
WARMING = "Warming up Julia"

# What the precompile step says first (``env_setup``), and Julia after it.
TO_COMPILE = "To compile:"
_TO_COMPILE = re.compile(rf"{TO_COMPILE} (.+)$")
_COMPILES = re.compile(r"\s*Precompiling \w+\.\.\.")
# Julia's line for a package it is through with: "  1.2 s  ✓ Makie". One for an
# extension ("Makie → SomeExt") is not of the packages counted.
_THROUGH_WITH = re.compile(r"\s*(?:[\d.]+ m?s\s+)?[✓✗?] (\w+)[^→]*$")
# Pkg's list of all it changed in the environment, a line for each of hundreds.
_LISTED = re.compile(r"[\s⌃⌅]*\[[0-9a-f]{8}\] ")


def hear(progress: Progress, line: str) -> None:
    """Take a line of what Julia prints as it installs and compiles packages."""
    line = line.rstrip()
    if not line or _LISTED.match(line):
        return
    if counted := _TO_COMPILE.match(line):
        progress.step(COMPILING, counted[1].split())
    elif _COMPILES.match(line):
        progress.step(COMPILING)
    else:
        through = _THROUGH_WITH.match(line)
        progress.say(line, through=through[1] if through else "")
