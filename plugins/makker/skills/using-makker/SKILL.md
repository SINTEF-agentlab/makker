---
name: using-makker
description: Run simulations and other scientific computing in a Makker session, a persistent Julia and Python workspace with simulators, their guides, background jobs and live figures. Use when the user asks to simulate, model, solve or plot something numerically, to run a simulator, or names Makker.
---

# Working in a Makker session

The `makker` MCP server gives you one persistent session in the folder you are
working in. Code run there keeps its variables and loaded packages between
calls, and what is run is recorded for the user (`makker sessions`).

## Start

1. Call `read_guide` with no name. It lists the guides of the folder's
   simulator and plugins, the same ones Makker's own agent works from.
2. If the task needs a simulator or a program the session does not have, call
   `add_plugin`. Its description lists what can be added, and the folder keeps
   what you add.
3. Read the guide that matches the task before you write a simulator's API. Do
   not write one from memory: where the guide leaves a gap, check in the session
   (`@doc`, `methods`, `help`).

## Running code

- Julia runs through `run_julia` and Python through `run_python`, never as a
  separate `julia` or `python` process, which shares no state with the session
  and pays the compile time again.
- The first Julia call in a folder can take minutes: its environment is
  installed and compiled once.
- A call that runs long answers "still running". `julia_wait` collects the
  result and `julia_interrupt` stops the code, for Python calls too. Long
  simulations are normal: wait for them, do not start them again.
- A command that runs for minutes, such as a simulator's executable, goes
  through `start_job`. `wait_job` and `list_jobs` follow it.
- Print summaries, not whole arrays or logs.

## Figures

Make Julia figures with `plot_julia`. Its result names the saved PNG and a link
to the live, interactive figure. Give the user that link, or open it in your
browser pane if you have one. Drawing again with the same `slot` updates the
open page.

## When the tools are missing

The server is the command `makker mcp serve`. If it did not start, Makker is not
installed or not on `PATH`: `uv tool install --python 3.14 makker` installs it and
`makker setup` prepares the machine.
