# Python kernel server (standard library only, Python 3.9 or newer). Shipped as
# a resource and run as
#   python -u server.py <control_port> [file...]      with env JK_TOKEN set
#
# Each file is run before the first eval, as server.jl includes its own.
#
# The Python end of the protocol server.jl speaks, frame for frame: one loopback
# TCP connection, each frame an ASCII header line "TYPE [args...] NBYTES\n"
# followed by exactly NBYTES raw payload bytes.
#
#   Python -> parent:  RDY <token> 0              handshake
#                      OUT <stdout|stderr> <n>    live output bytes
#                      RES <id> <ok|err|int> <n>  one result per eval
#   parent -> Python:  EXE <id> <n>               code to evaluate
#                      INT <id> 0                 interrupt eval <id>, if it runs
#
# Nothing is imported from outside the standard library and nothing is installed
# into the environment, so this runs in any Python: one made for the project, or
# one the user already has (a conda environment, a simulator's own interpreter).
#
# stdout/stderr are captured *in this process* at the fd level (dup2 onto pipes),
# so what C libraries and child processes write is included. Pump threads forward
# the bytes as OUT frames. After each eval the server writes a MARKER to both
# streams and sends RES only once the pumps have forwarded everything before it,
# so a result frame is always preceded by all the output its eval produced.
#
# Evaluation runs on the main thread, the only one Python raises
# KeyboardInterrupt on. The control reader and the pumps are threads of their
# own, so an INT is read while the eval it targets runs.
#
# Interrupts: on INT the reader signals the main thread itself, which reaches an
# eval that computes and one that waits in a system call alike. The parent
# follows up with SIGINT (CTRL_BREAK on Windows) to the process group, which also
# reaches the processes the eval started. Whichever comes first, the handler below
# raises KeyboardInterrupt, only while an eval is running, so a late signal cannot
# tear a result from its output or end the loop, and only once for each INT, so the
# second does not cut short the cleanup the first began. Python takes an interrupt between
# bytecodes: a long call inside C code is not stopped until it returns. CTRL_BREAK does
# not wake a wait (`time.sleep`), which an INT does.

import ast
import builtins
import contextlib
import faulthandler
import importlib
import inspect
import io
import linecache
import os
import queue
import re
import shlex
import signal
import socket
import subprocess
import sys
import threading
import tokenize
import traceback
import types

# Known edge, as in server.jl: an eval that prints these exact bytes releases the
# drain one step early.
MARKER = b"\x1e\x1eJK-EVAL-DONE\x1e\x1e"

# Byte cap on a result payload (a value's repr, or a traceback), the size the
# parent keeps of an eval's printed output, so a long value reaches the caller as
# long output does: whole up to this, then its start and end.
PAYLOAD_CAP = 512 * 1024

# A line that installs packages the way a notebook does: `%pip install x` or
# `!pip install x` (also `uv pip`). It becomes a call, so the rest of the code
# stays plain Python.
PIP_LINE = re.compile(r"([ \t]*)[%!][ \t]*(?:uv[ \t]+)?pip3?[ \t]+(.+?)[ \t]*$")
# And one that runs a script in the session, as a notebook's `%run file.py` does.
RUN_LINE = re.compile(r"([ \t]*)%run[ \t]+(.+?)[ \t]*$")
# Said with a syntax error on any other such line, which is not Python.
MAGIC_HINT = (
    "\nThis REPL runs plain Python. Of the notebook lines that start with % or !, "
    "only `%pip ...` and `%run file.py` work here; use `subprocess` for a shell command."
)

COMPILE_FLAGS = ast.PyCF_ALLOW_TOP_LEVEL_AWAIT

# What code in the session asks to have called after each eval, before the
# eval's output is closed: `__after_eval__.append(f)`, and `f` is given the value
# of the eval's last expression (None without one). It is how a plotting library
# shows the figures an eval left open, as a notebook does at the end of a cell.
AFTER_EVAL = []


class State:
    accept = False  # whether an interrupt may be raised in the main thread now
    raised = False  # whether one was, in the code that runs now
    current = None  # the id of the eval that is running
    cancelled = None  # the id of an eval interrupted before it started


STATE = State()
LOCK = threading.Lock()  # guards `current` and `cancelled` between the reader and the loop


def on_interrupt(signum, frame):
    if STATE.accept and not STATE.raised:
        STATE.raised = True
        raise KeyboardInterrupt


def interrupt_main_thread():
    """Deliver an interrupt to the main thread wherever it is: POSIX signals the
    thread, which also ends the system call it waits in; Windows raises SIGINT
    in-process, which sets the event its waits watch."""
    if hasattr(signal, "pthread_kill"):
        signal.pthread_kill(threading.main_thread().ident, signal.SIGINT)
    else:
        signal.raise_signal(signal.SIGINT)


def marker_prefix(tail):
    """How many trailing bytes of `tail` could be the start of a marker."""
    for k in range(min(len(tail), len(MARKER) - 1), 0, -1):
        if tail.endswith(MARKER[:k]):
            return k
    return 0


def cap_payload(text):
    data = text.encode("utf-8", "replace")
    if len(data) <= PAYLOAD_CAP:
        return data
    # A traceback ends with the error and a repr starts with the type, so keep
    # both ends and drop the middle.
    head = data[: PAYLOAD_CAP // 4].decode("utf-8", "ignore")
    tail = data[-(3 * PAYLOAD_CAP // 4) :].decode("utf-8", "ignore")
    dropped = len(data) - len(head.encode("utf-8")) - len(tail.encode("utf-8"))
    return (head + f"\n... ({dropped} bytes omitted) ...\n" + tail).encode("utf-8")


def value_repr(value):
    """REPL-style repr; "" for None so the parent can omit it."""
    if value is None:
        return ""
    try:
        return repr(value)
    except KeyboardInterrupt:
        raise
    except BaseException:
        return f"<{type(value).__name__}: value cannot be displayed as text>"


def ends_with_semicolon(code):
    """Whether code ends with `;` (a comment after it aside), which hides its
    value, as in IPython."""
    semi = False
    skip = (tokenize.NL, tokenize.NEWLINE, tokenize.COMMENT, tokenize.DEDENT, tokenize.ENDMARKER)
    try:
        for tok in tokenize.generate_tokens(io.StringIO(code).readline):
            if tok.type not in skip:
                semi = tok.string == ";"
    except (tokenize.TokenError, SyntaxError):
        return False
    return semi


def format_error(exc):
    """The traceback as the REPL prints it, without this server's own frames."""
    # The session's code is the first frame worth showing. An error from before
    # any of it ran (a syntax error, raised by the compiler) has no such frame
    # and is shown without a traceback.
    tb = exc.__traceback__
    while tb is not None and not tb.tb_frame.f_code.co_filename.startswith("<python-input-"):
        tb = tb.tb_next
    try:
        text = "".join(traceback.format_exception(type(exc), exc, tb)).rstrip("\n")
        if isinstance(exc, SyntaxError) and (exc.text or "").lstrip()[:1] in ("%", "!"):
            text += MAGIC_HINT
        return text
    except BaseException:
        # Error formatting must never break the eval loop.
        try:
            return f"{type(exc).__name__}: {exc}"
        except BaseException:
            return f"{type(exc).__name__} (could not be displayed)"


def words(args):
    """The words of a `%pip` or `%run` line, the same on every system: quotes
    group words and go, and a backslash stays, as in a Windows path."""
    lex = shlex.shlex(args, posix=True)
    lex.whitespace_split, lex.commenters, lex.escape = True, "", ""
    return list(lex)


def pip(args):
    """Run a pip command against this interpreter's environment.

    Through uv when the parent named one (JK_UV), which is much faster and needs
    no pip in the environment; else through the environment's own pip. Output
    goes to the eval like any other. A package installed this way can be
    imported straight away.
    """
    argv = words(args)
    uv = os.environ.get("JK_UV")
    if uv and argv:
        command = [uv, "pip", argv[0], "--python", sys.executable, *argv[1:]]
    else:
        command = [sys.executable, "-m", "pip", *argv]
    code = subprocess.call(command, stdin=subprocess.DEVNULL)
    importlib.invalidate_caches()
    if code != 0:
        raise RuntimeError(f"pip {' '.join(argv[:1])} failed (exit code {code})")


def parse(code, filename):
    """`code` as Python, and its syntax tree. A `%pip` or `%run` line becomes a
    call where Python stops at it, so one inside a string stays text."""
    lines = code.split("\n")
    while True:
        try:
            source = "\n".join(lines)
            return source, ast.parse(source, filename, "exec")
        except SyntaxError as exc:
            at = (exc.lineno or 0) - 1
            line = lines[at] if 0 <= at < len(lines) else ""
            for pattern, call in ((PIP_LINE, "__pip__"), (RUN_LINE, "__run__")):
                if match := pattern.match(line):
                    lines[at] = f"{match[1]}{call}({match[2]!r})"
                    break
            else:
                raise


class Session:
    """The persistent namespace, and how a piece of code runs in it."""

    def __init__(self):
        # A module of its own as `__main__`, so the user's names never meet this
        # server's, and what looks `__main__` up (pickle, inspect) finds theirs.
        self.module = types.ModuleType("__main__")
        self.module.__dict__["__builtins__"] = builtins
        sys.modules["__main__"] = self.module
        self.namespace = self.module.__dict__
        self.count = 0
        self.loop = None
        self.value = None  # of the last expression of the eval that just ran

    def run(self, code):
        """Run `code`; return the repr of its last expression ("" if none)."""
        self.count += 1
        filename = f"<python-input-{self.count}>"
        # Registered so a traceback can quote the lines of code that was never a
        # file (an entry with no mtime is left alone by `linecache.checkcache`).
        linecache.cache[filename] = (len(code), None, code.splitlines(True), filename)
        source, tree = parse(code, filename)
        last = None
        if tree.body and isinstance(tree.body[-1], ast.Expr) and not ends_with_semicolon(source):
            last = ast.Expression(tree.body.pop().value)
        if tree.body:
            self._exec(compile(tree, filename, "exec", flags=COMPILE_FLAGS))
        if last is None:
            return ""
        value = self._exec(compile(last, filename, "eval", flags=COMPILE_FLAGS))
        if value is not None:
            self.namespace["_"] = value
        self.value = value
        return value_repr(value)

    def run_file(self, args):
        """Run a script as `__main__` and keep its names, as `%run` does."""
        import runpy

        argv = words(args)
        saved, sys.argv = sys.argv, argv
        try:
            names = runpy.run_path(argv[0], run_name="__main__")
        finally:
            sys.argv = saved
        self.namespace.update((k, v) for k, v in names.items() if not k.startswith("__"))

    def _exec(self, code):
        result = eval(code, self.namespace)
        if code.co_flags & inspect.CO_COROUTINE:
            # Top-level `await`: the code compiled to a coroutine. One event loop
            # serves the whole session, so tasks left running carry over.
            import asyncio

            if self.loop is None:
                self.loop = asyncio.new_event_loop()
                asyncio.set_event_loop(self.loop)
            result = self.loop.run_until_complete(result)
        return result


def after_eval(session):
    value, session.value = session.value, None
    for hook in list(AFTER_EVAL):
        try:
            hook(value)
        except KeyboardInterrupt:
            raise
        except BaseException:
            traceback.print_exc()  # into this eval's output


def evaluate(session, eval_id, code):
    """Run one eval; return (status, payload). Interrupts are let in only here."""
    try:
        with LOCK:
            if STATE.cancelled == eval_id:
                return "int", ""  # an INT that came before its eval started
            STATE.current = eval_id
        try:
            STATE.raised, STATE.accept = False, True
            try:
                return "ok", session.run(code)
            finally:
                # The hooks are part of the eval, so an interrupt reaches them,
                # also the signal that follows one that stopped the code.
                STATE.raised = False
                after_eval(session)
        finally:
            STATE.accept = False
    except KeyboardInterrupt:
        return "int", ""
    except SystemExit as exc:
        # `exit()` also closes stdin, which the next `input()` would trip over.
        sys.stdin = open(os.devnull)  # noqa: SIM115 - it is the session's stdin
        code = "" if exc.code is None else f": {exc.code}"
        return "err", f"SystemExit{code} (the session keeps running)"
    except BaseException as exc:
        return "err", format_error(exc)


def main():
    port, load = int(sys.argv[1]), sys.argv[2:]
    token = os.environ.pop("JK_TOKEN", "")
    ctrl = socket.create_connection(("127.0.0.1", port))
    # One frame = one write below; without this, a small frame after another
    # unacknowledged one would stall on Nagle + delayed ACK.
    ctrl.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    wlock = threading.Lock()

    def sendframe(kind, args, body):
        head = " ".join((kind, *tuple(args), str(len(body)))) + "\n"
        with wlock:
            ctrl.sendall(head.encode("ascii") + body)

    requests = queue.Queue()

    # The control reader. Unknown frames are skipped whole, body included.
    def read_control():
        try:
            stream = ctrl.makefile("rb")
            while True:
                head = stream.readline()
                if not head:
                    break  # the parent closed the control socket
                parts = head.split()
                if len(parts) != 3:
                    continue
                eval_id = parts[1].decode("ascii", "replace")
                body = stream.read(int(parts[2]))
                if parts[0] == b"EXE":
                    requests.put((eval_id, body.decode("utf-8", "replace")))
                elif parts[0] == b"INT":
                    with LOCK:
                        if STATE.current == eval_id:
                            STATE.raised = False  # the parent asks again when one was caught
                            interrupt_main_thread()
                        else:
                            STATE.cancelled = eval_id  # not started yet, or finished
        except Exception:
            pass  # a torn connection ends the session as an EOF does
        finally:
            # The parent has gone, so nobody will read this eval's result or can
            # interrupt it: end the process now rather than when the code ends,
            # which for a simulation can be hours.
            if STATE.current is not None:
                os._exit(0)
            requests.put(None)

    drained = {"stdout": threading.Semaphore(0), "stderr": threading.Semaphore(0)}

    def pump(fd, stream):
        tail = b""
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            tail += chunk
            while True:
                at = tail.find(MARKER)
                if at < 0:
                    break
                if at:
                    sendframe("OUT", (stream,), tail[:at])
                tail = tail[at + len(MARKER) :]
                drained[stream].release()
            # Only bytes that could start a marker wait for the next chunk.
            n = len(tail) - marker_prefix(tail)
            if n:
                sendframe("OUT", (stream,), tail[:n])
                tail = tail[n:]

    try:
        import ctypes

        libc = ctypes.CDLL("ucrtbase" if os.name == "nt" else None)
    except Exception:
        libc = None

    # Close the eval's output: push everything (including C stdio buffers) into
    # the pipes, then wait until the pumps have forwarded up to the markers.
    def drain():
        for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
            with contextlib.suppress(Exception):
                stream.flush()
        if libc is not None:
            with contextlib.suppress(Exception):
                libc.fflush(None)
        os.write(1, MARKER)
        os.write(2, MARKER)
        drained["stdout"].acquire()
        drained["stderr"].acquire()

    # The process's own stdout and stderr stay open after the redirect below:
    # the parent tails them, and reads their closing as the process dying. A
    # crash inside native code prints where Python was to that stderr, which
    # the parent keeps as the kernel log and quotes on a death.
    own_stdout = os.dup(1)  # noqa: F841 - held open, never written
    crash_log = os.fdopen(os.dup(2), "w")
    # Only the crashed thread, and no C stack where that can be chosen (3.14+):
    # the parent quotes the end of this, and the code's own lines must fit in it.
    try:
        faulthandler.enable(file=crash_log, all_threads=False, c_stack=False)
    except TypeError:
        faulthandler.enable(file=crash_log, all_threads=False)

    # fd-level capture: from here on, everything written to fd 1/2 (by Python, by
    # C code, by child processes) lands in these pipes and is forwarded by the
    # pumps. stdin is the null device: nobody is there to answer a prompt.
    sys.stdout.flush()
    sys.stderr.flush()
    out_read, out_write = os.pipe()
    err_read, err_write = os.pipe()
    os.dup2(out_write, 1)
    os.dup2(err_write, 2)
    os.close(out_write)
    os.close(err_write)
    null = os.open(os.devnull, os.O_RDONLY)
    os.dup2(null, 0)
    os.close(null)
    # "\n" stays "\n": on Windows a text stream would write "\r\n" into the pipe.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="backslashreplace", newline="\n")

    # As in a REPL: imports resolve from the working directory, not from where
    # this file lives, and there are no command-line arguments.
    sys.path[0] = ""
    sys.argv = [""]
    builtins.__pip__ = pip
    builtins.__after_eval__ = AFTER_EVAL

    # What the parent wants in the session from its start: the files it named
    # after the port, each in a namespace of its own (what one leaves for the
    # session goes through builtins). One that fails says so in the startup log
    # and is left out.
    import runpy

    for file in load:
        try:
            runpy.run_path(file)
        except Exception:
            print(f"Could not load {file}:", file=crash_log)
            traceback.print_exc(file=crash_log)
            crash_log.flush()

    signal.signal(signal.SIGINT, on_interrupt)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, on_interrupt)

    for target, args in (
        (read_control, ()),
        (pump, (out_read, "stdout")),
        (pump, (err_read, "stderr")),
    ):
        threading.Thread(target=target, args=args, daemon=True).start()

    session = Session()
    builtins.__run__ = session.run_file
    sendframe("RDY", (token,), b"")

    while True:
        try:
            request = requests.get()
        except KeyboardInterrupt:
            continue  # stray interrupt between evals
        if request is None:
            break  # the parent went away
        eval_id, code = request
        try:
            status, payload = evaluate(session, eval_id, code)
        except KeyboardInterrupt:
            status, payload = "int", ""  # landed as the eval was leaving
        STATE.accept = False
        with LOCK:
            STATE.current = None
        # The code may have installed a handler of its own and left it.
        signal.signal(signal.SIGINT, on_interrupt)
        drain()
        sendframe("RES", (eval_id, status), cap_payload(payload))


main()
