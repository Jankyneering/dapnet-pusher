"use strict";

/* dapnet-pusher mini web UI. Talks to the management API on the same origin.
   The API key lives only in sessionStorage (cleared when the tab closes) and
   is sent as the X-API-Key header. All rendering uses textContent — never
   innerHTML with API data. */

const TARGET_FIELDS = {
  ntfy: [
    ["ntfy_url", "ntfy URL", "https://ntfy.sh", false],
    ["ntfy_topic", "Topic (required)", "my-topic", true],
    ["ntfy_token", "Token (optional)", "tk_...", false],
  ],
  gotify: [
    ["gotify_url", "Server URL (required)", "https://gotify.example.com", true],
    ["gotify_token", "App token (required)", "", true],
  ],
  pushover: [
    ["pushover_token", "App API token (required)", "", true],
    ["pushover_user", "User key (required)", "", true],
  ],
  telegram: [
    ["telegram_token", "Bot token (required)", "", true],
    ["telegram_chat_id", "Chat ID (required)", "", true],
  ],
  webhook: [
    ["webhook_url", "URL (required)", "http://192.168.1.50:8080/page", true],
    ["webhook_header_name", "Header name (optional)", "X-Api-Key", false],
    ["webhook_header_value", "Header value (optional)", "", false],
  ],
};

const state = {
  key: sessionStorage.getItem("dp_key") || "",
  mode: null,            // "operator" | "subscriber"
  ownName: null,
  editing: null,         // subscriber name being edited, or null for enroll
  subscribers: [],
};

const $ = (id) => document.getElementById(id);

function show(id, visible) {
  $(id).classList.toggle("hidden", !visible);
}

function setText(id, text) {
  $(id).textContent = text;
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    method: options.method || "GET",
    headers: {
      "X-API-Key": state.key,
      "Content-Type": "application/json",
    },
    body: options.body ? JSON.stringify(options.body) : undefined,
  });
  let data = {};
  try { data = await response.json(); } catch (e) { /* non-JSON */ }
  if (response.status === 401 || response.status === 403) {
    logout();
    throw new Error(data.error || "authentication failed");
  }
  if (!response.ok) {
    throw new Error(data.error || ("HTTP " + response.status));
  }
  return data;
}

function logout() {
  sessionStorage.removeItem("dp_key");
  state.key = "";
  state.mode = null;
  state.ownName = null;
  state.editing = null;
  show("app", false);
  show("login", true);
  show("logout", false);
  setText("status-pill", "signed out");
  $("status-pill").className = "pill";
}

async function login(key, ownName) {
  state.key = key;
  try {
    await api("/subscribers");
    state.mode = "operator";
  } catch (err) {
    if (!ownName) {
      state.key = "";
      show("login-name-wrap", true);
      throw new Error("Key not accepted as operator key. If this is your personal subscriber auth_key, enter your subscriber name below.");
    }
    state.ownName = ownName;
    try {
      await api("/subscribers/" + encodeURIComponent(ownName));
      state.mode = "subscriber";
    } catch (err2) {
      state.key = "";
      state.ownName = null;
      throw new Error("Sign-in failed: " + err2.message);
    }
  }
  sessionStorage.setItem("dp_key", state.key);
  show("login", false);
  show("app", true);
  show("logout", true);
  show("login-name-wrap", false);
  setText("login-error", "");
  show("login-error", false);
  await refresh();
}

async function refresh() {
  try {
    if (state.mode === "operator") {
      const status = await api("/status");
      renderStatus(status);
      const data = await api("/subscribers");
      state.subscribers = data.subscribers;
      setText("subs-note", "Operator view: all subscribers. Static entries are read-only here.");
      show("enroll-card", true);
      setText("form-title", state.editing ? "Edit subscriber " + state.editing : "Enroll a subscriber");
    } else {
      const sub = await api("/subscribers/" + encodeURIComponent(state.ownName));
      state.subscribers = [sub];
      setText("subs-note", "Subscriber view: your own watch list (" + state.ownName + ").");
      show("enroll-card", true);
      setText("form-title", "Edit my watch list");
      startEdit(sub);
    }
    renderSubscribers();
    setText("status-pill", state.mode === "operator" ? "operator" : "subscriber: " + state.ownName);
    $("status-pill").className = "pill online";
  } catch (err) {
    setText("status-pill", "error");
    $("status-pill").className = "pill offline";
    showError("form-error", err.message);
  }
}

function renderStatus(status) {
  const list = $("status-list");
  list.textContent = "";
  const rows = [
    ["Mode", status.mode],
    ["Version", status.version],
    ["Link", status.link],
    ["Subscribers", String(status.subscribers)],
    ["API-enrolled", String(status.api_subscribers)],
    ["Uptime", status.uptime_seconds + " s"],
  ];
  for (const [label, value] of rows) {
    const wrapper = document.createElement("div");
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = value;
    wrapper.appendChild(dt);
    wrapper.appendChild(dd);
    list.appendChild(wrapper);
  }
  const pill = $("status-pill");
  if (status.link === "offline") {
    pill.className = "pill offline";
  }
}

function ricText(rics) {
  return rics === null ? "all" : (rics.length ? rics.join(", ") : "none");
}

function pushSummary(push) {
  if (!push) return "—";
  const target = push.target || "ntfy";
  if (target === "ntfy") return "ntfy: " + (push.ntfy_topic || "?");
  if (target === "webhook") return "webhook: " + (push.webhook_url || "?");
  if (target === "gotify") return "gotify: " + (push.gotify_url || "?");
  if (target === "telegram") return "telegram: " + (push.telegram_chat_id || "?");
  if (target === "pushover") return "pushover";
  return target;
}

function renderSubscribers() {
  const body = $("subs-body");
  body.textContent = "";
  for (const sub of state.subscribers) {
    const tr = document.createElement("tr");
    const cells = [
      sub.name,
      ricText(sub.rics),
      sub.functions === null ? "all" : sub.functions.join(", "),
      pushSummary(sub.push),
      sub.managed,
    ];
    for (const value of cells) {
      const td = document.createElement("td");
      td.textContent = value;
      tr.appendChild(td);
    }
    const actions = document.createElement("td");
    actions.className = "actions-cell";

    const testBtn = document.createElement("button");
    testBtn.type = "button";
    testBtn.className = "secondary";
    testBtn.textContent = "Test";
    testBtn.addEventListener("click", () => testPush(sub.name));
    actions.appendChild(testBtn);

    const editable = state.mode === "operator" ? sub.managed === "api" : sub.name === state.ownName;
    if (editable) {
      const editBtn = document.createElement("button");
      editBtn.type = "button";
      editBtn.className = "secondary";
      editBtn.textContent = "Edit";
      editBtn.addEventListener("click", () => startEdit(sub));
      actions.appendChild(editBtn);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "danger";
      delBtn.textContent = "Delete";
      delBtn.addEventListener("click", () => deleteSubscriber(sub.name));
      actions.appendChild(delBtn);
    }
    tr.appendChild(actions);
    body.appendChild(tr);
  }
}

function buildTargetFields(target, push) {
  const container = $("target-fields");
  container.textContent = "";
  for (const [key, label, placeholder, required] of TARGET_FIELDS[target]) {
    const labelEl = document.createElement("label");
    labelEl.textContent = label;
    const input = document.createElement("input");
    input.type = "text";
    input.id = "f-" + key;
    input.placeholder = placeholder;
    input.required = required;
    input.autocomplete = "off";
    if (push && push[key] !== undefined && push[key] !== null) {
      input.value = push[key];
    }
    labelEl.appendChild(input);
    container.appendChild(labelEl);
  }
}

function readForm() {
  const push = { target: $("f-target").value };
  for (const [key] of TARGET_FIELDS[push.target]) {
    const value = $("f-" + key).value.trim();
    if (value) push[key] = value;
  }
  const body = {
    push: push,
    priority: parseInt($("f-priority").value, 10) || 3,
  };
  const ricsRaw = $("f-rics").value.trim();
  body.rics = ricsRaw === "" ? null : ricsRaw.split(",").map((s) => parseInt(s.trim(), 10));
  const functionsRaw = $("f-functions").value.trim();
  body.functions = functionsRaw === "" ? null : functionsRaw.split(",").map((s) => parseInt(s.trim(), 10));
  return body;
}

function startEdit(sub) {
  state.editing = sub.name;
  setText("form-title", (state.mode === "operator" ? "Edit subscriber " : "Edit my watch list ") + sub.name);
  $("f-name").value = sub.name;
  $("f-name").disabled = true;
  $("f-rics").value = sub.rics === null ? "" : sub.rics.join(", ");
  $("f-functions").value = sub.functions === null ? "" : sub.functions.join(", ");
  $("f-priority").value = sub.priority;
  $("f-target").value = (sub.push && sub.push.target) || "ntfy";
  buildTargetFields($("f-target").value, sub.push || {});
  show("f-cancel", true);
  show("authkey-box", false);
  $("f-submit").textContent = "Save changes";
}

function resetForm() {
  state.editing = null;
  $("sub-form").reset();
  $("f-name").disabled = false;
  $("f-priority").value = 3;
  $("f-target").value = "ntfy";
  buildTargetFields("ntfy", null);
  show("f-cancel", false);
  setText("form-title", state.mode === "operator" ? "Enroll a subscriber" : "Edit my watch list");
  $("f-submit").textContent = "Save subscriber";
  show("form-error", false);
  show("form-ok", false);
}

function showError(id, message) {
  setText(id, message);
  show(id, true);
}

async function submitForm(event) {
  event.preventDefault();
  show("form-error", false);
  show("form-ok", false);
  const body = readForm();
  if (body.rics && body.rics.some((n) => !Number.isInteger(n) || n < 1 || n > 2097151)) {
    showError("form-error", "RICs must be integers between 1 and 2097151");
    return;
  }
  if (body.functions && body.functions.some((n) => !Number.isInteger(n) || n < 0 || n > 3)) {
    showError("form-error", "Function bits must be integers between 0 and 3");
    return;
  }
  try {
    if (state.editing) {
      await api("/subscribers/" + encodeURIComponent(state.editing), { method: "PUT", body: body });
      show("form-ok", true);
      setText("form-ok", "Saved.");
    } else {
      body.name = $("f-name").value.trim();
      const result = await api("/subscribers", { method: "POST", body: body });
      setText("authkey-value", result.auth_key);
      show("authkey-box", true);
      show("form-ok", true);
      setText("form-ok", "Subscriber enrolled.");
    }
    resetForm();
    await refresh();
  } catch (err) {
    showError("form-error", err.message);
  }
}

async function deleteSubscriber(name) {
  if (!window.confirm("Delete subscriber " + name + "?")) return;
  try {
    await api("/subscribers/" + encodeURIComponent(name), { method: "DELETE" });
    if (state.mode === "subscriber" && name === state.ownName) {
      logout();
      return;
    }
    await refresh();
  } catch (err) {
    showError("form-error", err.message);
  }
}

async function testPush(name) {
  try {
    await api("/subscribers/" + encodeURIComponent(name) + "/test", { method: "POST" });
    show("form-ok", true);
    setText("form-ok", "Test notification sent to " + name + ".");
  } catch (err) {
    showError("form-error", err.message);
  }
}

$("login-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  show("login-error", false);
  const key = $("login-key").value.trim();
  const ownName = $("login-name").value.trim();
  try {
    await login(key, ownName || null);
    $("login-key").value = "";
    $("login-name").value = "";
  } catch (err) {
    showError("login-error", err.message);
  }
});

$("logout").addEventListener("click", logout);
$("sub-form").addEventListener("submit", submitForm);
$("f-cancel").addEventListener("click", () => { resetForm(); refresh(); });
$("f-target").addEventListener("change", () => buildTargetFields($("f-target").value, null));
$("authkey-copy").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText($("authkey-value").textContent);
    setText("authkey-copy", "Copied");
  } catch (err) {
    setText("authkey-copy", "Select & copy manually");
  }
});

buildTargetFields("ntfy", null);

if (state.key) {
  login(state.key, null).catch((err) => showError("login-error", err.message));
}
