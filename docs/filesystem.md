# The agent's filesystem

The agent touches files through the file tools (`read_file`, `write_file`,
`edit_file`, `delete`, `ls`, `glob`, `grep`), `execute` and its REPLs, and they
all operate on the real filesystem. The workspace backend
(`agent/backend.py:WorkspaceShellBackend`, assembled in
`agent/builder.py:build_backend`) runs in real-path mode: a relative path
resolves against the workspace (the session's project folder) and an absolute
path is used as-is. `run_julia`, `run_python` and `execute` resolve paths the
same way, since their working directory is the workspace too, so one string
names one file in every tool and the user can click any path the agent reports
to open it. The rule itself is `paths.py:resolve_agent_path`.

| What | Where | Access |
|---|---|---|
| workspace files | relative to the project folder, or their absolute path | read/write + shell |
| installed Julia package source | the real depot path (`pkgdir(<Pkg>)`) | read-only |
| the project's Python packages | `.makker/python-env/` | read/write |
| a `Pkg.develop` checkout | its real checkout path | read/write |
| agent memory | real files under the workspace state dir | read/write |
| skills | their real directories (package data and the user's skill folders) | read |
| added folders (`--add-dir`) | their real absolute path | read/write |

Everything is a real path. The file tools refuse to **write** into the shared
Julia depot (below). The shell has the project's Python environment first on
its path once the first `run_python` has made it, so `python`, `pip` and a
program a package installs are the project's there. Until then it refuses a bare
`python` or `pip` in a session with a Python REPL, and it always refuses a plain
`julia`: code runs in `run_python` or `run_julia`. `julia --project=<folder>`,
a Python named by its path, and any command in a [job](jobs.md) run as
written. A bare leading slash
(`/model.jl`) is the machine root, not the workspace, in every tool. One path
model across the file tools, the shell, and the REPLs means a path the agent
reads or writes is the same path it can hand to `run_julia` or `run_python`. The
`filesystem` eval suite checks this.

`include("file.jl")` inside `run_julia` and `plot_julia` resolves from the
workspace because the kernel runs code with no source path, as at the Julia
prompt (see [the REPL kernels](julia-kernel.md)). In `run_python`,
`runpy.run_path("file.py")` does the same.

## Package source is read-only

Installed Julia packages live in the shared depot
(`~/.julia/packages/<Pkg>/<hash>/`), which other projects share, so editing them
would corrupt those projects. The workspace backend is given the depot's
read-only roots (the registry `package_sources`, keyed by location) and refuses
`write_file`, `edit_file` and `delete` there, while reads and greps are unrestricted, which is
how the agent studies installed source. A `Pkg.develop` checkout lives outside
the depot, so it stays writable with no special-casing: location alone decides.

The agent finds a package's source with `pkgdir(<Pkg>)` in the Julia REPL and reads or
greps that real path (its `examples/`, `docs/`, `src/`); a package added
mid-session with `Pkg.add` is at its `pkgdir` path immediately and is covered by
the write-guard automatically.

## Memory and skills

Agent memory is real markdown under the workspace state dir
(`$XDG_DATA_HOME/makker/workspaces/<hash>/memory/`); the agent reads and
edits it at that real path, the `remember` tool writes there directly, and the
user can open the files. Ephemeral memory (used by the eval) is the same, in a
real temp directory that is discarded afterward.

Skills are read from their real directories. The bundled ones ship as package
data, so they resolve at a real site-packages path even from a `pip install`
with no repo checkout. The user's own are in `~/.agents/skills`, the state
home's `skills/`, and the workspace's `.agents/skills`. `skill_sources` returns
them all, lowest precedence first (last wins); see [Skills](skills.md).
