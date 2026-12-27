"""A matplotlib backend for a Python session Makker runs: figures reach the user.

Agg draws them. `plt.show()` saves the open figures as PNG files into the folder
the environment variable MAKKER_FIGURES names, and closes them, as a notebook
does; Makker shows what lands there. In the REPL the same happens at the end of
each call, for figures the code left open and for a figure that is the call's
value. A process without that folder gets plain Agg.

On the import path of the session and of the Python processes it starts
(`MPLBACKEND=module://makker_figures`), so it stays within what any Python 3
and any matplotlib 3 has.
"""

import builtins
import itertools
import os
import time

from matplotlib._pylab_helpers import Gcf
from matplotlib.backends.backend_agg import FigureCanvasAgg as FigureCanvas  # noqa: F401
from matplotlib.figure import Figure

# Sharp on a screen that doubles pixels; a figure that asks for more keeps it.
_DPI = 200
_count = itertools.count(1)


def _title(figure):
    """What the figure calls itself: its title, or that of its first titled axes."""
    texts = [getattr(figure, "_suptitle", None)]
    texts += [getattr(axes, "title", None) for axes in figure.get_axes()]
    for text in texts:
        words = " ".join(text.get_text().split()) if text is not None else ""
        if words:
            return words
    return ""


def _save(figure, folder):
    if len(figure.get_children()) <= 1:
        return  # only its background: nothing was drawn
    # Sorts in the order made, across the processes that write here.
    name = f"{time.time_ns():020d}-{os.getpid()}-{next(_count)}"
    part = os.path.join(folder, name + ".part")
    figure.savefig(
        part,
        format="png",
        dpi=max(figure.get_dpi(), _DPI),
        bbox_inches="tight",
        metadata={"Title": _title(figure)},
    )
    os.replace(part, os.path.join(folder, name + ".png"))  # whole, or not there


def show(*args, **kwargs):
    """Hand the open figures to Makker and close them; stopped in the middle,
    also those not drawn yet, which the next call would draw otherwise."""
    folder = os.environ.get("MAKKER_FIGURES")
    for manager in Gcf.get_all_fig_managers():
        try:
            if folder:
                _save(manager.canvas.figure, folder)
        except KeyboardInterrupt:
            Gcf.destroy_all()
            raise
        finally:
            if folder:
                Gcf.destroy(manager)


def _after_eval(value):
    """The end of a call in the REPL: what `show` does, and the call's value too
    when it is a figure that is no longer open."""
    folder = os.environ.get("MAKKER_FIGURES")
    if not folder:
        return
    opened = [manager.canvas.figure for manager in Gcf.get_all_fig_managers()]
    show()
    if isinstance(value, Figure) and value not in opened:
        _save(value, folder)


_hooks = getattr(builtins, "__after_eval__", None)
if isinstance(_hooks, list):
    _hooks.append(_after_eval)
