"""A pretend Eos console that speaks just enough OSC for the prototype.

Everything here is SIMULATED. The reply addresses follow what
``eos_mcp.osc.listener`` parses, not a capture from a real console, so a pass
against this fake proves the plumbing and says nothing about real Eos behaviour.
"""

from __future__ import annotations

import re
import threading
from typing import Any

from pythonosc import dispatcher, osc_server, udp_client

CHANNELS = 8


class FakeConsole:
    def __init__(self, listen_port: int, reply_port: int, host: str = "127.0.0.1") -> None:
        self.levels: dict[int, float] = {n: 0.0 for n in range(1, CHANNELS + 1)}
        self.cues: dict[str, tuple[str, dict[int, float]]] = {
            "1": ("Preshow", {1: 30, 2: 30, 7: 40}),
            "2": ("Opening, warm wash", {1: 80, 2: 70, 3: 60, 4: 50}),
            "3": ("Night", {5: 35, 6: 35, 8: 70}),
        }
        self.active = "1"
        self.levels.update(self.cues["1"][1])
        self.groups = {"1": "Front", "2": "Backlight"}
        self.subs = {"1": "House lights", "2": "Cyc"}
        self.selection: list[int] = []
        self.held: str | None = None  # cue number awaiting "Please Confirm"
        self.received: list[tuple[str, tuple[Any, ...]]] = []
        self._lock = threading.RLock()
        self._out = udp_client.SimpleUDPClient(host, reply_port)
        disp = dispatcher.Dispatcher()
        disp.set_default_handler(self._handle)
        self._server = osc_server.BlockingOSCUDPServer((host, listen_port), disp)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def stage(self) -> dict[int, float]:
        """Channel levels, for drawing the pretend camera picture.

        A real console does not publish this over the path used here.
        """
        with self._lock:
            return dict(self.levels)

    def _send(self, address: str, *args: Any) -> None:
        self._out.send_message(address, list(args))

    def _cue_order(self) -> list[str]:
        return sorted(self.cues, key=float)

    def _pending_cue(self) -> str | None:
        later = [c for c in self._cue_order() if float(c) > float(self.active)]
        return later[0] if later else None

    def publish(self, command: str = "") -> None:
        with self._lock:
            self._send("/eos/out/show/name", "Simulated show")
            self._send("/eos/out/event/state", 1)
            self._send(f"/eos/out/active/cue/1/{self.active}", 1.0)
            self._send("/eos/out/active/cue/text", f"1/{self.active} {self.cues[self.active][0]}")
            following = self._pending_cue()
            if following:
                self._send(f"/eos/out/pending/cue/1/{following}", 0.0)
                self._send("/eos/out/pending/cue/text", f"1/{following} {self.cues[following][0]}")
            else:
                self._send("/eos/out/pending/cue/text", "")
            self._send("/eos/out/active/chan", " ".join(map(str, self.selection)))
            self._send("/eos/out/cmd", f"LIVE: Cue  {self.active} : {command}")

    def _publish_faders(self) -> None:
        self._send("/eos/out/fader/1", "Page 1")
        for number, label in self.subs.items():
            self._send(f"/eos/out/fader/1/{number}/name", label)
            self._send(f"/eos/out/fader/1/{number}", 0.0)

    def _go(self, cue: str) -> None:
        self.active = cue
        self.levels = {n: 0.0 for n in self.levels}
        self.levels.update(self.cues[cue][1])

    def _record(self, cue: str) -> None:
        label = self.cues.get(cue, ("", {}))[0]
        self.cues[cue] = (label, {n: v for n, v in self.levels.items() if v})

    def _command(self, text: str) -> None:
        record = re.fullmatch(r"Record Cue (\d+(?:\.\d+)?) Enter", text, re.I)
        level = re.fullmatch(r"Chan (\d+) At (\d+) Enter", text, re.I)
        if record:
            cue = record.group(1)
            if cue in self.cues:
                self.held = cue
                self.publish(f"Record Cue {cue} - Please Confirm")
                return
            self._record(cue)
        elif level and int(level.group(1)) in self.levels:
            self.levels[int(level.group(1))] = min(float(level.group(2)), 100.0)
        else:
            self.publish(f"{text} Error: the simulator does not know this command")
            return
        self.publish(text.replace("Enter", "#"))

    def _handle(self, address: str, *args: Any) -> None:
        with self._lock:
            self.received.append((address, args))
            pressed = bool(args) and args[0] == 1.0
            if address in ("/eos/subscribe", "/eos/get/cue/active"):
                self.publish()
            elif address.startswith("/eos/fader/1/config/"):
                self._publish_faders()
            elif address == "/eos/get/version":
                self._send("/eos/out/get/version", "simulator")
            elif address == "/eos/newcmd" and args:
                self.held = None
                self._command(str(args[0]))
            elif address == "/eos/key/go_0" and pressed:
                following = self._pending_cue()
                if following:
                    self._go(following)
                self.publish()
            elif address == "/eos/key/stop" and pressed:
                earlier = [c for c in self._cue_order() if float(c) < float(self.active)]
                if earlier:
                    self._go(earlier[-1])
                self.publish()
            elif address == "/eos/key/enter" and pressed and self.held:
                cue, self.held = self.held, None
                self._record(cue)
                self.publish(f"Record Cue {cue} #")
            elif address == "/eos/key/clear_cmdline" and pressed:
                self.held = None
                self.publish()
            elif m := re.fullmatch(r"/eos/cue/1/([\d.]+)/fire", address):
                if m.group(1) in self.cues:
                    self._go(m.group(1))
                    self.publish()
            elif m := re.fullmatch(r"/eos/get/(cue/1|group|sub)/(count|index/(\d+))", address):
                self._enumerate(m.group(1), None if m.group(3) is None else int(m.group(3)))

    def _enumerate(self, token: str, index: int | None) -> None:
        if token == "cue/1":
            rows = [(c, self.cues[c][0]) for c in self._cue_order()]
        else:
            rows = list((self.groups if token == "group" else self.subs).items())
        if index is None:
            self._send(f"/eos/out/get/{token}/count", len(rows))
        elif index < len(rows):
            number, label = rows[index]
            target = f"{token}/{number}/0" if token == "cue/1" else f"{token}/{number}"
            self._send(f"/eos/out/get/{target}/list/0/3", index, f"sim-{token}-{number}", label)
