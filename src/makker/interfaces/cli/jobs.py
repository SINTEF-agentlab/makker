"""``makker jobs`` subcommand: this workspace's jobs, from outside a session."""

from __future__ import annotations

import argparse
import shutil
import time

from makker.interfaces.cli._helpers import add_workspace_flags
from makker.jobs.manager import describe, jobs_dir, lost_note, read_jobs, request_stop, tail
from makker.paths import workspace_root


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="makker jobs",
        description=(
            "List the jobs started in this workspace: the commands that run in the "
            "background, with their state and output file. A job ends with the "
            "session that started it unless it was started to be kept."
        ),
    )
    parser.add_argument(
        "action",
        nargs="?",
        choices=("list", "stop", "log", "clear"),
        default="list",
        help=(
            "list (default): running jobs and the latest ended ones. "
            "stop <job>: end a running job and all it started. "
            "log <job>: print the end of a job's output. "
            "clear: delete the records and output of jobs that have ended."
        ),
    )
    parser.add_argument("job", nargs="?", help="A job id, as the list shows it (job-3).")
    parser.add_argument("--all", action="store_true", help="List every ended job too.")
    add_workspace_flags(parser)
    return parser


def run(args: argparse.Namespace) -> int:
    workspace = workspace_root()
    jobs = read_jobs(workspace)
    if args.action in ("stop", "log"):
        job = next((job for job in jobs if job.id == args.job), None)
        if job is None:
            print(f"error: there is no job `{args.job}` here. `makker jobs` lists them.")
            return 2
        if args.action == "log":
            print(tail(job, 20_000) or "(no output yet)")
            return 0
        if lost := lost_note(job, workspace):
            print(lost)
            return 1
        if not job.running:
            print(f"{job.id} had already ended ({job.state.replace('_', ' ')}).")
            return 0
        request_stop(workspace, job.id)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            job = next(j for j in read_jobs(workspace) if j.id == args.job)
            if not job.running:
                break
            time.sleep(0.2)
        print(describe(job, workspace))
        return 0 if not job.running else 1
    if args.action == "clear":
        ended = [job for job in jobs if not job.running]
        for job in ended:
            shutil.rmtree(jobs_dir(workspace) / job.id.removeprefix("job-"), ignore_errors=True)
        print(f"Cleared {len(ended)} ended job{'' if len(ended) == 1 else 's'}.")
        return 0
    running = [job for job in jobs if job.running]
    ended = [job for job in jobs if not job.running]
    shown = running + (ended if args.all else ended[-10:])
    if not shown:
        print("No jobs in this workspace.")
        return 0
    for job in sorted(shown, key=lambda job: int(job.id.removeprefix("job-"))):
        print(describe(job, workspace))
    if len(shown) < len(jobs):
        print(f"({len(jobs) - len(shown)} older ended jobs not shown; --all lists them.)")
    return 0
