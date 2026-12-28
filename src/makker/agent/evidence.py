"""The steps a page links to, put in the page itself.

A page of the agent's that tells what was found can link a statement to the step that shows
it, by the number ``history`` gives: ``#step-12``, or ``#step-<session>-12`` for a step of
another session. What is put in is what the trace holds, not what the agent says it holds,
so the file carries its proof wherever it goes: the code, the files of the session that it
ran, as they were then, and what came out. It is done only when the agent asks for it: a
page from elsewhere could link every step to have the session told to it.
"""

from __future__ import annotations

import html
import re
from collections.abc import Collection
from functools import cache
from pathlib import Path

from makker.paths import resolve_agent_path, workspace_root, write_text
from makker.session import Session, existing_output_dir, list_sessions
from makker.tool_labels import tool_label
from makker.trace.steps import AGENT, SUBAGENT, USER, Step, cut, read_steps, whole
from makker.transcript.embed import image_data_uri, inline_images
from makker.transcript.markdown_html import render_markdown_html

_LINK = re.compile(r"""(?<=["'=])#(step-(?:([\w-]+)-)?(\d+))\b""")
_START, _END = "<!-- steps, put in by Makker -->", "<!-- end of steps -->"
_PUT_IN = re.compile(f"{_START}.*?{_END}\n?", re.DOTALL)
_BODY_END = re.compile(r"</body>", re.IGNORECASE)
_WHO = {USER: "The user", AGENT: "The agent", SUBAGENT: "A subagent"}
# The tools that run what they are given, and those that write a file or change one.
_RUN = frozenset({"run_julia", "run_python", "plot_julia", "execute", "start_job"})
_WRITE = frozenset({"write_file", "edit_file", "delete"})
# The most of what a step was given (its code, a file it ran) and of its output, in characters.
_GIVEN, _OUTPUT = 40_000, 8_000


def attach(page: Path, session: Session) -> str:
    """Put the steps ``page`` links to at its end, in place of those put there before.
    Returns what the agent should know of it."""
    was = page.read_text(encoding="utf-8", errors="surrogateescape")
    text, n, missing = with_steps(was, session)
    if text != was:
        write_text(page, text, errors="surrogateescape")
    if missing:
        return f"There is no {', '.join(missing)}: `history` has the steps' numbers."
    if n:
        return f"The {n} steps it links to are in it now." if n > 1 else "The step is in it now."
    return (
        'It links no step: link each finding to the step that shows it (`<a href="#step-12">`, '
        "numbered as in `history`), and show it again."
    )


def with_steps(page: str, session: Session) -> tuple[str, int, list[str]]:
    """The text of ``page`` with the steps it links to at its end, how many they are, and
    the links that name none."""
    text = _PUT_IN.sub("", page)
    workspace = session.workspace or workspace_root()
    sessions = {info.session_id: info for info in list_sessions(session.state_dir.parent.parent)}

    @cache
    def steps(session_id: str) -> dict[int, Step]:
        return {step.id: step for step in read_steps(sessions[session_id].state_dir)}

    put_in, missing = [], []
    for name, of, number in dict.fromkeys(_LINK.findall(text)):
        if re.search(rf"""\bid=["']?{name}\b""", text):
            continue  # a place in the page itself
        whose = [sid for sid in sessions if sid.endswith(of)] if of else [session.session_id]
        step = steps(whose[0]).get(int(number)) if len(whose) == 1 else None
        if step is None:
            missing.append(name)
            continue
        made = existing_output_dir(whose[0], workspace) if of else session.output_dir
        folders = [*([made, made / "artifacts"] if made else []), workspace]
        ran = _ran(step, steps(whose[0]).values())
        files = _files(ran, steps(whose[0]).values(), workspace)
        put_in.append(_section(name, step, ran, files, folders))
    if put_in:
        block = (
            f"{_START}\n{_FRAME.read_text(encoding='utf-8')}\n{''.join(put_in)}</section>\n{_END}\n"
        )
        end = max((tag.start() for tag in _BODY_END.finditer(text)), default=len(text))
        text = text[:end] + block + text[end:]
    return text, len(put_in), missing


# What the steps are put in: how they look, and the box a link opens one in.
_FRAME = Path(__file__).with_name("evidence.html")


def _ran(step: Step, steps: Collection[Step]) -> Step:
    """The step with the code behind ``step``: the one that started the job, for one that
    waited for it. A session that is resumed counts its jobs anew, so it is the last."""
    job = str(step.args.get("job_id") or "")
    if step.kind != "wait_job" or not job:
        return step
    named = re.compile(rf"\b{re.escape(job)}\b")
    started = [
        was
        for was in steps
        if was.id < step.id
        and was.kind in _RUN
        and not was.failed
        and named.search(was.result or "")
    ]
    return started[-1] if started else step


def _files(step: Step, steps: Collection[Step], workspace: Path) -> list[tuple[str, str]]:
    """The files the session had written that ``step`` ran, and those they name in turn:
    what each is, and what it held.

    One that nobody has touched since is what ran. One that was changed later is put
    together from the session's own calls, as the last of them before ``step`` left it.
    """
    if step.kind not in _RUN:
        return []
    files: dict[Path, tuple[int, str]] = {}
    for was in steps:
        if was.id >= step.id:
            break
        path = resolve_agent_path(str(was.args.get("file_path") or ""), workspace=workspace)
        if was.kind not in _WRITE or was.result is None or was.failed or path is None:
            continue
        _, held = files.pop(path, (0, None))
        if was.kind == "write_file":
            files[path] = was.id, str(was.args.get("content") or "")
        elif was.kind == "edit_file" and held is not None:
            old, new = str(was.args.get("old_string")), str(was.args.get("new_string"))
            if old in held:  # or more than these calls has changed it, and nobody knows how
                files[path] = was.id, held.replace(old, new)
    ran_at = step.when.timestamp()
    ran: dict[Path, tuple[str, str]] = {}
    texts = [step.said]
    while texts:
        text = texts.pop()
        for path in files:
            if path in ran or not _names(text, path):
                continue
            number, held = files[path]
            title = f"{path.name}, as step {number} left it"
            if path.is_file() and path.stat().st_mtime < ran_at:
                title = f"{path.name}, as it was then"
                held = path.read_text(encoding="utf-8", errors="replace")
            ran[path] = title, held
            texts.append(held)
    return list(ran.values())


def _names(text: str, file: Path) -> bool:
    """Whether code names ``file``, or imports it."""
    ways = rf"(?<![\w-]){re.escape(file.name)}(?!\w)"
    if file.suffix == ".py":
        ways += rf"|\b(?:import|from)\s+{re.escape(file.stem)}\b"
    return re.search(ways, text) is not None


def _section(
    name: str, step: Step, ran: Step, files: list[tuple[str, str]], folders: list[Path]
) -> str:
    who = _WHO.get(ran.kind) or tool_label(ran.kind)
    said, about, result = map(for_others, (ran.said, ran.about, step.result or ""))
    at = f"{step.when:%d %b %Y %H:%M}"
    title = " · ".join(filter(None, (f"Step {step.id}", about, who, at)))
    if step.kind == USER:
        parts = [f'<pre class="prose">{_text(said, _GIVEN)}</pre>']
    elif step.is_message:
        parts = [for_others(inline_images(render_markdown_html(step.said), folders))]
    else:
        parts = [f"<pre>{_text(said.removeprefix(about), _GIVEN)}</pre>"]
    for file, held in files:
        code = f"<pre>{_text(for_others(held), _GIVEN)}</pre>"
        parts.append(f"<details><summary>{html.escape(file)}</summary>{code}</details>")
    if result:
        parts.append(f"<p>{'It failed' if step.failed else 'Output'}</p>")
        parts.append(f"<pre>{_text(result, _OUTPUT)}</pre>")
    for shot in dict.fromkeys([*ran.pictures, *step.pictures]):
        if data := image_data_uri(shot.path, folders):
            parts.append(f'<img alt="{html.escape(for_others(shot.caption))}" src="{data}">')
    body = "\n".join(parts)
    return f'<details id="{name}"><summary>{html.escape(title)}</summary>\n{body}\n</details>\n'


def _text(text: str, most: int) -> str:
    return html.escape(cut(text, most))


def for_others(text: str) -> str:
    """``text`` as a page can hold it that is sent on: with ``~`` for the user's folder."""
    home = Path.home()
    if home != Path(home.anchor):
        ways = {str(home), home.as_posix(), str(home).replace("\\", "\\\\")}
        text = re.sub(rf"(?:{'|'.join(map(re.escape, ways))})(?![\w-]|\.\w)", "~", text)
    return whole(text)
