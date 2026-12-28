# Web platform spike

A local web page showing a camera view, the console state read over OSC, and a
chat that drives the existing MCP tools. It is a prototype against a simulated
console, meant to answer whether this shape is worth building.

## Run

```bash
uv sync --all-groups
uv run python -m webproto                  # stub chat
uv run python -m webproto --chat claude    # local, signed-in claude CLI
```

Open <http://127.0.0.1:8765>. `--port` changes the port.

![The prototype with a simulated console, holding an Enter press for confirmation](web-platform-spike.png)

The stub chat understands: `list cues`, `go`, `back`, `fire cue 2`,
`channel 5 at 60`, `record cue 4`, `confirm on console`, `clear command line`.

## Shape

```
browser ── HTTP, 127.0.0.1 ── webproto.web
   │                              ├── webproto.chat   message -> proposed calls
   │ camera (stays in browser)    └── webproto.gate   confirm gate
   │                                      │ in-process MCP client
   │                                  eos_mcp tools and OSC listener
   │                                      │ UDP, 127.0.0.1:18000 / 18001
   └────────────────────────────────  webproto.fake_console
```

- The tools are the ones the MCP server already exposes, called through a
  FastMCP client. No tool logic is duplicated and `eos_mcp` is unchanged.
- State on screen is what `eos_mcp`'s OSC listener parsed. The page polls twice
  a second.
- Python standard library for HTTP, plain HTML and JavaScript. No new
  dependencies.

## Confirm before record

Enforced in `webproto/gate.py`, not in a prompt.

- Deny by default: only the tools listed in `READ_ONLY` run at once. Every other
  tool, including ones added later, is held. That covers recording, levels,
  playback, keys and macros.
- The chat backend only returns proposed calls. It has no route to `confirm`,
  so a `confirm` field or a claim of approval in model output does nothing.
- A held call is frozen, runs once and expires after 60 seconds. It is refused if
  the show, Live/Blind state, selection or command line changed since it was
  proposed. Go, Back and key presses are also tied to the active and pending cues.
  Expiry and the console state are checked when the call gets its turn to run.
- One confirmed action makes every other waiting one stale: ask again. Go and
  key presses do not wait for the console's answer, so its state alone could
  look unchanged.
- The card shows the command line as it was when the action was proposed.
- The console's own "Please Confirm" needs a second confirmation (the Enter
  press).
- HTTP: loopback bind, `Host` check, per-run token and `Origin` check on every
  POST.

What it does not cover:

- **The stdio MCP server itself has no gate.** Claude Desktop or any other MCP
  client still calls every tool directly.
- Any program or user account on this machine can load the page, take the token
  and confirm: loopback ports are open to all of them. The gate guards against
  the model and against other web pages.
- The listener stores every operator's command line in one place, so another
  operator's typing can replace yours on the card and in the check.
- Local processes can send the listener false console state over UDP.
- Console state arrives over UDP, so a change made just before Confirm may not
  have arrived yet.
- Channel levels are not part of the check, so a look changed by hand between
  proposal and Confirm is recorded as it is at Confirm time.

## What is simulated

- **The console.** `fake_console.py` replies using the addresses the listener
  already parses. It was not captured from a real Eos, so it shows the plumbing
  works and nothing about real console behaviour. It knows two commands
  (`Record Cue N Enter`, `Chan N At L Enter`), Go, Stop/Back, fire and a few
  queries.
- **The stage picture.** It is drawn from the fake console's internal levels,
  not from OSC. A real setup would need the camera.
- **The chat**, by default: fixed phrases matched with regexes.

`--chat claude` runs `claude -p` with built-in tools and MCP servers off and a
JSON schema for the reply. It uses the CLI's existing sign-in. It has not been
run successfully end to end (the usage limit was reached during the spike).

The camera is only shown in the browser. No frame is sent to the server or to a
model.

The entry point overwrites `EOS_IP` and the ports, so it cannot be pointed at a
real console by accident.

## Before using a real console

1. Capture real Eos replies and check the listener and gate against them.
2. Add an explicit real-console mode, starting read-only.
3. Test `--chat claude` for tool choice and wrong-argument rate.
4. Decide whether the gate should move into `eos_mcp` so every client gets it.
5. Decide whether the AI should see the camera. That sends images of the venue,
   possibly with people in them, to a model provider.
6. Before anyone uses it from a phone or tablet: authentication and TLS. The
   camera also needs a secure context away from localhost.
