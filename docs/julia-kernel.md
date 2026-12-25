# The REPL kernels

`src/makker/kernel/` supervises a session's Julia process and gives the
agent a persistent REPL: state, loaded packages, and compiled methods survive
across turns. The same package runs the Python REPL beside it
(`PythonKernel`, with `server.py` in place of `server.jl`), so most of this
page holds for both; it speaks of Julia where the two differ. Each REPL is started on its first call (`lazy.py`), or,
when a plugin brings Julia packages, as the session opens.

The package depends on the standard library and one module of Makker's
(`procgroup.py`, for process groups). Both servers use only their language's
standard library, so a project's environment needs no agent-specific
dependency, and the Python one runs in any Python 3.9 or newer.

## Why a custom kernel

The agent needs four things together: live streaming of output while a
solve runs, cooperative interrupts that do not kill the session, a
structured result per evaluation (ok, error, or interrupted, separate from
whatever was printed), and a process the supervisor can cheaply restart.
General-purpose kernels (Jupyter/IJulia) bring a protocol and dependency
footprint into every environment, while subprocess-per-eval loses all
state and pays a full compile each time. The kernel is the small middle:
one process, one socket, one protocol.

## Protocol

The supervisor launches `julia server.jl <port>` (or `python -u server.py
<port>`) with a token in the environment (`JK_TOKEN`) and accepts one loopback
TCP connection. Everything on it is a length-prefixed frame, an ASCII header
line followed by exactly that many payload bytes:

```
server -> supervisor   RDY <token> 0           handshake
                       OUT <stream> <n>        live stdout/stderr bytes
                       RES <id> <status> <n>   one result per eval (ok | err | int)
supervisor -> server   EXE <id> <n>            code to evaluate
                       INT <id> 0              interrupt eval <id>, if it is running
```

No payload travels as a bare line, so frames are binary-safe and
unbounded: a multi-megabyte error message needs no special casing.

Output capture is at the file-descriptor level: the server redirects fd 1
and 2 into in-process pipes, so prints from C and Fortran libraries inside
the solvers are captured, not just the language's own. Pump tasks forward
the bytes as `OUT` frames as they appear, which is what makes progress bars
stream live into the front end.

Ordering comes from TCP itself. After each eval the server flushes both
streams (including C stdio buffers), writes an in-process marker, and sends
`RES` only after the pumps have forwarded everything before the marker. The
supervisor therefore never stitches streams back together: by the time it sees
a result, all of that eval's output has already arrived. It stays small: one
reader task and one pending future per eval (`connection.py`).

## What a session starts with, and hooks

`KernelConfig.load` names Julia files the server includes before the handshake,
and again in the fresh process after a reset. One that fails is left out, and
the startup log says why.

Code in the session can ask to be called after each eval: `push!(AFTER_EVAL, f)`,
and `f` is given the eval's value (`nothing` for one that threw). The hooks run
before the eval's output is closed, so what one prints belongs to that eval, and
an interrupt reaches them as it reaches the eval. The Python server has the same
list as `__after_eval__`. It is how Makker shows the
[figures a call made](pictures.md).

`display(x)` of something that is text prints into the eval's output.

## Interrupts and threading

`interrupt()` delivers a catchable `InterruptException` to the running eval
(`KeyboardInterrupt` in Python), so a stuck simulation cancels while the session
and its loaded state survive. The kernel is spawned in its own process group so
the interrupt targets only the kernel, never the agent:

- **POSIX:** `SIGINT` to the kernel's process group (spawned with `start_new_session`, so the group is the kernel and any Distributed workers it added; an ensemble's workers see the cancel too).
- **Windows:** `CTRL_BREAK_EVENT` to the kernel's process group (spawned with
  `CREATE_NEW_PROCESS_GROUP`). There is no per-process `SIGINT` on Windows, but
  Julia's console handler turns Ctrl+Break into the *same* `InterruptException`
  when `exit_on_sigint` is false (server.jl sets it). It also reaches the kernel's
  `Distributed` workers, which share its group.

Two details make delivery reliable:

- The kernel always launches with an interactive thread (`--threads N,1`).
  That pins the eval loop to one thread while the output pumps (and the
  control reader) run on the default pool. Julia delivers the interrupt on
  the root task's thread, and a pump sharing that thread could swallow it
  inside one of its own uninterruptible windows.
- The result handoff runs with interrupts deferred, so a late interrupt cannot
  tear an eval's output apart from its result frame.

Cancelling an eval interrupts it in two steps, because the signal alone is not
reliable for an eval that is waiting. Julia raises the `InterruptException` in
whichever task is running on the eval's thread when the signal arrives, which
for a waiting eval (a `sleep`, a socket, a lock) can be another task, such as a
live plot server's handler. So the supervisor first sends `INT <id>`: a reader
task takes it in even while the eval runs and wakes the waiting eval with the
exception directly, then interrupts any `Distributed` workers (POSIX only). An
`INT` for an eval that has not started cancels it when it would start; one for
an eval that has finished is ignored. An eval still running a moment later is
computing, and only the signal reaches it, so the supervisor then sends that.
The Python server does the same: on `INT` it interrupts its main thread, where
evals run, and the signal that follows also reaches the processes the eval
started.

If a signal can't be delivered (e.g. no console to target on Windows) or the
eval ignores it, the supervisor falls back to a restart (the only case where
REPL state is lost).

`N` (the compute thread count) defaults to physical cores minus one and is set by
the `--threads` flag, `MAKKER_JULIA_THREADS` or the web UI's **Settings** (see
[configuration](configuration.md)); a threaded solver, such as Jutul's assembly
and preconditioner, uses those threads for a single solve. Evaluation runs use
the same default.

A pure no-allocation spin (`while true; end`) is uninterruptible on any
Julia configuration. If an interrupt cannot recover the eval within a
timeout, the supervisor restarts the process and reports whether session
state was preserved. The kernel counts the processes it has started
(`generation`) and records when and why the latest replaced the one before
(`last_restart`), so a front end can tell the user that their state is gone,
and why. Callbacks registered with `on_restart` hear of every restart, whatever
caused it, once the fresh process is ready. A callback can return an awaitable
that sets the fresh process up: other evals wait for it, even ones that were
already queued when the restart came, so none runs on a half-ready process.

## Lifecycle and limits

- Reset is restart by design: Julia cannot unload code, so `reset_julia`
  always starts a fresh process, on the same environment or, with
  `environment=`, on another (`reset_python` does the same for Python). The
  precompile caches and warm packages make that cheap (see
  [making a plugin](adding-a-simulator.md)). The session warms a fresh
  Julia process as it did the first (through `on_restart`), so the plugins'
  packages, HYPRE's thread count and the plotting names come back with it,
  before any other call runs.
- Ending a kernel (a reset, a restart, the session's close) also ends the
  programs its code started and left running, such as a simulator run as a
  child process. On POSIX the kernel's process group is killed, so a program
  started in a session of its own is not touched. On Windows the kernel and
  every process it starts are in one Job Object, which ends them all. Both
  happen too after a kernel that left by itself (`exit()`, a crash).
- Code runs with no source path, as at the Julia prompt, so a user's
  `include("file.jl")` resolves from the workspace (the process working
  directory), also from code the eval parses itself (`plot_julia`'s), rather
  than from the server script's own directory, which is where Julia would
  otherwise look.
- Result payloads (a value's text, or an error) are capped at 512 KiB, the
  size kept of printed output, keeping their start and end, so a pathological
  error message cannot balloon a frame and a long value reaches the model as
  long output does. Streamed output flows uncapped to live sinks, but
  the buffered copy that becomes the result keeps a bounded head and tail
  (512 KiB per stream) with an omission note, so a runaway print loop cannot
  grow harness memory while the user decides to cancel.
- If the process dies, every waiter fails fast with the reason the
  connection saw, and the startup log (`julia-startup.log`, or
  `python-startup.log`, in the session directory) keeps the process's own
  boot errors. A respawn first moves the last process's log to
  `julia-startup.prev.log`, so why that process went away is still readable
  after the restart.
- GLMakie needs a display even headless, so on a Linux machine without one the
  session starts a private Xvfb and passes it through `DISPLAY` (never
  `xvfb-run`, which would merge the process's stdout and stderr).
