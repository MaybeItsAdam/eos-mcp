"""The confirm gate: the only route from the web prototype to an MCP tool.

Deny by default. A tool runs straight away only if it is named in
:data:`READ_ONLY`. Everything else - including any tool added to the server
later - is held until a person confirms that exact call.

The chat backend is only ever handed :meth:`Gate.propose`. It has no reference
to :meth:`Gate.confirm`, so no model output can approve its own action.
"""

from __future__ import annotations

import asyncio
import copy
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastmcp import Client, FastMCP

from eos_mcp.state import EosState

#: Tools that only ask the console for information.
#:
#: ``get_channel_parameters`` is deliberately absent: it reads by *selecting*
#: the channel, which changes what the operator has selected on the desk.
#: ``sync_state`` is included although it sends OSC: it subscribes and creates
#: OSC-side fader and direct select banks, and touches no show data.
READ_ONLY = frozenset(
    {
        "audit_show",
        "get_active_cue",
        "get_command_line",
        "get_connection_health",
        "get_direct_selects",
        "get_faders",
        "get_live_blind_state",
        "get_pending_cue",
        "get_selection",
        "get_show_info",
        "get_show_inventory",
        "get_system_state",
        "list_show_targets",
        "sync_state",
    }
)

#: How long a proposal stays confirmable.
TTL_SECONDS = 60.0
MAX_PENDING = 8


def console_context(tool: str, s: EosState) -> dict[str, object]:
    """What the operator was looking at when they were asked to confirm ``tool``."""
    seen: dict[str, object] = {
        "show": (s.show_name, s.show_path),
        "live_blind": s.live_blind_state,
        "selection": s.active_channels,
        # Enter, and anything appended to the line, commits what is already there.
        "command_line": s.command_line,
    }
    if tool in ("press_key", "go_cue", "stop_back_cue"):
        # press_key can be Go or Stop/Back too.
        seen["cues"] = (
            s.active_cue_list,
            s.active_cue_number,
            s.pending_cue_list,
            s.pending_cue_number,
        )
    return seen


class GateError(Exception):
    """A proposal or confirmation was refused. Nothing was sent."""


@dataclass(frozen=True)
class Pending:
    id: str
    tool: str
    arguments: dict[str, Any]
    context: object
    expires: float
    #: How many confirmed actions had finished when this was proposed.
    actions_before: int


class Gate:
    def __init__(
        self,
        server: FastMCP,
        context: Callable[[str], object] = lambda tool: None,
        ttl: float = TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """
        Args:
            server: The MCP server whose tools are being gated.
            context: Given a tool name, returns the console state a
                confirmation of it depends on. If that differs at confirm time,
                the call is refused.
            ttl: Seconds a proposal stays valid.
        """
        self._server = server
        self._context = context
        self._ttl = ttl
        self._clock = clock
        self._pending: dict[str, Pending] = {}
        self._lock = threading.Lock()
        # Tools share console state and clear parts of it while waiting for
        # replies, so only one runs at a time.
        self._run_lock = threading.Lock()
        # Confirmed actions finished so far. Written under the run lock.
        self._actions = 0

    def tools(self) -> list[dict[str, Any]]:
        async def _list() -> list[Any]:
            async with Client(self._server) as session:
                return await session.list_tools()

        return [
            {
                "name": t.name,
                "description": (t.description or "").strip().split("\n")[0],
                "schema": t.inputSchema,
                "needs_confirm": t.name not in READ_ONLY,
            }
            for t in asyncio.run(_list())
        ]

    def propose(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Run a read-only tool, or hold any other one for confirmation."""
        if not isinstance(tool, str) or not isinstance(arguments, dict):
            raise GateError("A tool call needs a name and an object of arguments.")
        known = {t["name"]: t["schema"] for t in self.tools()}
        if tool not in known:
            raise GateError(f"Unknown tool {tool!r}.")
        schema = known[tool]
        extra = set(arguments) - set(schema.get("properties", {}))
        missing = set(schema.get("required", [])) - set(arguments)
        if extra or missing:
            raise GateError(
                f"Bad arguments for {tool}: unknown {sorted(extra)}, missing {sorted(missing)}."
            )
        frozen = copy.deepcopy(arguments)

        if tool in READ_ONLY:
            with self._run_lock:
                result = self._execute(tool, frozen)
            return {"status": "done", "tool": tool, "result": result}

        with self._lock:
            self._drop_expired()
            if len(self._pending) >= MAX_PENDING:
                raise GateError("Too many actions are waiting. Confirm or cancel some first.")
            # Read before the context: an action finishing in between must count.
            actions_before = self._actions
            item = Pending(
                actions_before=actions_before,
                id=secrets.token_urlsafe(16),
                tool=tool,
                arguments=frozen,
                context=self._context(tool),
                expires=self._clock() + self._ttl,
            )
            self._pending[item.id] = item
        return {"status": "pending", **self._describe(item)}

    def confirm(self, pending_id: str) -> dict[str, Any]:
        """Run one held call, once. Only the HTTP confirm route calls this."""
        with self._lock:
            item = self._pending.pop(pending_id, None)
        if item is None:
            raise GateError("That action is no longer waiting. Nothing was sent.")
        # Checked once this call has its turn: waiting for another tool can
        # take seconds, and the console can change meanwhile.
        with self._run_lock:
            if self._clock() > item.expires:
                raise GateError("That confirmation expired. Nothing was sent; ask again.")
            # Go and key presses do not wait for the console to answer, so the
            # state can still look unchanged straight after another action.
            if item.actions_before != self._actions:
                raise GateError(
                    "Another action ran since this was proposed. Nothing was sent; ask again."
                )
            if self._context(item.tool) != item.context:
                raise GateError(
                    "The console changed since this was proposed. Nothing was sent; ask again."
                )
            try:
                result = self._execute(item.tool, item.arguments)
            finally:
                self._actions += 1
        return {"status": "done", "tool": item.tool, "result": result}

    def cancel(self, pending_id: str) -> bool:
        with self._lock:
            return self._pending.pop(pending_id, None) is not None

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            self._drop_expired()
            return [self._describe(p) for p in self._pending.values()]

    def _describe(self, item: Pending) -> dict[str, Any]:
        card: dict[str, Any] = {
            "id": item.id,
            "tool": item.tool,
            "arguments": copy.deepcopy(item.arguments),
            "expires_in": max(0, round(item.expires - self._clock())),
        }
        if isinstance(item.context, dict) and "command_line" in item.context:
            card["command_line"] = item.context["command_line"]
        return card

    def _drop_expired(self) -> None:
        now = self._clock()
        for key in [k for k, p in self._pending.items() if now > p.expires]:
            del self._pending[key]

    def _execute(self, tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        """Call the tool. The caller holds the run lock."""

        async def _call() -> Any:
            async with Client(self._server) as session:
                return await session.call_tool(tool, arguments, raise_on_error=False)

        outcome = asyncio.run(_call())
        if outcome.is_error or not isinstance(outcome.structured_content, dict):
            text = " ".join(getattr(c, "text", "") for c in outcome.content)
            return {"ok": False, "error": text or "The tool returned no result."}
        return dict(outcome.structured_content)
