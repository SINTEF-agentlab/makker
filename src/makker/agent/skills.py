"""Where a session's skills come from, what each one is called, and what is wrong with one.

Skills come from these folders, lowest precedence first; on a name clash the later
folder's skill wins, as in deepagents' ``SkillsMiddleware``:

- Built-in: the skills every session has.
- Plugins: each plugin's own, under its title (the agent builder appends them).
- Agents: ``~/.agents/skills``, the folder other agents and ``npx skills add -g``
  share.
- User: ``state_home()/skills``, the user's own Makker skills.
- Project: ``<workspace>/.agents/skills``, skills that belong to the folder and can
  be committed with it (``.makker/`` ignores itself in git, so they can't go there).

A user turns a skill off by name (``disabled_skills`` in the user config). This
module parses a ``SKILL.md`` the way deepagents does, so the skills listed here
are the ones the agent gets. It is kept apart from the agent builder so a front
end that only lists skills (the MCP server, ``makker skills``) need not import
the agent stack.
"""

from __future__ import annotations

import re
import shutil
import stat
import tempfile
import zipfile
import zlib
from collections.abc import Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from makker.paths import SHARED_SKILLS_DIR, state_home, workspace_root
from makker.settings_files import SettingsFileError, put_name
from makker.user_config import change_user_config, load_user_config

AGENTS_SKILLS = Path(".agents", "skills")
SKILL_FILE = "SKILL.md"

# deepagents' parse rules (``deepagents.middleware.skills``), which follow the
# Agent Skills specification; a test checks the two agree.
_FRONTMATTER = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)
_MAX_FILE = 10 * 1024 * 1024
_MAX_NAME = 64
_MAX_DESCRIPTION = 1024
_MAX_COMPATIBILITY = 500
# An installed skill or zip larger than this is refused.
_MAX_INSTALL = 50 * 1024 * 1024

Source = tuple[str, str]  # (folder, label)


def agents_skills_home() -> Path:
    """``~/.agents/skills``. A function, so tests can point it elsewhere."""
    return Path.home() / AGENTS_SKILLS


def user_skills_dir() -> Path:
    return state_home() / "skills"


def project_skills_dir(workspace: Path | None = None) -> Path:
    return (workspace or workspace_root()) / AGENTS_SKILLS


def skill_sources(
    *,
    plugins: Iterable[Source] = (),
    workspace: Path | None = None,
    user_skills: bool = True,
) -> list[Source]:
    """The skill folders, lowest precedence first, as ``SkillsMiddleware`` sources.

    The user's folders are listed whether or not they exist yet: the middleware
    lists them again every turn, so one made mid-session counts from the next
    message. ``user_skills=False`` leaves them out (evals, so a developer's own
    skills don't change what is measured).
    """
    sources: list[Source] = [(str(SHARED_SKILLS_DIR), "Built-in")]
    sources += [source for source in plugins if source not in sources]
    if user_skills:
        shared, project = agents_skills_home(), project_skills_dir(workspace)
        sources += [(str(shared), "Agents"), (str(user_skills_dir()), "User")]
        # Started in the home folder, the project's folder is the shared one.
        if project.resolve() != shared.resolve():
            sources.append((str(project), "Project"))
    return sources


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path  # its SKILL.md
    source: str = ""  # the label of the folder it is in
    # Why the agent doesn't get it, or None when it loads.
    error: str | None = None
    # What the specification faults in it; it loads all the same.
    problems: tuple[str, ...] = ()
    # False for a skill only the user calls up (``disable-model-invocation: true``):
    # the agent isn't offered it, and ``/name`` still pins it.
    model_invocable: bool = True


def _timestamp(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> Any:
    """A date that is none (``2026-13-45``) stays text. PyYAML raises ``ValueError``
    for it, which deepagents' loader does not catch: every turn would fail."""
    try:
        return loader.construct_yaml_timestamp(node)
    except ValueError:
        return loader.construct_scalar(node)


yaml.SafeLoader.add_constructor("tag:yaml.org,2002:timestamp", _timestamp)


def read_skill(skill_md: Path, source: str = "") -> Skill:
    """One ``SKILL.md``, parsed as deepagents parses it, with what is wrong with it."""

    folder = skill_md.parent.name

    def failed(error: str) -> Skill:
        return Skill(folder, "", skill_md, source, error=error)

    try:
        if skill_md.stat().st_size > _MAX_FILE:
            return failed("SKILL.md is larger than 10 MB")
        # Bytes decoded as deepagents does, without newline translation.
        text = skill_md.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return failed("SKILL.md is not UTF-8 text")
    except OSError as exc:
        return failed(f"SKILL.md can't be read ({exc.strerror or exc})")
    match = _FRONTMATTER.match(text)
    if match is None:
        return failed("no frontmatter (a `---` block at the top with name and description)")
    try:
        meta = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return failed("the frontmatter isn't valid YAML (try quoting the description)")
    if not isinstance(meta, dict):
        return failed("the frontmatter isn't a list of `key: value` fields")
    name = str(meta.get("name", "")).strip()
    description = str(meta.get("description", "")).strip()
    if not name or not description:
        return failed(f"no {'name' if not name else 'description'} in the frontmatter")

    problems: list[str] = []
    if name_problem := _name_problem(name):
        problems.append(name_problem)
    elif name != folder:
        problems.append(f"the name doesn't match its folder ({folder!r})")
    if len(description) > _MAX_DESCRIPTION:
        problems.append(f"the description is over {_MAX_DESCRIPTION} characters; the rest is cut")
        description = description[:_MAX_DESCRIPTION]
    compatibility = str(meta.get("compatibility", "")).strip()
    if len(compatibility) > _MAX_COMPATIBILITY:
        problems.append(f"compatibility is over {_MAX_COMPATIBILITY} characters; the rest is cut")
    hidden = str(meta.get("disable-model-invocation", "")).strip().lower() == "true"
    return Skill(
        name, description, skill_md, source, problems=tuple(problems), model_invocable=not hidden
    )


def _name_problem(name: str) -> str | None:
    if len(name) > _MAX_NAME:
        return f"the name is over {_MAX_NAME} characters"
    valid = all(c == "-" or (c.isalpha() and c.islower()) or c.isdigit() for c in name)
    if not valid or name.startswith("-") or name.endswith("-") or "--" in name:
        return "the name should be lowercase letters, digits and single hyphens"
    return None


def scan_skills(sources: Iterable[Source]) -> list[Skill]:
    """Every skill folder in ``sources``, in source order, whether it loads or not."""
    found: list[Skill] = []
    for folder, label in sources:
        root = Path(folder)
        if not root.is_dir():
            continue
        for path in sorted(root.glob(f"*/{SKILL_FILE}")):
            found.append(read_skill(path, label))
    return found


def disabled_skills() -> frozenset[str]:
    """The skills turned off. A config file that doesn't parse turns none off."""
    try:
        return frozenset(load_user_config().disabled_skills)
    except SettingsFileError:
        return frozenset()


def winning_skills(skills: Iterable[Skill]) -> list[Skill]:
    """The skills that load, the last of each name winning (in the first one's place)."""
    winners: dict[str, Skill] = {}
    for skill in skills:
        if skill.error is None:
            winners[skill.name] = skill
    return list(winners.values())


def skill_index(
    *,
    plugins: Iterable[Source] = (),
    workspace: Path | None = None,
    user_skills: bool = True,
) -> list[Skill]:
    """The skills the agent gets, by the name and description they declare."""
    return skills_in_use(
        skill_sources(plugins=plugins, workspace=workspace, user_skills=user_skills)
    )


def skills_in_use(sources: Iterable[Source]) -> list[Skill]:
    """The skills a session over ``sources`` loads: the winners that are not turned off."""
    disabled = disabled_skills()
    return [s for s in winning_skills(scan_skills(sources)) if s.name not in disabled]


@dataclass(frozen=True)
class SkillState:
    """A skill as the user's lists show it: whether it is on, and what it shadows."""

    skill: Skill
    enabled: bool
    replaced_by: str | None  # the label of the folder whose skill of this name is used
    replaces: tuple[str, ...]  # the labels of the folders whose skill of this name it hides

    @property
    def note(self) -> str:
        """The state in a few words, or nothing for a skill that is simply on."""
        skill = self.skill
        if skill.error is not None:
            return f"not loaded: {skill.error}"
        if not self.enabled:
            return "off"
        if self.replaced_by:
            return f"replaced by the {self.replaced_by} one"
        if self.replaces:
            return f"replaces the {' and '.join(self.replaces)} one"
        return skill.problems[0] if skill.problems else ""


def skill_states(sources: Sequence[Source]) -> list[SkillState]:
    """Every skill in ``sources``, loadable or not, with its state, in source order."""
    skills = scan_skills(sources)
    winners = {skill.name: skill for skill in winning_skills(skills)}
    off = disabled_skills()
    states = []
    for skill in skills:
        winner = winners.get(skill.name)
        loads = skill.error is None
        states.append(
            SkillState(
                skill,
                enabled=skill.name not in off,
                replaced_by=winner.source if loads and winner is not skill else None,
                replaces=tuple(
                    other.source
                    for other in skills
                    if loads
                    and winner is skill
                    and other is not skill
                    and other.name == skill.name
                    and other.error is None
                ),
            )
        )
    return states


def pinned_skill_names(prompt: str) -> list[str]:
    """The skills a message calls up by name at its start: ``/calibrate fit this well``.

    deepagents pins each named skill that is loaded and skips any other name, so
    a message that only starts with a path (``/tmp/x is empty``) pins nothing.
    """
    names: list[str] = []
    for token in prompt.split():
        name = token[1:]
        if not token.startswith("/") or not name or "/" in name or "\\" in name:
            break
        names.append(name)
    return names


# Changing the user's skills: `makker skills` and the web UI's Skills dialog.


class SkillInstallError(Exception):
    """A skill that can't be installed, with the reason in words for the user."""


@contextmanager
def _placing(dest_root: Path, what: str) -> Iterator[Path]:
    """A folder to put skills in. They land in ``dest_root`` once all are whole."""
    try:
        dest_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".installing-", dir=dest_root) as staging:
            yield Path(staging)
            for folder in list(Path(staging).iterdir()):
                folder.rename(dest_root / folder.name)
    except OSError as exc:
        raise SkillInstallError(f"couldn't save {what}: {exc}") from exc


def install_skills(source: Path, dest_root: Path) -> list[Skill]:
    """Copy the skill(s) at ``source`` into ``dest_root``, each in a folder named for it.

    ``source`` is a skill folder, a folder of skill folders, a ``.zip`` holding
    either, or a lone ``SKILL.md``. Every skill is checked first and nothing is
    copied unless all of them load and none is already installed there.
    """
    if not source.exists():
        raise SkillInstallError(f"{source} doesn't exist")
    with tempfile.TemporaryDirectory(prefix="makker-skill-") as tmp:
        if source.is_file() and source.suffix.lower() == ".zip":
            source = _unzip(source, Path(tmp))
        if source.is_file():
            if source.name != SKILL_FILE:
                raise SkillInstallError(f"expected a folder, a .zip or a {SKILL_FILE}")
            skills = [(read_skill(source), None)]
        else:
            skills = [(read_skill(path), path.parent) for path in _skill_files(source)]
        if not skills:
            raise SkillInstallError(f"no {SKILL_FILE} in {source} or the folders inside it")
        names = [skill.name for skill, _ in skills]
        if twice := sorted({name for name in names if names.count(name) > 1}):
            raise SkillInstallError(f"more than one skill here is named {twice[0]!r}")
        for skill, folder in skills:
            # Named within what the user handed over, not by a temporary path.
            where = SKILL_FILE if folder is None else f"{folder.name}/{SKILL_FILE}"
            if skill.error is not None:
                raise SkillInstallError(f"{where}: {skill.error}")
            if problem := _name_problem(skill.name):
                raise SkillInstallError(f"{where}: {problem}")
            if (dest_root / skill.name).exists():
                raise SkillInstallError(
                    f"a skill named {skill.name!r} is already in {dest_root}; remove it first"
                )
        with _placing(dest_root, ", ".join(names)) as staging:
            for skill, folder in skills:
                if folder is None:
                    (staging / skill.name).mkdir()
                    shutil.copyfile(skill.path, staging / skill.name / SKILL_FILE)
                else:
                    ignore = shutil.ignore_patterns(".git")
                    shutil.copytree(folder, staging / skill.name, ignore=ignore)
        return [read_skill(dest_root / name / SKILL_FILE) for name in names]


def write_skill(dest_root: Path, name: str, description: str, body: str) -> Skill:
    """Save a new skill written in a form: its ``SKILL.md`` in ``dest_root/name``."""
    name, description = name.strip(), " ".join(description.split())
    if problem := _name_problem(name):
        raise SkillInstallError(problem)
    if not description:
        raise SkillInstallError("a skill needs a description: what it does and when to use it")
    if (dest_root / name).exists():
        raise SkillInstallError(f"a skill named {name!r} is already in {dest_root}")
    fields = {"name": name, "description": description}
    meta = yaml.safe_dump(fields, sort_keys=False, allow_unicode=True, width=10_000)
    with _placing(dest_root, name) as staging:
        (staging / name).mkdir()
        text = f"---\n{meta}---\n\n{body.strip()}\n"
        (staging / name / SKILL_FILE).write_text(text, encoding="utf-8")
    return read_skill(dest_root / name / SKILL_FILE)


def _skill_files(folder: Path) -> list[Path]:
    """The ``SKILL.md`` of ``folder`` itself, else of each folder directly inside it."""
    own = folder / SKILL_FILE
    if own.is_file():
        return [own]
    return sorted(folder.glob(f"*/{SKILL_FILE}"))


def _unzip(archive: Path, into: Path) -> Path:
    """Extract ``archive`` after refusing paths that would land outside ``into``."""
    try:
        with zipfile.ZipFile(archive) as zf:
            members = zf.infolist()
            if sum(m.file_size for m in members) > _MAX_INSTALL:
                raise SkillInstallError(f"{archive.name} unpacks to more than 50 MB")
            for member in members:
                parts = Path(member.filename).parts
                unsafe = member.filename.startswith(("/", "\\")) or ".." in parts
                if unsafe or (parts and ":" in parts[0]):
                    raise SkillInstallError(f"{archive.name} has an unsafe path: {member.filename}")
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise SkillInstallError(
                        f"{archive.name} has a symbolic link: {member.filename}"
                    )
            zf.extractall(into)
    except zipfile.BadZipFile as exc:
        raise SkillInstallError(f"{archive.name} isn't a valid zip file") from exc
    except (RuntimeError, NotImplementedError, OSError, zlib.error) as exc:
        # An encrypted archive, an unsupported compression, a full disk.
        raise SkillInstallError(f"{archive.name} can't be unpacked: {exc}") from exc
    # A zip of one folder (the usual way to zip a skill) unpacks to that folder.
    entries = [p for p in into.iterdir() if p.name != "__MACOSX"]
    return entries[0] if len(entries) == 1 and entries[0].is_dir() else into


def remove_skill(name: str, roots: Sequence[Path]) -> Path:
    """Delete the skill called ``name`` from the first of ``roots`` that has it."""
    for root in roots:
        for skill in scan_skills([(str(root), "")]):
            if skill.name == name:
                folder = skill.path.parent
                if folder.is_symlink():
                    folder.unlink()
                else:
                    shutil.rmtree(folder)
                return folder
    raise SkillInstallError(f"no skill named {name!r} in {' or '.join(map(str, roots))}")


def set_skill_enabled(name: str, enabled: bool) -> None:
    """Turn a skill on or off for every folder, in the user config."""
    with change_user_config() as data:
        put_name(data, "disabled_skills", name, not enabled)
