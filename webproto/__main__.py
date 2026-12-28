"""Run the prototype: ``uv run python -m webproto``."""

from __future__ import annotations

import argparse
import os
from typing import Any

SIM_PORT_TX = 18000
SIM_PORT_RX = 18001


def main() -> None:
    parser = argparse.ArgumentParser(description="eos-mcp web prototype (simulated console)")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--chat", choices=["stub", "claude"], default="stub")
    args = parser.parse_args()

    # Set before eos_mcp is imported, and overwritten on purpose: this spike
    # must not reach a real console even if the shell has EOS_IP set.
    os.environ.update(
        EOS_IP="127.0.0.1",
        EOS_RX_HOST="127.0.0.1",
        EOS_PORT_TX=str(SIM_PORT_TX),
        EOS_PORT_RX=str(SIM_PORT_RX),
    )

    from eos_mcp import tools  # noqa: F401  (registers the MCP tools)
    from eos_mcp.app import mcp
    from eos_mcp.logging_setup import configure_logging
    from eos_mcp.osc.listener import listener
    from eos_mcp.state import snapshot

    from .chat import BACKENDS
    from .fake_console import FakeConsole
    from .gate import Gate, console_context
    from .web import BIND_HOST, build_server

    configure_logging()
    # Raises if the port is taken, so commands never go to some other listener.
    console = FakeConsole(SIM_PORT_TX, SIM_PORT_RX)
    console.start()
    if not listener.start():
        raise SystemExit(listener.bind_error)

    def read_state() -> dict[str, Any]:
        s = snapshot()
        bank = s.faders.get(1)
        return {
            "console": {
                "show": s.show_name,
                "mode": s.live_blind_label,
                "cue": s.active_cue_text,
                "cue_number": s.active_cue_number,
                "next": s.pending_cue_text,
                "command_line": s.command_line,
                "selection": s.active_channels,
                "faders": [
                    {"label": f.label, "level": f.level} for _, f in sorted(bank.faders.items())
                ]
                if bank
                else [],
            },
            "simulated_stage": console.stage(),
        }

    gate = Gate(mcp, context=lambda tool: console_context(tool, snapshot()))
    gate.propose("sync_state", {})
    server = build_server(args.port, gate, BACKENDS[args.chat], args.chat, read_state)
    print(f"http://{BIND_HOST}:{args.port}  (simulated console, chat: {args.chat})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        listener.stop()
        console.stop()


if __name__ == "__main__":
    main()
