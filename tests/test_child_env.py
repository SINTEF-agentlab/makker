"""Agent-run code (the Julia kernel, shell commands) does not inherit credentials."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from makker.credentials import is_secret_env_var, withheld_env_vars

_SECRETS = {
    "OPENAI_API_KEY": "openai-secret",
    "SOME_TOOL_API_KEY": "tool-secret",
    "GITHUB_TOKEN": "gh-secret",
    "OPENAI_ADMIN_KEY": "admin-secret",
    "AZURE_CLIENT_SECRET": "client-secret",
}


@pytest.fixture
def secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in _SECRETS.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("AZURE_OPENAI_ENDPOINT", "https://test-resource.openai.azure.com/")


def test_secret_names() -> None:
    others = ("AWS_SECRET_ACCESS_KEY", "PGPASSWORD", "GITHUB_PAT", "SSH_PASSPHRASE")
    for name in (*_SECRETS, "ANTHROPIC_API_KEY", "GOOGLE_API_KEY", *others):
        assert is_secret_env_var(name), name
    for name in ("PATH", "HOME", "DISPLAY", "JULIA_DEPOT_PATH", "KEYMAP", "AZURE_OPENAI_ENDPOINT"):
        assert not is_secret_env_var(name), name


def test_julia_launch_env_withholds_credentials(secrets: None) -> None:
    from makker.kernel import JuliaKernel, KernelConfig

    config = KernelConfig(env={"DISPLAY": ":99"}, env_remove=withheld_env_vars())
    _, _, env = JuliaKernel(config)._build_launch(12345)
    assert not set(_SECRETS) & set(env)
    assert env["AZURE_OPENAI_ENDPOINT"] == "https://test-resource.openai.azure.com/"
    # Explicit extras still apply, and the control token is set after filtering.
    assert env["DISPLAY"] == ":99"
    assert "JK_TOKEN" in env


def test_shell_commands_run_without_credentials(secrets: None, tmp_path: Path) -> None:
    from makker.agent.builder import build_backend

    # A script file and double quotes, which both cmd.exe and sh read the same way.
    probe = tmp_path / "probe.py"
    probe.write_text(f"import os\nprint(sorted(set(os.environ) & {set(_SECRETS)!r}))\n")
    result = build_backend(workspace=tmp_path).execute(f'"{sys.executable}" "{probe}"')
    assert result.exit_code == 0, result.output
    assert result.output.strip() == "[]"
