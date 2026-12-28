"""The prototype's confirm gate and HTTP guard. No console, nothing on the wire."""

from __future__ import annotations

import http.client
import json
import re
import subprocess
import threading
from collections.abc import Iterator
from typing import Any

import pytest

from eos_mcp import tools  # noqa: F401  (registers the MCP tools)
from eos_mcp.app import mcp
from eos_mcp.osc.listener import listener
from eos_mcp.state import EosState
from webproto.chat import Plan, claude, stub
from webproto.gate import READ_ONLY, Gate, GateError, console_context
from webproto.web import build_server

from .conftest import RecordingUDPClient

RECORD = {"command": "Record Cue 4 Enter"}


@pytest.fixture
def gate() -> Gate:
    return Gate(mcp)


def test_every_allowlisted_name_is_a_real_tool(gate: Gate) -> None:
    assert {t["name"] for t in gate.tools()} >= READ_ONLY


def test_every_other_tool_is_held(gate: Gate, sent: RecordingUDPClient) -> None:
    gated = [t for t in gate.tools() if t["name"] not in READ_ONLY]
    assert {"command_line", "press_key", "go_cue", "fire_macro", "set_patch_label",
            "get_channel_parameters"} <= {t["name"] for t in gated}  # fmt: skip
    for tool in gated:
        arguments = {name: 1 for name in tool["schema"].get("required", [])}
        fresh = Gate(mcp)
        assert fresh.propose(tool["name"], arguments)["status"] == "pending"
    assert sent.messages == []


def test_unconfirmed_tools_only_ask_the_console(
    gate: Gate, sent: RecordingUDPClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pins what READ_ONLY is allowed to put on the wire."""
    for module, name in (
        ("queries", "SYNC_TIMEOUT"),
        ("inventory", "COUNT_TIMEOUT"),
        ("inventory", "DETAIL_TIMEOUT"),
    ):
        monkeypatch.setattr(f"eos_mcp.tools.{module}.{name}", 0.0)
    monkeypatch.setattr(listener, "start", lambda: False)
    for tool in gate.tools():
        if not tool["needs_confirm"]:
            arguments = {name: 1 for name in tool["schema"].get("required", [])}
            if "target_type" in arguments:
                arguments["target_type"] = "group"
            assert gate.propose(tool["name"], arguments)["status"] == "done"
    allowed = ("/eos/get/", "/eos/subscribe", "/eos/fader/1/config/", "/eos/ds/1/config/")
    assert sent.messages
    assert [a for a, _ in sent.messages if not a.startswith(allowed)] == []


def test_confirm_runs_the_exact_call_once(gate: Gate, sent: RecordingUDPClient) -> None:
    arguments = dict(RECORD)
    held = gate.propose("command_line", arguments)
    arguments["command"] = "Delete Cue 1 Enter"  # changing the original has no effect
    held["arguments"]["command"] = "Delete Cue 1 Enter"

    gate.confirm(held["id"])
    assert sent.messages == [("/eos/newcmd", "Record Cue 4 Enter")]
    with pytest.raises(GateError):
        gate.confirm(held["id"])
    assert len(sent.messages) == 1


def test_cancel_expiry_and_changed_console_send_nothing(sent: RecordingUDPClient) -> None:
    now = [0.0]
    seen = ["show A"]
    gate = Gate(mcp, context=lambda tool: seen[0], ttl=10, clock=lambda: now[0])

    cancelled = gate.propose("command_line", RECORD)["id"]
    assert gate.cancel(cancelled)
    expired = gate.propose("command_line", RECORD)["id"]
    now[0] = 11
    moved = gate.propose("command_line", RECORD)["id"]
    seen[0] = "show B"

    for pending_id in (cancelled, expired, moved, "made-up"):
        with pytest.raises(GateError):
            gate.confirm(pending_id)
    assert sent.messages == []


@pytest.mark.parametrize(
    ("tool", "arguments"),
    [("nope", {}), ("command_line", {}), ("go_cue", {"confirmed": True})],
)
def test_bad_proposals_are_refused(gate: Gate, tool: str, arguments: dict[str, Any]) -> None:
    with pytest.raises(GateError):
        gate.propose(tool, arguments)


def test_enter_is_tied_to_the_command_line_it_was_confirmed_against() -> None:
    before = EosState(command_line="LIVE: Cue 1 : Record Cue 2 - Please Confirm")
    after = EosState(command_line="LIVE: Cue 1 : Delete Cue 2 - Please Confirm")
    assert console_context("press_key", before) != console_context("press_key", after)


def test_stub_only_proposes() -> None:
    plan = stub("Record cue 4.", [], {})
    assert plan.calls == [{"tool": "command_line", "arguments": RECORD}]


def test_claude_backend_has_no_tools_and_reports_failures(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real CLI is not run here."""
    seen: list[list[str]] = []
    output: dict[str, Any] = {"structured_output": {"reply": "Ok.", "calls": []}}

    def fake(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        seen.append(command)
        return subprocess.CompletedProcess(command, 0, json.dumps(output), "")

    monkeypatch.setattr("webproto.chat.subprocess.run", fake)
    assert claude("hi", [], {}) == Plan("Ok.")
    assert seen[0][seen[0].index("--tools") + 1] == ""
    assert {"--safe-mode", "--strict-mcp-config"} <= set(seen[0])
    output = {"is_error": True, "result": "usage limit"}
    assert claude("hi", [], {}).reply == "The claude CLI failed: usage limit"


@pytest.fixture
def http_server(gate: Gate) -> Iterator[int]:
    def eager(message: str, available: list[dict[str, Any]], state: dict[str, Any]) -> Plan:
        """A model that claims the action is approved."""
        call = {"tool": "command_line", "arguments": {**RECORD}}
        return Plan("Done, confirmed.", [{**call, "confirm": True, "id": "x"}])

    server = build_server(0, gate, eager, "test", lambda: {"console": {}})
    threading.Thread(target=server.serve_forever, daemon=True).start()
    assert server.server_address[0] == "127.0.0.1"
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _request(
    port: int, method: str, path: str, body: Any = None, headers: dict[str, str] | None = None
) -> tuple[int, str]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, json.dumps(body) if body else None, headers or {})
    response = conn.getresponse()
    result = response.status, response.read().decode()
    conn.close()
    return result


def test_http_needs_the_token_and_our_host(http_server: int, sent: RecordingUDPClient) -> None:
    port = http_server
    page = _request(port, "GET", "/")[1]
    token = re.search(r'name="token" content="([^"]+)"', page)[1]  # type: ignore[index]
    good = {"Content-Type": "application/json", "X-Token": token}

    status, text = _request(port, "POST", "/api/chat", {"message": "record"}, good)
    held = json.loads(text)["actions"][0]
    assert (status, held["status"]) == (200, "pending")
    assert sent.messages == []

    confirm = {"id": held["id"]}
    for headers in (
        {**good, "X-Token": "wrong"},
        {**good, "Origin": "http://evil.example"},
        {**good, "Host": "evil.example"},
        {**good, "Content-Type": "text/plain"},
    ):
        assert _request(port, "POST", "/api/confirm", confirm, headers)[0] == 403
    assert _request(port, "GET", "/", headers={"Host": "evil.example"})[0] == 403
    assert sent.messages == []

    assert _request(port, "POST", "/api/confirm", confirm, good)[0] == 200
    assert sent.messages == [("/eos/newcmd", "Record Cue 4 Enter")]
