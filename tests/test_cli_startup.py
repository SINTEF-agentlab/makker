"""Guard the cold-start cost: what needs no agent must not import its stack.

The agent stack (LangChain, LangGraph, deepagents, a provider's SDK) takes a second
to import, and many times that when its files are not cached. Commands that never
build an agent (``--version``, ``doctor``, ``sessions``, ``transcript``) must not pay
it, and the web server serves its page before it is there. This catches a stray
top-level import that would quietly pull the stack back in. Run in a fresh
interpreter so prior tests' imports don't mask a regression.
"""

from __future__ import annotations

import subprocess
import sys

import pytest

_LOADED = (
    "import sys;"
    "stack=('deepagents', 'langchain', 'langchain_core', 'langgraph', 'openai', 'anthropic');"
    "sys.exit(' '.join(x for x in stack if x in sys.modules) or None)"
)


def _assert_light(code: str, cwd=None) -> None:
    result = subprocess.run(
        [sys.executable, "-c", f"{code}\n{_LOADED}"], capture_output=True, text=True, cwd=cwd
    )
    assert result.returncode == 0, (
        f"the agent stack is imported, or this failed: {result.stderr.strip()}. Defer the "
        "import that pulls it in to where a session is built."
    )


@pytest.mark.parametrize(
    "module", ["interfaces.cli.main", "session", "trace", "transcript", "interfaces.server.app"]
)
def test_light_modules_do_not_import_the_agent_stack(module):
    _assert_light(f"import makker.{module}")


def test_the_page_loads_before_the_agent_stack(tmp_path):
    # The server imports the stack in another thread meanwhile, and two threads
    # importing LangChain at once deadlock: nothing the page asks for may touch it.
    _assert_light(
        "from fastapi.testclient import TestClient\n"
        "from makker.interfaces.server.app import create_app\n"
        "client = TestClient(create_app())\n"
        "for path in ('/models', '/models/menu', '/models/window?model=openai:gpt-6.2-sol',"
        " '/credentials', '/start', '/version', '/projects', '/sessions/history'):\n"
        "    assert client.get(path).status_code == 200, path",
        cwd=tmp_path,
    )


def test_cli_hides_the_pydantic_v1_warning():
    # The LangChain packages import pydantic.v1, which warns at the start of every
    # command on Python 3.14+. Issuing the warning again after the entry point loads
    # checks the filter on any Python, not only 3.14.
    code = (
        "import warnings, makker.__main__;"
        "warnings.warn(\"Core Pydantic V1 functionality isn't compatible with "
        'Python 3.14 or greater.", UserWarning)'
    )
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "Pydantic V1" not in result.stderr
