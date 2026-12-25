"""Changing the model in the terminal UI: ``/model``, ``/effort`` and ``/key``, with the
key or the download a model needs first."""

from __future__ import annotations

from functools import partial

from makker.agent.added_dirs import added_dirs
from makker.interfaces.tui.model_menu import (
    ApiKeyModal,
    ModelChoice,
    ModelMenu,
    OllamaPullModal,
)
from makker.interfaces.tui.widgets import (
    StatusBar,
)
from makker.paths import workspace_root


class ModelSwitch:
    """The part of ``TUIApp`` that changes its model."""

    async def _command_model(self, raw: str) -> None:
        """Open the selector, or switch directly to a given ``provider:model``."""
        target = raw.strip().strip("\"'")
        if not target:
            self.push_screen(ModelMenu(current=self._model_label), self._after_model_menu)
            return
        await self._switch_model(target)

    def _after_model_menu(self, choice: ModelChoice | None) -> None:
        if choice is None:
            return
        model_id, scope = choice
        self.run_worker(self._switch_model(model_id, scope=scope), name="model-switch")

    async def _switch_model(self, model_id: str, *, scope: str = "workspace") -> None:
        """Switch to ``model_id``, prompting for a missing provider key first.

        What there is to ask or refuse comes at once; the switch itself waits for a
        running turn to end. Local models go through ``_prepare_local_model``
        instead of the key prompt.
        """
        if self._agent_factory is None:
            await self._note("switching models isn't available in this session.")
            return
        waits = any(item.run is not None for item in self._session.queue.items)
        if model_id == self._model_label and self._agent is not None and not waits:
            await self._note(f"already using `{model_id}`.")
            return

        from makker.models import is_local, missing_provider_error

        # A prefix-less free-text spec would skip every check below and fail
        # opaquely on the next turn instead.
        problem = missing_provider_error(model_id)
        if problem is not None:
            await self._note(problem)
            return

        if is_local(model_id):
            await self._prepare_local_model(model_id, scope)
            return

        from makker.credentials import missing_credential

        env_var = missing_credential(model_id)
        if env_var is not None:
            self._prompt_api_key(model_id, scope, env_var)
            return
        await self._apply_at_rest(model_id, scope)

    async def _prepare_local_model(self, model_id: str, scope: str) -> None:
        """Check a local (Ollama) model is reachable, pulled, and tool-capable,
        then switch. Reports if the server is down; pulls the model if missing.
        """
        from makker import ollama_client
        from makker.models import is_ollama_cloud

        if not await ollama_client.is_reachable():
            await self._note(
                f"Ollama isn't reachable at {ollama_client.host()}. "
                f"{ollama_client.how_to_start()}, then try again."
            )
            return
        if is_ollama_cloud(model_id):
            # Hosted by Ollama (needs `ollama signin`); nothing to pull locally.
            await self._apply_at_rest(model_id, scope)
            return
        name = ollama_client.model_name(model_id)
        if await ollama_client.is_installed(name):
            await self._apply_local_if_tool_capable(model_id, scope, name)
            return

        def _after_pull(ok: bool | None) -> None:
            if ok:
                self.run_worker(
                    self._apply_local_if_tool_capable(model_id, scope, name), name="model-switch"
                )
            else:
                self.run_worker(
                    self._note(f"`{name}` was not pulled; switch cancelled."),
                    name="model-note",
                )

        self.push_screen(OllamaPullModal(model_name=name), _after_pull)

    async def _apply_local_if_tool_capable(self, model_id: str, scope: str, name: str) -> None:
        """Switch only if the daemon exposes tool calling for the model; the
        agent is tool-driven, so a tool-less model can't run here."""
        from makker import ollama_client

        if not await ollama_client.supports_tools(name):
            await self._note(
                f"`{model_id}` doesn't support tool calling, which this agent requires. "
                "Pick a tool-capable model, or update Ollama and re-pull if it should "
                "support tools."
            )
            return
        await self._apply_at_rest(model_id, scope)

    def _prompt_api_key(self, model_id: str, scope: str, env_var: str) -> None:
        """Collect the provider key in a modal, store it, then resume the switch."""
        from makker.models import provider_info

        info = provider_info(model_id)
        label = info.label if info else model_id

        def _on_key(key: str | None) -> None:
            if not key:
                self.run_worker(
                    self._note(f"`{model_id}` needs {env_var}; switch cancelled."),
                    name="model-note",
                )
                return
            from makker.credentials import store_credential

            store_credential(env_var, key)
            self.run_worker(self._apply_at_rest(model_id, scope), name="model-switch")

        self.push_screen(ApiKeyModal(env_var=env_var, provider_label=label), _on_key)

    async def _apply_at_rest(self, model_id: str, scope: str) -> None:
        await self._at_rest(f"/model {model_id}", partial(self._apply_model, model_id, scope))

    async def _apply_model(self, model_id: str, scope: str) -> bool:
        """Rebuild the agent on the new model and persist the choice."""
        if not await self._rebuild_agent(model_id):
            return False
        from makker.model_choices import remember_model

        where = remember_model(model_id, scope=scope, workspace=workspace_root())
        await self._note(f"model changed to `{model_id}` (saved to {where}).")
        return True

    async def _rebuild_agent(self, model_id: str) -> bool:
        """Build the agent on ``model_id``; ``False`` (with a note) if that fails.

        The rebuilt agent shares the session's checkpointer and thread id, so
        the conversation continues; ``/add-dir`` folders are re-applied.
        """
        dirs = [entry.path for entry in added_dirs(self._backend)] if self._backend else []
        # A local model not used here before is loaded to see what fits this
        # machine; off the event loop, so the screen stays alive meanwhile.
        name = model_id.partition(":")[2] or model_id
        await self._host.measure_model(
            model_id,
            on_wait=lambda: self._note(
                f"Measuring what context size `{name}` can run with on this machine…"
            ),
        )
        try:
            agent, backend = self._agent_factory(model_id, dirs)
        except Exception as exc:
            await self._note(f"could not switch to `{model_id}`: {exc}")
            return False

        self._agent = agent
        self._backend = backend
        self._model_label = model_id
        self._host.adopt_agent(agent, backend, model=model_id)
        self.query_one("#status", StatusBar).set_model(model_id)
        self._refresh_context_status()
        self._refresh_subtitle()
        return True

    async def _command_effort(self, arg: str) -> None:
        """Show the current model's effort and its levels, or set one. The level is
        saved for the model (``model_settings``) and applies from the next turn."""
        from dataclasses import replace

        from makker.model_settings import effort, effort_levels, load_settings, save_settings

        model_id = self._model_label
        levels, default = effort_levels(model_id) if model_id else ([], None)
        if not levels:
            await self._note(f"`{model_id or 'this model'}` has no effort levels to choose from.")
            return
        level = arg.strip().lower()
        if not level:
            await self._note(
                f"effort is `{effort(model_id)}`. Levels: {', '.join(levels)}. "
                "Usage: /effort <level>"
            )
            return
        if level not in levels:
            await self._note(f"`{model_id}` offers these levels: {', '.join(levels)}.")
            return
        if self._agent_factory is None:
            await self._note("changing the effort isn't available in this session.")
            return
        chosen = None if level == default else level
        save_settings(model_id, replace(load_settings(model_id), effort=chosen))
        if await self._rebuild_agent(model_id):
            await self._note(f"effort set to `{level}` for `{model_id}`.")

    async def _command_key(self, arg: str) -> None:
        """View provider API keys, or set one (``/key openai``).

        Setting a key here works even when the provider's key is already present,
        so it is the way to replace a wrong or expired one without leaving the app.
        """
        from makker.credentials import key_status, provider_by_name, user_env_path

        if not arg:
            lines = [f"API keys are saved in {user_env_path()}", ""]
            for st in key_status():
                if not st.is_set:
                    detail = "not set"
                elif st.source == "environment":
                    detail = f"set in your environment ({st.masked})"
                elif st.shadowed:
                    detail = f"saved, overridden by your environment ({st.masked})"
                else:
                    detail = f"saved ({st.masked})"
                lines.append(f"  {st.label:<10} {st.env_var:<20} {detail}")
            lines.append("")
            lines.append("Set or replace one with `/key <provider>`, e.g. `/key openai`.")
            await self._note("\n".join(lines))
            return

        info = provider_by_name(arg)
        if info is None or info.key_env_var is None:
            from makker.credentials import key_providers

            known = ", ".join(p.name for p in key_providers())
            await self._note(f"unknown provider `{arg}`. Known: {known}.")
            return

        env_var = info.key_env_var

        def _on_key(key: str | None) -> None:
            if not key:
                self.run_worker(self._note(f"`{info.label}` key unchanged."), name="key-note")
                return
            from makker.credentials import store_credential

            store_credential(env_var, key)
            saved = partial(self._key_saved, env_var)
            self.run_worker(self._at_rest(f"/key {info.name}", saved), name="key-note")

        self.push_screen(ApiKeyModal(env_var=env_var, provider_label=info.label), _on_key)

    async def _key_saved(self, env_var: str) -> None:
        """Say where a key was saved, and rebuild the agent if its model uses it.

        The model client reads its key when it is built, so without the rebuild
        the running agent keeps the old one.
        """
        from makker.credentials import user_env_path
        from makker.models import key_env_var

        note = f"Saved {env_var} to {user_env_path()}."
        model = self._model_label
        uses_it = model and self._agent_factory is not None and key_env_var(model) == env_var
        if uses_it and await self._rebuild_agent(model):
            note += f" `{model}` uses it from the next turn."
        await self._note(note)
