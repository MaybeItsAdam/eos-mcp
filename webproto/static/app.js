"use strict";
// Console labels and model text are untrusted: only textContent, never innerHTML.

const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="token"]').content;

async function post(path, body) {
  const response = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Token": token },
    body: JSON.stringify(body),
  });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Request failed.");
  return data;
}

function add(text, className) {
  const item = document.createElement("li");
  item.textContent = text;
  if (className) item.className = className;
  $("log").append(item);
  item.scrollIntoView({ block: "nearest" });
  return item;
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = text;
  if (className) node.className = className;
  return node;
}

// Show non-ASCII and control characters as escapes, so what is confirmed is
// exactly what will be sent.
const literal = (value) =>
  JSON.stringify(value).replace(/[^\x20-\x7e]/g, (c) => "\\u" + c.charCodeAt(0).toString(16).padStart(4, "0"));

function showResult(tool, result) {
  if (!result.ok) return add(`${tool} failed: ${result.error}`);
  const item = add(result.detail || `${tool} finished.`);
  if (result.targets) {
    item.append(element("pre", result.targets.map((t) => `${t.number.replace(/^1\/|\/0$/g, "")}  ${t.label}`).join("\n")));
  }
  if (result.awaiting_confirmation) {
    item.textContent = "The console is asking for its own confirmation. Nothing has changed yet. Send \"confirm on console\" to review the Enter press.";
  }
  return item;
}

function showPending(action) {
  const item = add("", "confirm");
  item.append(element("p", "Not sent yet. Confirm this action:"));
  item.append(element("pre", `${action.tool} ${literal(action.arguments)}`));
  if (action.command_line !== undefined) {
    item.append(element("p", "Console command line when proposed:"));
    item.append(element("pre", literal(action.command_line)));
  }
  const row = element("div", "", "actions");
  const yes = element("button", "Confirm", "yes");
  const no = element("button", "Cancel");
  yes.type = no.type = "button";
  const finish = (text) => { item.className = ""; item.textContent = text; };
  yes.addEventListener("click", async () => {
    yes.disabled = no.disabled = true;
    try {
      const done = await post("/api/confirm", { id: action.id });
      finish(`Confirmed: ${action.tool} ${literal(action.arguments)}`);
      showResult(done.tool, done.result);
    } catch (error) {
      finish(error.message);
    }
  });
  no.addEventListener("click", async () => {
    yes.disabled = no.disabled = true;
    try {
      await post("/api/cancel", { id: action.id });
      finish(`Cancelled: ${action.tool}. Nothing was sent.`);
    } catch (error) {
      finish(error.message);
    }
  });
  row.append(yes, no);
  item.append(row);
  item.scrollIntoView({ block: "nearest" });
}

$("ask").addEventListener("submit", async (event) => {
  event.preventDefault();
  const input = $("message");
  const message = input.value.trim();
  if (!message) return;
  input.value = "";
  add(message, "you");
  try {
    const answer = await post("/api/chat", { message });
    add(answer.reply);
    for (const action of answer.actions) {
      if (action.status === "pending") showPending(action);
      else if (action.status === "done") showResult(action.tool, action.result);
      else add(`Refused: ${action.error}`);
    }
  } catch (error) {
    add(error.message);
  }
});

const canvas = $("stage");
const ctx = canvas.getContext("2d");
// Simulated lamps: channel, x, colour.
const lamps = [[1, 130, "#ffd9a0"], [2, 230, "#ffd9a0"], [3, 330, "#ffc878"], [4, 430, "#ffc878"],
               [5, 530, "#6f9cff"], [6, 630, "#6f9cff"], [7, 730, "#e9e7e2"], [8, 830, "#9fb8ff"]];

function drawStage(levels) {
  ctx.globalAlpha = 1;
  ctx.fillStyle = "#08090b";
  ctx.fillRect(0, 0, 960, 540);
  ctx.fillStyle = "#1d1f24";
  ctx.fillRect(60, 390, 840, 110);
  for (const [channel, x, colour] of lamps) {
    const level = (levels[channel] || 0) / 100;
    ctx.fillStyle = colour;
    ctx.globalAlpha = level * 0.28;
    ctx.beginPath();
    ctx.moveTo(x - 10, 50); ctx.lineTo(x + 10, 50); ctx.lineTo(x + 85, 440); ctx.lineTo(x - 85, 440);
    ctx.fill();
    ctx.globalAlpha = level * 0.5;
    ctx.beginPath();
    ctx.ellipse(x, 440, 85, 24, 0, 0, Math.PI * 2);
    ctx.fill();
    ctx.globalAlpha = 1;
    ctx.fillStyle = level ? colour : "#4a4f59";
    ctx.fillRect(x - 14, 34, 28, 18);
    ctx.fillStyle = "#a4a9b3";
    ctx.font = "16px system-ui";
    ctx.textAlign = "center";
    ctx.fillText(channel, x, 22);
  }
}

$("use-camera").addEventListener("click", async () => {
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ video: true, audio: false });
    $("camera").srcObject = stream;
    $("camera").hidden = false;
    canvas.hidden = true;
    $("use-camera").hidden = true;
    $("source").textContent = "This device's camera (stays in the browser). Console is simulated.";
  } catch (error) {
    $("source").textContent = `Camera unavailable (${error.name}). Showing the simulated stage.`;
  }
});

async function poll() {
  try {
    const data = await (await fetch("/api/state")).json();
    const c = data.console;
    $("cue-number").textContent = c.cue_number ?? "-";
    $("cue-text").textContent = c.cue.replace(/^\S+\s/, "") || "Waiting for the console";
    $("cue-next").textContent = c.next ? `Next: ${c.next}` : "";
    $("show").textContent = c.show ?? "-";
    $("mode").textContent = c.mode;
    $("selection").textContent = c.selection || "None";
    $("command-line").textContent = c.command_line || "-";
    $("faders").textContent = c.faders.map((f) => `${f.label} ${Math.round(f.level * 100)}%`).join(", ") || "-";
    if (data.chat === "claude") $("chat-label").textContent = "Message (local claude CLI)";
    drawStage(data.simulated_stage);
  } catch {
    $("cue-text").textContent = "Prototype server is not responding";
  }
  setTimeout(poll, 500);
}
poll();
