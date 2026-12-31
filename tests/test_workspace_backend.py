"""Tests for the workspace backend: real paths, the depot write-guard, and grep.

The agent's filesystem is real paths; installed package source in the shared
Julia depot is read-only (writes and deletes refused), a ``Pkg.develop``
checkout is writable, and a type-filtered grep recurses into subdirectories.
"""

from __future__ import annotations

import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from makker.agent.backend import WorkspaceShellBackend
from makker.agent.builder import PackageSource, build_backend


@pytest.fixture
def source_dir(tmp_path: Path) -> Path:
    pkg = tmp_path / "BattMo"
    (pkg / "examples").mkdir(parents=True)
    (pkg / "examples" / "demo.jl").write_text("println(1)\n", encoding="utf-8")
    return pkg


def test_workspace_backend_relative_and_absolute_resolve_to_the_same_file(tmp_path: Path) -> None:
    # Real-path mode (as production runs it): a relative path resolves against
    # the workspace and the file's absolute path resolves to itself — the same
    # file the REPL and execute see, with no phantom <ws>/<abs> re-rooting.
    ws = tmp_path.resolve()
    backend = WorkspaceShellBackend(root_dir=ws, virtual_mode=False, inherit_env=True)

    backend.write("model.jl", "x = 1\n")
    assert (ws / "model.jl").read_text() == "x = 1\n"
    # The relative path and the file's real absolute path read the same file.
    for key in ("model.jl", str(ws / "model.jl")):
        result = backend.read(key)
        assert result.error is None
        assert "x = 1" in result.file_data["content"]


def test_a_picture_inside_a_page_is_left_out_of_what_is_read(tmp_path: Path) -> None:
    picture = "data:image/png;base64," + "iVBORw0KGgo" * 9000
    page = f"<h1>Result</h1>\n<img src='{picture}'>\n<p>57.7 %</p>\n"
    (tmp_path / "page.html").write_text(page, encoding="utf-8")
    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, env=dict(os.environ))
    read = backend.read("page.html").file_data["content"]
    short = "<h1>Result</h1>\n<img src='data:image/png;base64,[99 kB left out]'>\n<p>57.7 %</p>"
    assert read.strip() == short
    assert (
        short
        in backend.execute(f'"{sys.executable}" -c "print(open(\'page.html\').read())"').output
    )
    backend.edit("page.html", "57.7", "57.8")  # what is on disk keeps its picture
    assert (tmp_path / "page.html").read_text(encoding="utf-8") == page.replace("57.7", "57.8")


def test_what_a_command_prints_is_read_with_all_its_letters(tmp_path: Path) -> None:
    (tmp_path / "målinger æøå.csv").touch()
    (tmp_path / "say.py").write_text("print('høyde → 2')", encoding="utf-8")
    env = dict(os.environ)
    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, env=env)
    listed = backend.execute("dir /b" if os.name == "nt" else "ls")
    assert "målinger æøå.csv" in listed.output
    said = backend.execute(f'"{sys.executable}" say.py')
    assert (said.output.splitlines()[0], said.exit_code) == ("høyde → 2", 0)
    assert backend.execute("exit 3").exit_code == 3


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
@pytest.mark.parametrize(
    ("command", "printed"),
    [
        ("dir /b *.csv", "målinger æøå.csv\ntrykk → 2.csv"),
        ("cd under && dir /b", "dypere ø.txt"),
        ('echo "a & b" & echo c', '"a & b" \nc'),
        ("echo 100%% %OS% ^& !x! blåbær", "100%% Windows_NT & !x! blåbær"),
        ('"mitt program\\si.cmd" "på to" && echo ok', 'hei "på to"\nok'),
        ("cd under && exit 3", "<no output>\n\nExit code: 3"),
        pytest.param(
            "\necho " + "x" * 9000,
            "[stderr] The command line is too long.\n\nExit code: 1",
            id="long",
        ),
    ],
)
def test_what_cmd_says_itself_has_all_its_letters(
    tmp_path: Path, command: str, printed: str
) -> None:
    for name in ("målinger æøå.csv", "trykk → 2.csv", "under/dypere ø.txt"):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).touch()
    (tmp_path / "mitt program").mkdir()
    (tmp_path / "mitt program" / "si.cmd").write_text("@echo hei %1\n")
    (tmp_path / "cmd.bat").write_text("@echo not this one\n")
    env = dict(os.environ)
    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, env=env)
    assert backend.execute(command).output.strip() == printed


@pytest.mark.skipif(os.name != "nt", reason="cmd.exe")
def test_a_command_over_its_time_does_not_go_on_with_the_rest(tmp_path: Path) -> None:
    env = dict(os.environ)
    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False, env=env)
    said = backend.execute("ping -n 4 127.0.0.1 >nul & echo on > on.txt", timeout=1)
    assert said.exit_code == 124
    time.sleep(4)
    assert not (tmp_path / "on.txt").exists()


def test_workspace_backend_nests_relative_subdirs(tmp_path: Path) -> None:
    ws = tmp_path.resolve()
    backend = WorkspaceShellBackend(root_dir=ws, virtual_mode=False, inherit_env=True)
    backend.write("sub/dir/a.jl", "y = 2\n")
    assert (ws / "sub" / "dir" / "a.jl").read_text() == "y = 2\n"


def test_workspace_backend_absolute_path_writes_the_real_file(tmp_path: Path) -> None:
    # In real-path mode an absolute path is honored as itself (no workspace-only
    # restriction, no phantom): the file tools behave like the real filesystem,
    # matching execute and run_julia.
    ws = tmp_path.resolve()
    backend = WorkspaceShellBackend(root_dir=ws, virtual_mode=False, inherit_env=True)

    target = ws / "nested" / "model.jl"
    res = backend.write(str(target), "x = 1\n")
    assert res.error is None
    assert target.read_text() == "x = 1\n"
    # Exactly one file was created, at the real absolute path (no re-rooted copy).
    assert list(ws.rglob("model.jl")) == [target]


def test_registry_package_source_is_read_only_at_its_real_path(
    tmp_path: Path, source_dir: Path
) -> None:
    # Registry source lives in the shared depot: the agent reads/greps it at its
    # real path, but writes are refused so it can't corrupt the depot.
    backend = build_backend(
        workspace=tmp_path,
        package_sources=[PackageSource(name="BattMo", path=source_dir)],
    )
    assert backend.read(str(source_dir / "examples" / "demo.jl")).error is None
    write = backend.write(str(source_dir / "examples" / "x.jl"), "y")
    assert write.error is not None
    assert "read-only" in write.error
    assert not (source_dir / "examples" / "x.jl").exists()


def test_developed_source_outside_the_depot_is_writable(tmp_path: Path, source_dir: Path) -> None:
    # A Pkg.develop checkout (writable=True) is not a read-only root, so the
    # agent can edit it at its real path.
    backend = build_backend(
        workspace=tmp_path,
        package_sources=[PackageSource(name="BattMo", path=source_dir, writable=True)],
    )
    result = backend.write(str(source_dir / "examples" / "x.jl"), "y = 1")
    assert result.error is None
    assert (source_dir / "examples" / "x.jl").read_text(encoding="utf-8") == "y = 1"


def test_depot_readonly_roots_guard_the_packages_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.agent.builder import _depot_readonly_roots

    # The depots Julia is set to use are guarded before it has said where its
    # packages are.
    shared = tmp_path / "shared" / "packages"
    monkeypatch.setenv("JULIA_DEPOT_PATH", str(shared.parent))
    assert _depot_readonly_roots(None) == (shared,)
    depot = tmp_path / ".julia" / "packages"
    registry = depot / "JutulDarcy" / "abc123"
    dev = tmp_path / "dev" / "MyPkg"
    # A registry source guards the whole depot `packages` dir (so a mid-session
    # Pkg.add is covered); a dev checkout is excluded.
    roots = _depot_readonly_roots(
        [
            PackageSource(name="JutulDarcy", path=registry, writable=False),
            PackageSource(name="MyPkg", path=dev, writable=True),
        ]
    )
    assert roots == (depot, shared)


def test_the_depot_guard_holds_for_another_spelling_of_the_same_folder(tmp_path: Path) -> None:
    depot = tmp_path / "depot" / "packages"
    (depot / "Jutul").mkdir(parents=True)
    if not Path(str(depot).upper()).exists():
        pytest.skip("needs a case-insensitive filesystem (the macOS and Windows default)")
    backend = WorkspaceShellBackend(
        root_dir=tmp_path, virtual_mode=False, inherit_env=True, readonly_roots=(depot,)
    )
    other_case = tmp_path / "depot" / "Packages" / "Jutul" / "src.jl"
    assert backend.write(str(other_case), "x = 1").error
    assert not (depot / "Jutul" / "src.jl").exists()


def test_a_depot_julia_has_not_made_yet_leaves_writes_alone(tmp_path: Path) -> None:
    # A machine without Julia: the depot it would use has no packages folder.
    depot = tmp_path / "depot" / "packages"
    backend = WorkspaceShellBackend(
        root_dir=tmp_path, virtual_mode=False, inherit_env=True, readonly_roots=(depot,)
    )
    assert backend.write(str(tmp_path / "model.jl"), "x = 1").error is None
    (depot / "Jutul").mkdir(parents=True)
    assert backend.write(str(depot / "Jutul" / "src.jl"), "x = 1").error


def test_makkers_own_install_is_read_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # A model that read a bundled skill by its path once wrote its scripts
    # beside it, and overwrote a skill. The refusal says where files go.
    install = tmp_path / "lib" / "site-packages" / "makker"
    skill = install / "skills" / "guide" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("guide", encoding="utf-8")
    monkeypatch.setattr("makker.agent.builder.PACKAGE_ROOT", install)
    ws = tmp_path / "project"
    ws.mkdir()
    # A workspace that holds the install further up (the home folder) too.
    assert build_backend(workspace=tmp_path).write(str(skill), "SKIP").error
    backend = build_backend(workspace=ws)
    refused = backend.write(str(install / "workspace" / "model.jl"), "x = 1").error
    assert refused and "project" in refused
    assert not (install / "workspace").exists()
    assert backend.edit(str(skill), "guide", "SKIP").error
    assert backend.delete(str(skill)).error
    assert skill.read_text(encoding="utf-8") == "guide"
    assert backend.write("model.jl", "x = 1").error is None


def test_makkers_own_checkout_as_the_workspace_stays_writable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install = tmp_path / "makker" / "src" / "makker"
    install.mkdir(parents=True)
    monkeypatch.setattr("makker.agent.builder.PACKAGE_ROOT", install)
    backend = build_backend(workspace=tmp_path / "makker")
    assert backend.write(str(install / "paths.py"), "x = 1").error is None


def test_grep_with_extension_filter_recurses_into_subdirs(tmp_path: Path, source_dir: Path) -> None:
    # A type-filtered grep (glob="*.jl") must find matches in subdirectories. The
    # upstream backend now handles bare globs recursively; this guards package
    # extension code (e.g. plot_variable_graph in Jutul's src/ext/).
    deep = source_dir / "src" / "ext" / "graphmakie_ext.jl"
    deep.parent.mkdir(parents=True)
    deep.write_text("function plot_variable_graph(x) end\n", encoding="utf-8")

    backend = build_backend(workspace=tmp_path)
    hit = backend.grep("plot_variable_graph", path=str(source_dir), glob="*.jl")
    matches = getattr(hit, "matches", hit)
    assert matches, "grep with glob='*.jl' must recurse into src/ext/"


def test_grep_forwards_search_options_to_the_composite(tmp_path: Path) -> None:
    # The upstream composite should cap searches without materializing all matches.
    for index in range(3):
        (tmp_path / f"a{index}.jl").write_text("using Jutul\n", encoding="utf-8")

    backend = build_backend(workspace=tmp_path)
    capped = backend.grep("using Jutul", path=str(tmp_path), glob="*.jl", max_count=1)
    assert capped.error is None
    assert len(capped.matches) == 1
    assert capped.truncated


async def test_agrep_forwards_search_options_to_the_composite(tmp_path: Path) -> None:
    for index in range(3):
        (tmp_path / f"a{index}.jl").write_text("using Jutul\n", encoding="utf-8")

    backend = build_backend(workspace=tmp_path)
    capped = await backend.agrep("using Jutul", path=str(tmp_path), glob="*.jl", max_count=1)
    assert capped.error is None
    assert len(capped.matches) == 1
    assert capped.truncated


def test_delete_is_refused_inside_the_read_only_depot(tmp_path: Path, source_dir: Path) -> None:
    # `delete` removes a directory recursively, so the depot guard has to cover
    # it too: one call would otherwise take out an installed package's source.
    backend = build_backend(
        workspace=tmp_path,
        package_sources=[PackageSource(name="BattMo", path=source_dir)],
    )
    result = backend.delete(str(source_dir / "examples"))
    assert result.error is not None
    assert "read-only" in result.error
    assert (source_dir / "examples" / "demo.jl").exists()


def test_delete_removes_a_workspace_directory(tmp_path: Path) -> None:
    backend = build_backend(workspace=tmp_path)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (scratch / "run.jl").write_text("x = 1\n", encoding="utf-8")

    assert backend.delete(str(scratch)).error is None
    assert not scratch.exists()


def test_execute_refuses_shell_julia_only(tmp_path) -> None:
    from makker.agent.backend import WorkspaceShellBackend

    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False)
    for command in (
        "julia -e 'include(\"analysis.jl\")'",
        "pwd && julia script.jl",
        "echo hi | julia",
    ):
        result = backend.execute(command)
        assert result.exit_code == 2, command
        assert "run_julia" in result.output

    # Only the head token of a shell segment counts as an invocation.
    for command in ("python3 -c 'print(1)'", "grep -r julia . || true"):
        assert backend.execute(command).exit_code != 2, command


def test_a_call_that_names_its_environment_is_not_plain() -> None:
    from makker.agent.backend import plain_invocations

    assert plain_invocations("julia run.jl") == ["julia"]
    assert plain_invocations("/opt/julia/bin/julia -e 1") == ["julia"]
    assert plain_invocations("julia --project=.makker/julia-envs/battmo run.jl") == []
    assert plain_invocations("cd x && julia --project run.jl") == []
    assert plain_invocations("pip install x") == ["pip"]
    assert plain_invocations(".venv/bin/python run.py") == []
    assert plain_invocations("./python run.py") == []
    # As Windows names them, in either case and with either slash.
    assert plain_invocations(r"C:\Julia\bin\julia.exe run.jl") == ["julia"]
    assert plain_invocations("Python.EXE run.py; PIP3 install x") == ["python", "pip3"]
    assert plain_invocations(r".makker\python-env\Scripts\python.exe run.py") == []
    assert plain_invocations("python3.12 run.py") == []


@pytest.mark.parametrize(
    ("command", "found"),
    [
        ("time julia run.jl", ["julia"]),
        ("JULIA_NUM_THREADS=4 julia run.jl", ["julia"]),
        ("env -i A=1 timeout 60 julia run.jl", ["julia"]),
        ("cd study\njulia run.jl", ["julia"]),
        ("if true; then julia run.jl; fi", ["julia"]),
        ("(julia run.jl)", ["julia"]),
        ("x=$(julia run.jl)", ["julia"]),
        ('grep -E "python|julia" notes.md', []),
        ("echo 'first; julia second'", []),
        ("cat > run.sh <<'EOF'\njulia run.jl\nEOF\nls", []),
        ("cat > run.sh <<EOF && julia run.jl\ntext\nEOF", ["julia"]),
        ("echo it's; julia run.jl", ["julia"]),
        ('out="$(julia run.jl)"', ["julia"]),
        ('echo "it\'s $(cat "a b.txt" | julia) now"', ["julia"]),
        ('echo "`julia run.jl`"', ["julia"]),
        ('echo "$(basename "$(julia run.jl)")"', ["julia"]),
        ("echo '$(julia run.jl)'", []),
        ('echo "$(date) julia `date` julia"', []),
        (r'echo "\$(julia)"', []),
        ("command julia run.jl", ["julia"]),
        ("command -v julia", []),
        ("if command -v julia >/dev/null; then echo yes; fi", []),
        ("command -p -V julia && julia run.jl", ["julia"]),
        ("which julia || type julia", []),
        ("python a.py; . my-env/bin/activate && python b.py; julia c.jl", ["python", "julia"]),
        ("conda activate my-env && python run.py", []),
        (r"my-env\Scripts\activate.bat && python run.py", []),
    ],
)
def test_an_interpreter_is_found_where_a_program_is_named(command: str, found: list[str]) -> None:
    from makker.agent.backend import interpreter_invocation, plain_invocations

    assert plain_invocations(command) == found
    assert interpreter_invocation(command, ("julia",)) == ("julia" if "julia" in found else None)


def test_execute_refuses_julia_wherever_it_is_in_the_command(tmp_path) -> None:
    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False)
    for command in ("python prep.py && julia run.jl", "julia.exe run.jl"):
        result = backend.execute(command)
        assert result.exit_code == 2 and "run_julia" in result.output, command


def test_the_shells_python_is_the_projects_from_the_first_command_that_names_it(
    tmp_path, monkeypatch
) -> None:
    import threading

    from makker.agent import backend as module
    from makker.python.env import PythonEnvError, env_python, python_env_dir

    python = env_python(python_env_dir(tmp_path))
    windows = sys.platform == "win32"

    def make(workspace):
        if python.exists():
            return python, None
        python.parent.mkdir(parents=True)
        python.write_text("", encoding="utf-8")
        for name in ("makker-test-program", "pip"):
            program = python.parent / (f"{name}.bat" if windows else name)
            echo = "@echo" if windows else "#!/bin/sh\necho"
            program.write_text(f"{echo} project {name}\n", encoding="utf-8")
            program.chmod(0o755)
        return python, "Made the environment."

    monkeypatch.setattr(module, "ensure_python_env", make)
    chosen = None
    backend = build_backend(workspace=tmp_path, own_python=lambda: chosen)
    # Neither another program nor a word makes it.
    assert backend.execute("makker-test-program").exit_code not in (0, 2)
    assert "python" in backend.execute("echo python").output and not python.exists()

    first = backend.execute("pip")
    assert (first.exit_code, first.output) == (0, "project pip\n\n[Made the environment.]")
    assert backend.execute("pip").output.strip() == "project pip"
    assert backend.execute("makker-test-program").output.strip() == "project makker-test-program"
    # A name the environment does not have is some other interpreter's.
    result = backend.execute("pip3 --version")
    assert result.exit_code == 2 and "not from this project's" in result.output

    # Where the agent has set its session on another one, that is named by its path.
    chosen = tmp_path / "conda" / "bin" / "python"
    result = backend.execute("pip install x")
    assert result.exit_code == 2 and f"`{chosen} -m pip`" in result.output
    chosen = None

    # One that is stopped while the environment is made does not run.
    shutil.rmtree(python.parent)
    stop = threading.Event()
    stop.set()
    ended = backend.default._execute("pip > ran", timeout=5, cancellation_event=stop)
    assert ended.exit_code == 130 and not (tmp_path / "ran").exists()

    def fails(workspace):
        raise PythonEnvError("`uv` is not on PATH")

    monkeypatch.setattr(module, "ensure_python_env", fails)
    result = backend.execute("python run.py")
    assert (result.exit_code, result.output) == (2, "Error: `uv` is not on PATH")
    # A session without a Python REPL has the user's.
    (elsewhere := tmp_path / "elsewhere").mkdir()
    assert "uv" not in build_backend(workspace=elsewhere).execute("python --version").output


@pytest.mark.skipif(sys.platform != "win32", reason="cmd.exe's first-line limit")
def test_execute_refuses_a_command_on_several_lines_on_windows(tmp_path) -> None:
    from makker.jobs.runner import WINDOWS_LINE_BREAK

    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False)
    result = backend.execute("type nul > ran\necho second")
    assert (result.exit_code, result.output) == (2, WINDOWS_LINE_BREAK)
    assert not (tmp_path / "ran").exists()
    # Blank lines around one line are trimmed: a leading one would leave cmd.exe
    # nothing to run.
    result = backend.execute("\r\necho hi\r\n")
    assert result.exit_code == 0 and "hi" in result.output


async def test_async_execute_refuses_shell_julia(tmp_path) -> None:
    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False)
    result = await backend.aexecute("julia -e 1")
    assert result.exit_code == 2
    assert "run_julia" in result.output


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")
async def test_cancelling_a_shell_command_stops_it(tmp_path: Path) -> None:
    # A stopped turn cancels the tool call; the command must not keep running.
    import asyncio
    import os

    backend = WorkspaceShellBackend(root_dir=tmp_path, virtual_mode=False)
    pid_file = tmp_path / "pid"
    task = asyncio.create_task(backend.aexecute(f"echo $$ > {pid_file}; sleep 30"))
    for _ in range(200):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        await asyncio.sleep(0.05)
    pid = int(pid_file.read_text())

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX shell syntax")
def test_shell_commands_never_see_provider_keys(tmp_path: Path, monkeypatch) -> None:
    from makker.models import provider_key_vars

    for name in provider_key_vars():
        monkeypatch.setenv(name, "sk-do-not-leak")
    monkeypatch.setenv("MAKKER_TEST_KEPT", "yes")
    backend = build_backend(workspace=tmp_path)

    output = backend.execute("env").output

    assert "sk-do-not-leak" not in output
    assert "MAKKER_TEST_KEPT=yes" in output  # the rest of the environment is kept


def test_provider_key_vars_cover_every_keyed_provider() -> None:
    from makker.models import PROVIDERS, provider_key_vars

    keyed = {info.key_env_var for info in PROVIDERS.values() if info.key_env_var}
    assert provider_key_vars() == keyed
    assert "OPENAI_API_KEY" in provider_key_vars()
