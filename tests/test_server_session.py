"""End-to-end tests for the server: REST lifecycle and the turn WebSocket.

The agent and Julia kernel are fakes (see ``makker.lab.fakes``), so a turn runs through the
real ``TurnRunner`` and wire protocol without a provider API or a Julia process.
A test ``SessionManager`` is injected with a host factory that wraps those fakes.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import socket
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any, ClassVar

import pytest
from fastapi.testclient import TestClient

from _config import write_config
from _server import open_stream
from makker.agent.turns import TurnInterrupt, TurnRunResult
from makker.interfaces.server.app import create_app
from makker.interfaces.server.manager import SessionBusyError, SessionManager, busy_detail
from makker.interfaces.server.replay import artifact_wire_events
from makker.lab.fakes import (
    FakeJulia,
    echo_agent,
    interrupt_agent,
    make_fake_plugin,
    streaming_agent,
)
from makker.message_queue import MessageQueue
from makker.plugins.base import Branding, JuliaPackages, Plugin
from makker.session import Session, default_session_id
from makker.session_host import SessionHost


def _manager(
    agent_factory: Callable[[], Any], tmp_path: Path, *, max_live: int = 16
) -> SessionManager:
    """A manager whose sessions wrap a fresh fake agent and a real (fake-kernel) Session."""

    async def host_factory(
        *, model, approval_mode, workspace, resume, session_id, plugins=()
    ) -> SessionHost:
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=agent_factory())

    return SessionManager(host_factory=host_factory, max_live=max_live)


def _client(agent_factory: Callable[[], Any], tmp_path: Path) -> TestClient:
    return TestClient(create_app(_manager(agent_factory, tmp_path)))


def _on_disk(session_id: str) -> str:
    """Leave a session's record on disk, as an earlier server would have."""
    from makker.session import sessions_root
    from makker.trace import TraceLog

    TraceLog(sessions_root() / session_id / "trace.sqlite").close()
    return session_id


def _answer(ws: Any) -> dict:
    """The next message but those that say what waits for the agent."""
    while (message := ws.receive_json())["type"] == "queue":
        pass
    return message


def _drain_turn(ws: Any) -> list[dict]:
    """Read events until the turn ends or pauses for approval."""
    events: list[dict] = []
    while True:
        event = ws.receive_json()
        events.append(event)
        if event["type"] in {"turn_end", "interrupt"}:
            return events


@pytest.fixture(autouse=True)
def _provider_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Placeholder keys so the create-session credential guard doesn't depend on the
    host environment. These tests drive fake agents, never a real provider; a session
    creates with the default model (openai), so without a key the guard would 400
    here on CI (no keys) but pass on a dev box. Tests of the missing-key path clear
    the relevant key themselves.
    """
    for var in ("OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.setenv(var, "test-key")


def test_models_endpoint(tmp_path: Path) -> None:
    from makker.interfaces.server import protocol

    with _client(echo_agent, tmp_path) as client:
        body = client.get("/models").json()
    assert "default" in body
    assert isinstance(body["providers"], list)
    assert "openrouter" in body["providers"]
    assert any(model["provider"] == "openrouter" for model in body["models"])
    # The version a third-party front end negotiates against is announced here.
    assert body["protocol"] == protocol.PROTOCOL_VERSION


def test_live_models_endpoint_uses_provider_catalog(tmp_path: Path, monkeypatch) -> None:
    from makker import models

    info = models.ModelInfo("openai:gpt-6-luna", "gpt-6-luna", "API-listed")
    local = models.ModelInfo("ollama:qwen3.8:27b", "qwen3.8:27b", local=True)
    monkeypatch.setattr(models, "discover_available_models", lambda: {"openai": [info]})

    async def ollama():
        return [local]

    monkeypatch.setattr(models, "discover_ollama_models", ollama)
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/models/live").json()
    assert body == {
        "models": [
            {
                "id": "openai:gpt-6-luna",
                "label": "gpt-6-luna",
                "provider": "openai",
                "note": "API-listed",
                "window": None,
                "local": False,
            },
            {
                "id": "ollama:qwen3.8:27b",
                "label": "qwen3.8:27b",
                "provider": "ollama",
                "note": "",
                "window": None,
                "local": True,
            },
        ]
    }


def test_model_menu_endpoint_returns_the_short_list(tmp_path: Path, monkeypatch) -> None:
    from makker import models
    from makker.model_choices import set_pinned
    from makker.recent_models import record_recent_model

    async def ollama():
        return [models.ModelInfo("ollama:qwen3.8:27b", "qwen3.8:27b", local=True)]

    listed = models.discover_models

    def off_the_loop() -> Any:
        # A model server that is down takes seconds, which no session may wait for.
        with pytest.raises(RuntimeError):
            asyncio.get_running_loop()
        return listed()

    monkeypatch.setattr(models, "discover_models", off_the_loop)
    monkeypatch.setattr(models, "discover_ollama_models", ollama)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    record_recent_model("openai:gpt-6-luna")
    set_pinned("openrouter:vendor/model", True)
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/models/menu", params={"current": "openai:gpt-6.2-sol"}).json()
    titles = [section["title"] for section in body["sections"]]
    assert titles[:2] == ["Pinned", "Recent"] and titles[-1] == "Local"
    recent = [m["id"] for m in body["sections"][1]["models"]]
    assert recent == ["openai:gpt-6.2-sol", "openai:gpt-6-luna"]
    assert "Anthropic" not in titles  # no key, so not on the short list
    assert body["pinned"] == ["openrouter:vendor/model"]


def test_the_jobs_of_a_session_over_http(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        # These test sessions keep no jobs; `tests/test_jobs.py` covers one that does.
        assert client.get(f"/sessions/{sid}/jobs").json() == {"enabled": False, "jobs": []}
        assert client.get(f"/sessions/{sid}/jobs/job-1").status_code == 404
        assert client.get("/sessions/nobody/jobs").status_code == 404


def test_pinning_a_model_over_http(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        pinned = client.post("/models/pinned", json={"model": "openai:x", "pinned": True})
        assert pinned.json() == {"pinned": ["openai:x"]}
        unpinned = client.post("/models/pinned", json={"model": "openai:x", "pinned": False})
        assert unpinned.json() == {"pinned": []}


def test_model_settings_over_http(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from makker import models
    from makker.model_settings import load_settings

    profile = {"reasoning_effort_levels": ["low", "medium", "high"], "max_output_tokens": 64_000}
    monkeypatch.setattr(models, "bundled_profile", lambda model_id: profile)
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/models/settings", params={"model": "openai:x"}).json()
        assert body["effort"]["current"] == "medium"
        assert body["output"]["choices"][-1] == 64_000 and body["context"] is None
        saved = client.post("/models/settings", json={"model": "openai:x", "effort": "high"})
        assert saved.json()["effort"]["current"] == "high"
    assert load_settings("openai:x").effort == "high"


def test_a_new_session_counts_as_a_recent_use_of_its_model(tmp_path: Path) -> None:
    from makker.recent_models import load_recent_models

    async def factory(**kw: Any) -> SessionHost:
        session = Session.create(
            julia=FakeJulia(),
            session_id=default_session_id(),
            state_root=tmp_path,
        )
        return SessionHost(session=session, agent=echo_agent(), model=kw["model"])

    app = create_app(SessionManager(host_factory=factory), default_model="openai:gpt-6-luna")
    with TestClient(app) as client:
        client.post("/sessions", json={})
    assert load_recent_models() == ["openai:gpt-6-luna"]


def test_a_session_resumed_from_disk_runs_the_model_it_last_ran(tmp_path: Path) -> None:
    from makker.session import sessions_root
    from makker.trace import TraceLog
    from makker.trace.schema import MODEL

    sid = default_session_id()
    trace = TraceLog(sessions_root() / sid / "trace.sqlite")
    trace.append(MODEL, {"model": "anthropic:recorded"})
    trace.close()
    (sessions_root() / sid / "approval-mode").write_text("ask")
    asked: list[tuple[str | None, str | None]] = []

    async def factory(**kw: Any) -> SessionHost:
        asked.append((kw["model"], kw["approval_mode"]))
        session = Session.create(
            julia=FakeJulia(),
            session_id=kw["session_id"] or default_session_id(),
            state_root=tmp_path,
        )
        return SessionHost(session=session, agent=echo_agent())

    app = create_app(
        SessionManager(host_factory=factory),
        default_model="openai:launch",
        default_approval_mode="auto",
    )
    with TestClient(app) as client:
        for resumed in (sid, _on_disk(default_session_id())):
            r = client.post(f"/sessions/{resumed}/resume", json={})
            assert r.status_code == 200, r.text
    # The recorded model beats the launch default, as the mode chosen in the session
    # does where it asks more; a session with none gets the launch's.
    assert asked == [("anthropic:recorded", "ask"), ("openai:launch", "auto")]


def test_models_endpoint_reports_the_launch_default_model(tmp_path: Path) -> None:
    # /models reports the server's actual default so the UI seeds the right model: the
    # launch --model when set, else the catalog default. Otherwise the UI would show
    # and resume onto the catalog default even when the server runs a different model.
    from makker.models import DEFAULT_MODEL

    app = create_app(_manager(echo_agent, tmp_path), default_model="provider:custom")
    with TestClient(app) as c:
        assert c.get("/models").json()["default"] == "provider:custom"
    with TestClient(create_app(_manager(echo_agent, tmp_path))) as c:
        assert c.get("/models").json()["default"] == DEFAULT_MODEL


def test_a_model_chosen_before_any_session_is_the_one_new_sessions_start_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # First run without the default model's key: no session can start, so the page
    # chooses the model through REST. It is saved for the folder like a switch in a
    # session, and the page's default, the key check and the next session follow it.
    from makker.paths import workspace_root
    from makker.workspace import load_workspace_config

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    seen: list[str | None] = []

    async def host_factory(
        *, model, approval_mode, workspace, resume, session_id, plugins=()
    ) -> SessionHost:
        seen.append(model)
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=echo_agent())

    manager = SessionManager(host_factory=host_factory, max_live=16)
    with TestClient(create_app(manager)) as client:
        refused = client.post("/sessions", json={})
        assert refused.json()["detail"]["error"] == "credential_required"
        assert client.post("/models/current", json={"model": "no-prefix"}).status_code == 400
        chosen = client.post("/models/current", json={"model": "anthropic:claude-x"})
        assert chosen.json() == {"model": "anthropic:claude-x"}
        assert client.get("/models").json()["default"] == "anthropic:claude-x"
        assert client.post("/sessions", json={}).status_code == 200
    assert load_workspace_config(workspace_root()).model == "anthropic:claude-x"
    assert seen == ["anthropic:claude-x"]


def test_credentials_endpoint_lists_providers(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/credentials").json()
    assert "path" in body
    providers = {p["provider"]: p for p in body["providers"]}
    assert {"openai", "anthropic", "google_genai", "openrouter"} <= set(providers)
    # The placeholder keys read as set; only masked previews cross the wire.
    assert providers["openai"]["is_set"] and providers["openai"]["masked"]


@pytest.mark.parametrize(
    ("provider", "env_var"),
    [("anthropic", "ANTHROPIC_API_KEY"), ("openrouter", "OPENROUTER_API_KEY")],
)
def test_post_credentials_saves_and_is_reflected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, env_var: str
) -> None:
    monkeypatch.setenv(env_var, "")
    with _client(echo_agent, tmp_path) as client:
        before = {p["provider"]: p for p in client.get("/credentials").json()["providers"]}
        assert not before[provider]["is_set"]
        ok = client.post("/credentials", json={"provider": provider, "value": "sk-newkey-1234"})
        assert ok.status_code == 200 and ok.json()["env_var"] == env_var
        after = {p["provider"]: p for p in client.get("/credentials").json()["providers"]}
        assert after[provider]["is_set"] and after[provider]["source"] == "file"
        # Unknown providers are rejected, not written.
        assert (
            client.post("/credentials", json={"provider": "bogus", "value": "x"}).status_code == 400
        )
        assert client.delete(f"/credentials/{provider}").status_code == 200
        gone = {p["provider"]: p for p in client.get("/credentials").json()["providers"]}
        assert not gone[provider]["is_set"]
        assert client.delete("/credentials/bogus").status_code == 404


@pytest.mark.parametrize(
    ("model", "env_var"),
    [
        ("openai:test-model", "OPENAI_API_KEY"),
        ("openrouter:vendor/test-model", "OPENROUTER_API_KEY"),
    ],
)
def test_create_session_requires_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str, env_var: str
) -> None:
    # A new session on a model whose key is missing is refused with a structured error
    # (the UI shows a key prompt on it), before any kernel is stood up.
    monkeypatch.delenv(env_var, raising=False)
    app = create_app(_manager(echo_agent, tmp_path), default_model=model)
    with TestClient(app) as client:
        resp = client.post("/sessions", json={})
        assert resp.status_code == 400
        detail = resp.json()["detail"]
        assert detail["error"] == "credential_required" and detail["env_var"] == env_var
        # A keyless local model still creates fine.
        assert client.post("/sessions", json={"model": "ollama:qwen3"}).status_code == 200


def test_a_resume_without_the_models_key_asks_for_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The page opens its key prompt on this answer, as it does for a new chat.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    sid = _on_disk(default_session_id())
    with TraceLog(sessions_root() / sid / "trace.sqlite") as log:
        log.append("model", {"model": "openrouter:vendor/test-model"})
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        refused = client.post(f"/sessions/{sid}/resume", json={})
        assert refused.status_code == 400
        assert refused.json()["detail"]["error"] == "credential_required"
        assert refused.json()["detail"]["env_var"] == "OPENROUTER_API_KEY"
        assert manager.list_ids() == []
        monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
        assert client.post(f"/sessions/{sid}/resume", json={}).status_code == 200


def test_an_unknown_approval_mode_is_refused(tmp_path: Path) -> None:
    sid = _on_disk(default_session_id())
    with _client(echo_agent, tmp_path) as client:
        for path in ("/sessions", f"/sessions/{sid}/resume"):
            refused = client.post(path, json={"approval_mode": "never"})
            assert refused.status_code == 400
            assert "ask, workspace, auto" in refused.json()["detail"]
        assert client.get("/sessions").json()["sessions"] == []


def test_version_reports_the_install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from makker import update_check

    monkeypatch.setattr(update_check, "refresh_if_stale", lambda: None)
    monkeypatch.setattr(update_check, "pending_update", lambda: "9.9.9")
    app = create_app(_manager(echo_agent, tmp_path))
    with TestClient(app) as client:
        info = client.get("/version").json()
    assert info["makker"] and "+" not in info["makker"]
    assert "simulator" not in info
    assert info["update"] == "9.9.9"
    monkeypatch.setenv(update_check.DISABLE_ENV_VAR, "1")
    with TestClient(app) as client:
        assert client.get("/version").json()["update"] is None


@pytest.mark.parametrize(
    ("model", "env_var"),
    [
        ("openai:test-model", "OPENAI_API_KEY"),
        ("openrouter:vendor/test-model", "OPENROUTER_API_KEY"),
    ],
)
def test_set_model_prompts_for_missing_key_over_ws(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, model: str, env_var: str
) -> None:
    monkeypatch.delenv(env_var, raising=False)
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "command", "command": "set_model", "arg": model})
            msg = _answer(ws)
    assert msg["type"] == "credential_required" and msg["env_var"] == env_var


def test_the_welcome_names_what_the_projects_list_names(tmp_path: Path, monkeypatch) -> None:
    from makker.interfaces.server.routes.models import GENERAL_EXAMPLES
    from makker.paths import workspace_root
    from makker.plugins import environments

    def start(*plugins: str) -> dict:
        write_config(workspace_root(), plugins=plugins)
        with _client(echo_agent, tmp_path) as client:
            return client.get("/start").json()

    # No plugins: the general welcome.
    body = start()
    assert "default" not in body and body["branding"] is None
    assert body["welcome"] == {"display_name": "", "examples": list(GENERAL_EXAMPLES)}

    # One plugin: its title and its starter prompts.
    jutuldarcy = environments.get("jutuldarcy")
    body = start("jutuldarcy")
    assert body["welcome"]["display_name"] == "JutulDarcy"
    assert body["welcome"]["examples"] == list(jutuldarcy.example_prompts)

    # Two: both named, their prompts in turn.
    welcome = start("jutuldarcy", "opm")["welcome"]
    assert welcome["display_name"] == "JutulDarcy and OPM Flow"
    assert welcome["examples"][0] == jutuldarcy.example_prompts[0]
    assert welcome["examples"][1].startswith("Run this deck in OPM Flow")
    assert len(welcome["examples"]) == 4

    # A plugin that brings others speaks for them.
    body = start("reservoir")
    assert body["welcome"]["display_name"] == "Reservoir simulation"
    assert all("SPE1" in prompt for prompt in body["welcome"]["examples"])


def test_start_endpoint_carries_installed_branding(tmp_path: Path, monkeypatch) -> None:
    # An installed plugin names the welcome screen and supplies its starter
    # prompts, so a demo built on Makker introduces itself, not the simulator.
    from makker.plugins import base as plugins_mod

    branded = Plugin(
        name="demo",
        surfaces=("web",),
        branding=Branding(
            display_name="Demo", tagline="Build a thing.", example_prompts=("Do a thing.",)
        ),
    )
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [branded])
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/start").json()
    assert body["branding"] == {
        "display_name": "Demo",
        "tagline": "Build a thing.",
        "examples": ["Do a thing."],
    }


def test_start_endpoint_ignores_branding_from_another_surface(tmp_path: Path, monkeypatch) -> None:
    from makker.plugins import base as plugins_mod

    tui_only = Plugin(name="demo", surfaces=("tui",), branding=Branding(display_name="Demo"))
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [tui_only])
    with _client(echo_agent, tmp_path) as client:
        assert client.get("/start").json()["branding"] is None


def test_the_plugins_a_new_session_names_go_on_the_projects_list(
    tmp_path: Path, workspace: Path
) -> None:
    from makker.workspace import load_workspace_config

    with TestClient(create_app(_manager(echo_agent, tmp_path))) as client:
        assert client.post("/sessions", json={"plugins": ["opm"]}).status_code == 200
        assert load_workspace_config(workspace).plugins == ("opm",)
        refused = client.post("/sessions", json={"plugins": ["nothing"]})
        assert refused.status_code == 400 and "nothing" in refused.json()["detail"]
        # Without any, the project's list is as it was.
        assert client.post("/sessions", json={}).status_code == 200
        assert load_workspace_config(workspace).plugins == ("opm",)


def test_default_approval_mode_applies_when_request_omits_it(tmp_path: Path) -> None:
    # `makker web --approval-mode auto` sets the default policy for new sessions;
    # a per-request approval_mode still wins (and the UI can change it live).
    seen: list[str | None] = []

    async def host_factory(
        *, model, approval_mode, workspace, resume, session_id, plugins=()
    ) -> SessionHost:
        seen.append(approval_mode)
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=echo_agent())

    manager = SessionManager(host_factory=host_factory, max_live=16)
    with TestClient(create_app(manager, default_approval_mode="auto")) as client:
        assert client.post("/sessions", json={}).status_code == 200
        assert client.post("/sessions", json={"approval_mode": "ask"}).status_code == 200
    assert seen == ["auto", "ask"]  # omitted → the launch default; explicit → the request


def test_default_model_applies_when_request_omits_it(tmp_path: Path) -> None:
    # `makker web --model <m>` sets the default model for new sessions; a
    # per-request model (the UI's picker) still wins.
    seen: list[str | None] = []

    async def host_factory(
        *, model, approval_mode, workspace, resume, session_id, plugins=()
    ) -> SessionHost:
        seen.append(model)
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=echo_agent())

    manager = SessionManager(host_factory=host_factory, max_live=16)
    with TestClient(create_app(manager, default_model="prov:base")) as client:
        assert client.post("/sessions", json={}).status_code == 200
        assert client.post("/sessions", json={"model": "prov:override"}).status_code == 200
    assert seen == ["prov:base", "prov:override"]


async def test_launch_defaults_reach_session_host_start(monkeypatch, tmp_path: Path) -> None:
    # The folder-fixed launch knobs (--threads/--add-dir/--ephemeral-memory/
    # --julia-project) ride in the default host factory's closure and are handed
    # to SessionHost.start for every session, so the server honours them.
    from makker.interfaces.server.manager import SessionLaunchDefaults, make_host_factory
    from makker.session_host import SessionHost

    captured: dict[str, Any] = {}

    async def fake_start(**kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(session=SimpleNamespace())

    monkeypatch.setattr(SessionHost, "start", staticmethod(fake_start))

    factory = make_host_factory(
        SessionLaunchDefaults(
            julia_project=tmp_path / "proj",
            threads="3",
            add_dirs=(tmp_path / "extra",),
            ephemeral_memory=True,
            base_path="/restricted",
        )
    )
    host = await factory(
        model=None,
        approval_mode=None,
        workspace=None,
        resume=False,
        session_id=None,
        plugins=(),
    )
    assert captured["threads"] == "3"
    assert captured["ephemeral_memory"] is True
    assert captured["add_dirs"] == (tmp_path / "extra",)
    assert captured["julia_project"] == tmp_path / "proj"
    assert host.session.base_path == "/restricted"

    await make_host_factory()(
        model=None,
        approval_mode=None,
        workspace=None,
        resume=False,
        session_id=None,
        plugins=(),
    )
    assert captured["julia_project"] is None


@pytest.mark.parametrize("surface", ["tui", "web"])
async def test_start_wires_surface_and_plugin_dependencies(
    monkeypatch, tmp_path: Path, surface: str
) -> None:
    """``SessionHost.start`` threads ``surface`` into the ``Session`` it creates,
    and makes the project's environment with the local packages of discovered
    and passed-in plugins."""
    import makker.kernel as kernel_mod
    from makker import session_julia
    from makker.agent import builder as builder_mod
    from makker.julia import prepared
    from makker.julia import requirements as requirements_mod
    from makker.plugins import base as plugins_mod

    workspace = tmp_path / "ws"
    workspace.mkdir()
    plugin = make_fake_plugin(tmp_path)

    monkeypatch.setattr(requirements_mod, "require_julia", lambda *a, **kw: None)
    monkeypatch.setattr(kernel_mod, "JuliaKernel", lambda config: FakeJulia())
    warmup_calls = {}

    def _fake_warmup(*args, **kwargs):
        warmup_calls.update(kwargs)

    monkeypatch.setattr(session_julia, "start_warmup", _fake_warmup)
    monkeypatch.setattr(builder_mod, "resolve_package_sources", lambda project: [])

    discovered_cap = Plugin(name="discovered", julia=JuliaPackages(package="DiscoveredCap"))
    passed_cap = Plugin(name="passed", julia=JuliaPackages(package="PassedCap"))
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [discovered_cap])

    prepare_calls: dict[str, Any] = {}

    def _fake_prepare(ws, plugins):
        prepare_calls["names"] = [p.name for p in plugins]
        return prepared.Made(ws)

    monkeypatch.setattr(prepared, "project_env", _fake_prepare)
    # Its packages are compiled: the start waits for Julia, as it does then.
    monkeypatch.setattr(prepared, "due", lambda *args: False)

    build_calls: dict[str, Any] = {}

    def _fake_build_agent(session, **kwargs):
        build_calls["surface"] = kwargs.get("surface")
        build_calls["plugins"] = kwargs.get("plugins")
        return object(), None

    monkeypatch.setattr(builder_mod, "build_agent", _fake_build_agent)

    host = await SessionHost.start(
        workspace=workspace,
        state_root=tmp_path,
        surface=surface,
        plugins=[plugin, passed_cap],
        julia=True,
    )
    try:
        # A plugin brings Julia packages: Julia starts behind the session.
        await asyncio.wait([host.warmup_task])
        assert {"discovered", "passed"} <= set(prepare_calls["names"])
        assert host.session.surface == surface
        assert build_calls["surface"] == surface
        assert warmup_calls["native_plotting"] is (surface != "web")
        assert discovered_cap in build_calls["plugins"]
        assert passed_cap in build_calls["plugins"]
        assert plugin in build_calls["plugins"]
    finally:
        await host.aclose()


async def test_teardown_stops_the_warmup_a_restart_started(monkeypatch, tmp_path: Path) -> None:
    """A restart warms the fresh process again, so the warm-up the host reports, and
    stops before the kernel closes, is whichever is current, not the first. And
    a restart that stopping it causes starts no warm-up of its own."""
    import makker.kernel as kernel_mod
    from makker import session_julia
    from makker.agent import builder as builder_mod
    from makker.julia import requirements as requirements_mod
    from makker.plugins import base as plugins_mod

    kernel = FakeJulia()
    warmups: list[asyncio.Task[None]] = []
    closing = False

    async def _warm() -> None:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            if closing:  # mid-eval, which ignores the interrupt: the kernel restarts
                await kernel.restart()
            raise

    def _start_warmup(*_args: Any, abandonable: Any = None, **_kwargs: Any) -> asyncio.Task[None]:
        abandonable.set()  # past loading, in what it warms after that
        warmups.append(asyncio.create_task(_warm()))
        return warmups[-1]

    monkeypatch.setattr(requirements_mod, "require_julia", lambda *a, **kw: None)
    monkeypatch.setattr(kernel_mod, "JuliaKernel", lambda config: kernel)
    monkeypatch.setattr(session_julia, "start_warmup", _start_warmup)
    monkeypatch.setattr(builder_mod, "resolve_package_sources", lambda project: [])
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    monkeypatch.setattr(builder_mod, "build_agent", lambda session, **kw: (object(), None))

    host = await SessionHost.start(
        workspace=tmp_path,
        state_root=tmp_path,
        surface="web",
        plugins=[make_fake_plugin(tmp_path)],
        julia=True,
        julia_project=tmp_path,
    )
    await host.warmup_task  # Julia starts behind the session, then is warmed
    assert host.warmup_task is warmups[0]
    await host.session.julia.reset()
    assert host.warmup_task is warmups[1]
    assert warmups[0].cancelled() or warmups[0].cancelling()
    await asyncio.sleep(0)  # the new warm-up gets going
    closing = True
    await host.aclose()
    assert warmups[1].cancelled()
    assert kernel.restart_count == 1 and len(warmups) == 2


@pytest.mark.parametrize("writes", ["typing", "turn"])
async def test_a_chat_opened_again_starts_julia_once_someone_writes(
    monkeypatch, tmp_path: Path, writes: str
) -> None:
    """Most are only read, and Julia with a simulator takes 2 GB."""
    import makker.kernel as kernel_mod
    from makker.agent import builder as builder_mod
    from makker.julia import prepared
    from makker.julia import requirements as requirements_mod
    from makker.julia import warmup as warmup_mod
    from makker.plugins import base as plugins_mod

    kernels: list[FakeJulia] = []
    monkeypatch.setattr(requirements_mod, "require_julia", lambda *a, **kw: None)
    monkeypatch.setattr(
        kernel_mod, "JuliaKernel", lambda config: kernels.append(FakeJulia()) or kernels[-1]
    )
    monkeypatch.setattr(warmup_mod, "start_warmup", lambda *a, **kw: None)
    monkeypatch.setattr(builder_mod, "resolve_package_sources", lambda project: [])
    monkeypatch.setattr(builder_mod, "build_agent", lambda session, **kw: (object(), None))
    monkeypatch.setattr(plugins_mod, "discover_plugins", lambda: [])
    monkeypatch.setattr(prepared, "project_env", lambda ws, plugins: prepared.Made(ws))
    monkeypatch.setattr(prepared, "due", lambda *args: False)

    async def start(surface: str = "web", **kwargs: Any) -> SessionHost:
        plugins = [make_fake_plugin(tmp_path)]
        return await SessionHost.start(
            workspace=tmp_path, state_root=tmp_path, surface=surface, plugins=plugins, **kwargs
        )

    host = await start(julia=True)
    host.session.trace.append("message_user", {"content": "hello"})
    await asyncio.wait([host.warmup_task])
    assert len(kernels) == 1  # a new session's starts at once
    await host.aclose()

    again = await start(julia=True, session_id=host.session_id, resume=True)
    try:
        await asyncio.sleep(0)
        assert again.warmup_task is None and len(kernels) == 1
        if writes == "typing":
            await _stream(_FakeWS(), again).handle({"type": "typing"})
        else:
            with pytest.raises(RuntimeError, match="no turn"):
                await again.drive_turn(_no_turn)
        await asyncio.wait([again.warmup_task])
        again.wake_julia()  # and only once
        assert len(kernels) == 2
    finally:
        await again.aclose()

    # In the terminal a chat is opened to go on with it.
    terminal = await start("tui", julia=True, session_id=host.session_id, resume=True)
    try:
        await asyncio.wait([terminal.warmup_task])
        assert len(kernels) == 3
    finally:
        await terminal.aclose()


async def _no_turn() -> None:
    raise RuntimeError("no turn")


async def test_a_session_that_fails_to_start_leaves_nothing_to_resume(
    monkeypatch, tmp_path: Path
) -> None:
    import makker.kernel as kernel_mod
    from makker.agent import builder as builder_mod
    from makker.julia import prepared
    from makker.julia import requirements as requirements_mod
    from makker.session import list_sessions

    workspace = tmp_path / "ws"
    workspace.mkdir()
    monkeypatch.setattr(requirements_mod, "require_julia", lambda *a, **kw: None)
    monkeypatch.setattr(kernel_mod, "JuliaKernel", lambda config: FakeJulia())
    monkeypatch.setattr(builder_mod, "resolve_package_sources", lambda project: [])
    monkeypatch.setattr(prepared, "project_env", lambda ws, plugins: prepared.Made(ws))
    monkeypatch.setattr(prepared, "due", lambda *args: False)

    def _broken_build(session, **kwargs):
        raise RuntimeError("the model could not be built")

    monkeypatch.setattr(builder_mod, "build_agent", _broken_build)

    with pytest.raises(RuntimeError, match="could not be built"):
        await SessionHost.start(
            workspace=workspace,
            state_root=tmp_path,
            surface="tui",
            plugins=[make_fake_plugin(tmp_path)],
            julia=True,
            warmup=False,
        )
    assert list_sessions(tmp_path) == []
    assert not any((workspace / "makker-output" / "sessions").glob("*"))


async def test_session_start_checks_julia_and_the_image_off_the_event_loop(
    monkeypatch, tmp_path: Path
) -> None:
    # The server runs every session on one event loop; a blocking `julia --version`
    # (juliaup can stall it) or source hashing there froze all of them.
    import threading

    from makker import sysimage as sysimage_mod
    from makker.julia import prepared

    on_loop: list[bool] = []

    def _check(*args: Any, **kwargs: Any) -> None:
        on_loop.append(threading.current_thread() is threading.main_thread())

    def _make(ws: Path, plugins: Any) -> prepared.Made:
        _check()  # where `julia --version` is asked
        return prepared.Made(ws)

    def _decide(*args: Any, **kwargs: Any) -> None:
        _check()
        raise RuntimeError("stop here")

    monkeypatch.setattr(prepared, "project_env", _make)
    monkeypatch.setattr(prepared, "due", lambda *args: False)
    monkeypatch.setattr(sysimage_mod, "decide", _decide)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    host = await SessionHost.start(
        workspace=workspace,
        state_root=tmp_path,
        surface="web",
        plugins=[make_fake_plugin(tmp_path)],
        julia=True,
        warmup=False,
        with_agent=False,
    )
    try:
        # Julia starts behind the session, and its first call hears how that went.
        with pytest.raises(RuntimeError, match="stop here"):
            await host.session.julia.eval("1")
    finally:
        await host.aclose()
    assert on_loop == [False, False]


def test_unbound_server_starts_a_session_without_a_simulator(tmp_path: Path) -> None:
    # No bound simulator: a session that names none is a general one.
    with _client(echo_agent, tmp_path) as client:
        assert client.post("/sessions", json={}).status_code == 200


@pytest.fixture
def no_wait_for_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    """A session no page has connected to yet can be evicted at once."""
    monkeypatch.setattr("makker.interfaces.server.manager.CONNECT_WITHIN_S", 0.0)


async def test_a_session_just_opened_waits_for_its_page(tmp_path: Path) -> None:
    """Pages that open together past the cap do not close each other's sessions."""
    manager = _manager(echo_agent, tmp_path, max_live=1)
    a, b = await manager.create(), await manager.create()
    assert await manager.acquire(a.session_id) is a and await manager.acquire(b.session_id) is b
    a.detach()  # its page has come and gone
    await manager.create()
    assert a.session_id not in manager.list_ids() and b.session_id in manager.list_ids()


@pytest.mark.usefixtures("no_wait_for_pages")
def test_manager_caps_live_sessions(tmp_path: Path) -> None:
    # Each live session pins a Julia kernel, so the manager keeps only the most
    # recent ``max_live`` and closes the rest (they stay resumable on disk).
    manager = _manager(echo_agent, tmp_path, max_live=2)
    with TestClient(create_app(manager)) as client:
        ids = [client.post("/sessions", json={}).json()["session_id"] for _ in range(3)]
        live = client.get("/sessions").json()["sessions"]
    assert set(live) == {ids[1], ids[2]}  # the oldest was evicted


@pytest.mark.usefixtures("no_wait_for_pages")
async def test_eviction_skips_attached_sessions(tmp_path: Path) -> None:
    # A session a client is connected to must not be torn down mid-turn: eviction
    # skips attached hosts and takes the oldest idle one instead, even when the
    # attached host is the oldest.
    manager = _manager(echo_agent, tmp_path, max_live=2)
    a = await manager.create()
    a.attach()  # a live connection now holds the oldest session
    b = await manager.create()
    c = await manager.create()  # over cap → evict the oldest *idle* host (b)
    live = set(manager.list_ids())
    assert a.session_id in live  # attached, so kept despite being oldest
    assert c.session_id in live
    assert b.session_id not in live

    # One left at an approval is kept too: its turn goes on in its Julia.
    a.detach()
    a.turn_stream = SimpleNamespace(working=False, waiting=True)
    await manager.create()
    assert a.session_id in manager.list_ids()

    # So is one whose study is being written, until that is done.
    a.turn_stream, written = None, asyncio.Event()
    a.study_task = asyncio.create_task(written.wait())
    await manager.create()
    assert a.session_id in manager.list_ids()
    written.set()
    await a.study_task
    await manager.create()
    assert a.session_id not in manager.list_ids()
    assert c.session_id not in manager.list_ids()


def test_second_connection_to_a_session_is_refused(tmp_path: Path) -> None:
    # Two live sockets on one session would run turns on one kernel concurrently;
    # the second is refused, and once the first closes a new one can attach.
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with (
            open_stream(client, sid),  # first holds the session
            client.websocket_connect(f"/sessions/{sid}/stream") as ws2,
        ):
            refused = ws2.receive_json()
        assert refused["type"] == "error" and "another window" in refused["message"]
        # The first socket has closed, so a fresh connection attaches and runs.
        with open_stream(client, sid) as ws3:
            ws3.send_json({"type": "prompt", "text": "hi"})
            assert _drain_turn(ws3)[-1]["type"] == "turn_end"


def test_create_list_delete(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        assert sid in client.get("/sessions").json()["sessions"]
        assert client.delete(f"/sessions/{sid}").json() == {"ok": True}
        assert client.get("/sessions").json()["sessions"] == []
        assert client.delete(f"/sessions/{sid}").status_code == 404


async def test_manager_aclose_isolates_a_failing_teardown(tmp_path: Path) -> None:
    # Server shutdown closes every live session; one session whose teardown raises
    # (e.g. a kernel already gone) must not abort the loop and orphan the rest.
    class _Host:
        def __init__(self, sid: str, boom: bool) -> None:
            self.session_id = sid
            self._boom = boom
            self.closed = False

        @property
        def attached(self) -> bool:
            return False

        async def aclose(self) -> None:
            self.closed = True
            if self._boom:
                raise RuntimeError("kernel already gone")

    manager = SessionManager()
    first, second = _Host("a", boom=True), _Host("b", boom=False)
    manager._hosts["a"] = first  # type: ignore[assignment]
    manager._hosts["b"] = second  # type: ignore[assignment]

    await manager.aclose()  # must not raise despite first's teardown error

    assert first.closed and second.closed  # both were torn down
    assert manager.list_ids() == []  # and both removed from the registry


async def test_a_session_still_closing_is_waited_for(tmp_path: Path) -> None:
    # Its REPLs and database are open until the close ends: a session started from
    # the same files before that, or a record deleted under it, would clash with it.
    manager = _manager(echo_agent, tmp_path)
    host = await manager.create()
    release = asyncio.Event()
    really_close = host.aclose

    async def slow_close() -> None:
        await release.wait()
        await really_close()

    host.aclose = slow_close  # type: ignore[method-assign]
    closing = asyncio.ensure_future(manager.close(host.session_id))
    await asyncio.sleep(0)
    others = {
        asyncio.ensure_future(manager.resume(host.session_id)),
        asyncio.ensure_future(manager.stop(host.session_id)),
    }
    done, _ = await asyncio.wait(others, timeout=0.05)
    assert manager.list_ids() == [] and not done

    release.set()
    await asyncio.wait({closing, *others})
    assert manager.list_ids() == [host.session_id]

    # The server going down waits for one that was already closing.
    release.clear()
    again = manager.get(host.session_id)
    again.aclose = slow_close  # type: ignore[union-attr, method-assign]
    closing = asyncio.ensure_future(manager.close(host.session_id))
    await asyncio.sleep(0)
    down = asyncio.ensure_future(manager.aclose())
    assert not (await asyncio.wait({down}, timeout=0.05))[0]
    release.set()
    await asyncio.wait({closing, down})


def test_reattach_leaves_the_live_host_as_is(tmp_path: Path) -> None:
    # Reattaching to a live idle session must NOT reconfigure it from the resume
    # request. The live host is authoritative: an in-session model/approval change
    # already updated it through the set_model/set_approval command (see
    # test_command_reconfigures_session). The UI always reports the default model by
    # name and never sends the approval mode, so honouring the request here would
    # revert the user's in-session choice on every reconnect.
    async def host_factory(
        *, model, approval_mode, workspace, resume, session_id, plugins=()
    ) -> SessionHost:
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=echo_agent(), model=model)

    manager = SessionManager(host_factory=host_factory, max_live=16)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={"model": "prov:b"}).json()["session_id"]
        host = manager.get(sid)
        calls: list[dict] = []
        host.reconfigure = lambda **kw: calls.append(kw)  # type: ignore[method-assign]

        # Even a resume request naming a different model leaves the live host untouched.
        resp = client.post(f"/sessions/{sid}/resume", json={"model": "prov:c"})
        assert resp.json()["kernel_restarted"] is False
        assert calls == []


def test_reconfigure_keeps_state_consistent_when_build_fails(tmp_path: Path, monkeypatch) -> None:
    # If build_agent fails, reconfigure must leave the host reporting its
    # previous, still-running model — not the rejected value, which a same-value
    # reattach would later read as "unchanged" and silently skip, stranding the
    # desync. An unknown approval mode is refused the same way, with no rebuild.
    import pytest

    session = Session.create(
        julia=FakeJulia(), session_id=default_session_id(), state_root=tmp_path
    )
    host = SessionHost(
        session=session, agent="AGENT-0", backend=None, model="prov:a", approval_mode="ask"
    )

    def boom(*args, **kwargs):
        raise ValueError("model 'prov:b' is not available")

    monkeypatch.setattr("makker.agent.builder.build_agent", boom)
    with pytest.raises(ValueError):
        host.reconfigure(model="prov:b")
    with pytest.raises(ValueError):
        host.set_approval_mode("bogus")

    assert host.approval_mode == "ask"  # not poisoned to the rejected value
    assert host.model == "prov:a"
    assert host.agent == "AGENT-0"  # the previous agent still runs


def test_ws_streaming_prompt(tmp_path: Path) -> None:
    with _client(streaming_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "hi"})
            events = _drain_turn(ws)
    texts = [e["text"] for e in events if e["type"] == "text"]
    assert "".join(texts) == "Hello world"
    assert events[-1]["type"] == "turn_end"


class _FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_text(self, message: str) -> None:
        self.sent.append(json.loads(message))


def _stream(ws: _FakeWS, host: Any) -> Any:
    """A session stream sending to ``ws``, as if it were attached."""
    from makker.interfaces.server.stream import _SessionStream

    stream = _SessionStream(host)
    stream._ws = ws  # type: ignore[assignment]
    return stream


async def test_the_window_is_asked_to_use_a_page(tmp_path: Path, monkeypatch) -> None:
    session = Session.create(julia=None, state_root=tmp_path)
    ws = _FakeWS()
    st = _stream(ws, SimpleNamespace(busy=False, session=session))
    assert session.ask_window is None  # until the window says it can
    await st.handle({"type": "pages"})
    ask = session.ask_window
    assert ask is not None

    async def asked(request: dict) -> tuple[asyncio.Task, dict]:
        task = asyncio.ensure_future(ask(request))
        while not ws.sent:
            await asyncio.sleep(0)
        return task, ws.sent.pop()

    task, page = await asked({"file": "/p/a.html", "script": "return 1"})
    assert page == {"type": "page", "id": page["id"], "file": "/p/a.html", "script": "return 1"}
    await st.handle({"type": "page_answer", "id": page["id"] - 1, "value": "late"})
    await st.handle({"type": "page_answer", "id": page["id"], "value": "1"})
    assert (await task)["value"] == "1"

    # One whose call the user stops, one that takes too long, then one whose window is
    # closed meanwhile. What a script still does is ended with the first two.
    task, _ = await asked({"file": "/p/a.html"})
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert ws.sent.pop() == {"type": "page_stop"}
    monkeypatch.setattr("makker.interfaces.server.stream.PAGE_WAIT_S", 0.01)
    assert "did not answer" in (await (await asked({"url": "https://example.org"}))[0])["refused"]
    assert ws.sent.pop() == {"type": "page_stop"}
    monkeypatch.undo()
    task, _ = await asked({"file": "/p/a.html"})
    st.detach(ws)
    assert (await task) == {"refused": "the window was closed"}
    assert session.ask_window is None
    assert await ask({"file": "/p/a.html"}) is None


async def test_stream_delta_renders_terminal_output_and_trailing_flushes() -> None:
    # Streamed tool output is rendered the way the TUI renders it: the accumulated
    # raw stream is replayed through the terminal emulator (a progress bar's carriage
    # returns collapse to one line, not a stack) and the client replaces the card.
    # Throttling is leading+trailing, so a delta within the interval still gets shown
    # by a trailing flush rather than lingering until the next event.
    ws = _FakeWS()
    st = _stream(ws, SimpleNamespace(busy=False, session=SimpleNamespace(queue=MessageQueue())))
    cid = "c1"

    await st._on_tool_delta(
        cid, {"type": "tool", "event": "delta", "tool_call_id": cid, "content": "step 1\rstep 2"}
    )
    assert ws.sent[-1]["replace"] is True
    assert ws.sent[-1]["content"] == "step 2"  # the carriage return overwrote, not stacked

    sent_so_far = len(ws.sent)
    await st._on_tool_delta(
        cid, {"type": "tool", "event": "delta", "tool_call_id": cid, "content": "\nstep 3"}
    )
    assert len(ws.sent) == sent_so_far  # within the throttle: not sent yet...
    assert cid in st._tool_flush  # ...but a trailing flush is scheduled
    await st._tool_flush[cid]  # which sends the combined, rendered state
    assert "step 3" in ws.sent[-1]["content"]

    st._end_tool_stream(cid)  # the final result ends the stream and clears state
    assert cid not in st._tool_streams and cid not in st._tool_flush


def test_ws_echo_prompt(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "hi"})
            events = _drain_turn(ws)
    assert any(e["type"] == "text" and "Echo:" in e["text"] for e in events)
    assert events[-1]["type"] == "turn_end"


def test_ws_interrupt_then_approve(tmp_path: Path) -> None:
    with _client(interrupt_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "please run"})
            paused = _drain_turn(ws)
            interrupt = paused[-1]
            assert interrupt["type"] == "interrupt"
            assert interrupt["actions"][0]["name"] == "execute"
            assert set(interrupt["allowed_decisions"]) == {"approve", "reject", "respond"}

            ws.send_json({"type": "decision", "decision": "approve"})
            resumed = _drain_turn(ws)
    assert any(e["type"] == "text" and "approval handled" in e["text"] for e in resumed)
    assert resumed[-1]["type"] == "turn_end"


def test_ws_decision_must_name_a_decision(tmp_path: Path) -> None:
    # A message with no decision (or a misspelt one) is refused, never read as an
    # approval, and the approval stays pending to be answered properly.
    with _client(interrupt_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "please run"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"

            for bad in ({"type": "decision"}, {"type": "decision", "decision": "aprove"}):
                ws.send_json(bad)
                assert ws.receive_json()["type"] == "error"

            ws.send_json({"type": "decision", "decision": "approve"})
            resumed = _drain_turn(ws)
    assert any(e["type"] == "text" and "approval handled" in e["text"] for e in resumed)


def test_artifact_route_answers_head(tmp_path: Path) -> None:
    # The canvas probes a static plot's URL with HEAD before mounting its frame; a
    # 405 there made every such plot wait out the probe's retries (about 7 s).
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        artifacts = manager.get(sid).session.output_dir / "artifacts"  # type: ignore[union-attr]
        artifacts.mkdir(parents=True, exist_ok=True)
        (artifacts / "scene.html").write_text("<p>plot</p>", encoding="utf-8")

        url = f"/sessions/{sid}/artifacts/scene.html"
        assert client.get(url).text == "<p>plot</p>"
        head = client.head(url)
        assert head.status_code == 200
        assert head.content == b""


def test_a_shown_page_is_served_closed_off(tmp_path: Path) -> None:
    # A page some program wrote runs its scripts without this server's origin:
    # in the side panel's frame, and when it is opened in a tab of its own.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        artifacts = manager.get(sid).session.output_dir / "artifacts"  # type: ignore[union-attr]
        (artifacts / "pages").mkdir(parents=True, exist_ok=True)
        (artifacts / "pages" / "fig-1234.html").write_text("<p>page</p>", encoding="utf-8")
        (artifacts / "report.html").write_text("<p>report</p>", encoding="utf-8")

        page = client.get(f"/sessions/{sid}/artifacts/pages/fig-1234.html")
        assert page.text == "<p>page</p>" and page.headers["content-type"].startswith("text/html")
        assert page.headers["content-security-policy"].startswith("sandbox allow-scripts")
        # What Makker writes itself is served as before.
        report = client.get(f"/sessions/{sid}/artifacts/report.html")
        assert "content-security-policy" not in report.headers


def test_a_picture_a_reply_links_to_is_served(tmp_path: Path) -> None:
    # A reply names a picture the way the agent names any file: under the
    # workspace (the test's folder), or by its full path. Only pictures are served.
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "oil rate.png").write_bytes(b"png")
    (tmp_path / "notes.txt").write_text("not a picture", encoding="utf-8")
    elsewhere = tmp_path / "fig.svg"
    elsewhere.write_text("<svg/>", encoding="utf-8")
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]

        def get(path: str):
            return client.get(f"/sessions/{sid}/picture", params={"path": path})

        assert get("out/oil rate.png").content == b"png"
        assert get("out/oil%20rate.png").content == b"png"
        assert get(elsewhere.as_uri()).text == "<svg/>"
        own = get(str(elsewhere))
        assert own.text == "<svg/>"
        assert own.headers["content-security-policy"] == "sandbox"
        assert get("notes.txt").status_code == 404
        assert get("out/missing.png").status_code == 404


def test_a_file_a_reply_links_to_is_served_as_text(tmp_path: Path) -> None:
    # A link in a reply names a file as the agent names any file. Its text is
    # sent, never a page: what the agent wrote is read in the browser, not run.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "fit model.py").write_bytes("print('æ')\n".encode())
    page = tmp_path / "page.html"
    page.write_text("<script>alert(1)</script>", encoding="utf-8")
    (tmp_path / "data.bin").write_bytes(b"\xff\xfe\x00")
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]

        def get(path: str):
            return client.get(f"/sessions/{sid}/file", params={"path": path})

        script = get("src/fit model.py")
        assert script.text == "print('æ')\n" and get("src/fit%20model.py").text == script.text
        own = get(str(page))
        assert own.text == "<script>alert(1)</script>" and get(page.as_uri()).text == own.text
        assert own.headers["content-type"].startswith("text/plain")
        assert own.headers["content-security-policy"] == "sandbox"
        assert own.headers["x-content-type-options"] == "nosniff"
        # What cannot be shown says why, for the panel to say in turn.
        assert get("src/missing.py").json() == {"detail": "There is no file src/missing.py."}
        assert get("src").status_code == 404
        binary = get("data.bin")
        assert (binary.status_code, binary.json()["detail"]) == (
            415,
            "data.bin is not a text file.",
        )

        # Any file can be kept as it is, and the desktop app asks where it lies.
        def of(what: str, path: str):
            return client.get(f"/sessions/{sid}/{what}", params={"path": path})

        kept = of("download", "data.bin")
        assert kept.content == b"\xff\xfe\x00"
        assert kept.headers["content-disposition"] == 'attachment; filename="data.bin"'
        assert "attachment" in of("download", str(page)).headers["content-disposition"]
        assert of("where", "src/fit model.py").json() == {
            "path": str(tmp_path / "src" / "fit model.py")
        }
        assert of("download", "src").status_code == of("where", "missing.csv").status_code == 404


def test_the_file_tree_lists_one_folder_of_the_project(tmp_path: Path) -> None:
    import os

    work = tmp_path / "work"
    (work / "src").mkdir(parents=True)
    (work / "src" / "fit.py").write_text("1\n", encoding="utf-8")
    (work / "Notes.md").write_text("# Notes\n", encoding="utf-8")
    (work / "old.csv").write_text("a\n", encoding="utf-8")
    os.utime(work / "old.csv", (0, 0))  # from before the session
    (work / ".hidden").write_text("", encoding="utf-8")
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]

        def listed(folder: str | None = None):
            params = {} if folder is None else {"dir": folder}
            return client.get(f"/sessions/{sid}/files", params=params)

        assert {"name": "work", "dir": True, "changed": True} in listed().json()["entries"]
        # Folders first, then files by name whatever their case; nothing hidden.
        assert listed("work").json() == {
            "entries": [
                {"name": "src", "dir": True, "changed": True},
                {"name": "Notes.md", "dir": False, "changed": True},
                {"name": "old.csv", "dir": False, "changed": False},
            ],
            "more": 0,
        }
        assert [e["name"] for e in listed("work/src").json()["entries"]] == ["fit.py"]
        # The project folder and nothing above it.
        assert listed("..").json() == {"detail": "There is no folder ..."}
        assert listed(str(tmp_path.parent)).status_code == 404
        assert listed("work/Notes.md").status_code == 404
        # A session the server does not know has no folder, not the server's own.
        assert client.get("/sessions/20250101-000000-nothere/files").status_code == 404


def test_the_file_tree_opens_a_folder_linked_into_the_project(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory
) -> None:
    shared = tmp_path_factory.mktemp("shared")
    (shared / "grid.dat").write_text("1\n", encoding="utf-8")
    try:
        (tmp_path / "data").symlink_to(shared, target_is_directory=True)
    except OSError:
        pytest.skip("this system makes no links")
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]

        def listed(folder: str):
            return client.get(f"/sessions/{sid}/files", params={"dir": folder})

        assert {"name": "data", "dir": True, "changed": True} in listed("").json()["entries"]
        assert [e["name"] for e in listed("data").json()["entries"]] == ["grid.dat"]
        # The way up from it is the project's own, not that of where it leads.
        assert listed("data/..").json() == listed("").json()
        assert listed("data/../..").status_code == 404


def test_a_linked_picture_that_is_gone_is_served_from_the_sessions_copy(tmp_path: Path) -> None:
    from makker.agent.pictures import keep_linked_pictures
    from makker.trace import TraceLog

    picture = tmp_path / "fit.png"
    picture.write_bytes(b"png")
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        session = manager.get(sid).session  # type: ignore[union-attr]
        # As the end of a turn does it, on a connection this thread may use.
        with TraceLog(session.state_dir / "trace.sqlite") as log:
            kept = SimpleNamespace(trace=log, output_dir=session.output_dir, workspace=None)
            keep_linked_pictures(kept, "![The fit](fit.png)")
        picture.unlink()

        assert client.get(f"/sessions/{sid}/picture", params={"path": "fit.png"}).content == b"png"
        other = client.get(f"/sessions/{sid}/picture", params={"path": "other.png"})
        assert other.status_code == 404


def test_a_picture_is_served_by_the_name_the_sessions_tools_give_it(tmp_path: Path) -> None:
    # A plot tool names its picture `artifacts/<name>`, in the session's output
    # folder; a reply that links it by that name shows it. A project file of
    # that name is the project's.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        output = manager.get(sid).session.output_dir  # type: ignore[union-attr]
        (output / "artifacts").mkdir(parents=True, exist_ok=True)
        (output / "artifacts" / "rate.png").write_bytes(b"plot")

        def get(path: str, route: str = "picture"):
            return client.get(f"/sessions/{sid}/{route}", params={"path": path})

        assert get("artifacts/rate.png").content == b"plot"
        # A film is served as itself too; another file is not.
        (tmp_path / "run.mp4").write_bytes(b"film")
        film = get("run.mp4")
        assert film.content == b"film" and film.headers["content-type"] == "video/mp4"
        (tmp_path / "run.csv").write_text("a\n", encoding="utf-8")
        assert get("run.csv").status_code == 404
        assert get("artifacts/rate.png", "file").text == "plot"
        assert get("artifacts/../../rate.png").status_code == 404
        (tmp_path / "artifacts").mkdir()
        (tmp_path / "artifacts" / "rate.png").write_bytes(b"project")
        assert get("artifacts/rate.png").content == b"project"


def test_ws_reconnect_resurfaces_a_pending_approval(tmp_path: Path) -> None:
    # If the connection drops while an approval is pending, a fresh connection to the
    # same live session re-surfaces the interrupt (read from the persisted graph state)
    # so the user can still answer it, instead of the paused turn being orphaned.
    with _client(interrupt_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "please run"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"
        # ws closed without deciding (a dropped connection); the session stays live.
        with open_stream(client, sid) as ws2:
            resurfaced = ws2.receive_json()  # re-sent on attach, before any prompt
            assert resurfaced["type"] == "interrupt"
            assert resurfaced["actions"][0]["name"] == "execute"
            ws2.send_json({"type": "decision", "decision": "approve"})
            resumed = _drain_turn(ws2)
    assert any(e["type"] == "text" and "approval handled" in e["text"] for e in resumed)
    assert resumed[-1]["type"] == "turn_end"


def test_an_approval_that_a_stop_dropped_does_not_come_back(tmp_path: Path) -> None:
    def agent() -> Any:
        agent = interrupt_agent()

        async def aupdate_state(_config: dict, values: None, as_node: str) -> None:
            agent._pending_interrupts = []

        agent.aupdate_state = aupdate_state
        return agent

    with _client(agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "please run"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"
            ws.send_json({"type": "cancel"})
            assert _drain_turn(ws)[-1]["type"] == "turn_end"
        with open_stream(client, sid) as ws2:
            ws2.send_json({"type": "command", "command": "nonsense"})
            assert ws2.receive_json()["type"] == "error"


def test_ws_always_allow_auto_approves_future_interrupts(tmp_path: Path) -> None:
    # "Always allow" approves now and remembers the category, so a later interrupt
    # of the same kind auto-approves without asking the user again (like the TUI).
    def agent() -> Any:
        return interrupt_agent(
            tool_name="write_file",
            tool_args={"file_path": "a.jl", "content": "x = 1"},
            allowed_decisions=["approve", "reject"],
        )

    with _client(agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "edit a file"})
            interrupt = _drain_turn(ws)[-1]
            assert interrupt["type"] == "interrupt"
            assert interrupt["allowlist"] == ["file_edits"]  # offered to the front end

            ws.send_json({"type": "decision", "decision": "always_allow"})
            assert _drain_turn(ws)[-1]["type"] == "turn_end"

            # A second file-edit interrupt is now resolved automatically: the client
            # sees the turn complete and is never asked to approve again.
            ws.send_json({"type": "prompt", "text": "edit another file"})
            second = _drain_turn(ws)
            assert second[-1]["type"] == "turn_end"
            assert not any(e["type"] == "interrupt" for e in second)


def test_a_prompt_runs_on_the_agent_a_waiting_plugin_change_builds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The agent changed the plugins in a turn that was stopped: the change is
    # applied as the next turn starts, and that turn runs on what it built.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        host = manager.get(sid)
        old, ran = host.runner, []

        class Rebuilt:
            def __getattr__(self, name: str) -> Any:
                return getattr(old, name)

            async def run_prompt(self, text: str, **kwargs: Any) -> Any:
                ran.append(text)
                return await old.run_prompt(text, **kwargs)

        async def apply_plugins() -> None:
            host.plugins_waiting = False
            host._runner = Rebuilt()

        monkeypatch.setattr(host, "apply_plugins", apply_plugins)
        host.plugins_waiting = True
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "go on"})
            assert _drain_turn(ws)[-1]["type"] == "turn_end"
        assert ran == ["go on"]


def test_ws_always_allow_never_allows_shell(tmp_path: Path) -> None:
    # A shell card offers no "always allow"; a client that sends it anyway gets a
    # one-off approval, and the next shell command asks again.
    def agent() -> Any:
        return interrupt_agent(tool_name="execute", allowed_decisions=["approve", "reject"])

    with _client(agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "run ls"})
            interrupt = _drain_turn(ws)[-1]
            assert interrupt["allowlist"] == []

            ws.send_json({"type": "decision", "decision": "always_allow"})
            assert _drain_turn(ws)[-1]["type"] == "turn_end"

            ws.send_json({"type": "prompt", "text": "run ls again"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"


def test_ws_unknown_session(tmp_path: Path) -> None:
    with (
        _client(echo_agent, tmp_path) as client,
        client.websocket_connect("/sessions/nope/stream") as ws,
    ):
        assert ws.receive_json() == {"type": "error", "message": "no such session"}


def test_resuming_a_session_with_no_record_starts_nothing(tmp_path: Path) -> None:
    started: list[str] = []

    async def factory(**kwargs: Any) -> SessionHost:
        started.append(kwargs["session_id"])
        raise AssertionError("no kernel for a session that does not exist")

    with TestClient(create_app(SessionManager(host_factory=factory))) as client:
        response = client.post(f"/sessions/{default_session_id()}/resume", json={})

    assert response.status_code == 404
    assert started == []


def test_a_frame_that_is_not_a_json_object_keeps_the_connection(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_bytes(b"\x00\x01")
            ws.send_text("[1, 2]")
            ws.send_text("not json")
            for _ in range(3):
                assert ws.receive_json()["type"] == "error"
            ws.send_json({"type": "prompt", "text": "still here?"})
            assert _drain_turn(ws)[-1]["type"] == "turn_end"


def test_ws_decision_without_pending_is_error(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "decision", "decision": "approve"})
            event = ws.receive_json()
    assert event["type"] == "error"
    assert "no approval" in event["message"]


async def test_side_outputs_forward_artifacts_and_ui_commands(tmp_path: Path) -> None:
    """Both directions of the user-interface channel meet at the trace.

    A plugin's tool drives the front end by appending a ``ui`` event; the
    flush turns it into a ``ui`` wire message. The kinds are read back from the
    trace, so a writer and this reader agreeing is the whole contract.
    """
    from makker.trace import schema

    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    host = SessionHost(session=session, agent=None)
    ws = _FakeWS()
    st = _stream(ws, host)

    session.trace.append(schema.UI_COMMAND, {"action": "set_param", "payload": {"p": 2}})
    session.trace.append(
        schema.ARTIFACT,
        schema.artifact_payload(path="artifacts/p.png", mime="image/png", caption="fig"),
    )
    await st._flush_side_outputs()
    assert [m["type"] for m in ws.sent] == ["ui", "artifact"]
    assert ws.sent[0] == {"type": "ui", "action": "set_param", "payload": {"p": 2}}

    # The high-water mark means a second flush re-sends nothing.
    await st._flush_side_outputs()
    assert len(ws.sent) == 2

    # Nor one that starts while the first is still sending, as when a message joins
    # the turn just as a step ends.
    for p in (3, 4):
        session.trace.append(schema.UI_COMMAND, {"action": "set_param", "payload": {"p": p}})
    send = ws.send_text

    async def slow(message: str) -> None:
        await asyncio.sleep(0.01)
        await send(message)

    ws.send_text = slow
    await asyncio.gather(st._flush_side_outputs(), st._flush_side_outputs())
    assert sorted(m["payload"]["p"] for m in ws.sent[2:]) == [3, 4]


async def test_side_outputs_are_sent_once_when_two_calls_end_together(tmp_path: Path) -> None:
    from makker.trace import schema

    session = Session.create(julia=FakeJulia(), state_root=tmp_path)
    sent: list[str] = []

    class SlowWS(_FakeWS):
        async def send_text(self, message: str) -> None:
            await asyncio.sleep(0)  # a send lets others run
            sent.append(json.loads(message)["action"])

    st = _stream(SlowWS(), SessionHost(session=session, agent=None))
    for action in ("a", "b", "c"):
        session.trace.append(schema.UI_COMMAND, {"action": action, "payload": {}})
    await asyncio.gather(st._flush_side_outputs(), st._flush_side_outputs())
    assert sent == ["a", "b", "c"]


def test_artifact_wire_events_png_and_html() -> None:
    payloads = [
        {"path": "artifacts/plot.png", "mime": "image/png", "caption": "fig"},
        {
            "path": "artifacts/scene.html",
            "mime": "text/html",
            "caption": "interactive",
            "kind": "plot",
            "poster": "artifacts/scene.png",
            "slot": "scene",
            "tool_call_id": "call-2",
        },
        {
            "path": "artifacts/report.html",
            "mime": "text/html",
            "caption": "Run report",
            "kind": "report",
            "slot": "report",
        },
    ]
    events = artifact_wire_events(payloads, "sid")
    assert events[0] == {
        "type": "artifact",
        "url": "/sessions/sid/artifacts/plot.png",
        "mime": "image/png",
        "kind": None,
        "source": None,
        "caption": "fig",
        "slot": None,
        "format": None,
        "tool_call_id": None,
    }
    # An interactive plot becomes a viz carrying its kind, slot, poster URL and
    # the call that made it.
    assert events[1] == {
        "type": "viz",
        "url": "/sessions/sid/artifacts/scene.html",
        "title": "interactive",
        "kind": "plot",
        "poster": "/sessions/sid/artifacts/scene.png",
        "slot": "scene",
        "live": False,
        "record": None,
        "width": None,
        "height": None,
        "tool_call_id": "call-2",
    }
    # A written report is a viz too, of kind "report" and with no poster.
    assert events[2] == {
        "type": "viz",
        "url": "/sessions/sid/artifacts/report.html",
        "title": "Run report",
        "kind": "report",
        "poster": None,
        "slot": "report",
        "live": False,
        "record": None,
        "width": None,
        "height": None,
        "tool_call_id": None,
    }


def test_artifact_wire_events_live_plot_uses_live_url() -> None:
    # A live-served plot carries a live_url (the session's Bonito server); the viz
    # points there instead of the static export, but the poster is still served
    # as a session artifact.
    # A live plot's durable record is the PNG (mime image/png); the live_url is
    # where the figure is actually served, so the viz points there, not at the PNG.
    payloads = [
        {
            "path": "artifacts/reservoir.png",
            "mime": "image/png",
            "caption": "Reservoir",
            "kind": "plot",
            "poster": "artifacts/reservoir.png",
            "slot": "reservoir",
            "live_url": "http://127.0.0.1:9123/viz/reservoir",
            "source_code": "plot_reservoir(model, states)",
            "size_px": [1600, 900],
            "authored_px": [1200, 800],
        },
    ]
    (event,) = artifact_wire_events(payloads, "sid")
    assert event == {
        "type": "viz",
        "url": "http://127.0.0.1:9123/viz/reservoir",
        "title": "Reservoir",
        "kind": "plot",
        "poster": "/sessions/sid/artifacts/reservoir.png",
        "slot": "reservoir",
        "live": True,
        # Recorded code makes the plot replayable; the record names its artifact.
        "record": "artifacts/reservoir.png",
        "width": 1600,
        "height": 900,
        "authored": [1200, 800],
        "tool_call_id": None,
    }


def test_artifact_wire_events_replay_falls_back_to_poster() -> None:
    # On resume the Julia process (and its Bonito server) is gone, so the recorded
    # live_url is dead. Replaying with live=False must point the viz at the still-on
    # -disk PNG poster, not the dead URL, so the plot is still viewable (static).
    payloads = [
        {
            "path": "artifacts/reservoir.png",
            "mime": "image/png",
            "caption": "Reservoir",
            "kind": "plot",
            "poster": "artifacts/reservoir.png",
            "slot": "reservoir",
            "live_url": "http://127.0.0.1:9123/viz/reservoir",
            "source_code": "plot_reservoir(model, states)",
            "size_px": [1600, 900],
        },
    ]
    (event,) = artifact_wire_events(payloads, "sid", live=False)
    assert event == {
        "type": "viz",
        "url": "/sessions/sid/artifacts/reservoir.png",  # the poster, not the dead live_url
        "title": "Reservoir",
        "kind": "plot",
        "poster": "/sessions/sid/artifacts/reservoir.png",
        "slot": "reservoir",
        "live": False,
        # The record survives the downgrade: it is what the regenerate button
        # sends back to revive the view in a fresh kernel.
        "record": "artifacts/reservoir.png",
        "width": 1600,
        "height": 900,
        "tool_call_id": None,
    }


def test_artifact_wire_events_replays_only_figures_still_served() -> None:
    # A live session's server may have dropped a figure since it was recorded (the
    # agent closed it, or the route cap released it): that one shows its poster.
    def payload(slot: str) -> dict:
        return {
            "path": f"artifacts/{slot}.png",
            "mime": "image/png",
            "kind": "plot",
            "poster": f"artifacts/{slot}.png",
            "slot": slot,
            "live_url": f"/live/sid/viz/{slot}",
        }

    kept, dropped = artifact_wire_events(
        [payload("kept"), payload("dropped")], "sid", live=True, live_routes={"/viz/kept"}
    )
    assert kept["live"] is True and kept["url"] == "/live/sid/viz/kept"
    assert dropped["live"] is False and dropped["url"] == "/sessions/sid/artifacts/dropped.png"


def test_artifact_wire_events_prefixes_base_path() -> None:
    payloads = [
        {
            "path": "artifacts/scene.html",
            "mime": "text/html",
            "caption": "interactive",
            "kind": "plot",
            "poster": "artifacts/scene.png",
            "live_url": "/live/sid/viz/scene",
            "source_code": "lines(1:10)",
        },
    ]
    (event,) = artifact_wire_events(payloads, "sid", base_path="/restricted")
    assert event["url"] == "/restricted/live/sid/viz/scene"
    assert event["poster"] == "/restricted/sessions/sid/artifacts/scene.png"


def _plot_eval_handler(code: str):
    """Answers for the plot functions the replot path calls."""
    from makker.julia.session import EvalResult

    said = {}
    if "MakkerWebPlots.start_server(" in code:
        said = {"port": 9123, "secret": "s3cret"}
    elif "MakkerWebPlots.repair_picking!(" in code:
        said = {"open_screen": "ok", "pick": "ok"}
    elif "MakkerWebPlots.live(" in code:
        said = {"size": "1600x900"}
    elif refit := re.search(r"MakkerWebPlots\.refit\([^(]*\((\d+), (\d+)\)", code):
        said = {"size": "x".join(refit.groups())}  # echo the requested size
    return EvalResult(output="".join(f"__MAKKER_PLOT__ {k}={v}\n" for k, v in said.items()))


def _plot_state(tmp_path: Path):
    """A stream state over a session whose trace holds one replayable plot."""
    from makker.trace import schema

    session = Session.create(julia=FakeJulia(eval_handler=_plot_eval_handler), state_root=tmp_path)
    session.trace.append(
        schema.ARTIFACT,
        schema.artifact_payload(
            path="artifacts/res.png",
            mime="image/png",
            caption="Reservoir",
            format="png",
            kind="plot",
            poster="artifacts/res.png",
            slot="res",
            live_url="/live/x/viz/res",
            source_code="plot_reservoir(model, states)",
        ),
    )
    # The poster the replayed CairoMakie.save would write (a fake kernel writes
    # nothing); without it the finalize honestly records the HTML fallback.
    poster = session.output_dir / "artifacts" / "res.png"
    poster.parent.mkdir(parents=True, exist_ok=True)
    poster.write_bytes(b"png")

    class _CheckpointAgent:
        def __init__(self) -> None:
            self.updates: list[dict] = []

        async def aupdate_state(self, _config: dict, update: dict) -> None:
            self.updates.append(update)

    agent = _CheckpointAgent()
    host = SessionHost(session=session, agent=agent)
    ws = _FakeWS()
    return _stream(ws, host), ws, session


async def test_replot_revive_reserves_route_and_revives_view(tmp_path: Path) -> None:
    # The regenerate button: the recorded code re-runs on the plot's own route,
    # the re-finalized artifact flushes as a fresh live viz, and the turn ends.
    st, ws, session = _plot_state(tmp_path)
    await st._replot_turn("artifacts/res.png", "revive", None)
    viz = next(m for m in ws.sent if m["type"] == "viz")
    assert viz["live"] is True
    assert viz["url"] == f"/live/{session.session_id}/s3cret/viz/res"
    assert viz["slot"] == "res"
    assert viz["record"] == "artifacts/res.png"
    assert (viz["width"], viz["height"]) == (1600, 900)
    assert ws.sent[-1]["type"] == "turn_end"
    [update] = st._host.agent.updates
    [note] = update["messages"]
    assert "regenerated a plot" in note.content
    assert "plot_reservoir(model, states)" in note.content
    # The replay served the figure and saved a fresh poster (the poster block runs).
    assert any("MakkerWebPlots.live(" in c and "poster = true" in c for c in session.julia.calls)


async def test_replot_unknown_record_is_an_error(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)
    await st._replot_turn("artifacts/nope.png", "revive", None)
    assert ws.sent[0]["type"] == "error"
    assert "no recorded code" in ws.sent[0]["message"]


async def test_replot_popout_serves_independent_route_and_close_releases_it(
    tmp_path: Path,
) -> None:
    # A popout replays the code into its own route (an independent figure), skips
    # the poster (the record already exists), and the close releases that route.
    st, ws, session = _plot_state(tmp_path)
    await st._replot_turn("artifacts/res.png", "popout", None)
    (ready,) = [m for m in ws.sent if m["type"] == "popout_ready"]
    assert ready["error"] is None
    # The popup gets the scale-to-fit wrapper, sized from the figure's echo
    # (1600x900 from the fake kernel), hosting the independent live route.
    assert ready["url"] == f"/popout/{session.session_id}?route=res--pop1&w=1600&h=900"
    assert not any(m["type"] == "viz" for m in ws.sent)  # no artifact re-recorded
    serve = next(c for c in session.julia.calls if "MakkerWebPlots.live(" in c)
    assert "res--pop1" in serve
    assert "poster = false" in serve  # poster skipped for the ephemeral view

    await st._close_popout(ready["url"])
    close = session.julia.calls[-1]
    assert "MakkerWebPlots.close_plots(" in close and "res--pop1" in close
    # A second close for the same URL is a no-op (the route is no longer ours).
    calls = len(session.julia.calls)
    await st._close_popout(ready["url"])
    assert len(session.julia.calls) == calls


async def test_replot_with_target_size_refits_the_figure(tmp_path: Path) -> None:
    # A replay that carries a client-measured size (the popup window) *fits*
    # the figure to it by the same rule as a fresh plot, squash floors included,
    # never a raw resize that could crush a wide layout into a small window.
    st, ws, session = _plot_state(tmp_path)
    await st._start_replot(
        {"type": "replot", "record": "artifacts/res.png", "width": 900, "height": 850}
    )
    await st._turn
    serve = next(c for c in session.julia.calls if "MakkerWebPlots.live(" in c)
    assert "fit = (900, 850)" in serve
    # The viz reports the echoed size, not the request: the figure's own layout
    # has the last word on what a resize actually produced.
    viz = next(m for m in ws.sent if m["type"] == "viz")
    assert (viz["width"], viz["height"]) == (1600, 900)


async def test_replot_with_junk_size_replays_unresized(tmp_path: Path) -> None:
    st, _ws, session = _plot_state(tmp_path)
    await st._start_replot(
        {"type": "replot", "record": "artifacts/res.png", "width": "huge", "height": -3}
    )
    await st._turn
    serve = next(c for c in session.julia.calls if "MakkerWebPlots.live(" in c)
    assert "fit =" not in serve and "size =" not in serve


async def test_replot_without_size_fits_the_session_panel_hint(tmp_path: Path) -> None:
    # A plain regenerate re-fits to the panel the same way a fresh plot does:
    # the client refreshes the hint just before sending the replot.
    st, _ws, session = _plot_state(tmp_path)
    session.web_canvas_hint = (900, 1100)
    await st._start_replot({"type": "replot", "record": "artifacts/res.png"})
    await st._turn
    serve = next(c for c in session.julia.calls if "MakkerWebPlots.live(" in c)
    assert "fit = (900, 1100)" in serve


async def test_refit_resizes_the_live_figure_in_place(tmp_path: Path) -> None:
    # The canvas's stage-mismatch message: the kernel resize!-es the routed
    # figure (no code re-run) and answers refit_done with the echoed size; junk
    # states drop the request silently; the client's scaled presentation is
    # the always-correct fallback.
    st, ws, session = _plot_state(tmp_path)
    session.web_plot_secret = "s3cret"  # the live server that serves the figure
    await st.handle({"type": "refit", "record": "artifacts/res.png", "width": 1200, "height": 1000})
    await asyncio.gather(*st._refits)
    call = session.julia.calls[-1]
    assert "(1200, 1000)" in call
    assert '"/s3cret/viz/res"' in call
    done = next(m for m in ws.sent if m["type"] == "refit_done")
    assert (done["record"], done["width"], done["height"]) == ("artifacts/res.png", 1200, 1000)
    assert not any(m["type"] == "viz" for m in ws.sent)  # in place: no re-pin

    calls = len(session.julia.calls)
    await st.handle({"type": "refit", "record": "artifacts/res.png", "width": 9, "height": 9})
    await st.handle({"type": "refit", "record": "artifacts/nope.png", "width": 900, "height": 900})
    await asyncio.gather(*st._refits)
    assert len(session.julia.calls) == calls  # junk size and unknown record: dropped


def test_fit_target_is_the_panel_shape_scaled_only_by_the_floors() -> None:
    # The one fit rule (the Python twin of ``fit_target`` in web_plots.jl): aspect clamped
    # near the authored shape (letterbox rather than distort), fitted inside
    # the panel at full text size, scaled up only by the squash floors.
    from makker.interfaces.server.live import _fit_target

    # A panel at least as big as the figure, shaped within the clamp: the
    # target IS the panel, no bands.
    assert _fit_target([1200, 900], [1000, 800]) == [1200, 900]
    # A panel shorter than the figure: the floor keeps the authored height and
    # the browser scales the result down.
    assert _fit_target([1200, 800], [1000, 900]) == [1350, 900]
    # A wide figure in a narrow panel: the aspect clamp reshapes it toward the
    # panel, but the squash floor keeps it at its authored width. The browser
    # scales it down instead, which is what keeps every label whole; a
    # compressed canvas hangs fixed-pixel text out past its edge.
    assert _fit_target([700, 901], [1600, 800]) == [1600, 1200]
    # A tall figure in a flat panel: widened only to 3/2 of its aspect,
    # full height, mild side bands, never stretched flat.
    assert _fit_target([1600, 900], [800, 1000]) == [1200, 1000]
    # The cap: a huge authored figure cannot demand an absurd canvas.
    assert _fit_target([500, 400], [4000, 3000]) == [1500, 1200]
    # No authored size recorded (or junk): the stage itself is the target.
    assert _fit_target([800, 600], None) == [800, 600]
    assert _fit_target([800, 600], [0, 900]) == [800, 600]


async def test_refit_anchors_its_floor_to_the_authored_size(tmp_path: Path) -> None:
    # A wide-authored figure re-fitted for a narrow panel keeps its *authored*
    # width, not whatever it was last resized to, so repeated refits never
    # ratchet it narrower; the panel only decides its shape.
    from makker.trace import schema

    st, ws, session = _plot_state(tmp_path)
    session.trace.append(
        schema.ARTIFACT,
        schema.artifact_payload(
            path="artifacts/wide.png",
            mime="image/png",
            caption="Wide",
            format="png",
            kind="plot",
            size_px=[1067, 951],
            authored_px=[1600, 800],
            slot="wide",
            live_url="/live/x/viz/wide",
            source_code="plot_reservoir(model)",
        ),
    )
    await st.handle({"type": "refit", "record": "artifacts/wide.png", "width": 700, "height": 901})
    await asyncio.gather(*st._refits)
    call = session.julia.calls[-1]
    # The aspect clamp reshapes it toward the panel (4:3, from 2:1) and the
    # squash floor then holds the authored 1600 width rather than the 1067 the
    # panel would allow. The browser scales the result down.
    assert "(1600, 1200)" in call
    done = next(m for m in ws.sent if m["type"] == "refit_done")
    assert (done["width"], done["height"]) == (1600, 1200)


async def test_refit_widens_a_tall_figure_only_to_the_distortion_bound(tmp_path: Path) -> None:
    # A portrait-authored figure re-fitted for a wide flat panel widens only to
    # 3/2 of its authored aspect, and keeps its authored height: full height at
    # full text size with mild side bands, never stretched flat.
    from makker.trace import schema

    st, ws, session = _plot_state(tmp_path)
    session.trace.append(
        schema.ARTIFACT,
        schema.artifact_payload(
            path="artifacts/tall.png",
            mime="image/png",
            caption="Tall",
            format="png",
            kind="plot",
            size_px=[800, 1000],
            authored_px=[800, 1000],
            slot="tall",
            live_url="/live/x/viz/tall",
            source_code="plot_wells(model)",
        ),
    )
    await st.handle({"type": "refit", "record": "artifacts/tall.png", "width": 1600, "height": 900})
    await asyncio.gather(*st._refits)
    call = session.julia.calls[-1]
    assert "(1200, 1000)" in call
    done = next(m for m in ws.sent if m["type"] == "refit_done")
    assert (done["width"], done["height"]) == (1200, 1000)


async def test_a_replay_that_blows_up_still_ends_its_turn(tmp_path: Path) -> None:
    # A replay holds the turn guard, and the UI shows it as working until the
    # turn ends. Anything that escapes without a closing message leaves the
    # front end spinning with nothing to click, the "it just hung" bug. Even
    # a failure nobody anticipated has to end the turn.
    st, ws, session = _plot_state(tmp_path)

    async def _explode(code: str):
        raise RuntimeError("kaboom")

    session.julia._eval_handler = _explode
    await st._start_replot({"type": "replot", "record": "artifacts/res.png"})
    await st._turn
    kinds = [m["type"] for m in ws.sent]
    assert "error" in kinds, kinds
    assert "turn_end" in kinds, kinds  # the UI is released either way


async def test_a_wedged_refit_gives_the_kernel_back(tmp_path: Path) -> None:
    # Kernel evals serialize on one lock and have no deadline of their own,
    # which is right for work the user asked for and wrong for a cosmetic
    # resize: an eval that never returns here would hold the lock and every
    # later turn would sit silent behind it, the worst failure to have in
    # front of an audience. The re-fit gives up instead, and the view simply
    # stays scaled.
    from makker.agent import plot_julia
    from makker.agent.plot_julia import refit_web

    _st, _ws, session = _plot_state(tmp_path)
    started = asyncio.Event()

    async def _wedged(code: str):
        started.set()
        await asyncio.sleep(3600)  # never returns on its own

    session.julia._eval_handler = _wedged
    monkey = plot_julia.REFIT_TIMEOUT_S
    plot_julia.REFIT_TIMEOUT_S = 0.05
    try:
        err, echoed = await refit_web(session, "res", [900, 600])
    finally:
        plot_julia.REFIT_TIMEOUT_S = monkey
    assert started.is_set()  # it really did reach the kernel
    assert echoed is None and err is not None and "in time" in err


async def test_a_refit_deadline_counts_only_the_resize(tmp_path: Path) -> None:
    # A refit that queued behind a long eval used to count the queue against its
    # deadline, so it could expire just as the resize began, and cancelling then
    # interrupts Julia mid-resize: wasted at best, and a restart when the
    # interrupt went astray. It now waits for an idle kernel and only then starts
    # the clock, so a long wait in the queue costs nothing.
    from makker.agent import plot_julia
    from makker.agent.plot_julia import refit_web

    _st, _ws, session = _plot_state(tmp_path)
    session.julia.busy = True  # a long eval holds the kernel
    monkey = plot_julia.REFIT_TIMEOUT_S
    plot_julia.REFIT_TIMEOUT_S = 0.05
    try:
        refit = asyncio.create_task(refit_web(session, "res", [900, 600]))
        await asyncio.sleep(0.5)  # ten deadlines
        assert not refit.done()
        assert not any("refit(" in code for code in session.julia.calls)
        session.julia.busy = False
        err, echoed = await asyncio.wait_for(refit, timeout=5)
    finally:
        plot_julia.REFIT_TIMEOUT_S = monkey
    assert err is None, err
    assert echoed == [900, 600]


async def test_a_newer_refit_replaces_one_still_waiting(tmp_path: Path) -> None:
    # A view resized again and again during a long run must not queue a re-fit
    # per resize, to run one after another at stale sizes once the run ends: only
    # the latest size is applied.
    from makker.agent.plot_julia import refit_web

    _st, _ws, session = _plot_state(tmp_path)
    session.julia.busy = True  # a long eval holds the kernel
    older = asyncio.create_task(refit_web(session, "res", [700, 500]))
    await asyncio.sleep(0.05)
    newer = asyncio.create_task(refit_web(session, "res", [900, 600]))
    other_view = asyncio.create_task(refit_web(session, "res--pop1", [800, 800]))
    err, _ = await asyncio.wait_for(older, timeout=5)
    assert err is not None and "newer resize" in err
    session.julia.busy = False
    assert await asyncio.wait_for(newer, timeout=5) == (None, [900, 600])
    assert (await asyncio.wait_for(other_view, timeout=5))[0] is None
    resizes = [code for code in session.julia.calls if "refit(" in code]
    assert len(resizes) == 2 and not any("700" in code for code in resizes)


async def test_refit_queues_behind_a_running_turn_without_blocking(tmp_path: Path) -> None:
    # A refit during a simulation must neither be dropped (the stage would stay
    # letterboxed with nothing to retry it) nor block the WebSocket loop (a
    # cancel must still get through): it is spawned, queues on the kernel's own
    # eval lock, and lands when the kernel frees.
    st, _ws, session = _plot_state(tmp_path)

    async def _hang() -> None:
        await asyncio.sleep(30)

    st._turn = asyncio.create_task(_hang())
    try:
        await st.handle(
            {"type": "refit", "record": "artifacts/res.png", "width": 1500, "height": 900}
        )
        # handle() returned immediately (no await on the eval); the spawned task
        # completes on its own even though the "turn" is still running.
        await asyncio.gather(*st._refits)
        assert any("(1500, 900)" in c for c in session.julia.calls)
    finally:
        st._turn.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await st._turn


async def test_canvas_size_hint_lands_on_the_session(tmp_path: Path) -> None:
    # The ui_event hint doubles as live session state for plot_julia; junk
    # measurements never overwrite a good hint.
    st, _ws, session = _plot_state(tmp_path)
    await st.handle(
        {"type": "ui_event", "payload": {"kind": "canvas_size", "width": 810, "height": 930}}
    )
    assert session.web_canvas_hint == (810, 930)
    await st.handle({"type": "ui_event", "payload": {"kind": "canvas_size", "width": 5}})
    assert session.web_canvas_hint == (810, 930)
    await st.handle({"type": "ui_event", "payload": "not a dict"})
    assert session.web_canvas_hint == (810, 930)


async def test_the_approval_mode_changes_under_a_running_turn(tmp_path: Path) -> None:
    # It is read at each tool call, so the next call of the turn runs in it. A
    # model switch rebuilds the agent, and waits for the turn.
    st, ws, _session = _plot_state(tmp_path)

    async def _hang() -> None:
        await asyncio.sleep(30)

    st._turn = asyncio.create_task(_hang())
    try:
        await st.handle({"type": "command", "command": "set_approval", "arg": "auto"})
        assert ws.sent[-1] == {"type": "approval_mode", "mode": "auto"}
        assert st._host.approval_mode == "auto"
        assert st._snapshot()["approval_mode"] == "auto"
        await st.handle({"type": "command", "command": "set_model", "arg": "anthropic:c"})
        await asyncio.sleep(0)
        assert ws.sent[-1]["type"] == "queue"
        assert [i["text"] for i in ws.sent[-1]["items"]] == ["/model anthropic:c"]
        # Saved settings for the agent to take up, on the model it has by then.
        await st.handle({"type": "command", "command": "set_model", "arg": ""})
        await asyncio.sleep(0)
        assert ws.sent[-1]["items"][-1]["text"] == "New settings"
    finally:
        st._turn.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await st._turn


async def test_replot_refused_while_busy(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)

    async def _hang() -> None:
        await asyncio.sleep(30)

    st._turn = asyncio.create_task(_hang())
    try:
        await st._start_replot({"type": "replot", "record": "artifacts/res.png"})
        assert ws.sent[-1]["type"] == "error"
        await st._start_replot(
            {"type": "replot", "record": "artifacts/res.png", "target": "popout"}
        )
        assert ws.sent[-1]["type"] == "popout_ready"
        assert ws.sent[-1]["url"] is None
        assert "finish the current turn" in ws.sent[-1]["error"]
    finally:
        st._turn.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await st._turn


def test_command_reconfigures_session(tmp_path: Path) -> None:
    # A `command` message rebuilds the agent in place for a new model, and sets
    # the approval mode on the live policy without a rebuild. reconfigure is
    # stubbed here (the real one rebuilds a provider-backed agent); a following
    # unknown command, whose error we read, proves the first were processed in order.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        host = manager.get(sid)
        calls: list[dict] = []

        def switch(**kw: Any) -> None:
            calls.append(kw)
            host._model = kw["model"]

        host.reconfigure = switch  # type: ignore[method-assign]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "command", "command": "set_model", "arg": "anthropic:c"})
            switched = _answer(ws)  # the page shows a switch only once it took
            meter = _answer(ws)  # and the context against the new window
            # Its settings changed: rebuilt on the model it has.
            ws.send_json({"type": "command", "command": "set_model", "arg": ""})
            assert _answer(ws) == switched and _answer(ws)["type"] == "context"
            ws.send_json({"type": "command", "command": "set_approval", "arg": "auto"})
            ws.send_json({"type": "command", "command": "bogus"})
            mode = _answer(ws)
            err = _answer(ws)
        # A later connection is told the model the session runs.
        with client.websocket_connect(f"/sessions/{sid}/stream") as ws:
            snapshot = ws.receive_json()
    assert calls == [{"model": "anthropic:c"}] * 2
    assert switched == {"type": "model", "model": "anthropic:c"}
    assert mode == {"type": "approval_mode", "mode": "auto"}
    # Saved like the terminal's switch: the next session here starts on it.
    from makker.paths import workspace_root
    from makker.recent_models import load_recent_models
    from makker.workspace import load_workspace_config

    assert load_workspace_config(workspace_root()).model == "anthropic:c"
    assert load_recent_models()[0] == "anthropic:c"
    assert meter["type"] == "context"
    assert host.approval_mode == "auto"
    assert err["type"] == "error" and "bogus" in err["message"]
    assert snapshot["model"] == "anthropic:c"


def test_command_compact_and_add_dir(tmp_path: Path) -> None:
    # /compact and /add-dir reply with a `notice`; the host methods are stubbed
    # (the real ones summarize via a model / mutate the backend).
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        host = manager.get(sid)
        host.add_dir = lambda arg: f"added:{arg}"  # type: ignore[method-assign]

        async def fake_compact() -> tuple[str, None]:
            return "compacted:ok", None

        host.compact = fake_compact  # type: ignore[method-assign]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "command", "command": "add_dir", "arg": "/data"})
            n1 = _answer(ws)
            ws.send_json({"type": "command", "command": "compact"})
            n2 = _answer(ws)
            meter = _answer(ws)
    assert n1 == {"type": "notice", "text": "added:/data", "command": "add_dir"}
    assert meter["type"] == "context"
    assert n2 == {"type": "notice", "text": "compacted:ok", "command": "compact"}


async def test_compacting_can_be_stopped_and_always_answers(tmp_path: Path) -> None:
    # The summary is a model call, which can take minutes.
    from makker.session_host import HostBusy

    st, _ws, _session = _plot_state(tmp_path)
    started = asyncio.Event()

    async def slow() -> tuple[str, None]:
        started.set()
        await asyncio.sleep(60)
        return "never", None

    async def compact_with(compact: Any) -> None:
        st._host.compact = compact
        await st.handle({"type": "command", "command": "compact"})

    await compact_with(slow)
    await started.wait()
    later = _FakeWS()
    await st.attach(later)
    assert later.sent[0]["busy"] is True
    await st.handle({"type": "cancel"})
    await asyncio.gather(*st._queue_tasks)
    answers = [m for m in later.sent[1:] if m["type"] != "queue"]
    assert answers == [{"type": "notice", "text": "Compaction stopped.", "command": "compact"}]
    assert not st._busy()

    for problem, kind in ((HostBusy("wait a little"), "notice"), (OSError("no model"), "error")):

        async def refuse(problem: Exception = problem) -> tuple[str, None]:
            raise problem

        await compact_with(refuse)
        await asyncio.gather(*st._queue_tasks)
        answer = [m for m in later.sent if m["type"] != "queue"][-1]
        assert (answer["type"], answer["command"]) == (kind, "compact")


def test_transcript_and_memory_endpoints(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        html = client.get(f"/sessions/{sid}/transcript")
        assert html.status_code == 200 and "text/html" in html.headers["content-type"]
        assert html.headers["content-disposition"].startswith("attachment")
        # To read in the canvas: inline, and sandboxed away from the page's origin.
        shown = client.get(f"/sessions/{sid}/transcript", params={"view": "1"})
        assert "content-disposition" not in shown.headers and shown.text == html.text
        assert shown.headers["content-security-policy"].startswith("sandbox allow-scripts")
        md = client.get(f"/sessions/{sid}/transcript", params={"format": "md"})
        assert md.status_code == 200 and "markdown" in md.headers["content-type"]
        mem = client.get(f"/sessions/{sid}/memory")
        assert mem.status_code == 200 and "Memory" in mem.text
        assert client.get("/sessions/nope/transcript").status_code == 404


def test_a_session_downloads_as_its_transcript_and_what_it_made(tmp_path: Path) -> None:
    import io
    import zipfile

    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        out = client.app.state.manager.get(sid).session.output_dir
        (out / "artifacts").mkdir(parents=True, exist_ok=True)
        (out / "artifacts" / "rates.png").write_bytes(b"png")
        (out / "transcript.md").write_text("an older copy", encoding="utf-8")
        got = client.get(f"/sessions/{sid}/archive")
        assert client.get("/sessions/nope/archive").status_code == 404

    assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
    assert got.headers["content-disposition"] == f'attachment; filename="{out.name}.zip"'
    with zipfile.ZipFile(io.BytesIO(got.content)) as archive:
        assert archive.testzip() is None
        # The transcript is written now, and is there once.
        assert sorted(archive.namelist()) == [
            f"{out.name}/artifacts/rates.png",
            f"{out.name}/transcript.html",
            f"{out.name}/transcript.md",
        ]
        assert b"<html" in archive.read(f"{out.name}/transcript.html")
        assert archive.read(f"{out.name}/transcript.md") != b"an older copy"


def test_context_endpoint_reports_the_context(tmp_path: Path) -> None:
    # /context returns the report the TUI renders. It reads the trace from a fresh
    # connection because the endpoint runs in a threadpool and the session's own
    # SQLite connection is bound to the thread it was created on — a regression
    # guard for the cross-thread error that returned a 500.
    from makker.trace import TraceLog

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        state_dir = manager.get(sid).session.state_dir  # type: ignore[union-attr]
        with TraceLog(state_dir / "trace.sqlite") as log:  # own connection (test thread)
            log.append("model_usage", {"input_tokens": 1200, "output_tokens": 80})
        resp = client.get(f"/sessions/{sid}/context")
        assert resp.status_code == 200
        assert resp.json()["breakdown"] == [{"key": "all", "label": "In context", "tokens": 1280}]
        assert client.get("/sessions/nope/context").status_code == 404


def test_model_window_endpoint_reports_the_budget(tmp_path: Path, monkeypatch) -> None:
    from makker import models

    monkeypatch.setattr(models, "model_profile", lambda model_id: {})
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/models/window", params={"model": "openai:gpt-from-the-future"}).json()
    assert body == {
        "model": "openai:gpt-from-the-future",
        "window": 200_000,
        "window_source": "assumed",
        "compact_at": 170_000,
    }


def test_history_endpoint_shape(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        body = client.get("/sessions/history").json()
    assert isinstance(body.get("sessions"), list)
    for s in body["sessions"]:
        assert {"id", "title", "started", "sim", "live"} <= set(s)


def test_every_connection_opens_with_the_session_as_it_stands(tmp_path: Path) -> None:
    # The replay used to be a separate request, so a reconnect that skipped it
    # (or a turn that kept writing after it) left the page behind the session.
    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        stream = f"/sessions/{sid}/stream"
        with client.websocket_connect(stream) as ws:
            first = ws.receive_json()
            ws.send_json({"type": "prompt", "text": "hi"})
            _drain_turn(ws)
        with client.websocket_connect(stream) as ws:
            again = ws.receive_json()

    assert first == {
        "type": "snapshot",
        "messages": [],
        "turn": [],
        "busy": False,
        "model": None,
        "approval_mode": "ask",
        "context": None,
        "setups": [],
        "queue": [],
    }
    assert again["type"] == "snapshot" and again["busy"] is False
    assert {"type": "user", "text": "hi"} in again["messages"]


async def test_a_busy_session_is_never_evicted_or_deleted(tmp_path: Path) -> None:
    # The turn outliving its socket is only safe if nothing tears the kernel down
    # under it: the host is detached by then, so `attached` alone no longer covers
    # it.
    manager = _manager(echo_agent, tmp_path, max_live=2)
    try:
        working = await manager.create()
        working.detach()  # the connection that started the turn has gone
        working._driving = 1  # a turn under way

        # Opening two more would evict the oldest, which is the busy one.
        for _ in range(2):
            await manager.create()
        assert working.session_id in manager.list_ids()

        # And a delete that demands an idle session refuses it.
        with pytest.raises(SessionBusyError):
            await manager.close(working.session_id, require_idle=True)

        # Once the turn ends it is an ordinary idle session again.
        working._driving = 0
        assert await manager.close(working.session_id, require_idle=True)
    finally:
        await manager.aclose()


async def test_a_session_whose_jobs_still_run_is_not_closed_for_being_idle(
    tmp_path: Path,
) -> None:
    # A job ends with its session, and its turn is over long before it is: with
    # no socket and no turn the session looks idle, and closing it to make room,
    # for an update or on a stray delete would stop the user's run.
    import sys
    from contextlib import AsyncExitStack

    from makker.jobs.manager import Jobs, StillRunning

    project = tmp_path / "project"
    project.mkdir()
    sleeper = f'"{sys.executable}" -c "import time; time.sleep(60)"'

    async def host_factory(
        *, model, approval_mode, workspace, resume, session_id, plugins=()
    ) -> SessionHost:
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        session.jobs = Jobs(project, session_id=session.session_id, eval_wait=0.05)
        stack = AsyncExitStack()
        stack.push_async_callback(session.jobs.aclose)  # as a real session's close does
        return SessionHost(session=session, agent=echo_agent(), exit_stack=stack)

    async def ended(jobs: Jobs, job_id: str) -> str:
        (job,) = await jobs.wait([job_id], 30.0)
        return job.state

    manager = SessionManager(host_factory=host_factory, max_live=1)
    try:
        working = await manager.create()
        sid, jobs = working.session_id, working.session.jobs
        assert not working.holds_work and not manager.any_busy()

        command = jobs.start(sleeper)
        await manager.create()  # over the cap, and the oldest is the one with the job
        assert sid in manager.list_ids()
        assert jobs.get(command.id).state == "running"
        assert manager.any_busy()  # so the browser's update waits for it too
        with pytest.raises(SessionBusyError) as refused:
            await manager.close(sid, require_idle=True)
        assert busy_detail(refused.value).startswith("This session has jobs or messages left.")
        jobs.stop(command.id)
        assert await ended(jobs, command.id) == "stopped"
        assert not working.holds_work

        # One that waits for cores is as much the session's as one that runs.
        jobs.cores = 1
        first, waiting = jobs.start(sleeper), jobs.start(sleeper)
        assert jobs.get(waiting.id).state == "queued"
        jobs.stop(first.id)
        assert await ended(jobs, first.id) == "stopped"
        assert working.holds_work
        jobs.stop(waiting.id)
        assert await ended(jobs, waiting.id) == "stopped"
        assert not working.holds_work

        # Code in a REPL that outlived its call's wait.
        release = asyncio.Event()

        async def evaluate(sink) -> str:
            await release.wait()
            return "the result"

        with pytest.raises(StillRunning):
            await jobs.run_eval("run_julia", evaluate)
        await manager.create()
        assert sid in manager.list_ids() and manager.any_busy()
        release.set()
        assert await jobs.attend("eval-1", timeout=5) == "the result"
        assert not working.holds_work

        # A kept job goes on without the session, so it holds nothing back.
        kept = jobs.start(sleeper, keep=True)
        assert not working.holds_work and not manager.any_busy()
        jobs.stop(kept.id)
        assert await ended(jobs, kept.id) == "stopped"

        # The user stopping the session ends its jobs with it, as the docs say.
        last = jobs.start(sleeper)
        assert await manager.stop(sid) is True
        assert sid not in manager.list_ids()
        assert jobs.get(last.id).state == "stopped"
    finally:
        await manager.aclose()


def test_max_live_sessions_is_configurable(monkeypatch: pytest.MonkeyPatch) -> None:
    # Each live session pins a Julia process, so the cap is a memory decision that
    # belongs to whoever runs the server, not to a constant in the source.
    from makker.interfaces.server.manager import DEFAULT_MAX_LIVE

    def cap() -> int:
        return SessionManager()._max_live

    monkeypatch.delenv("MAKKER_MAX_LIVE_SESSIONS", raising=False)
    assert cap() == DEFAULT_MAX_LIVE

    monkeypatch.setenv("MAKKER_MAX_LIVE_SESSIONS", "10")
    assert cap() == 10

    # A typo must not stop the server from starting, and neither must a value
    # that would leave no room for the session being opened.
    for bad in ("", "  ", "lots", "0", "-3", "3.5"):
        monkeypatch.setenv("MAKKER_MAX_LIVE_SESSIONS", bad)
        assert cap() == DEFAULT_MAX_LIVE, bad

    # The user's own setting counts from when it is saved, under the variable.
    from makker.user_config import update_user_config

    manager = SessionManager()
    update_user_config(max_live_sessions=7)
    assert manager._max_live == 7
    monkeypatch.setenv("MAKKER_MAX_LIVE_SESSIONS", "10")
    assert manager._max_live == 10

    # An explicit argument still wins, which is what the tests here rely on.
    assert SessionManager(max_live=2)._max_live == 2


def test_opening_a_session_does_not_reorder_the_list(tmp_path: Path) -> None:
    # Ordering is by when a chat was last worked on, so merely reopening one must
    # not send it to the top. A resume writes lifecycle events, and counting every
    # event kind made a session look freshly edited just for being clicked.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()
    root.mkdir(parents=True, exist_ok=True)
    older, newer = "2026-06-20-1000-aaaa", "2026-06-20-1100-bbbb"
    for sid in (older, newer):  # appended in order, so `newer` speaks last
        d = root / sid
        d.mkdir()
        with TraceLog(d / "trace.sqlite") as log:
            log.append("session_start", {"session_id": sid, "simulator": "demo"})
            log.append("message_user", {"content": f"work on {sid}"})

    with _client(echo_agent, tmp_path) as client:

        def order() -> list[str]:
            return [s["id"] for s in client.get("/sessions/history").json()["sessions"]]

        assert order() == [newer, older]

        # Opening the older one grows its trace with lifecycle events, and leaves
        # it where it was.
        assert client.post(f"/sessions/{older}/resume", json={}).status_code == 200
        with TraceLog(root / older / "trace.sqlite") as log:
            log.append("session_end", {"session_id": older})
        assert order() == [newer, older]

        # Saying something in it does move it to the top.
        with TraceLog(root / older / "trace.sqlite") as log:
            log.append("message_assistant", {"content": "carrying on"})
        assert order() == [older, newer]


@pytest.mark.usefixtures("no_wait_for_pages")
def test_live_marker_follows_the_kernel_budget(tmp_path: Path) -> None:
    # Only DEFAULT_MAX_LIVE hosts (and so Julia kernels) are kept at once, so most
    # of a long history can never be live: opening one evicts the oldest, which
    # loses its marker. What must always hold is that the session you just clicked
    # comes back live, whether or not it had been evicted.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()
    root.mkdir(parents=True, exist_ok=True)

    def on_disk(session_id: str) -> None:
        d = root / session_id
        d.mkdir(exist_ok=True)
        with TraceLog(d / "trace.sqlite") as log:
            log.append("session_start", {"session_id": session_id, "simulator": "demo"})
            log.append("message_user", {"content": f"prompt {session_id}"})

    manager = _manager(echo_agent, tmp_path, max_live=3)
    with TestClient(create_app(manager)) as client:

        def live() -> set[str]:
            body = client.get("/sessions/history").json()["sessions"]
            return {s["id"] for s in body if s["live"]}

        ids = []
        for _ in range(5):
            sid = client.post("/sessions", json={}).json()["session_id"]
            on_disk(sid)
            ids.append(sid)

        # Capped at the budget, oldest evicted first.
        assert live() == set(ids[2:])
        assert ids[0] not in live()

        # Clicking the evicted one brings it back, on a fresh kernel.
        body = client.post(f"/sessions/{ids[0]}/resume", json={}).json()
        assert body["kernel_restarted"] is True
        assert ids[0] in live()
        assert len(live()) == 3  # still capped: reviving it evicted the next oldest

        # Clicking one that is still live keeps it live, without restarting Julia.
        body = client.post(f"/sessions/{ids[4]}/resume", json={}).json()
        assert body["kernel_restarted"] is False
        assert ids[4] in live()


def test_history_changed_arrives_before_the_turn_ends(tmp_path: Path) -> None:
    # A session is only listable once its first prompt is on the trace, and the
    # nudge used to ride on the titling hook, which runs after the turn. A new
    # chat therefore stayed out of the sidebar for as long as the turn took, which
    # is minutes when it runs a simulation. It must land while the turn is going.
    with _client(streaming_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "hi"})
            events = _drain_turn(ws)

    kinds = [e["type"] for e in events]
    nudges = [
        i
        for i, e in enumerate(events)
        if e["type"] == "ui" and e.get("action") == "history_changed"
    ]
    assert nudges, f"no history_changed in {kinds}"
    # Strictly before the end of the turn, and only one per turn.
    assert len(nudges) == 1
    assert nudges[0] < kinds.index("turn_end")


def test_history_marks_live_sessions(tmp_path: Path) -> None:
    # The sidebar draws its dot from this, so it has to track the in-memory
    # registry: live while the host is resident, and never for a session this
    # server only knows from disk.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()
    root.mkdir(parents=True, exist_ok=True)

    def on_disk(session_id: str) -> None:
        """A listable session directory, which is what /sessions/history reads."""
        d = root / session_id
        d.mkdir(exist_ok=True)
        with TraceLog(d / "trace.sqlite") as log:
            log.append("session_start", {"session_id": session_id, "simulator": "jutuldarcy"})
            log.append("message_user", {"content": f"conversation {session_id}"})

    stale = "2026-06-20-1835-dead"
    on_disk(stale)

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        # The test manager keeps its state under tmp_path, so mirror the live
        # session into the listed root: history joins the two by id.
        on_disk(sid)

        def entries() -> dict[str, dict]:
            return {s["id"]: s for s in client.get("/sessions/history").json()["sessions"]}

        assert entries()[sid]["live"] is True
        assert entries()[stale]["live"] is False

        # A connection attaching does not change it: the flag is about the host
        # being resident, not about who is holding it.
        host = manager.get(sid)
        assert host is not None and host.attach()
        assert entries()[sid]["live"] is True
        host.detach()

        # A chat left while it works says so, and so does one left waiting on an
        # approval: the page marks both, so the user can switch back and forth.
        assert (entries()[sid]["working"], entries()[sid]["waiting"]) == (False, False)
        host.turn_stream = SimpleNamespace(working=True, waiting=False)
        assert (entries()[sid]["working"], entries()[sid]["waiting"]) == (True, False)
        host.turn_stream = SimpleNamespace(working=False, waiting=True)
        assert (entries()[sid]["working"], entries()[sid]["waiting"]) == (False, True)
        host.turn_stream = None
        assert entries()[stale]["working"] is False

        # Dropped from the registry: only the on-disk conversation is left.
        assert client.delete(f"/sessions/{sid}").json() == {"ok": True}
        assert entries()[sid]["live"] is False


def test_history_derives_title_when_none_stored(tmp_path: Path) -> None:
    # A real conversation whose title file never landed (its titling never persisted)
    # must still appear in history, derived from its first prompt, instead of
    # vanishing. An abandoned new-chat (no prompt) is hidden.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()  # workspace_state_dir()/sessions under the autouse fixture
    root.mkdir(parents=True, exist_ok=True)

    convo = root / "2026-06-20-1835-aaaa"
    convo.mkdir()
    with TraceLog(convo / "trace.sqlite") as log:
        log.append("session_start", {"session_id": convo.name, "simulator": "battmo"})
        log.append("message_user", {"content": "Discharge the chen cell and plot the voltage"})

    empty = root / "2026-06-20-1840-bbbb"
    empty.mkdir()
    with TraceLog(empty / "trace.sqlite") as log:
        log.append("session_start", {"session_id": empty.name, "simulator": "battmo"})

    with _client(echo_agent, tmp_path) as client:
        sessions = client.get("/sessions/history").json()["sessions"]

    by_id = {s["id"]: s for s in sessions}
    assert "2026-06-20-1835-aaaa" in by_id  # the real conversation shows...
    shown = by_id["2026-06-20-1835-aaaa"]
    assert shown["title"].startswith("Discharge the chen cell")  # ...with a derived title
    assert shown["plugins"] == ["battmo"]
    assert "2026-06-20-1840-bbbb" not in by_id  # the abandoned new-chat stays hidden


def test_history_caps_by_last_use_not_creation(tmp_path: Path) -> None:
    # The `limit` cap is applied AFTER sorting by last use, not before: an old-created
    # but recently-used session must survive the cut, and a newest-created but
    # least-recently-used one is dropped.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()
    root.mkdir(parents=True, exist_ok=True)
    # Appended oldest-id last, so id order (newest first) is A,B,C while activity
    # order (latest last) is A,B,C — i.e. the oldest id, C, was used most recently.
    for sid in ("2026-06-22-2300-aaaa", "2026-06-22-1200-bbbb", "2026-06-22-0100-cccc"):
        d = root / sid
        d.mkdir()
        with TraceLog(d / "trace.sqlite") as log:
            log.append("session_start", {"session_id": sid, "simulator": "battmo"})
            log.append("message_user", {"content": f"work {sid[-4:]}"})

    with _client(echo_agent, tmp_path) as client:
        ids = [s["id"] for s in client.get("/sessions/history?limit=2").json()["sessions"]]

    assert ids[0] == "2026-06-22-0100-cccc"  # oldest id, used most recently → top
    assert "2026-06-22-2300-aaaa" not in ids  # newest id, used first → cut by the limit
    assert len(ids) == 2


def test_history_opens_only_the_traces_it_shows_and_only_when_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()
    for day in range(1, 6):
        d = root / f"2026-06-0{day}-1200-aaaa"
        d.mkdir(parents=True)
        at = datetime(2026, 6, day, 12, tzinfo=UTC)
        with TraceLog(d / "trace.sqlite") as log:
            log.append("message_user", {"content": f"day {day}"}, at=at)
        os.utime(d / "trace.sqlite", (at.timestamp() + 1,) * 2)
    opened: list[str] = []
    real = TraceLog.open_readonly
    monkeypatch.setattr(
        TraceLog, "open_readonly", lambda path: opened.append(path.parent.name[8:10]) or real(path)
    )

    with _client(echo_agent, tmp_path) as client:

        def titles() -> list[str]:
            opened.clear()
            sessions = client.get("/sessions/history?limit=2").json()["sessions"]
            return [s["title"] for s in sessions]

        assert titles() == ["day 5", "day 4"] and opened == ["05", "04"]
        assert titles() == ["day 5", "day 4"] and opened == []
        with TraceLog(root / "2026-06-01-1200-aaaa" / "trace.sqlite") as log:
            log.append("message_assistant", {"content": "used again"})
        assert titles() == ["day 1", "day 5"] and opened == ["01"]


def test_delete_refuses_a_session_open_in_a_connection(tmp_path: Path) -> None:
    # Deleting a session a connection is driving would tear its kernel down under a
    # running turn; refuse with 409. Once the socket closes (detaches), delete works.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid):
            assert client.delete(f"/sessions/{sid}").status_code == 409
        assert client.delete(f"/sessions/{sid}").status_code == 200


async def test_end_all_tool_streams_clears_state_and_cancels_flushes() -> None:
    # A cancelled/errored turn leaves tool-stream state behind; _end_all_tool_streams
    # must drop every per-call dict and cancel any pending trailing-flush task.
    import asyncio
    import contextlib

    st = _stream(_FakeWS(), SimpleNamespace(session=SimpleNamespace(queue=MessageQueue())))
    st._tool_streams["c1"] = "partial output"
    st._tool_render_at["c1"] = 1.0
    st._tool_delta_wire["c1"] = {"type": "tool", "event": "delta", "tool_call_id": "c1"}
    task = asyncio.create_task(asyncio.sleep(100))
    st._tool_flush["c1"] = task

    st._end_all_tool_streams()

    assert st._tool_streams == {} and st._tool_flush == {} and st._tool_delta_wire == {}
    with contextlib.suppress(asyncio.CancelledError):
        await task
    assert task.cancelled()


def test_history_ordered_by_last_use_not_creation(tmp_path: Path) -> None:
    # History is ordered by when each session was last used (its latest event), not
    # by when it was created: a session with an older id but more recent activity
    # comes first. This is the "order I last used it" the user expects.
    from makker.session import sessions_root
    from makker.trace import TraceLog

    root = sessions_root()
    root.mkdir(parents=True, exist_ok=True)

    newer_id = root / "2026-06-22-2000-newr"  # newer id, but used earlier
    newer_id.mkdir()
    with TraceLog(newer_id / "trace.sqlite") as log:
        log.append("session_start", {"session_id": newer_id.name, "simulator": "battmo"})
        log.append("message_user", {"content": "older activity"})

    older_id = root / "2026-06-22-1000-oldr"  # older id, but used just now
    older_id.mkdir()
    with TraceLog(older_id / "trace.sqlite") as log:  # appended after → later timestamp
        log.append("session_start", {"session_id": older_id.name, "simulator": "battmo"})
        log.append("message_user", {"content": "most recent activity"})

    with _client(echo_agent, tmp_path) as client:
        sessions = client.get("/sessions/history").json()["sessions"]

    order = [s["id"] for s in sessions if s["id"].endswith(("-newr", "-oldr"))]
    assert order == ["2026-06-22-1000-oldr", "2026-06-22-2000-newr"]


def test_session_overview_reads_plugins_first_prompt_and_last_activity(tmp_path: Path) -> None:
    from makker.interfaces.server.replay import _session_overview
    from makker.trace import TraceLog

    sd = tmp_path / "s1"
    sd.mkdir()
    with TraceLog(sd / "trace.sqlite") as log:
        log.append("session_start", {"session_id": "s1", "plugins": ["jutuldarcy", "opm"]})
        log.append("message_user", {"content": "build a 5-spot waterflood"})
        log.append("message_user", {"content": "now plot it"})  # only the first is used
    plugins, first_prompt, last_active = _session_overview(sd)
    assert (plugins, first_prompt) == (["jutuldarcy", "opm"], "build a 5-spot waterflood")
    assert last_active and last_active >= "2026"  # the most recent event's timestamp

    empty = tmp_path / "s2"
    empty.mkdir()
    with TraceLog(empty / "trace.sqlite") as log:
        # A trace from before plugins names the simulator.
        log.append("session_start", {"session_id": "s2", "simulator": "jutuldarcy"})
    plugins, first_prompt, _ = _session_overview(empty)
    assert (plugins, first_prompt) == (["jutuldarcy"], None)


def test_messages_endpoint_replays_conversation(tmp_path: Path) -> None:
    from makker.trace import TraceLog

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        state_dir = manager.get(sid).session.state_dir  # type: ignore[union-attr]
        with TraceLog(state_dir / "trace.sqlite") as log:  # own connection (test thread)
            log.append("message_user", {"content": "set up a reservoir"})
            log.append("message_reasoning", {"content": "I'll build a small grid"})
            log.append(
                "tool_call",
                {"id": "c1", "name": "run_julia", "args": {"code": "1+1"}},
            )
            log.append(
                "tool_result",
                {"tool_call_id": "c1", "name": "run_julia", "content": "2", "status": "success"},
            )
            log.append("message_assistant", {"content": "done — here it is"})
            log.append(
                "context_compaction",
                {"summarized": 16, "kept": 3, "offloaded": True, "manual": False, "cutoff": 16},
            )
        msgs = client.get(f"/sessions/{sid}/messages").json()["messages"]
    assert {"type": "user", "text": "set up a reservoir"} in msgs
    assert {"type": "reasoning", "text": "I'll build a small grid"} in msgs
    assert {"type": "assistant", "text": "done — here it is"} in msgs
    # A tool replays as a requested card followed by its finished result, so the
    # resumed chat shows the full tool card with its output (not just text).
    requested = next(m for m in msgs if m["type"] == "tool" and m["event"] == "requested")
    assert requested["tool_call_id"] == "c1" and requested["args"] == {"code": "1+1"}
    finished = next(m for m in msgs if m["type"] == "tool" and m["event"] == "finished")
    assert finished["tool_call_id"] == "c1" and finished["content"] == "2"
    # A compaction replays as the same note the live turn showed.
    compaction = next(m for m in msgs if m["type"] == "compaction")
    assert compaction["text"] == "Context compacted." and compaction["summarized"] == 16


def test_messages_endpoint_ends_resultless_tool_calls(tmp_path: Path) -> None:
    # A call that was stopped with its turn records no result, nor did an update of the
    # plan always. Replay must still emit a terminal event so the card resolves instead
    # of spinning forever on resume, and says of the stopped one what the page did live.
    from makker.trace import TraceLog

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        state_dir = manager.get(sid).session.state_dir  # type: ignore[union-attr]
        with TraceLog(state_dir / "trace.sqlite") as log:
            log.append("tool_call", {"id": "t1", "name": "write_todos", "args": {"todos": []}})
            log.append("tool_call", {"id": "t2", "name": "run_julia", "args": {"code": "f()"}})
            # deliberately no tool_result for either
        msgs = client.get(f"/sessions/{sid}/messages").json()["messages"]
    ends = {m["tool_call_id"]: m["event"] for m in msgs if m["type"] == "tool"}
    assert ends == {"t1": "finished", "t2": "stopped"}


def test_first_turn_generates_llm_title(tmp_path: Path, monkeypatch: Any) -> None:
    # After the first turn the server replaces the first-prompt title with a
    # content-aware one (best-effort) and nudges the front end to refresh history.
    from makker import session as session_mod
    from makker.agent import titling

    async def fake_title(model_id: Any, conversation: str) -> str:
        return "Reservoir Sweep Study"

    monkeypatch.setattr(titling, "generate_session_title", fake_title)

    with _client(echo_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "set up a small reservoir"})
            events = _drain_turn(ws)
            renamed = ws.receive_json()  # the post-turn history-refresh signal
    assert events[-1]["type"] == "turn_end"
    assert renamed["type"] == "ui" and renamed["action"] == "history_changed"
    assert renamed["payload"]["title"] == "Reservoir Sweep Study"
    # The new title is persisted, so a history listing shows it.
    titles = [s.title for s in session_mod.list_sessions(state_root=tmp_path)]
    assert "Reservoir Sweep Study" in titles


def test_upload_writes_to_workspace(tmp_path: Path) -> None:
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        manager.get(sid).workspace = tmp_path  # type: ignore[union-attr]
        resp = client.post(
            f"/sessions/{sid}/upload",
            files={"file": ("my data.csv", b"a,b\n1,2\n", "text/csv")},
        )
    assert resp.status_code == 200
    assert resp.json()["path"] == "uploads/my_data.csv"  # basename + sanitized
    assert (tmp_path / "uploads" / "my_data.csv").read_bytes() == b"a,b\n1,2\n"


def test_an_upload_never_replaces_another_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.interfaces.server.routes import artifacts

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        manager.get(sid).workspace = tmp_path  # type: ignore[union-attr]

        def upload(name: str, data: bytes) -> Any:
            return client.post(f"/sessions/{sid}/upload", files={"file": (name, data)})

        names = ["å.csv", "ø.csv", "å.csv", "a\u030a.csv", "../a b?.csv"]
        paths = [upload(n, str(i).encode()).json()["path"] for i, n in enumerate(names)]
        assert paths == [
            "uploads/å.csv",
            "uploads/ø.csv",
            "uploads/å-2.csv",
            "uploads/å-3.csv",
            "uploads/a_b_.csv",
        ]
        assert [(tmp_path / p).read_bytes() for p in paths] == [b"0", b"1", b"2", b"3", b"4"]

        # One refused as too large leaves the file of its name alone.
        monkeypatch.setattr(artifacts, "_MAX_UPLOAD_BYTES", 4)
        assert upload("å.csv", b"too much").status_code == 413
    assert (tmp_path / "uploads" / "å.csv").read_bytes() == b"0"
    assert len(list((tmp_path / "uploads").iterdir())) == len(names)


def test_resume_rejects_malformed_session_id(tmp_path: Path) -> None:
    # A client-supplied id that isn't the server-generated shape is refused before
    # any disk access, so it can't become a path traversal into mkdir.
    with _client(echo_agent, tmp_path) as client:
        resp = client.post("/sessions/foo%24bar/resume", json={})
    assert resp.status_code == 404


def test_a_number_json_cannot_say_reaches_the_page_as_text(tmp_path: Path) -> None:
    # A failed run is often recorded as rmse=NaN. A bare NaN is no JSON: the browser
    # would drop the whole message, and with a snapshot the whole chat.
    from makker.trace import TraceLog

    metrics = {"rmse": float("nan"), "peak": float("inf"), "steps": 3, "name": "a"}
    said = {"rmse": "NaN", "peak": "Infinity", "steps": 3, "name": "a"}

    def strict(text: str) -> Any:
        return json.loads(text, parse_constant=lambda name: pytest.fail(f"bare {name}"))

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        state_dir = manager.get(sid).session.state_dir  # type: ignore[union-attr]
        call = {"id": "c1", "name": "record_attempt", "args": {"metrics": metrics}}
        with TraceLog(state_dir / "trace.sqlite") as log:  # own connection (test thread)
            log.append("message_user", {"content": "calibrate"})
            log.append("tool_call", call)
        with client.websocket_connect(f"/sessions/{sid}/stream") as ws:
            snapshot = strict(ws.receive_text())
        listed = strict(client.get(f"/sessions/{sid}/messages").text)
    for messages in (snapshot["messages"], listed["messages"]):
        calls = [m["args"]["metrics"] for m in messages if m.get("args")]
        assert calls and all(call == said for call in calls)


def test_messages_rejects_malformed_session_id(tmp_path: Path) -> None:
    with _client(echo_agent, tmp_path) as client:
        resp = client.get("/sessions/foo%24bar/messages")
    assert resp.status_code == 404


def test_resume_refuses_when_session_in_use(tmp_path: Path) -> None:
    # Re-resuming a session another connection holds would tear its live kernel
    # down; the server returns 409 instead.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        manager.get(sid).attach()  # type: ignore[union-attr]  # simulate an active connection
        resp = client.post(f"/sessions/{sid}/resume", json={})
    assert resp.status_code == 409


async def test_acquire_attaches_promotes_and_refuses_a_second_connection(tmp_path: Path) -> None:
    # acquire() is the atomic claim a WebSocket makes: it attaches an idle live host
    # (so eviction, which skips attached hosts, can't tear it down mid-connect), and
    # returns None for a host that is missing or already attached elsewhere.
    manager = _manager(echo_agent, tmp_path)
    host = await manager.create()
    sid = host.session_id

    first = await manager.acquire(sid)
    assert first is host and host.attached
    assert await manager.acquire(sid) is None  # already attached: a second tab is refused
    assert await manager.acquire("no-such-session") is None  # not live

    host.detach()
    assert await manager.acquire(sid) is host  # reattachable once idle again


async def test_concurrent_resumes_of_one_session_start_one_kernel(tmp_path: Path) -> None:
    # Two at once (two tabs, or a retry while the first still prepares the env)
    # each started a kernel, and registering the second closed the first.
    started: list[str] = []
    gate = asyncio.Event()

    async def host_factory(*, session_id, **_kwargs) -> SessionHost:
        started.append(session_id)
        await gate.wait()
        session = Session.create(julia=FakeJulia(), session_id=session_id, state_root=tmp_path)
        return SessionHost(session=session, agent=echo_agent())

    manager = SessionManager(host_factory=host_factory)
    sid = default_session_id()
    first = asyncio.create_task(manager.resume(sid))
    second = asyncio.create_task(manager.resume(sid))
    await asyncio.sleep(0)
    gate.set()
    a, b = await asyncio.gather(first, second)

    assert a is b
    assert started == [sid]
    assert manager.list_ids() == [sid]


async def test_close_require_idle_refuses_an_attached_session(tmp_path: Path) -> None:
    # A delete must not tear a kernel down under a live connection: with require_idle
    # the check and the pop are one atomic step, raising rather than closing.
    manager = _manager(echo_agent, tmp_path)
    host = await manager.create()
    sid = host.session_id
    host.attach()
    with pytest.raises(SessionBusyError):
        await manager.close(sid, require_idle=True)
    assert manager.get(sid) is host  # still registered, untouched
    host.detach()
    assert await manager.close(sid, require_idle=True) is True


def test_respond_decision_without_message_sends_an_empty_message(tmp_path: Path) -> None:
    # langchain's HITL reads decision["message"] by subscript for a respond (unlike
    # reject), so the server must always include it. A respond with no text resolves
    # the turn and the resume decision carries message="" rather than omitting it.
    with _client(interrupt_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "please run"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"
            ws.send_json({"type": "decision", "decision": "respond"})  # no "message" field
            resumed = _drain_turn(ws)
            agent = client.app.state.manager.get(sid).agent  # type: ignore[attr-defined]
        decision = next(iter(agent.resume_inputs[-1].resume.values()))["decisions"][0]
    assert resumed[-1]["type"] == "turn_end"
    assert decision["type"] == "respond"
    assert decision["message"] == ""


def test_resume_reattaches_to_a_live_idle_session(tmp_path: Path) -> None:
    # Navigating back to a session that's still live (idle, not attached) must
    # reattach to the existing host rather than rebuild it, so its Julia REPL
    # state survives — and the response says the kernel was not restarted.
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        before = manager.get(sid)
        resp = client.post(f"/sessions/{sid}/resume", json={})
        assert resp.status_code == 200
        assert resp.json()["kernel_restarted"] is False
        assert manager.get(sid) is before  # the same live host, not a rebuilt one


async def _accept_recording_server(recorder: list[bytes]):
    """A bare TCP listener that records anything a client sends it."""

    async def handle(reader, writer):
        with contextlib.suppress(Exception):
            recorder.append(await asyncio.wait_for(reader.read(1), timeout=0.3))
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


def test_readiness_probe_never_reaches_the_plot_server(tmp_path: Path) -> None:
    """A HEAD on a live plot route must not be forwarded to Bonito.

    The canvas polls this route to learn when the live server is up, retrying with
    backoff. Bonito renders the figure's app for anything that reaches its route --
    HEAD included -- and every render leaves a WGLMakie screen and a session
    registered on the figure that nothing removes, because no browser ever attaches
    to a probe. Makie resolves a scene's screen by taking the first match, so those
    corpses shadow the live view and picking (with the click-to-select built on it)
    stops working.

    Asserting the upstream received *no bytes* is the point: a forwarding proxy
    would send it a request line, which is exactly what allocates the screen.
    """

    manager = _manager(echo_agent, tmp_path)
    client = TestClient(create_app(manager))
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]

    # Nothing serving live plots for this session yet.
    assert client.head(f"/live/{sid}/viz/anything").status_code == 404

    received: list[bytes] = []

    async def run() -> tuple[int, list[bytes]]:
        server = await _accept_recording_server(received)
        port = server.sockets[0].getsockname()[1]
        manager.get(sid).session.web_plot_port = port
        resp = client.head(f"/live/{sid}/viz/plot")
        server.close()
        await server.wait_closed()
        return resp.status_code, received

    status, sent = asyncio.run(run())
    assert status == 200, "a reachable plot server must read as ready"
    assert sent == [] or sent == [b""], f"probe was forwarded upstream: {sent!r}"


def test_readiness_probe_reports_an_unreachable_plot_server(tmp_path: Path) -> None:
    """A recorded port with nothing behind it must not read as ready.

    Otherwise the canvas mounts a live frame against a dead port instead of waiting.
    """

    manager = _manager(echo_agent, tmp_path)
    client = TestClient(create_app(manager))
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]

    with socket.socket() as probe:  # a port nothing is listening on
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
    manager.get(sid).session.web_plot_port = dead_port

    assert client.head(f"/live/{sid}/viz/plot").status_code == 502


def test_set_model_refused_while_approval_pending(tmp_path: Path) -> None:
    """Switching models would rebuild the agent out from under a paused approval."""
    with _client(interrupt_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "run it"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"
            ws.send_json(
                {
                    "type": "command",
                    "command": "set_model",
                    "arg": "openai:test-model",
                }
            )
            err = ws.receive_json()
    assert err["type"] == "error"
    assert "pending approval" in err["message"]


@pytest.mark.parametrize(
    "message",
    [
        {"type": "command", "command": "compact"},
        {"type": "replot", "record": "artifacts/res.png"},
    ],
)
def test_the_conversation_is_left_alone_while_approval_pending(
    tmp_path: Path, message: dict
) -> None:
    """Compacting, or noting a regenerated plot, would drop the paused call and
    the decision about to be given for it. The card stays answerable instead."""
    with _client(interrupt_agent, tmp_path) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "run it"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"
            ws.send_json(message)
            answer = ws.receive_json()
            ws.send_json({"type": "decision", "decision": "approve"})
            events = _drain_turn(ws)
    assert "the pending approval before" in answer.get("message", answer.get("text"))
    assert events[-1]["type"] == "turn_end"
    assert events[-1]["text"] == "approval handled"


def test_set_approval_auto_resolves_a_pending_interrupt(tmp_path: Path) -> None:
    """Switching to auto mode resumes an approval that is now a foregone conclusion."""
    manager = _manager(interrupt_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        with open_stream(client, sid) as ws:
            ws.send_json({"type": "prompt", "text": "run it"})
            assert _drain_turn(ws)[-1]["type"] == "interrupt"
            ws.send_json({"type": "command", "command": "set_approval", "arg": "auto"})
            events = _drain_turn(ws)
    # The page is told the mode it is in, and that its card is answered, before
    # the turn's own messages come.
    assert events[0] == {"type": "approval_mode", "mode": "auto"}
    assert events[1] == {"type": "interrupt_resolved"}
    assert events[-1]["type"] == "turn_end"
    assert events[-1]["text"] == "approval handled"


def test_proxied_plot_socket_does_not_keepalive_the_plot_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proxy must not hold the plot server to a pong deadline.

    The peer on this hop is the Julia process, whose plot-server handler tasks share
    a thread pool with whatever the kernel is computing: a long solve leaves them
    unscheduled for far longer than any sane keepalive allows. A ping therefore
    measures how busy Julia is rather than whether the connection is alive, and the
    client library's default is to close on the timeout -- which the browser answers
    by reconnecting, once per timeout, for as long as the solve runs.
    """

    import websockets

    dial_kwargs: list[dict[str, Any]] = []

    class _IdleUpstream:
        """Connects, then says nothing -- a plot server whose thread pool is busy."""

        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *exc: Any) -> bool:
            return False

        async def send(self, data: Any) -> None:
            pass

        async def close(self) -> None:
            pass

        def __aiter__(self) -> Any:
            return self

        async def __anext__(self) -> Any:
            await asyncio.sleep(3600)
            raise StopAsyncIteration

    def spy(url: str, **kwargs: Any) -> _IdleUpstream:
        dial_kwargs.append(kwargs)
        return _IdleUpstream()

    monkeypatch.setattr(websockets, "connect", spy)

    manager = _manager(echo_agent, tmp_path)
    client = TestClient(create_app(manager))
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]
    manager.get(sid).session.web_plot_port = 9999  # never dialled for real

    with client.websocket_connect(f"/live/{sid}/9e53-4780-81c6"):
        pass

    assert dial_kwargs, "the proxy never dialled the plot server"
    # Absent is not the same as off: leaving it out is what selects the 20s default.
    assert "ping_interval" in dial_kwargs[0], "keepalive left at the library default"
    assert dial_kwargs[0]["ping_interval"] is None, (
        "keepalive on this hop closes a working socket whenever Julia is busy"
    )
    # The dial must also be patient: the plot server shares Julia's interactive
    # thread with the eval loop, so a long eval delays the upstream handshake for
    # exactly as long as it runs. The library default (10s) drops a merely-busy
    # server; anything under a solve's timescale reintroduces that.
    assert dial_kwargs[0].get("open_timeout", 10) >= 60, (
        "upstream handshake patience must cover a long eval, not a network RTT"
    )


def test_dead_plot_server_refuses_the_handshake(tmp_path: Path) -> None:
    """A dial the proxy cannot complete must refuse the browser's handshake,
    never accept-then-close.

    The distinction drives the client's retry state machine: Bonito's reconnect
    budgets ~30s of backed-off attempts and then gives up, but a successful open
    resets that budget. Accept-then-close grants every attempt a fresh budget, so
    a tab whose session was evicted (or whose kernel died) reconnects forever. A
    refused handshake lets the client's own give-up logic run.
    """

    from fastapi import WebSocketDisconnect

    manager = _manager(echo_agent, tmp_path)
    client = TestClient(create_app(manager))
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]
    with socket.socket() as probe:  # a port nothing is listening on
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
    manager.get(sid).session.web_plot_port = dead_port

    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/live/{sid}/viz/plot"):
        raise AssertionError("handshake was accepted against a dead upstream")


def test_upstream_handshake_error_is_a_refusal_not_a_traceback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A plot server answering the upgrade with an HTTP error must read as a
    refused handshake, not an unhandled exception.

    Bonito answers a WS upgrade for a route that no longer exists (one removed by
    close_julia_plots while a browser still held its tab) with a plain HTTP response;
    the client library surfaces that as InvalidHandshake, which is not an OSError.
    Unhandled, every such reconnect attempt prints a full ASGI traceback.
    """

    import websockets
    from fastapi import WebSocketDisconnect
    from websockets.exceptions import InvalidHandshake

    def rejecting_dial(url: str, **kwargs: Any) -> Any:
        raise InvalidHandshake("upgrade rejected")

    monkeypatch.setattr(websockets, "connect", rejecting_dial)

    manager = _manager(echo_agent, tmp_path)
    client = TestClient(create_app(manager))
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]
    manager.get(sid).session.web_plot_port = 9999  # never dialled for real

    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/live/{sid}/viz/plot"):
        raise AssertionError("handshake was accepted despite the upstream rejection")


def test_closing_a_vanished_client_does_not_raise(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The proxy's final close must swallow a client that is already gone.

    Under uvicorn, sending the close frame to a browser that disconnected abruptly
    (tab closed, machine slept) raises ClientDisconnected, which starlette converts
    to WebSocketDisconnect; neither is a RuntimeError, so a close guard covering
    only that lets the exception escape and print an ASGI traceback per abandoned
    socket. The endpoint is driven directly with uvicorn's actual exception so the
    starlette conversion path is the thing under test.
    """

    import websockets
    from starlette.websockets import WebSocket
    from uvicorn.protocols.utils import ClientDisconnected

    from makker.interfaces.server.live import live_plot_ws_proxy

    class _IdleUpstream:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *exc: Any) -> bool:
            return False

        async def send(self, data: Any) -> None:
            pass

        async def close(self) -> None:
            pass

        def __aiter__(self) -> Any:
            return self

        async def __anext__(self) -> Any:
            await asyncio.sleep(3600)
            raise StopAsyncIteration

    monkeypatch.setattr(websockets, "connect", lambda url, **kw: _IdleUpstream())

    manager = _manager(echo_agent, tmp_path)
    app = create_app(manager)
    client = TestClient(app)
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]
    manager.get(sid).session.web_plot_port = 9999  # dial is monkeypatched

    # One connect, then the client vanishes; the close frame then hits a dead
    # transport, which is exactly when uvicorn raises ClientDisconnected.
    inbox = [{"type": "websocket.connect"}, {"type": "websocket.disconnect", "code": 1006}]

    async def receive() -> dict[str, Any]:
        if inbox:
            return inbox.pop(0)
        await asyncio.sleep(3600)
        raise AssertionError("unreachable")

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "websocket.close":
            raise ClientDisconnected()

    scope = {
        "type": "websocket",
        "path": f"/live/{sid}/viz/plot",
        "raw_path": f"/live/{sid}/viz/plot".encode(),
        "query_string": b"",
        "headers": [],
        "scheme": "ws",
        "server": ("testserver", 80),
        "client": ("testclient", 50000),
        "subprotocols": [],
    }
    ws = WebSocket(scope, receive=receive, send=send)
    # Must complete without raising WebSocketDisconnect out of the endpoint,
    # which uvicorn would log as "Exception in ASGI application".
    asyncio.run(live_plot_ws_proxy(ws, sid, "viz/plot", manager))


def test_live_plot_get_waits_out_a_busy_julia(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The HTTP proxy's read timeout must cover a long eval, connect staying quick.

    The plot server shares Julia's interactive thread with the kernel's eval loop,
    so a mounted iframe's GET routinely sits unanswered for the length of a solve:
    the OS accepts the TCP connection and the request queues. A short read timeout
    turns every such busy spell into a 502 the canvas shows as a broken plot;
    waiting renders it when the eval yields.
    """

    import httpx

    captured: list[Any] = []

    async def fake_request(self: Any, method: str, url: str, **kwargs: Any) -> Any:
        captured.append(kwargs.get("timeout"))
        return httpx.Response(200, headers={"content-type": "text/html"}, content=b"ok")

    monkeypatch.setattr(httpx.AsyncClient, "request", fake_request)

    manager = _manager(echo_agent, tmp_path)
    client = TestClient(create_app(manager))
    sid = client.post("/sessions", json={"model": "ollama:qwen3"}).json()["session_id"]
    manager.get(sid).session.web_plot_port = 9999  # request is faked

    assert client.get(f"/live/{sid}/viz/plot").status_code == 200
    assert captured and isinstance(captured[0], httpx.Timeout)
    assert (captured[0].read or 0) >= 300, "a busy Julia must queue, not 502"
    assert (captured[0].connect or 0) <= 10, "a dead port must still fail fast"


def test_live_plots_do_not_go_through_the_users_proxy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The plot server is on this computer, where a company's or cluster's proxy cannot go."""
    from websockets.sync.server import serve

    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")
        monkeypatch.setenv(name.lower(), "http://127.0.0.1:1")
    monkeypatch.delenv("NO_PROXY", raising=False)
    monkeypatch.delenv("no_proxy", raising=False)

    def page(connection: Any, request: Any) -> Any:
        return None if "Upgrade" in request.headers else connection.respond(200, "a figure")

    plots = serve(lambda ws: ws.send("a frame"), "127.0.0.1", 0, process_request=page)
    threading.Thread(target=plots.serve_forever, daemon=True).start()
    try:
        manager = _manager(echo_agent, tmp_path)
        with TestClient(create_app(manager)) as client:
            sid = client.post("/sessions", json={}).json()["session_id"]
            manager.get(sid).session.web_plot_port = plots.socket.getsockname()[1]
            assert client.get(f"/live/{sid}/viz/plot").text == "a figure"
            with client.websocket_connect(f"/live/{sid}/viz/plot") as ws:
                assert ws.receive_text() == "a frame"
    finally:
        plots.shutdown()


async def test_a_turn_that_breaks_after_the_agent_still_ends(tmp_path: Path) -> None:
    # The composer is locked until the server says the turn ended, so a failure
    # after the agent returned, while shaping the end itself, must not take
    # the end with it. Without the backstop the browser waits on a turn nobody
    # is running, with an equally inert stop button, and only a reload frees it.
    st, ws, _session = _plot_state(tmp_path)

    class _Result:
        interrupts: ClassVar[list[Any]] = []

        @property
        def messages(self) -> list[Any]:
            raise RuntimeError("the messages could not be read")

    async def ok(*_args: Any, **_kwargs: Any) -> Any:
        return _Result()

    st._host.drive_turn = ok  # type: ignore[assignment]
    await st._run_turn(lambda: None)

    assert [m["type"] for m in ws.sent].count("turn_end") == 1
    assert any(m["type"] == "error" for m in ws.sent)


async def test_the_end_is_sent_once_even_when_the_tail_breaks(tmp_path: Path) -> None:
    # The turn succeeded and its end went out; a failure afterwards (titling, the
    # host-context flush) must neither be reported as a turn failure nor produce
    # a second end.
    st, ws, _session = _plot_state(tmp_path)

    class _Result:
        interrupts: ClassVar[list[Any]] = []
        messages: ClassVar[list[Any]] = []

    async def ok(*_args: Any, **_kwargs: Any) -> Any:
        return _Result()

    def explode() -> None:
        raise RuntimeError("titling went wrong")

    st._host.drive_turn = ok  # type: ignore[assignment]
    st._host.maybe_title = lambda _cb: explode()  # type: ignore[assignment]
    await st._run_turn(lambda: None)

    assert [m["type"] for m in ws.sent].count("turn_end") == 1
    assert not [m for m in ws.sent if m["type"] == "error"]


async def test_cancel_answers_even_with_no_turn_running(tmp_path: Path) -> None:
    # If the client thinks a turn is in flight and the server does not, the
    # client is the one stuck: the stop button must still free its composer.
    st, ws, _session = _plot_state(tmp_path)
    await st.cancel_turn()
    assert [m["type"] for m in ws.sent] == ["turn_end"]
    assert ws.sent[0]["cancelled"] is True


async def test_the_page_stops_one_call_or_goes_on_without_it(tmp_path: Path) -> None:
    st, ws, session = _plot_state(tmp_path)
    stopped: list[str] = []
    session.stop_call["c1"] = lambda: stopped.append("c1")
    session.jobs = SimpleNamespace(release=lambda call: call == "c1")
    await st.handle({"type": "call", "id": "c1", "action": "background"})
    assert not stopped and not ws.sent
    await st.handle({"type": "call", "id": "c1", "action": "stop"})
    await st.handle({"type": "call", "id": "ended", "action": "stop"})
    assert stopped == ["c1"] and not ws.sent

    session.stop_call["c2"] = lambda: None
    await st.handle({"type": "call", "id": "c2", "action": "background"})
    assert [m["type"] for m in ws.sent] == ["error"]


async def test_a_slow_stop_does_not_hold_up_the_socket(tmp_path: Path) -> None:
    # A REPL can take ten seconds and more to stop what it runs. Asking again must
    # not cut that short, and the page's other messages are read meanwhile.
    st, ws, session = _plot_state(tmp_path)
    started, may_stop = asyncio.Event(), asyncio.Event()

    async def slow_to_stop(*_args: Any, **_kwargs: Any) -> Any:
        try:
            started.set()
            await asyncio.sleep(30)
        finally:
            await may_stop.wait()

    st._host.drive_turn = slow_to_stop  # type: ignore[assignment]
    await st._start_prompt("go")
    await started.wait()
    async with asyncio.timeout(5):
        for _ in range(2):
            await st.handle({"type": "cancel"})
        await st.handle({"type": "ui_event", "payload": {"kind": "seen"}})
    assert st._host.busy
    assert not [m for m in ws.sent if m["type"] == "turn_end"]
    assert [e.payload for e in session.trace.events_of("ui_event")] == [
        {"payload": {"kind": "seen"}}
    ]

    may_stop.set()
    await asyncio.wait({st._turn}, timeout=5)
    assert [m["cancelled"] for m in ws.sent if m["type"] == "turn_end"] == [True]
    assert not st._host.busy


async def test_a_stop_while_the_approval_is_sent_ends_the_turn(tmp_path: Path) -> None:
    # The page has no card to answer yet, so nothing else would free its composer.
    st, ws, _session = _plot_state(tmp_path)
    sending = asyncio.Event()

    async def paused(*_args: Any, **_kwargs: Any) -> Any:
        return TurnRunResult(messages=[], interrupts=[TurnInterrupt("i1", {})])

    async def slow_to_send(_interrupt: Any) -> None:
        sending.set()
        await asyncio.sleep(30)

    st._host.drive_turn = paused  # type: ignore[assignment]
    st._send_interrupt = slow_to_send  # type: ignore[method-assign]
    await st._start_prompt("go")
    await sending.wait()
    await st.cancel_turn()
    await asyncio.wait({st._turn}, timeout=5)
    assert [m["cancelled"] for m in ws.sent if m["type"] == "turn_end"] == [True]
    # Nor does the next message wait for an answer to it.
    sending.clear()
    await st._start_prompt("again")
    await asyncio.wait_for(sending.wait(), timeout=5)
    await st.cancel_turn()
    await asyncio.wait({st._turn}, timeout=5)


async def test_a_page_follows_a_repl_getting_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from makker.interfaces.server import stream as stream_module
    from makker.interfaces.server.stream import _stream_of
    from makker.kernel.lazy import LazyKernel

    monkeypatch.setattr(stream_module, "SETUP_INTERVAL_S", 0.01)
    st, _ws, session = _plot_state(tmp_path)
    host, repl = st._host, LazyKernel(tmp_path)
    host._follow("Python", repl)
    stream = _stream_of(host)  # the stream the session's first connection makes
    ws = _FakeWS()

    def told() -> list[dict[str, Any]]:
        return [message for message in ws.sent if message["type"] == "repl_setup"]

    with repl.progress.follow():
        repl.progress.step("Installing", ["one", "two", "three"])
        await asyncio.sleep(0)
        # A page that comes in the middle of it gets all of it, then what is new.
        await stream.attach(ws)
        (first,) = ws.sent[0]["setups"]
        assert (first["name"], first["task"], first["status"]) == ("Python", None, "running")
        assert (first["done"], first["total"], first["log"]) == (0, 3, "Installing\n")
        repl.progress.say("one", through="one")
        repl.progress.say("two")
        await _soon(told)
        (more,) = told()
        assert (more["done"], more["log"], more["at"]) == (1, "one\ntwo\n", first["at"])
        assert more["step"] == "Installing: two, three"  # the last ones by name
        repl.progress.say("three")
    await _soon(lambda: told()[-1]["status"] == "done")
    assert "".join(message["log"] for message in told()) == "one\ntwo\nthree\n"
    assert host.setups == {} and stream._setup_said == {}

    # It is in the record: one entry, for a page that is loaded again.
    later = _FakeWS()
    await stream.attach(later)
    (again,) = later.sent[0]["setups"]
    assert (again["at"], again["status"]) == (first["at"], "done")
    assert again["log"] == "Installing\none\ntwo\nthree\n"
    assert session.trace.events_of("repl_setup")[0].payload["name"] == "Python"


async def test_a_page_hears_when_a_plugin_change_that_waited_is_applied(tmp_path: Path) -> None:
    # Applied once a stopped turn has ended, no request or turn end says so.
    from makker.interfaces.server.stream import _stream_of

    st, _ws, _session = _plot_state(tmp_path)
    stream = _stream_of(st._host)  # the stream the session's first connection makes
    stream._ws = ws = _FakeWS()
    await st._host.on_plugins_applied()
    assert ws.sent == [{"type": "plugins_changed"}]


async def test_a_reattached_socket_can_stop_the_turn_but_not_start_another(
    tmp_path: Path,
) -> None:
    st, first_ws, _session = _plot_state(tmp_path)
    started = asyncio.Event()
    finished = asyncio.Event()

    async def slow(*_args: Any, **_kwargs: Any) -> Any:
        started.set()
        try:
            await asyncio.sleep(30)
        finally:
            finished.set()

    st._host.drive_turn = slow  # type: ignore[assignment]
    assert not st.working
    await st._start_prompt("first")
    await started.wait()
    st.detach(first_ws)  # the user switched away; the turn runs on
    assert st._host.busy and st.working and not st.waiting

    second_ws = _FakeWS()
    await st.attach(second_ws)
    await st._start_prompt("second")
    await st._start_replot({"record": "artifacts/res.png"})
    await asyncio.sleep(0)
    assert [message["type"] for message in second_ws.sent] == ["snapshot", "queue", "error"]

    await st.cancel_turn()
    await _soon(lambda: not st.working)
    assert finished.is_set() and not st._host.busy
    assert second_ws.sent[-1]["cancelled"] is True
    assert not [m for m in first_ws.sent if m.get("cancelled")]


async def test_a_socket_attaching_mid_turn_sees_all_of_it(tmp_path: Path) -> None:
    # A laptop that sleeps through a simulation reconnects mid-turn: it gets what
    # the turn has sent so far (merged as the page merges it) and then the rest,
    # with nothing lost and nothing twice.
    from makker.agent.turns import TurnTextDelta, TurnToolEvent

    st, first_ws, _session = _plot_state(tmp_path)
    halfway = asyncio.Event()
    go_on = asyncio.Event()

    async def turn(_start: Any, *, on_message: Any) -> Any:
        await on_message(TurnTextDelta("Hel"))
        await on_message(TurnTextDelta("lo"))
        await on_message(TurnToolEvent("requested", "run_julia", "c1", {"code": "simulate()"}))
        await on_message(TurnToolEvent("delta", "run_julia", "c1", content="step 1"))
        halfway.set()
        await go_on.wait()
        await on_message(TurnToolEvent("finished", "run_julia", "c1", content="done"))
        await on_message(TurnTextDelta(" again"))
        return SimpleNamespace(interrupts=[], messages=[])

    st._host.drive_turn = turn  # type: ignore[assignment]
    st._host.maybe_title = lambda _cb: None  # type: ignore[assignment]
    await st._start_prompt("simulate it")
    await halfway.wait()
    st.detach(first_ws)
    sent_before = len(first_ws.sent)

    second_ws = _FakeWS()
    await st.attach(second_ws)
    snapshot = second_ws.sent[0]
    assert snapshot["type"] == "snapshot" and snapshot["busy"] is True
    assert snapshot["messages"][-1] == {"type": "user", "text": "simulate it"}
    turn_so_far = [
        (m["type"], m.get("event"), m.get("text") or m.get("content") or None)
        for m in snapshot["turn"]
    ]
    assert turn_so_far == [
        ("ui", None, None),  # the history refresh every turn starts with
        ("text", None, "Hello"),
        ("tool", "requested", None),
        ("tool", "delta", "step 1"),
    ]
    # Its clock and its steps' times carry on from when they began, not from now.
    requested = next(m for m in snapshot["turn"] if m.get("event") == "requested")
    assert snapshot["started_at"] <= requested["at"] <= snapshot["now"]

    go_on.set()
    await st._turn
    after = [(m["type"], m.get("event"), m.get("text")) for m in second_ws.sent[1:]]
    assert after == [
        ("tool", "finished", None),
        ("text", None, " again"),
        ("context", None, None),
        ("turn_end", None, ""),
    ]
    assert len(first_ws.sent) == sent_before  # the detached socket got nothing more

    # Once the turn is over the record holds it, and a snapshot is the record.
    third_ws = _FakeWS()
    st.detach(second_ws)
    await st.attach(third_ws)
    assert third_ws.sent[0]["busy"] is False and third_ws.sent[0]["turn"] == []


async def test_a_socket_attaching_mid_turn_sees_what_its_subagents_do(tmp_path: Path) -> None:
    from makker.agent.turns import TurnSubagentEvent, TurnToolEvent
    from makker.lab.fakes import make_event

    st, first_ws, session = _plot_state(tmp_path)
    halfway = asyncio.Event()
    go_on = asyncio.Event()
    result = {"tool_call_id": "j", "name": "plot_julia", "content": "Figure shown"}

    async def turn(_start: Any, *, on_message: Any) -> Any:
        await on_message(TurnToolEvent("started", "task", "t1", {"description": "Plot it"}))
        call = {"id": "j", "name": "plot_julia", "args": {}}
        await on_message(TurnSubagentEvent("t1", make_event(1, "tool_call", call)))
        halfway.set()
        await go_on.wait()
        session.trace.append(
            "artifact", {"path": "artifacts/new.png", "caption": "New", "tool_call_id": "j"}
        )
        await on_message(TurnSubagentEvent("t1", make_event(2, "tool_result", result)))
        await on_message(TurnToolEvent("finished", "task", "t1", content="Plotted"))
        return SimpleNamespace(interrupts=[], messages=[])

    st._host.drive_turn = turn  # type: ignore[assignment]
    st._host.maybe_title = lambda _cb: None  # type: ignore[assignment]
    await st._start_prompt("plot it")
    await halfway.wait()
    st.detach(first_ws)
    ws = _FakeWS()
    await st.attach(ws)
    snapshot = ws.sent[0]
    [step] = [m for m in snapshot["turn"] if m["type"] == "subagent"]
    assert (step["task"], step["message"]["event"]) == ("t1", "requested")
    # Its clock carries on from when it began.
    assert snapshot["started_at"] <= step["message"]["at"] <= snapshot["now"]

    go_on.set()
    await st._turn
    # What it made is shown as soon as its call has ended, not when the subagent has.
    after = [m["type"] for m in ws.sent[1:]]
    made = next(i for i, kind in enumerate(after) if kind in ("viz", "artifact"))
    assert after.index("subagent") < made < after.index("tool")


# --- renaming, stopping and deleting sessions -------------------------------


def _recorded(session_id: str, prompt: str = "hello") -> Path:
    """A past session's record where the routes look for one; returns its folder."""
    from makker.session import sessions_root
    from makker.trace import TraceLog

    state_dir = sessions_root() / session_id
    state_dir.mkdir(parents=True)
    with TraceLog(state_dir / "trace.sqlite") as log:
        log.append("session_start", {"session_id": session_id, "simulator": "demo"})
        log.append("message_user", {"content": prompt})
    return state_dir


def test_a_past_session_is_renamed_where_listings_and_transcripts_read_it(
    tmp_path: Path,
) -> None:
    from makker.session import read_session_title
    from makker.trace import TraceLog

    sid = "2026-06-20-1835-aaaa"
    state_dir = _recorded(sid)
    with _client(echo_agent, tmp_path) as client:
        renamed = client.patch(f"/sessions/history/{sid}", json={"title": "  Two\n wells  "})
        assert renamed.json() == {"title": "Two wells"}
        listed = {s["id"]: s for s in client.get("/sessions/history").json()["sessions"]}
        assert listed[sid]["title"] == "Two wells"

        assert client.patch(f"/sessions/history/{sid}", json={"title": " "}).status_code == 400
        missing = client.patch("/sessions/history/2026-01-01-0000-none", json={"title": "x"})
        assert missing.status_code == 404

    assert read_session_title(state_dir) == "Two wells"
    with TraceLog.open_readonly(state_dir / "trace.sqlite") as log:
        assert log.iter_events()[-1].payload == {"session_id": sid, "title": "Two wells"}


async def test_a_title_given_by_hand_outlives_the_generated_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        host = manager.get(sid)
        assert host is not None

        async def generated(_model: Any, _conversation: str) -> str:
            # The user renames the chat while the model is still thinking of a title.
            client.patch(f"/sessions/history/{sid}", json={"title": "Mine"})
            return "Generated"

        monkeypatch.setattr("makker.agent.titling.generate_session_title", generated)
        await host._retitle("User: hi", None)
        assert host.session.title == "Mine"
        # And no title is generated for a chat that already has one by hand.
        assert host.titled and host.maybe_title() is None


async def test_stopping_a_session_cancels_its_turn_and_keeps_its_record(tmp_path: Path) -> None:
    manager = _manager(echo_agent, tmp_path)
    try:
        host = await manager.create()
        sid, state_dir = host.session_id, host.session.state_dir
        turn = asyncio.create_task(asyncio.sleep(60))
        assert host.claim_turn(turn)

        # Open in another window: left alone, its turn still running.
        host.attach()
        with pytest.raises(SessionBusyError):
            await manager.stop(sid, grace=0.1)
        assert not turn.done()

        # Changing its plugins: said so, not that it is open elsewhere.
        host.detach()
        host._rebuilding = True
        with pytest.raises(SessionBusyError) as refused:
            await manager.stop(sid)
        assert busy_detail(refused.value).startswith("This session is changing its plugins")
        host._rebuilding = False

        turn = asyncio.create_task(asyncio.sleep(60))
        assert host.claim_turn(turn)
        assert await manager.stop(sid) is True
        assert turn.cancelled()
        assert sid not in manager.list_ids()
        assert (state_dir / "trace.sqlite").exists()
        assert await manager.stop(sid) is False  # no longer live
    finally:
        await manager.aclose()


def test_stop_over_http_closes_the_session_and_leaves_it_resumable(tmp_path: Path) -> None:
    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        sid = client.post("/sessions", json={}).json()["session_id"]
        state_dir = manager.get(sid).session.state_dir
        assert client.delete(f"/sessions/{sid}?force=true").json() == {"ok": True}
        assert manager.get(sid) is None and state_dir.is_dir()
        assert client.delete(f"/sessions/{sid}?force=true").status_code == 404


def test_deleting_a_session_removes_its_record_and_leaves_its_output(tmp_path: Path) -> None:
    from makker.session import read_last_session, write_last_session

    past = "2026-06-20-1835-aaaa"
    past_dir = _recorded(past)
    write_last_session(past)

    manager = _manager(echo_agent, tmp_path)
    with TestClient(create_app(manager)) as client:
        # A live one is closed first.
        sid = client.post("/sessions", json={}).json()["session_id"]
        session = manager.get(sid).session
        kept = session.output_dir / "result.txt"
        kept.write_text("42", encoding="utf-8")
        assert session.output_dir != session.state_dir

        assert client.delete(f"/sessions/history/{sid}").json() == {"ok": True}
        assert manager.get(sid) is None
        assert not session.state_dir.exists()
        assert kept.read_text(encoding="utf-8") == "42"

        # A past one goes too, with the pointer that named it as the last used.
        assert client.delete(f"/sessions/history/{past}").json() == {"ok": True}
        assert not past_dir.exists() and read_last_session() is None
        assert past not in {s["id"] for s in client.get("/sessions/history").json()["sessions"]}

        assert client.delete(f"/sessions/history/{past}").status_code == 404
        assert client.delete("/sessions/history/..%2F..").status_code == 404


async def test_the_user_can_restart_a_repl_between_turns_and_the_agent_is_told(
    tmp_path: Path,
) -> None:
    st, ws, _session = _plot_state(tmp_path)
    resets: list[str] = []

    async def reset() -> None:
        resets.append("julia")

    st._host.session.julia = SimpleNamespace(kernel=object(), reset=reset)
    st._host.session.python = SimpleNamespace(kernel=None)
    await st._handle_command({"type": "command", "command": "restart_repl", "arg": "julia"})
    await st._handle_command({"type": "command", "command": "restart_repl", "arg": "python"})
    await _soon(lambda: not st._queue.items)
    notes = [m["text"] for m in ws.sent if m["type"] == "notice"]
    assert notes == [
        "Julia restarted. The agent is told at its next turn.",
        "Python is not running in this session.",
    ]
    assert resets == ["julia"]
    # Once, at the start of the agent's next turn.
    assert "The user restarted Julia between turns" in (st._host._news() or "")
    assert st._host._news() is None


async def test_a_repl_that_runs_a_call_that_became_a_job_is_not_restarted(
    tmp_path: Path,
) -> None:
    from makker.jobs.manager import Jobs, StillRunning

    st, ws, _session = _plot_state(tmp_path)
    resets: list[str] = []

    async def reset() -> None:
        resets.append("julia")

    st._host.session.julia = SimpleNamespace(kernel=object(), reset=reset)
    jobs = st._host.session.jobs = Jobs(tmp_path, session_id="s", eval_wait=0.01)
    release = asyncio.Event()

    async def simulation(_sink) -> str:
        await release.wait()
        return "done"

    # The turn has ended; the call goes on as a job.
    with pytest.raises(StillRunning):
        await jobs.run_eval("run_julia", simulation, repl=st._host.session.julia)
    try:
        await st._handle_command({"type": "command", "command": "restart_repl", "arg": "julia"})
        await _soon(lambda: not st._queue.items)
        # A note, not an error the page offers to retry.
        [note] = [m["text"] for m in ws.sent if m["type"] == "notice"]
        assert note.startswith("Julia is still running eval-1 (") and "a restart would end" in note
        assert not [m for m in ws.sent if m["type"] == "error"]
        assert resets == []
    finally:
        release.set()
    assert await jobs.attend("eval-1", timeout=5) == "done"
    await st._handle_command({"type": "command", "command": "restart_repl", "arg": "julia"})
    await _soon(lambda: resets == ["julia"])


async def test_a_replot_while_the_agent_is_rebuilt_is_refused_with_a_word(
    tmp_path: Path,
) -> None:
    # The host would not let them start, and a page that waits for their end
    # (a regenerate's spinner, a popup window) would wait for good.
    from makker.session_host import CHANGING

    st, ws, _session = _plot_state(tmp_path)
    st._host._rebuilding = True
    try:
        await st._start_replot({"record": "artifacts/res.png"})
        await st._start_replot({"record": "artifacts/res.png", "target": "popout"})
    finally:
        st._host._rebuilding = False
    assert st._turn is None
    sent = [(m["type"], m.get("message") or m.get("error")) for m in ws.sent]
    assert sent == [("error", CHANGING), ("popout_ready", CHANGING)]


async def _soon(check: Callable[[], Any]) -> None:
    for _ in range(200):
        if check():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("it did not happen")


def _turns_that_wait(st: Any) -> asyncio.Queue[Exception | None]:
    """Have each turn of ``st`` run until this queue says how it ends."""
    from makker.agent.turns import TurnRunResult

    ends: asyncio.Queue[Exception | None] = asyncio.Queue()

    async def drive(_start: Any, *, on_message: Any) -> Any:
        if (failed := await ends.get()) is not None:
            raise failed
        return TurnRunResult([], [])

    st._host.drive_turn = drive
    return ends


def _sent(ws: _FakeWS, *kinds: str) -> list[Any]:
    """What ``ws`` was sent of these kinds: its text, or what waits."""
    return [
        m.get("text", [item["text"] for item in m.get("items", [])])
        for m in ws.sent
        if m["type"] in kinds
    ]


async def test_what_is_sent_during_a_turn_is_taken_up_when_it_ends(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)
    ends = _turns_that_wait(st)
    ran: list[str] = []

    async def run_command(command: str, arg: str) -> None:
        ran.append(f"{command} {arg}".strip())

    st._run_command = run_command
    prompt = {"type": "prompt"}
    await st.handle({**prompt, "text": "first", "id": "a"})
    await st.handle({**prompt, "text": "second", "id": "b", "after": True})
    await st.handle({**prompt, "text": "dropped", "id": "c"})
    await st.handle({**prompt, "text": "changed", "id": "d"})
    await st.handle({"type": "command", "command": "set_model", "arg": "openai:x"})
    await st.handle({**prompt, "text": "on the new model", "id": "e"})
    await st.handle({"type": "queued", "id": "c", "action": "remove"})
    await st.handle({"type": "queued", "id": "d", "action": "edit"})
    assert _sent(ws, "returned") == ["changed"]
    items = _waiting(ws)
    assert [(i["text"], i["after"], i.get("command", False)) for i in items] == [
        ("second", True, False),
        ("/model openai:x", True, True),
        ("on the new model", True, False),
    ]
    assert ran == []

    ends.put_nowait(None)
    await _soon(lambda: _sent(ws, "turn_start") == ["first", "second"])
    assert ran == []
    ends.put_nowait(None)
    await _soon(lambda: _sent(ws, "turn_start") == ["first", "second", "on the new model"])
    assert ran == ["set_model openai:x"]
    # The page knows what has left the queue by the time the turn it became starts.
    kinds = [m["type"] for m in ws.sent]
    last = len(kinds) - 1 - kinds[::-1].index("turn_start")
    assert ws.sent[last]["id"] == "e"
    assert _waiting(SimpleNamespace(sent=ws.sent[:last])) == []
    ends.put_nowait(None)
    await _soon(lambda: not st.working)


def _waiting(ws: Any) -> list[dict]:
    return next(m["items"] for m in reversed(ws.sent) if m["type"] == "queue")


async def test_a_stop_hands_back_what_waits_and_a_message_sent_after_it_goes_out(
    tmp_path: Path,
) -> None:
    st, ws, _session = _plot_state(tmp_path)
    _turns_that_wait(st)
    await st._start_prompt("first")
    await st._start_prompt("one")
    await st._start_prompt("two", after=True)
    await asyncio.sleep(0)
    # One after the other, as the socket brings them: the stopped turn takes a while
    # to end, and what is sent meanwhile waits and can be taken back.
    await st.handle({"type": "cancel"})
    await st.handle({"type": "cancel"})
    await st.handle({"type": "prompt", "text": "dropped", "id": "d"})
    await st.handle({"type": "queued", "id": "d", "action": "remove"})
    await st.handle({"type": "prompt", "text": "instead"})
    assert _sent(ws, "returned") == ["one\n\ntwo"]
    await _soon(lambda: _sent(ws, "turn_start") == ["first", "instead"])
    assert len([m for m in ws.sent if m.get("cancelled")]) == 1
    await st.cancel_turn()
    await _soon(lambda: not st.working)


def _commands_that_wait(st: Any) -> asyncio.Queue[bool]:
    """Have each command of ``st`` run until this queue says whether it could be done."""
    ends: asyncio.Queue[bool] = asyncio.Queue()

    async def run_command(command: str, _arg: str) -> bool:
        done = await ends.get()
        await st._send({"type": "notice", "text": f"{command} done"} if done else _FAILED)
        return done

    st._run_command = run_command
    return ends


_FAILED = {"type": "error", "message": "no such model"}


async def test_what_is_sent_while_a_command_runs_waits_and_can_be_taken_back(
    tmp_path: Path,
) -> None:
    st, ws, _session = _plot_state(tmp_path)
    turns, commands = _turns_that_wait(st), _commands_that_wait(st)
    await st.handle({"type": "command", "command": "compact"})
    await _soon(lambda: st.working)
    await st.handle({"type": "prompt", "text": "dropped", "id": "a"})
    await st.handle({"type": "prompt", "text": "go on", "id": "b"})
    await st.handle({"type": "queued", "id": "a", "action": "remove"})
    assert _sent(ws, "turn_start") == []
    commands.put_nowait(True)
    await _soon(lambda: _sent(ws, "turn_start") == ["go on"])
    turns.put_nowait(None)
    await _soon(lambda: not st.working)


async def test_a_message_sent_now_stops_the_turn_and_comes_next(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)
    ends = _turns_that_wait(st)
    await st.handle({"type": "prompt", "text": "first"})
    await st.handle({"type": "prompt", "text": "then plot it", "after": True})
    await st.handle({"type": "prompt", "text": "wait, use metres", "id": "m", "after": True})
    await asyncio.sleep(0)  # the turn has begun
    await st.handle({"type": "queued", "id": "m", "action": "now"})
    await _soon(lambda: _sent(ws, "turn_start") == ["first", "wait, use metres"])
    ended = [m for m in ws.sent if m["type"] == "turn_end"]
    assert [m.get("cancelled") for m in ended] == [True]
    # Unlike a stop, it leaves the others waiting.
    assert _sent(ws, "returned") == [] and _sent(ws, "queue")[-1] == ["then plot it"]
    ends.put_nowait(None)
    await _soon(lambda: _sent(ws, "turn_start")[-1] == "then plot it")

    # At an approval it ends the paused turn, with the approval unanswered.
    ends.put_nowait(None)
    await _soon(lambda: not st._turn_runs())
    st._pending = [SimpleNamespace(value={}, id="a")]
    await st.handle({"type": "prompt", "text": "not that", "id": "n", "after": True})
    await asyncio.sleep(0.05)
    assert _sent(ws, "turn_start")[-1] == "then plot it"
    await st.handle({"type": "queued", "id": "n", "action": "now"})
    await _soon(lambda: _sent(ws, "turn_start")[-1] == "not that")
    assert "interrupt_resolved" in [m["type"] for m in ws.sent]
    ends.put_nowait(None)
    await _soon(lambda: not st.working)


async def test_a_message_behind_a_command_that_failed_goes_back_to_the_user(
    tmp_path: Path,
) -> None:
    st, ws, _session = _plot_state(tmp_path)
    turns, commands = _turns_that_wait(st), _commands_that_wait(st)
    await st.handle({"type": "prompt", "text": "first"})
    await st.handle({"type": "command", "command": "set_model", "arg": "b"})
    await st.handle({"type": "prompt", "text": "redo it with b"})
    st.detach(ws)  # the user looks at another chat meanwhile
    turns.put_nowait(None)
    commands.put_nowait(False)
    await _soon(lambda: not st.working)
    assert _sent(ws, "turn_start") == ["first"]
    # Not closed for being idle, nor the server restarted: it holds the message.
    assert st._host.holds_work and not st._host.busy

    # Back in the chat: what became of the switch, and the message to send again.
    page = _FakeWS()
    await st.attach(page)
    assert page.sent[0]["missed"] == [_FAILED]
    await _soon(lambda: _sent(page, "returned") == ["redo it with b"])
    assert _waiting(page) == [] and not st._host.holds_work
    assert "missed" not in st._snapshot()


async def test_a_message_that_waited_runs_on_the_selection_made_meanwhile(
    tmp_path: Path,
) -> None:
    st, ws, _session = _plot_state(tmp_path)
    turns, commands = _turns_that_wait(st), _commands_that_wait(st)
    order: list[Any] = []
    st._host.set_host_context = lambda context: order.append(context) or True
    await st.handle({"type": "command", "command": "compact"})
    await _soon(lambda: st.working)
    await st.handle({"type": "prompt", "text": "analyse the selected well"})
    await st.handle({"type": "host_context", "context": {"well": "B"}})
    assert order == []
    commands.put_nowait(True)
    await _soon(lambda: _sent(ws, "turn_start") == ["analyse the selected well"])
    assert order == [{"well": "B"}]
    turns.put_nowait(None)
    await _soon(lambda: not st.working)


async def test_a_failed_turn_hands_back_what_waited_for_it(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)
    ends = _turns_that_wait(st)
    await st._start_prompt("first")
    await st._start_prompt("second", after=True)
    st.detach(ws)  # nobody is there to take it back yet
    ends.put_nowait(RuntimeError("no such model"))
    await _soon(lambda: not st.working)
    await asyncio.sleep(0.05)
    assert [item.text for item in st._queue.items] == ["second"]

    page = _FakeWS()
    await st.attach(page)
    await _soon(lambda: _sent(page, "returned") == ["second"])
    assert _sent(page, "turn_start") == [] and _waiting(page) == []


async def test_a_stop_at_an_approval_ends_the_turn_it_holds_up(tmp_path: Path) -> None:
    st, ws, session = _plot_state(tmp_path)
    turns = _turns_that_wait(st)
    ended: list[str] = []
    session.subagent_repls = SimpleNamespace(end_all=lambda: ended.append("subagents"))
    st._pending = [SimpleNamespace(interrupt_id="i", value={})]
    await st.handle({"type": "cancel"})
    assert [m["type"] for m in ws.sent] == ["interrupt_resolved", "turn_end"]
    # The subagent that asked will not go on, so its REPLs end too.
    assert ended == ["subagents"]
    await st.handle({"type": "prompt", "text": "do this instead"})
    await _soon(lambda: _sent(ws, "turn_start") == ["do this instead"])
    turns.put_nowait(None)
    await _soon(lambda: not st.working)


async def test_a_message_sent_while_an_approval_is_open_waits_for_it(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)
    ends = _turns_that_wait(st)
    st._pending = [SimpleNamespace(interrupt_id="i", value={})]
    await st._start_prompt("and then plot it", "m", after=True)
    await st._go_on()
    assert _sent(ws, "turn_start") == []
    [item] = st._snapshot()["queue"]
    assert (item["id"], item["text"], item["after"]) == ("m", "and then plot it", True)
    st._pending = []
    await st._go_on()
    await _soon(lambda: _sent(ws, "turn_start") == ["and then plot it"])
    ends.put_nowait(None)
    await _soon(lambda: not st.working)


async def test_a_rebuild_that_begins_under_a_command_is_answered_too(tmp_path: Path) -> None:
    st, ws, _session = _plot_state(tmp_path)

    async def rebuild_begins() -> list:
        st._host._rebuilding = True
        return []

    st._host.pending_interrupts = rebuild_begins
    await st.handle({"type": "replot", "record": "artifacts/res.png"})
    assert not await st._run_command("compact", "")
    assert [m["type"] for m in ws.sent] == ["error", "notice"]
    assert all("changing its plugins" in str(m.values()) for m in ws.sent)
    assert not st._busy()
