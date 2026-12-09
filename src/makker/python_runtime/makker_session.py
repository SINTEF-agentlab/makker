"""Run at the start of a Python session Makker runs, and again after a restart.

Figures reach the user whatever matplotlib backend the code picks. Makker's own
(makker_figures, which MPLBACKEND names) hands them over at the end of each
call, but code that picks another, as `matplotlib.use("Agg")` in a script
written for a machine without a screen does, never loads it. So at the end of
a call that has pyplot loaded without it, this loads makker_figures, whose own
hook takes over from then on, and hands over what that call left open.

Standard library only, and matplotlib is not loaded for it.
"""

import builtins
import sys


def _figures(value):
    if "matplotlib.pyplot" in sys.modules and "makker_figures" not in sys.modules:
        import makker_figures

        makker_figures._after_eval(value)


builtins.__after_eval__.append(_figures)
