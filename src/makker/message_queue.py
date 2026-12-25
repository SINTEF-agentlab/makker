"""What the user sends while the agent works, until its time comes.

A message joins the running turn at the agent's next step (``agent/queued.py``
gives it to the agent there), or, when it is sent for later, starts a turn of its
own once this one has ended. A command that needs the agent at rest (a model
switch, a compaction) waits for the end of the turn too. A session has one queue,
whichever front end shows it.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

Command = Callable[[], Awaitable[bool | None]]

# How long a command carried out at once may take before it is listed.
BRIEF_S = 0.3


@dataclass
class Queued:
    """One message or command that waits."""

    text: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    # Waits for the turn to end, not only for the agent's next step.
    after: bool = False
    # What a command does once no turn runs, ``False`` when it could not be done;
    # ``None`` for a message.
    run: Command | None = None
    # The command is being carried out.
    running: bool = False
    # Not listed yet: see ``add``.
    brief: bool = False
    # The user wants it read at once (``SessionHost.send_now``), and the turn was
    # stopped for it.
    now: bool = False
    cut_in: bool = False


class MessageQueue:
    def __init__(self) -> None:
        self._items: list[Queued] = []
        # Told when what waits has changed: a front end shows it again.
        self.on_change: Callable[[], None] | None = None
        # Told of each message the running turn takes up, as it does.
        self.on_joined: Callable[[Queued], None] | None = None
        self._for_next_step = asyncio.Event()

    @property
    def items(self) -> tuple[Queued, ...]:
        return tuple(self._items)

    @property
    def listed(self) -> tuple[Queued, ...]:
        """What to show as waiting."""
        return tuple(item for item in self._items if not item.brief)

    @property
    def busy(self) -> bool:
        """Whether a command that waited is being carried out."""
        return any(item.running for item in self._items)

    @property
    def for_next_step(self) -> bool:
        """Whether a message waits for the agent's next step."""
        return self._for_next_step.is_set()

    def add(
        self,
        text: str,
        *,
        id: str | None = None,
        after: bool = False,
        run: Command | None = None,
        brief: bool = False,
    ) -> None:
        """Add a message, or with ``run`` a command, which always waits for the end.

        A message behind a waiting command waits for it: one sent after a model
        switch is meant for the new model. A command sent twice in a row is
        carried out once, as it was asked for last. A ``brief`` one, carried out at
        once, is listed only if it takes a while: most are over before it is read.
        """
        last = self._items[-1] if self._items else None
        if run and last and last.run and last.text == text and not last.running:
            last.run = run
            return
        behind = any(item.run is not None for item in self._items)
        item = Queued(text, after=after or run is not None or behind, run=run, brief=brief)
        if id:
            item.id = id
        self._items.append(item)
        self._changed()
        if brief:
            asyncio.get_running_loop().call_later(BRIEF_S, self._list, item)

    def _list(self, item: Queued) -> None:
        item.brief = False
        if item in self._items:
            self._changed()

    def take(self) -> list[Queued]:
        """The messages for the running turn's next step, which leave the queue."""
        taken = [item for item in self._items if not item.after]
        if taken:
            self._items = [item for item in self._items if item.after]
            if self.on_joined is not None:
                for item in taken:
                    self.on_joined(item)
            self._changed()
        return taken

    def next(self) -> Queued | None:
        """What comes first once no turn runs: a message meant for the turn that
        has ended, else the oldest. It stays until it is removed or carried out."""
        for_that_turn = (item for item in self._items if not item.after)
        return next(for_that_turn, self._items[0] if self._items else None)

    async def carry_out(self, item: Queued) -> bool:
        """Run a command that waited; whether it could be done. It shows as running
        until it has ended."""
        assert item.run is not None
        item.running = True
        self._changed()
        try:
            return await item.run() is not False
        finally:
            self._items = [other for other in self._items if other is not item]
            self._changed()

    def remove(self, id: str) -> Queued | None:
        """Take one out of the queue; ``None`` if it has gone, or is running."""
        for item in self._items:
            if item.id == id and not item.running:
                self._items.remove(item)
                self._changed()
                return item
        return None

    def hurry(self, id: str) -> Queued | None:
        """Have a message wait for the next step only; ``None`` if it has gone, is a
        command, or was hurried before."""
        for item in self._items:
            if item.id == id and item.run is None and not item.now:
                item.now, item.after = True, False
                self._changed()
                return item
        return None

    def give_back(self) -> str:
        """Take the messages out, as one text for the user's message box. The
        commands stay: they wait only for the turn to end."""
        messages = [item for item in self._items if item.run is None]
        if messages:
            self._items = [item for item in self._items if item.run is not None]
            self._changed()
        return "\n\n".join(item.text for item in messages)

    def clear(self) -> None:
        """Drop everything: the session is ending."""
        self._items = []
        self._changed()

    async def message_for_next_step(self) -> None:
        """Return once a message waits for the agent's next step."""
        await self._for_next_step.wait()

    def _changed(self) -> None:
        if any(not item.after for item in self._items):
            self._for_next_step.set()
        else:
            self._for_next_step.clear()
        if self.on_change is not None:
            self.on_change()
