"""What each slash command of the terminal UI does (``commands.py`` lists them; the ones
about the model are in ``model_switch.py``)."""

from __future__ import annotations

import asyncio
from functools import partial
from pathlib import Path

from makker.agent.added_dirs import AddDirError, add_dir, added_dirs
from makker.agent.skills import skill_sources, skill_states
from makker.context_panel import (
    context_report,
    render_context_markdown,
)
from makker.interfaces.tui.commands import (
    ALL_COMMANDS,
    find_command,
    needs_rest,
)
from makker.interfaces.tui.widgets import (
    MessageBlock,
)
from makker.open_file import open_path
from makker.paths import workspace_root
from makker.plugins.base import collect_skill_dirs
from makker.preview import shorten
from makker.session_host import HostBusy
from makker.trace import TraceLog
from makker.transcript import render_html, render_markdown


def _resolve_editor() -> list[str] | None:
    """The editor command for ``/memory edit``: ``$VISUAL``/``$EDITOR``, else
    a platform default, so the command works out of the box."""
    import os
    import shlex
    import shutil

    for var in ("VISUAL", "EDITOR"):
        if value := os.environ.get(var):
            if shutil.which(value):  # one program, whose path may have spaces
                return [value]
            # Not as a POSIX shell where a backslash separates folders.
            return [part.strip("\"'") for part in shlex.split(value, posix=os.sep == "/")]
    found = next((name for name in ("nano", "vim", "vi", "notepad") if shutil.which(name)), None)
    return [found] if found else None


class CommandHandlers:
    """The part of ``TUIApp`` that runs slash commands."""

    async def _handle_command(self, command: str) -> None:
        """Dispatch a slash command to its ``_command_<name>`` handler.

        The handler method is named by the spec (``SlashCommandSpec.handler_attr``),
        so declaring a spec in ``commands.py`` and defining the method here is all
        it takes to add a command.
        """
        head, _, tail = command.partition(" ")
        spec = find_command(head.lower())
        if spec is None:
            await self._note(f"unknown command: {head}. Try /help.")
            return
        arg = tail.strip()
        run = partial(getattr(self, spec.handler_attr), arg)
        if needs_rest(spec.name, arg):
            await self._at_rest(command, run)
        else:
            await self._attempt(run)

    async def _command_help(self, _arg: str) -> None:
        # Commands only; /skills lists the skills a message can call up.
        lines = [f"{spec.name:<16}{spec.description}" for spec in ALL_COMMANDS]
        await self._note("\n".join(lines))

    async def _command_transcript(self, arg: str) -> None:
        fmt = arg.lower()
        if fmt not in ("", "html", "md", "markdown"):
            await self._note("usage: /transcript [md]")
            return
        out = self._session.output_dir
        with TraceLog.open_readonly(self._session.state_dir / "trace.sqlite") as trace:
            events = trace.iter_events()
        if fmt in ("", "html"):
            target = out / "transcript.html"
            content = render_html(events, artifact_dirs=[out, out / "artifacts"])
        else:
            target = out / "transcript.md"
            content = render_markdown(events)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        open_path(target)
        await self._note(f"transcript written to {target}")

    async def _command_copy(self, _arg: str) -> None:
        await self._copy_last_assistant_message()

    async def _copy_last_assistant_message(self) -> None:
        """Copy the most recent assistant reply to the clipboard (OSC 52).

        A reliable alternative to mouse-selection when the terminal doesn't
        cooperate with Textual's text selection.
        """
        assistant_blocks = [
            block for block in self._log.query(MessageBlock) if block.has_class("assistant")
        ]
        if not assistant_blocks:
            await self._note("no assistant message to copy yet")
            return
        self.copy_to_clipboard(assistant_blocks[-1].content_text)
        await self._note("copied the last assistant message to the clipboard")

    async def _command_clear(self, _arg: str) -> None:
        await self._clear_visible_log()

    async def _command_quit(self, _arg: str) -> None:
        self.exit()

    async def _command_approval_mode(self, arg: str) -> None:
        if not arg:
            await self._note(
                f"approval mode is `{self._approval.mode.value}`. "
                "Usage: /approval-mode ask|workspace|auto"
            )
            return
        try:
            self._host.set_approval_mode(arg)
        except ValueError as exc:
            await self._note(str(exc))
            return
        await self._note(f"approval mode set to `{self._approval.mode.value}` for this session.")
        await self._auto_approve_pending_if_allowed()
        self._refresh_prompt_guide()

    async def _command_context(self, _arg: str) -> None:
        body = render_context_markdown(context_report(self._session.trace))
        await self._log.mount(MessageBlock("Context", "system", body, markdown=True))
        self._jump_to_latest()

    async def _command_study(self, arg: str) -> None:
        """Show the study this session is, brought up to date by its model."""
        if arg not in ("", "anew", "page"):
            await self._note("usage: /study [page | anew]")
            return
        # Beside a turn that runs: it takes up to a minute, and stops nothing.
        self.run_worker(self._show_study(arg), group="study", exclusive=True)

    async def _show_study(self, how: str) -> None:
        await self._note("Going through the session. This can take a minute.")
        try:
            # Asked for again, it is the same writing that is waited for.
            study = await asyncio.shield(self._host.write_study(anew=how == "anew"))
        except Exception as exc:
            await self._note(f"the study could not be written: {exc}")
            return
        body = study.text()
        if not body:
            await self._note("Nothing was tried yet.")
            return
        if how == "page":
            from makker.study_page import study_page

            target = self._session.output_dir / "study.html"
            page = await asyncio.to_thread(study_page, study, self._session)
            target.write_text(page, encoding="utf-8")
            open_path(target)
            await self._note(f"study written to {target}")
            return
        await self._log.mount(MessageBlock("Study", "system", body, markdown=True))
        self._jump_to_latest()

    async def _command_compact(self, _arg: str) -> None:
        """Summarize older turns of the live thread on request."""
        if not self._model_label or self._agent is None:
            await self._note("compacting needs an active model.")
            return
        self._busy = True
        self._cancel_requested = False
        self._cancel_rendered = False
        self._turn_worker = self.run_worker(
            self._run_compaction(), exclusive=True, group="turn", name="turn"
        )

    async def _run_compaction(self) -> None:
        self._set_status("compacting…")
        try:
            note, result = await self._host.compact()
        except asyncio.CancelledError:
            await self._note("Compaction cancelled.")
            raise
        except Exception as exc:
            await self._note(f"compaction failed: {exc}")
        else:
            if result is not None:
                self._refresh_context_status()
            await self._note(note)
        finally:
            await self._finish_turn()

    async def _command_add_dir(self, raw: str) -> bool | None:
        """Add a folder to the agent filesystem, or list the folders already added.

        With no argument, lists the folders added this session; with a path,
        records it so the file tools reach it. The real-path backend already
        reaches any absolute path, so the folder is usable on the next tool call.
        """
        if self._backend is None:
            await self._note("adding folders isn't available in this session.")
            return

        path = raw.strip().strip("\"'")
        if not path:
            dirs = added_dirs(self._backend)
            if dirs:
                lines = ["Added folders:"]
                lines += [f"  `{entry.path}`" for entry in dirs]
                await self._note("\n".join(lines))
            else:
                await self._note(
                    "usage: /add-dir <path>. Adds a folder the agent can read and edit."
                )
            return

        try:
            entry = add_dir(self._backend, path, workspace=workspace_root())
        except AddDirError as exc:
            await self._note(f"could not add folder: {exc}")
            return False

        await self._note(
            f"Added `{entry.path}`. The agent reads, greps, writes, and edits it "
            f"by its real absolute path in every tool."
        )

    def _memory_dir(self) -> Path:
        from makker.agent.memory import ensure_memory_dir
        from makker.paths import workspace_memory_dir

        return ensure_memory_dir(self._session.memory_dir(workspace_memory=workspace_memory_dir()))

    async def _command_memory(self, arg: str) -> None:
        """View workspace memory, one note, or open it in $EDITOR."""
        from makker.agent.memory import (
            memory_note_path,
            render_memory_overview,
        )

        memory_dir = self._memory_dir()
        head, _, rest = arg.partition(" ")
        head = head.strip()

        if head == "edit":
            await self._memory_edit(memory_dir, rest.strip())
            return
        if not head:
            body = render_memory_overview(memory_dir)
            await self._log.mount(MessageBlock("Memory", "system", body, markdown=True))
            self._jump_to_latest()
            return

        target = memory_note_path(memory_dir, head)
        if not target.exists():
            await self._note(f"no memory note named `{target.name}`. /memory lists them.")
            return
        body = target.read_text(encoding="utf-8")
        await self._log.mount(MessageBlock(target.name, "system", body, markdown=True))
        self._jump_to_latest()

    async def _memory_edit(self, memory_dir: Path, name: str) -> None:
        """Suspend the TUI and open a memory file in the user's editor."""
        import subprocess

        from makker.agent.memory import MEMORY_INDEX_FILENAME, memory_note_path

        target = memory_note_path(memory_dir, name) if name else memory_dir / MEMORY_INDEX_FILENAME
        if not target.exists():
            await self._note(f"no memory note named `{target.name}`. /memory lists them.")
            return
        editor = _resolve_editor()
        if not editor:
            await self._note(f"no editor found. Set $EDITOR, or open the file directly: {target}")
            return
        try:
            with self.suspend():
                subprocess.run([*editor, str(target)], check=False)
        except OSError as exc:
            await self._note(f"could not start `{editor[0]}` ({exc}). The file is {target}")
            return
        await self._note(f"edited `{target.name}`; the agent sees it from its next turn.")

    async def _command_mcp(self, _arg: str) -> None:
        statuses = self._host.mcp_servers
        lines = [f"- {status.line()}" for status in statuses] or [
            "None yet. Add one with `makker mcp add <name> -- <command>`."
        ]
        lines += ["", "Change them with `makker mcp`; a change counts from the next session."]
        await self._log.mount(
            MessageBlock("MCP servers", "system", "\n".join(lines), markdown=True)
        )
        self._jump_to_latest()

    async def _command_plugins(self, arg: str) -> None:
        action, _, target = arg.strip().partition(" ")
        target = target.strip()
        if action in ("add", "remove") and target:
            # Preparing a plugin can take minutes: the chat goes on meanwhile.
            await self._note(f"{'Adding' if action == 'add' else 'Removing'} {target}…")
            self.run_worker(self._change_plugins(action, target), name="plugins")
            return
        await self._show_plugins([])

    async def _change_plugins(self, action: str, target: str) -> None:
        from makker.plugins.folder import PluginError

        try:
            await self._host.change_plugins(**{action: target})
        except (PluginError, HostBusy) as exc:
            lines = [f"{str(exc)[:1].upper()}{str(exc)[1:]}.", ""]
        else:
            lines = [f"{'Added' if action == 'add' else 'Removed'} {target}.", ""]
        await self._show_plugins(lines)

    async def _show_plugins(self, lines: list[str]) -> None:
        from makker.plugins import listing

        entries = self._host.plugin_entries
        offers = {o.name: o for o in listing.offers(workspace_root(), entries)}

        def line(name: str) -> str:
            offer = offers.get(name)
            about = f"{offer.label}. {offer.description}" if offer else "not found"
            return f"- `{name}` {shorten(about, 100)}"

        lines += [line(name) for name in entries] or ["None in this session."]
        more = [name for name in offers if name not in entries]
        if more:
            lines += ["", "**Can be added**", *(line(name) for name in more)]
        lines += ["", "`/plugins add <name or folder>` and `/plugins remove <name>` change them."]
        await self._log.mount(MessageBlock("Plugins", "system", "\n".join(lines), markdown=True))
        self._jump_to_latest()

    async def _command_jobs(self, arg: str) -> None:
        from makker.jobs.manager import describe, read_jobs, request_stop

        workspace = workspace_root()
        action, _, job_id = arg.strip().partition(" ")
        if action == "stop" and job_id.strip():
            found = request_stop(workspace, job_id.strip())
            text = (
                f"Stopping {job_id.strip()}." if found else f"There is no job `{job_id.strip()}`."
            )
        else:
            jobs = read_jobs(workspace)
            mine = self._session.session_id
            shown = [job for job in jobs if job.running or job.session == mine]
            text = "\n".join(f"- {describe(job, workspace)}" for job in shown) or "No jobs."
        await self._log.mount(MessageBlock("Jobs", "system", text, markdown=True))
        self._jump_to_latest()

    async def _command_skills(self, _arg: str) -> None:
        sources = skill_sources(
            plugins=collect_skill_dirs(self._host.session_plugins),
            workspace=workspace_root(),
            user_skills=self._session.user_skills,
        )
        states = skill_states(sources)
        lines: list[str] = []
        for folder, label in reversed(sources):
            here = [state for state in states if state.skill.source == label]
            if not here and label not in ("User", "Project"):
                continue
            lines.append(f"**{label}** · `{folder}`")
            lines += [
                f"- `/{state.skill.name}` {shorten(state.skill.description, 90)}"
                + (f" *({state.note})*" if state.note else "")
                for state in here
            ] or ["- none yet"]
            lines.append("")
        lines.append(
            "Call one up with `/<name>`. Add your own with `makker skills add <folder>`, "
            "or ask Makker to turn this chat into a skill."
        )
        await self._log.mount(MessageBlock("Skills", "system", "\n".join(lines), markdown=True))
        self._jump_to_latest()
