let authTokenOverride;
let authTokenPersisted = true;

function getAuthToken() {
  if (authTokenOverride !== undefined) return authTokenOverride;
  if (typeof location !== "undefined" && location.hash && location.hash.length > 1) {
    let token = "";
    try { token = decodeURIComponent(location.hash.slice(1)); } catch (_e) {}
    if (token && !token.startsWith("/")) {
      try {
        localStorage.setItem("harness_ui_auth_token", token);
      } catch (_e) {
        authTokenOverride = token;
        authTokenPersisted = false;
      }
      try {
        if (window.history && window.history.replaceState) {
          window.history.replaceState(window.history.state, "",
            window.location.pathname + window.location.search);
        }
      } catch (_e) {}
      return token;
    }
  }
  // The fragment is a one-time launch handoff. Remove it before API requests;
  // the durable credential is read from this browser's local storage.
  try {
    if (typeof history !== "undefined" && history.replaceState) {
      history.replaceState(history.state, "", location.pathname + location.search);
    }
  } catch (_e) {}
  try {
    return localStorage.getItem("harness_ui_auth_token") || null;
  } catch (_e) {
    return null;
  }
}

function setAuthToken(token) {
  const value = token ? String(token).trim() : null;
  let persisted = true;
  try {
    if (value) localStorage.setItem("harness_ui_auth_token", value);
    else localStorage.removeItem("harness_ui_auth_token");
  } catch (_e) {
    persisted = false;
  }
  // Keep the in-memory override only when storage is blocked; a persisted
  // value must stay replaceable by a later launch fragment (recovery flow).
  authTokenOverride = persisted ? undefined : value;
  authTokenPersisted = persisted;
  updateAuthDisplay();
  return persisted;
}

window.HARNESS_GET_TOKEN = getAuthToken;
window.HARNESS_SET_TOKEN = setAuthToken;

// Opening the tokenized gui-open.url from an already-open bare tab changes only
// the fragment. Adopt it like a fresh launch: store it, close the auth gate so
// the pending 401 retry can proceed, and refresh the authenticated panels.
window.addEventListener("hashchange", () => {
  const token = getAuthToken();
  updateAuthDisplay();
  if (!token) return;
  if (isAuthPromptOpen) finishAuthPrompt(token, authPromptGeneration);
  pollRoute();
  pollSpend();
  refreshSessionList();
  loadHistory();
});

let isAuthPromptOpen = false;
let authPromptPromise = null;
let authPromptGeneration = 0;
let authPromptResolve = null;
let displayedPairCode = null;

function setAuthModalMode(mode) {
  const title = document.getElementById("auth-title");
  const desc = document.getElementById("auth-desc");
  const connectHelp = document.getElementById("auth-connect-help");
  const connectPanel = document.getElementById("auth-connect-panel");
  const pairPanel = document.getElementById("auth-pair-panel");
  const pairing = mode === "pair";
  if (title) title.textContent = pairing
    ? "Pair another browser" : "Connect this browser to Harness";
  if (desc) desc.textContent = pairing
    ? "Create a short-lived code for a browser profile you control. The server token stays private."
    : "Use a one-time pairing code from a signed-in Harness window. The server token stays private.";
  if (connectHelp) connectHelp.hidden = pairing;
  if (connectPanel) connectPanel.hidden = pairing;
  if (pairPanel) pairPanel.hidden = !pairing;
}

function setAuthFeedback(message, isError = true) {
  const feedback = document.getElementById("auth-feedback");
  if (!feedback) return;
  feedback.textContent = message || "";
  feedback.hidden = !message;
  feedback.style.color = isError ? "var(--bad)" : "var(--accent)";
}

function finishAuthPrompt(value, generation = authPromptGeneration) {
  if (generation !== authPromptGeneration) return;
  const modal = document.getElementById("auth-modal");
  if (modal) modal.hidden = true;
  isAuthPromptOpen = false;
  authPromptPromise = null;
  const resolve = authPromptResolve;
  authPromptResolve = null;
  if (resolve) resolve(value);
}

function promptForAuthToken(errMsg) {
  if (isAuthPromptOpen && authPromptPromise) return authPromptPromise;
  isAuthPromptOpen = true;
  const generation = ++authPromptGeneration;
  authPromptPromise = new Promise((resolve) => {
    authPromptResolve = resolve;
    const modal = document.getElementById("auth-modal");
    const input = document.getElementById("auth-pair-input");
    const connectBtn = document.getElementById("btn-connect-pair");
    const cancelBtn = document.getElementById("btn-cancel-token");
    if (!modal) {
      finishAuthPrompt(null, generation);
      return;
    }
    setAuthModalMode("connect");
    setAuthFeedback(errMsg || "");
    if (input) {
      input.value = "";
      input.onkeydown = (event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          if (connectBtn) connectBtn.click();
        } else if (event.key === "Escape") {
          event.preventDefault();
          if (cancelBtn) cancelBtn.click();
        }
      };
    }
    modal.hidden = false;
    if (input) input.focus();
    if (connectBtn) {
      connectBtn.disabled = false;
      connectBtn.onclick = async () => {
        const code = input ? input.value.trim().replace(/[\s-]/g, "").toUpperCase() : "";
        if (!/^[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{10}$/.test(code)) {
          setAuthFeedback("Enter the 10-character pairing code shown in Harness.");
          if (input) input.focus();
          return;
        }
        connectBtn.disabled = true;
        setAuthFeedback("Connecting this browser?", false);
        try {
          const response = await fetch("/api/auth/pair/redeem", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ code }),
            cache: "no-store",
          });
          const result = await response.json().catch(() => ({}));
          if (generation !== authPromptGeneration || !isAuthPromptOpen) return;
          if (!response.ok || !result.token) {
            setAuthFeedback(response.status === 401
              ? "That code expired, was used already, or was typed incorrectly. Create a new code in the signed-in window."
              : (result.error || "Harness could not pair this browser (HTTP " + response.status + ")."));
            return;
          }
          const token = result.token;
          const persisted = setAuthToken(token);
          if (input) input.value = "";
          finishAuthPrompt(token, generation);
          pollRoute();
          pollSpend();
          refreshSessionList();
          if (!persisted) updateAuthDisplay();
        } catch (_e) {
          if (generation === authPromptGeneration && isAuthPromptOpen) {
            setAuthFeedback("Could not reach Harness. Confirm the server is running and try again.");
          }
        } finally {
          if (generation === authPromptGeneration && isAuthPromptOpen) {
            connectBtn.disabled = false;
          }
        }
      };
    }
    if (cancelBtn) {
      cancelBtn.onclick = () => finishAuthPrompt(null, generation);
    }
  });
  return authPromptPromise;
}

window.HARNESS_PROMPT_AUTH = promptForAuthToken;

function promptForPairingCode() {
  const modal = document.getElementById("auth-modal");
  if (!modal) return;
  authPromptGeneration += 1;
  isAuthPromptOpen = true;
  authPromptPromise = null;
  authPromptResolve = null;
  displayedPairCode = null;
  setAuthModalMode("pair");
  setAuthFeedback("");
  const output = document.getElementById("auth-pair-code");
  const copyBtn = document.getElementById("btn-copy-pair");
  const createBtn = document.getElementById("btn-create-pair");
  const cancelBtn = document.getElementById("btn-cancel-token");
  if (output) output.textContent = "";
  if (copyBtn) copyBtn.hidden = true;
  if (createBtn) {
    createBtn.disabled = false;
    createBtn.onclick = async () => {
      createBtn.disabled = true;
      setAuthFeedback("Creating a one-time code?", false);
      try {
        const response = await fetch("/api/auth/pair/create", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-Harness-Auth": getAuthToken() || "",
          },
          body: "{}",
          cache: "no-store",
        });
        const result = await response.json().catch(() => ({}));
        if (!response.ok || !result.code) {
          if (response.status === 401) {
            setAuthToken(null);
            setAuthModalMode("connect");
            setAuthFeedback("This browser needs to pair again. Use a code from another signed-in Harness window.");
          } else {
            setAuthFeedback(result.error || "Could not create a code (HTTP " + response.status + ").");
          }
          return;
        }
        displayedPairCode = result.code;
        if (output) output.textContent =
          result.code.slice(0, 5) + "-" + result.code.slice(5);
        if (copyBtn) copyBtn.hidden = false;
        setAuthFeedback("Code ready. Enter it in the other browser within five minutes.", false);
      } catch (_e) {
        setAuthFeedback("Could not reach Harness. Confirm the server is running and try again.");
      } finally {
        createBtn.disabled = false;
      }
    };
  }
  if (copyBtn) {
    copyBtn.onclick = async () => {
      if (!displayedPairCode) return;
      try {
        await navigator.clipboard.writeText(
          displayedPairCode.slice(0, 5) + "-" + displayedPairCode.slice(5));
        setAuthFeedback("Pairing code copied.", false);
      } catch (_e) {
        setAuthFeedback("Select and copy the code shown above.");
      }
    };
  }
  if (cancelBtn) {
    cancelBtn.onclick = () => {
      modal.hidden = true;
      isAuthPromptOpen = false;
      authPromptPromise = null;
      authPromptResolve = null;
    };
  }
  modal.hidden = false;
}

function updateAuthDisplay() {
  const btn = document.getElementById("btn-auth-toggle");
  const text = document.getElementById("auth-text");
  const icon = document.getElementById("auth-icon");
  const token = getAuthToken();
  if (btn && text) {
    if (token) {
      text.textContent = authTokenPersisted ? "Connected" : "Tab only";
      if (icon) icon.textContent = "\u{1F512}";
      btn.title = authTokenPersisted
        ? "Create a one-time code to connect another browser."
        : "Connected for this tab only. Browser storage is blocked; pairing is needed again after closing it.";
    } else {
      text.textContent = "Connect";
      if (icon) icon.textContent = "\u{1F513}";
      btn.title = "Connect this browser with a one-time pairing code.";
    }
  }
}

// API Fetch Helper
function networkError(netErr) {
  const origin = (typeof location !== "undefined" && location.origin && location.origin !== "null")
    ? location.origin : "the local Harness server";
  const err = new Error(
    `Cannot reach the Harness server at ${origin}. Start or restart \`harness serve\`, reload this page, then retry (${netErr.message}).`
  );
  err.networkError = true;
  return err;
}

async function api(path, opts = {}) {
  const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
  const token = getAuthToken();
  if (token) headers["X-Harness-Auth"] = token;
  let res;
  try {
    res = await fetch(path, Object.assign({}, opts, { headers }));
  } catch (netErr) {
    throw networkError(netErr);
  }
  let body = null;
  try { body = await res.json(); } catch (_e) {}
  if (res.status === 401) {
    if (token) setAuthToken(null);
    const errReason = (body && body.error) ? body.error : "This browser is not connected to Harness.";
    const entered = await promptForAuthToken(errReason);
    if (entered) {
      headers["X-Harness-Auth"] = entered;
      try {
        res = await fetch(path, Object.assign({}, opts, { headers }));
      } catch (netErr) {
        throw networkError(netErr);
      }
      try { body = await res.json(); } catch (_e) {}
    }
  }
  if (!res.ok) {
    const msg = (body && body.error) ? body.error : `${res.status} ${res.statusText}`;
    throw new Error(msg);
  }
  return body;
}

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
const fmtCost = (v) => (typeof v === "number") ? `$${v.toFixed(4)}` : "$0.0000";

// Browser storage can be denied (blocked site data/cookies) or full. Raw
// localStorage/sessionStorage access then throws and stops this script before
// the page can boot or pair. These wrappers keep a tab-local memory map
// authoritative: a value written or removed in this tab is always read back
// from memory, even when the browser write fails (quota or denial).
function uiStorage(kind) {
  const memory = new Map();
  let store = null;
  try {
    store = kind === "session" ? window.sessionStorage : window.localStorage;
  } catch (_e) {
    store = null;
  }
  const browserGet = (key) => {
    try { return store ? store.getItem(key) : null; } catch (_e) { return null; }
  };
  return {
    getItem(key) {
      if (memory.has(key)) return memory.get(key);
      return browserGet(key);
    },
    setItem(key, value) {
      const text = String(value);
      memory.set(key, text);
      try { if (store) store.setItem(key, text); } catch (_e) {}
    },
    removeItem(key) {
      memory.set(key, null);
      try { if (store) store.removeItem(key); } catch (_e) {}
    },
  };
}
const localUiStorage = uiStorage("local");
const sessionUiStorage = uiStorage("session");

// Client State
let sessionId = localUiStorage.getItem("harness_session_id") || "sess_" + Math.random().toString(36).slice(2, 10);
localUiStorage.setItem("harness_session_id", sessionId);

// A fresh page starts review-first. Auto Apply is a deliberate page-local choice.
localUiStorage.removeItem("harness_auto_apply");
let autoApply = false;
// Mirror of the server-side ``allow_escalation`` setting (single source of
// truth: /api/settings). The old localStorage flag is gone -- it desynced
// from the server and clicking the route badge changed nothing real.
let paidEnabled = null;
let webEnabled = localUiStorage.getItem("harness_web_enabled") === "true";
// Retire the old profile-global workspace: blank now means chat-only.
localUiStorage.removeItem("harness_workdir");
const workspaceKey = (id) => `harness_workspace:${id}`;
let workDir = sessionUiStorage.getItem(workspaceKey(sessionId)) || "";
window.getHarnessWorkspace = () => workDir.trim();
let currentRunId = null;
let activeAgentMessage = null;
let pollTimer = null;
let runGeneration = 0;
let eventSeq = 0;
let routeRequestSeq = 0;

// Initialize
window.addEventListener("DOMContentLoaded", () => {
  setupDriverNl();
  setupInputHandlers();
  setupHeaderControls();
  setupSidebar();
  setupStarterChips();
  loadHistory();
  pollSpend();
  pollRoute();
  fetchIdentity();
  setInterval(pollSpend, 8000);
  setInterval(pollRoute, 15000);
});

// Setup Sidebar (session list, workdir)
function setupSidebar() {
  const workdirInput = $("#workdir-input");
  if (workdirInput) {
    workdirInput.value = workDir;
    workdirInput.addEventListener("change", () => {
      workDir = workdirInput.value.trim();
      if (workDir) sessionUiStorage.setItem(workspaceKey(sessionId), workDir);
      else sessionUiStorage.removeItem(workspaceKey(sessionId));
    });
  }
  refreshSessionList();
}

// Session list: fetch + render
async function refreshSessionList() {
  const list = $("#session-list");
  if (!list) return;
  try {
    const data = await api("/api/chat/sessions");
    const sessions = data.sessions || [];
    list.innerHTML = "";
    if (!sessions.length) {
      list.innerHTML = `<div class="session-empty">No conversations yet</div>`;
      return;
    }
    for (const s of sessions) {
      const item = document.createElement("div");
      item.className = "session-item" + (s.id === sessionId ? " active" : "");
      const when = new Date(s.updated_at * 1000).toLocaleString();
      item.innerHTML = `
        <span class="session-preview" title="${esc(s.preview)} · ${esc(when)}">${esc(s.preview)}</span>
        <button type="button" class="session-delete" title="Delete conversation">✕</button>
      `;
      item.querySelector(".session-delete").addEventListener("click", (e) => {
        e.stopPropagation();
        deleteSession(s.id);
      });
      item.addEventListener("click", () => switchSession(s.id));
      list.appendChild(item);
    }
  } catch (_e) {
    list.innerHTML = `<div class="session-empty">Session list unavailable</div>`;
  }
}

async function switchSession(id) {
  if (id === sessionId) return;
  sessionId = id;
  localUiStorage.setItem("harness_session_id", sessionId);
  workDir = sessionUiStorage.getItem(workspaceKey(sessionId)) || "";
  const workdirInput = $("#workdir-input");
  if (workdirInput) workdirInput.value = workDir;
  autoApply = false;
  updateModeDisplay();
  $("#chat-feed").innerHTML = "";
  $("#welcome-hero").hidden = false;
  await loadHistory();
  refreshSessionList();
}

async function deleteSession(id) {
  if (!confirm("Delete this conversation?")) return;
  try {
    await api("/api/chat/session/delete", { method: "POST", body: JSON.stringify({ session_id: id }) });
    if (id === sessionId) {
      sessionId = "sess_" + Math.random().toString(36).slice(2, 10);
      localUiStorage.setItem("harness_session_id", sessionId);
      workDir = "";
      autoApply = false;
      const workdirInput = $("#workdir-input");
      if (workdirInput) workdirInput.value = "";
      updateModeDisplay();
      $("#chat-feed").innerHTML = "";
      $("#welcome-hero").hidden = false;
    }
    refreshSessionList();
  } catch (_e) {}
}

// Setup Starter Chips
function setupStarterChips() {
  $$(".starter-chip").forEach(chip => {
    chip.addEventListener("click", () => {
      const prompt = chip.dataset.prompt;
      if (prompt) {
        $("#prompt-input").value = prompt;
        submitPrompt(prompt);
      }
    });
  });
}

// Setup Header Controls
function setupHeaderControls() {
  const modeBtn = $("#btn-mode-toggle");
  updateModeDisplay();

  modeBtn.addEventListener("click", () => {
    autoApply = !autoApply;
    updateModeDisplay();
  });

  const routeBtn = $("#route-badge");
  if (routeBtn) {
    updateRouteDisplay();
    // Persisted toggle (POST /api/settings -> config.json). Plain click
    // switches the primary route posture (free <-> paid); Shift+click arms
    // or disarms automatic paid escalation. The server's response is the
    // new truth -- the UI re-renders from what was actually persisted.
    routeBtn.addEventListener("click", async (ev) => {
      if (!backendSettings || routeBtn.disabled) return;
      const s = backendSettings;
      const body = ev.shiftKey
        ? { allow_escalation: !s.allow_escalation }
        : { use_free: s.use_free === false };
      routeBtn.disabled = true;
      try {
        const data = await api("/api/settings", {
          method: "POST",
          body: JSON.stringify(body),
        });
        backendSettings = data.settings || backendSettings;
        if (backendSettings && typeof backendSettings.allow_escalation === "boolean") {
          paidEnabled = backendSettings.allow_escalation;
        }
      } catch (e) {
        routeBtn.title = "Toggle failed: " + e.message;
      } finally {
        routeBtn.disabled = false;
      }
      updateRouteDisplay();
    });
  }

  // Price-cap popover: click the spend meter to adjust the run ceiling
  // (slider for quick range, text input for exact values; server validates
  // against the hard ceiling and refuses out-of-range values).
  const meter = $("#spend-meter");
  const capPop = $("#cap-popover");
  if (meter && capPop) {
    meter.classList.add("clickable");
    meter.addEventListener("click", (ev) => {
      ev.stopPropagation();
      if (capPop.hidden) openCapPopover();
      else closeCapPopover();
    });
    $("#cap-slider").addEventListener("input", () => {
      const v = Number($("#cap-slider").value);
      $("#cap-text").value = v.toFixed(2);
      $("#cap-slider-val").textContent = fmtCost(v);
    });
    $("#cap-text").addEventListener("input", () => {
      const v = Number($("#cap-text").value);
      if (Number.isFinite(v) && v >= CAP_SLIDER_MIN && v <= CAP_SLIDER_MAX) {
        $("#cap-slider").value = String(v);
        $("#cap-slider-val").textContent = fmtCost(v);
      }
    });
    $("#cap-text").addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") $("#cap-save").click();
    });
    $("#cap-save").addEventListener("click", () => saveCap($("#cap-text").value));
    document.addEventListener("click", (ev) => {
      if (!capPop.hidden && !capPop.contains(ev.target)) closeCapPopover();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && !capPop.hidden) closeCapPopover();
    });
  }


  $("#btn-new-chat").addEventListener("click", () => {
    sessionId = "sess_" + Math.random().toString(36).slice(2, 10);
    localUiStorage.setItem("harness_session_id", sessionId);
    workDir = "";
    autoApply = false;
    const workdirInput = $("#workdir-input");
    if (workdirInput) workdirInput.value = "";
    updateModeDisplay();
    $("#chat-feed").innerHTML = "";
    $("#welcome-hero").hidden = false;
    $("#prompt-input").value = "";
    $("#prompt-input").focus();
    refreshSessionList();
  });

  const webBtn = $("#btn-web-toggle");
  if (webBtn) {
    updateWebDisplay();
    webBtn.addEventListener("click", (ev) => {
      if (ev.shiftKey) {
        ev.stopPropagation();
        const pop = $("#web-popover");
        if (pop && pop.hidden) openWebPopover();
        else closeWebPopover();
        return;
      }
      webEnabled = !webEnabled;
      localUiStorage.setItem("harness_web_enabled", webEnabled ? "true" : "false");
      updateWebDisplay();
    });
    const webPop = $("#web-popover");
    if (webPop) {
      $("#web-allowlist-save").addEventListener("click", saveWebAllowlist);
      $("#web-allowlist-hosts").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") $("#web-allowlist-save").click();
      });
      document.addEventListener("click", (ev) => {
        if (!webPop.hidden && !webPop.contains(ev.target)
            && !webBtn.contains(ev.target)) closeWebPopover();
      });
      document.addEventListener("keydown", (ev) => {
        if (ev.key === "Escape" && !webPop.hidden) closeWebPopover();
      });
    }
  }

  const authBtn = $("#btn-auth-toggle");
  if (authBtn) {
    updateAuthDisplay();
    authBtn.addEventListener("click", () => {
      if (getAuthToken()) promptForPairingCode();
      else promptForAuthToken("Connect this browser with a one-time pairing code.");
    });
  }

  setupServiceControls();
}

// Service controls (#1192): the web GUI must offer the same start/stop/restart
// and status surface as the Windows status tray. All routes require auth.
function setupServiceControls() {
  const btn = $("#btn-service-toggle");
  const pop = $("#service-popover");
  if (!btn || !pop) return;
  let busy = false;
  let latest = null;
  let pollTimer = null;
  // Base URL of the supervisor's always-on control endpoint when the status
  // payload names one (#1192). It survives a stopped managed server, so the
  // web GUI can still show status and Start after Stop. Remember it across
  // page reloads and closed popovers: a page loaded before a tray Stop must
  // still reach the control daemon while the managed server is down.
  const SUPERVISOR_BASE_KEY = "harness_service_control_url";
  let supervisorBase = "";
  try {
    const savedBase = localStorage.getItem(SUPERVISOR_BASE_KEY) || "";
    if (/^http:\/\/(127\.0\.0\.1|localhost|\[::1\]):\d+$/.test(savedBase)) {
      supervisorBase = savedBase;
    }
  } catch (_e) {}

  function rememberSupervisorBase(url) {
    supervisorBase = url ? String(url).replace(/\/+$/, "") : "";
    try {
      if (supervisorBase) localStorage.setItem(SUPERVISOR_BASE_KEY, supervisorBase);
      else localStorage.removeItem(SUPERVISOR_BASE_KEY);
    } catch (_e) {}
  }

  async function controlFetch(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    const token = getAuthToken();
    if (token) headers["X-Harness-Auth"] = token;
    const res = await fetch(supervisorBase + path, Object.assign({}, opts, { headers }));
    let body = null;
    try { body = await res.json(); } catch (_e) {}
    if (!res.ok) {
      const err = new Error((body && body.error) || `${res.status} ${res.statusText}`);
      err.status = res.status;
      throw err;
    }
    return body;
  }

  function adoptStatus(data) {
    if (!data || typeof data !== "object") return;
    latest = data;
    if (data.control_url) rememberSupervisorBase(data.control_url);
    render();
  }

  const onOff = (ok) => (ok ? "on" : "off");
  const row = (id, text) => {
    const el = $(id);
    if (el) el.textContent = text;
  };
  const message = (text, isError = true) => {
    const el = $("#service-error");
    if (!el) return;
    el.textContent = text || "";
    el.hidden = !text;
    el.style.color = isError ? "var(--red)" : "var(--green)";
  };

  function render() {
    const s = latest;
    const startBtn = $("#service-start");
    const stopBtn = $("#service-stop");
    const restartBtn = $("#service-restart");
    const openBtn = $("#service-open");
    const exitBtn = $("#service-exit");
    const text = $("#service-text");
    if (!s) {
      if (text) text.textContent = "Service";
      return;
    }
    const stateText = s.running ? "running" : "stopped";
    if (text) text.textContent = `Service: ${stateText}`;
    btn.title = `Harness service ${stateText} at ${s.address || "127.0.0.1"}: start, stop, restart, open and exit`;
    row("#service-state", stateText);
    row("#service-address", s.address || "");
    row("#service-gui", onOff(!!s.gui));
    row("#service-mcp", `${onOff(!!s.mcp)} - ${Number(s.tools || 0)} tools`);
    row("#service-cli", onOff(!!s.cli));
    row("#service-supervisor", onOff(!!s.supervisor));
    row("#service-commit", s.commit || "-");
    if (startBtn) startBtn.disabled = busy || !!s.running;
    if (stopBtn) stopBtn.disabled = busy || !s.running;
    if (restartBtn) restartBtn.disabled = busy || !s.running;
    // Same enable rule as the tray menu: Open and Exit stay available while
    // the service runs or is stopped; they are disabled only while busy.
    if (openBtn) openBtn.disabled = busy;
    if (exitBtn) exitBtn.disabled = busy;
  }

  async function refresh() {
    if (supervisorBase) {
      try {
        adoptStatus(await controlFetch("/api/service/status"));
        return;
      } catch (_e) {
        // The supervisor endpoint is gone; fall through to this server's route.
        rememberSupervisorBase("");
      }
    }
    try {
      adoptStatus(await api("/api/service/status"));
    } catch (_e) {
      // Disconnected while the service stops or restarts; keep the last rows
      // and retry on the next poll.
    }
  }

  async function act(action) {
    if (busy) return;
    const routes = {
      start: "/api/service/start",
      stop: "/api/service/stop",
      restart: "/api/service/restart",
      open: "/api/service/open",
      exit: "/api/service/exit",
    };
    const url = routes[action];
    if (!url) return;
    busy = true;
    render();
    message("");
    try {
      let result = null;
      if (supervisorBase) {
        try {
          result = await controlFetch(url, { method: "POST", body: "{}" });
        } catch (err) {
          if (err && err.status === 401) {
            setAuthToken(null);
            if (await promptForAuthToken(err.message)) {
              result = await controlFetch(url, { method: "POST", body: "{}" });
            } else {
              throw err;
            }
          } else {
            rememberSupervisorBase("");
            result = await api(url, { method: "POST", body: "{}" });
          }
        }
      } else {
        result = await api(url, { method: "POST", body: "{}" });
      }
      if (result && result.status) adoptStatus(result.status);
      if (action === "open") {
        message("Open Harness GUI requested.", false);
      } else if (action === "exit") {
        message("Harness is exiting. This page will disconnect.", false);
      } else if (action === "stop") {
        message(supervisorBase
          ? "Harness is stopping. This control stays connected through the supervisor: press Start Harness when you are ready."
          : "Harness is stopping. Reload this page after Harness starts again.", false);
      } else if (action === "restart") {
        message("Harness is restarting. This page reconnects when the server is back.", false);
      } else {
        message(result && result.already_running
          ? "Harness is already running."
          : "Harness start requested.", false);
      }
      if (action !== "stop" && action !== "exit") refresh();
    } catch (err) {
      message((err && err.message) || `Could not ${action} Harness.`);
    } finally {
      busy = false;
      render();
    }
  }

  function stopPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  btn.addEventListener("click", (ev) => {
    ev.stopPropagation();
    pop.hidden = !pop.hidden;
    if (!pop.hidden) {
      refresh();
      stopPolling();
      pollTimer = setInterval(refresh, 5000);
    } else {
      stopPolling();
    }
  });
  document.addEventListener("click", (ev) => {
    if (!pop.hidden && !pop.contains(ev.target) && !btn.contains(ev.target)) {
      pop.hidden = true;
      stopPolling();
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape" && !pop.hidden) {
      pop.hidden = true;
      stopPolling();
    }
  });
  const startBtn = $("#service-start");
  const stopBtn = $("#service-stop");
  const restartBtn = $("#service-restart");
  const openBtn = $("#service-open");
  const exitBtn = $("#service-exit");
  if (startBtn) startBtn.addEventListener("click", () => act("start"));
  if (stopBtn) stopBtn.addEventListener("click", () => act("stop"));
  if (restartBtn) restartBtn.addEventListener("click", () => act("restart"));
  if (openBtn) openBtn.addEventListener("click", () => act("open"));
  if (exitBtn) exitBtn.addEventListener("click", () => act("exit"));
}

let backendSettings = null;

function updateRouteDisplay() {
  const badge = $("#route-badge");
  const text = $("#route-text");
  const icon = $("#route-icon");
  if (!badge || !text) return;

  const s = backendSettings || {};
  const hasPaidKey = s.paid_key_present;

  if (!backendSettings || typeof paidEnabled !== "boolean") {
    badge.classList.add("disarmed");
    text.textContent = "Route: loading...";
    badge.title = "Routing posture is loading from the server.";
    return;
  }

  if (s.use_free === false) {
    badge.classList.remove("disarmed");
    if (icon) icon.textContent = "💳";
    text.textContent = "Primary: paid";
    badge.title = "Paid primary route. Click to switch to free primary; Shift+click to arm/disarm paid escalation.";
    if (s.allow_escalation === false) badge.classList.add("disarmed");
    return;
  }

  if (hasPaidKey === false) {
    badge.classList.add("disarmed");
    if (icon) icon.textContent = "💳";
    text.textContent = "Primary: free · escalation unavailable";
    badge.title = "No paid API key configured; free tier only.";
    return;
  }

  if (paidEnabled) {
    badge.classList.remove("disarmed");
    if (icon) icon.textContent = "💳";
    text.textContent = "Primary: free · paid escalation armed";
    badge.title = "Paid escalation ARMED: automatic fallback to cheapest capable paid model on limits (Shift+click to disarm)";
  } else {
    badge.classList.add("disarmed");
    if (icon) icon.textContent = "💳";
    text.textContent = "Primary: free · escalation disarmed";
    badge.title = "Paid escalation DISARMED: free tier only; ask before entering paid rungs (Shift+click to arm)";
  }
}


function updateWebDisplay() {
  const btn = $("#btn-web-toggle");
  if (!btn) return;
  const icon = $("#web-icon");
  const text = $("#web-text");
  if (webEnabled) {
    btn.classList.remove("web-off");
    icon.textContent = "🌐";
    text.textContent = "Web on";
    btn.title = "Web tools ON: chat may search and fetch allowlisted pages for this run";
  } else {
    btn.classList.add("web-off");
    icon.textContent = "🌐";
    text.textContent = "Web off";
    btn.title = "Web tools OFF: the agent has no internet access and will say so";
  }
}

function updateModeDisplay() {
  const modeBtn = $("#btn-mode-toggle");
  const icon = $("#mode-icon");
  const text = $("#mode-text");
  if (autoApply) {
    modeBtn.classList.remove("review-mode");
    icon.textContent = "⚡";
    text.textContent = "Auto";
    modeBtn.title = "Autonomous mode: changes verified and applied automatically";
  } else {
    modeBtn.classList.add("review-mode");
    icon.textContent = "🛡️";
    text.textContent = "Review";
    modeBtn.title = "Review-first mode: inspect diff before applying";
  }
}

// Setup Input & Textarea Auto-growth
function setupInputHandlers() {
  const ta = $("#prompt-input");
  const form = $("#chat-form");
  const stopBtn = $("#btn-stop");

  ta.addEventListener("input", () => {
    ta.style.height = "auto";
    ta.style.height = Math.min(ta.scrollHeight, 180) + "px";
  });

  ta.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      if (ta.value.trim()) {
        form.dispatchEvent(new Event("submit"));
      }
    }
  });

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const val = ta.value.trim();
    if (!val || currentRunId) return;
    submitPrompt(val);
  });

  stopBtn.addEventListener("click", async () => {
    const agentMsg = activeAgentMessage;
    if (!agentMsg) return;
    agentMsg.stopRequested = true;
    stopBtn.disabled = true;
    stopBtn.title = "Stop requested; waiting for the active request to close...";
    agentMsg.stepperTitleText.textContent = "Stop requested; closing the active request...";
    // /api/chat creates the run before returning its ID. Preserve this stop
    // intent and send it as soon as that response arrives.
    if (currentRunId) await requestRunCancellation(currentRunId, agentMsg);
  });
}

async function requestRunCancellation(runId, agentMsg) {
  try {
    const result = await api(`/api/runs/${runId}/cancel`, { method: "POST" });
    if (currentRunId !== runId || activeAgentMessage !== agentMsg) return false;
    if (!result.cancel_requested) throw new Error("server did not accept the stop request");
    agentMsg.activeRequests = {};
    agentMsg.activeRequestAt = null;
    return true;
  } catch (_e) {
    if (currentRunId !== runId || activeAgentMessage !== agentMsg) return false;
    const stopBtn = $("#btn-stop");
    stopBtn.disabled = false;
    stopBtn.title = "Stop execution";
    agentMsg.stopRequested = false;
    agentMsg.stepperTitleText.textContent = "Stop request failed; try again.";
    return false;
  }
}

// Submit Prompt
async function submitPrompt(prompt) {
  const generation = ++runGeneration;
  if (pollTimer !== null) clearTimeout(pollTimer);
  pollTimer = null;
  $("#welcome-hero").hidden = true;
  const ta = $("#prompt-input");
  ta.value = "";
  ta.style.height = "auto";

  // Append User Bubble
  appendUserMessage(prompt);

  // Append Agent Card with Live Progress Stepper
  const agentMsg = createAgentMessageCard();
  activeAgentMessage = agentMsg;
  $("#chat-feed").appendChild(agentMsg.card);
  scrollToBottom();

  setInFlight(true);

  try {
    const payload = {
      prompt: prompt,
      session_id: sessionId,
      auto_apply: autoApply,
      web: webEnabled,
    };
    if (typeof paidEnabled === "boolean") payload.allow_paid = paidEnabled;
    if (workDir) payload.root_dir = workDir;

    const run = await api("/api/chat", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (generation !== runGeneration || activeAgentMessage !== agentMsg) return;
    currentRunId = run.id;
    eventSeq = 0;
    if (agentMsg.stopRequested) await requestRunCancellation(run.id, agentMsg);
    if (generation !== runGeneration || currentRunId !== run.id
        || activeAgentMessage !== agentMsg) return;
    pollExecution(run.id, agentMsg, generation);
      } catch (err) {
        if (generation !== runGeneration || activeAgentMessage !== agentMsg) return;
        agentMsg.stepper.hidden = true;
        if (err && err.networkError) {
          // The POST never reached the server. Put the draft back so a long
          // prompt is not lost when the local UI server has stopped.
          ta.value = prompt;
          ta.dispatchEvent(new Event("input"));
          ta.focus();
          agentMsg.body.innerHTML = `<p style="color:var(--red);">${esc(err.message)}</p>`
            + `<p>Your prompt was restored to the box. Send it again once the server is back.</p>`;
        } else {
          agentMsg.body.innerHTML = `<p style="color:var(--red);">Error starting task: ${esc(err.message)}</p>`;
        }
        activeAgentMessage = null;
        setInFlight(false);
      }
    }

// A lossy live stream is not a failed run, but cannot be presented as a
// complete progress transcript. Keep this notice independent of step titles
// and the final result body so subsequent events cannot erase it.
function showRunEventLoss(agentMsg, detail) {
  const notice = agentMsg.eventLossNotice;
  if (notice) {
    notice.hidden = false;
    agentMsg.eventLossReasons = agentMsg.eventLossReasons || [];
    if (!agentMsg.eventLossReasons.includes(detail) && agentMsg.eventLossReasons.length < 4) {
      agentMsg.eventLossReasons.push(detail);
    }
    notice.textContent = "Live progress incomplete: " + agentMsg.eventLossReasons.join(" ")
      + " Final result remains separately available.";
  }
}

// Poll Execution & Events
function pollExecution(runId, agentMsg, generation = runGeneration) {
  const pollInterval = 350;
  let stopped = false;

  function ownsRun() {
    return !stopped && generation === runGeneration
      && currentRunId === runId && activeAgentMessage === agentMsg;
  }

  async function tick() {
    if (!ownsRun()) return;
    pollTimer = null;
    try {
      // 1. Fetch recent events
      const evData = await api(`/api/runs/${runId}/events?after=${eventSeq}`);
      if (!ownsRun()) return;
      if (evData.gap || evData.recovered) {
        showRunEventLoss(agentMsg, evData.recovered
          ? "the old process's progress history is unavailable."
          : evData.gap.definite === false
            ? "older task history may have expired from the event buffer."
            : "older events were evicted from the event buffer.");
        // A lost completion may leave a stale provider progress indicator.
        // Rebuild it only from the retained, complete events below.
        agentMsg.activeRequests = {};
        agentMsg.activeRequestAt = null;
      }
      if (evData.events && evData.events.length) {
        for (const ev of evData.events) {
          eventSeq = Math.max(eventSeq, ev.seq);
          if (ev.event_payload_truncated) {
            showRunEventLoss(agentMsg, "an oversized or invalid event payload was clipped.");
            continue;
          }
          handleLiveEvent(ev, agentMsg);
        }
      }
      // Gap-only and filtered-empty pages must advance the cursor too.
      if (Number.isSafeInteger(evData.last_seq)) eventSeq = Math.max(eventSeq, evData.last_seq);
      if (agentMsg.stopRequested) {
        agentMsg.stepperTitleText.textContent = "Stop requested; closing the active request...";
      } else if (Object.keys(agentMsg.activeRequests || {}).length) {
        updateActiveProviderProgress(agentMsg);
      }

      // 2. Check run status
      const resData = await api(`/api/runs/${runId}/result`);
      if (!ownsRun()) return;
      // The terminal result may arrive while a bounded event page still has
      // retained telemetry. Drain the finite remaining tail before ending
      // the poll, otherwise pagination would silently hide available events.
      if (resData.status !== "running" && !evData.has_more) {
        stopped = true;
        if (pollTimer !== null) clearTimeout(pollTimer);
        pollTimer = null;
        currentRunId = null;
        agentMsg.stopRequested = false;
        agentMsg.activeRequests = {};
        agentMsg.activeRequestAt = null;
        activeAgentMessage = null;
        setInFlight(false);
        renderFinalResult(resData, agentMsg);
        pollSpend();
        // The session file is persisted at turn end; refresh so the new
        // conversation appears in the sidebar with its preview.
        refreshSessionList();
        return;
      }
    } catch (_e) {}

    // Schedule only after the current poll has completely finished. This
    // prevents overlapping requests and makes late responses harmless once
    // another run owns the UI.
    if (ownsRun()) {
      pollTimer = setTimeout(tick, pollInterval);
    }
  }

  tick();
}

// Live Progress Stepper Updates
const PHASE_OK_STATUSES = new Set(["ok", "applied", "verified", "completed", "merged"]);

function phaseKey(agentMsg, nodeId) {
  return `r${agentMsg.orchRound || 1}:${nodeId || "?"}`;
}

function ensurePhase(agentMsg, nodeId, target, instruction) {
  const key = phaseKey(agentMsg, nodeId);
  if (agentMsg.phaseItems[key]) return agentMsg.phaseItems[key];
  if (!agentMsg.phaseList) {
    agentMsg.phaseList = document.createElement("div");
    agentMsg.phaseList.className = "phase-list";
    agentMsg.stepperBody.appendChild(agentMsg.phaseList);
  }
  const row = document.createElement("div");
  row.className = "step-item";
  const excerpt = String(instruction || target || "").slice(0, 70);
  row.innerHTML = `<span class="step-icon">·</span> <span>${esc(String(nodeId || "?"))}`
    + `${target ? ` → ${esc(String(target))}` : ""}${excerpt ? `: ${esc(excerpt)}` : ""}</span>`;
  const glyph = row.querySelector(".step-icon");
  agentMsg.phaseList.appendChild(row);
  const phase = { row, glyph };
  agentMsg.phaseItems[key] = phase;
  scrollToBottom();
  return phase;
}

function setPhase(agentMsg, nodeId, glyph, done) {
  const phase = agentMsg.phaseItems[phaseKey(agentMsg, nodeId)];
  if (!phase) return;
  phase.glyph.textContent = glyph;
  phase.row.className = `step-item${done ? " done" : ""}`;
}

// One outcome vocabulary for final results and terminal live events, so a
// deferred, refused or cancelled result never renders as a green success.
function outcomeForStatus(rawStatus) {
  const status = String(rawStatus || "");
  const success = ["ok", "completed", "complete", "done", "success"].includes(status);
  const stopped = ["error", "failed", "cancelled", "refused"].includes(status);
  const glyph = success ? "✓" : stopped ? "✕" : "⏸";
  const label = success ? "Done" :
    status === "deferred" ? "Deferred" :
      status === "awaiting_consent" ? "Waiting for consent" :
        status === "cancelled" ? "Cancelled" :
          status === "refused" ? "Refused" :
            status === "running" || status === "pending" || status === "queued"
              ? "Still running" :
              `Not complete${status ? ` (${status})` : ""}`;
  const title = success ? "Execution complete" :
    status === "error" || status === "failed" ? "Execution stopped" :
      status === "cancelled" ? "Execution cancelled" :
        status === "refused" ? "Refused" :
          status === "deferred" ? "Deferred" :
            status === "awaiting_consent" ? "Waiting for consent" :
              status === "running" || status === "pending" || status === "queued"
                ? "Still running" :
                label;
  return { status, success, stopped, glyph, label, title };
}

// One visible row per real request phase. State only changes when the server
// emits the transition; there is no timer-driven progress or fake completion.
function setLivePhase(agentMsg, key, label, glyph, state) {
  if (!agentMsg || !agentMsg.stepperBody) return;
  const pkey = `live:${key}`;
  if (!agentMsg.phaseList) {
    agentMsg.phaseList = document.createElement("div");
    agentMsg.phaseList.className = "phase-list";
    agentMsg.stepperBody.insertBefore(agentMsg.phaseList, agentMsg.stepperBody.firstChild || null);
  }
  let phase = agentMsg.phaseItems[pkey];
  if (!phase) {
    const row = document.createElement("div");
    row.className = "step-item";
    row.innerHTML = `<span class="step-icon">·</span> <span class="step-label"></span>`;
    phase = {
      row,
      glyph: row.querySelector(".step-icon"),
      label: row.querySelector(".step-label"),
    };
    agentMsg.phaseList.appendChild(row);
    agentMsg.phaseItems[pkey] = phase;
  }
  phase.glyph.textContent = glyph || "·";
  phase.label.textContent = String(label || "");
  phase.row.className = `step-item${state === "done" ? " done" : state === "running" ? " active" : ""}`;
  scrollToBottom();
}

function finishRunningPhases(agentMsg, glyph) {
  if (!agentMsg || !agentMsg.phaseItems) return;
  Object.keys(agentMsg.phaseItems).forEach((key) => {
    if (!key.startsWith("live:")) return;
    const phase = agentMsg.phaseItems[key];
    if (phase && phase.row && phase.row.className.includes("active")) {
      const finalGlyph = glyph || "✓";
      phase.glyph.textContent = finalGlyph;
      phase.row.className = finalGlyph === "✓" ? "step-item done" : "step-item";
    }
  });
}

function activateModularAspect(agentMsg, aspectId, label, icon) {
  const bar = agentMsg.aspectBar || (agentMsg.card && agentMsg.card.querySelector(".aspect-pipeline-bar"));
  if (!bar) return;
  bar.hidden = false;

  const existing = bar.querySelector(`[data-aspect="${aspectId}"]`);
  if (existing) {
    if (label) existing.textContent = `${icon ? icon + " " : ""}${label}`;
    const allChips = bar.querySelectorAll(".aspect-chip");
    allChips.forEach(c => {
      if (c === existing) {
        c.classList.remove("done");
        c.classList.add("active");
      } else {
        c.classList.remove("active");
        c.classList.add("done");
      }
    });
    return;
  }

  // Mark all previous chips done
  const prevChips = bar.querySelectorAll(".aspect-chip");
  prevChips.forEach(c => {
    c.classList.remove("active");
    c.classList.add("done");
  });

  // If there are already chips, add an arrow separator
  if (prevChips.length > 0) {
    const arrow = document.createElement("span");
    arrow.className = "aspect-arrow";
    arrow.textContent = "➔";
    bar.appendChild(arrow);
  }

  // Create new active modular chip
  const chip = document.createElement("span");
  chip.className = "aspect-chip active";
  chip.dataset.aspect = aspectId;
  chip.textContent = `${icon ? icon + " " : ""}${label}`;
  bar.appendChild(chip);
}

function handleLiveEvent(ev, agentMsg) {
  const body = agentMsg.stepperBody;
  agentMsg.stepper.hidden = false;

  let label = "";
  let icon = "✓";
  let active = false;
  let appendRow = true;

  if (ev.type === "chat_turn_start") {
    label = "Request accepted; preparing context and routing.";
    agentMsg.stepperTitleText.textContent = "Preparing your request...";
    setLivePhase(agentMsg, "request", "Request received", "✓", "done");
    setLivePhase(agentMsg, "route", "Routing request", "•", "running");
  } else if (ev.type === "chat_resume") {
    label = `Resuming the interrupted ${ev.route || "conversation"} request from its saved context.`;
    agentMsg.stepperTitleText.textContent = "Resuming your request...";
  } else if (ev.type === "chat_resume_unavailable") {
    label = "No interrupted chat request is saved to resume.";
    agentMsg.stepperTitleText.textContent = "Ready for a new request.";
  } else if (ev.type === "hourglass_request") {
    label = `Request review started (${ev.intent || "general"}; up to ${ev.max_rounds || 1} answer round(s)).`;
    agentMsg.stepperTitleText.textContent = "Reviewing your request...";
    setLivePhase(agentMsg, "route", "Routed to request review", "✓", "done");
    setLivePhase(agentMsg, "context", "Gathering context", "•", "running");
  } else if (ev.type === "simple_request_start") {
    label = "Simple answer lane started; preparing the direct answer.";
    agentMsg.stepperTitleText.textContent = "Preparing the answer...";
    setLivePhase(agentMsg, "route", "Routed to the direct answer lane", "✓", "done");
    setLivePhase(agentMsg, "answer", "Preparing answer", "•", "running");
    appendRow = false;
  } else if (ev.type === "simple_request_complete") {
    const outcome = outcomeForStatus(ev.status || "ok");
    label = `Simple answer ${outcome.success ? "complete" : outcome.label.toLowerCase()}.`;
    icon = outcome.glyph;
    setLivePhase(agentMsg, "answer",
      outcome.success ? "Answer complete" : `Answer ${outcome.label.toLowerCase()}`,
      outcome.glyph, outcome.success ? "done" : "idle");
    finishRunningPhases(agentMsg, outcome.glyph);
    setLivePhase(agentMsg, "done", outcome.success ? "Done" : outcome.label,
      outcome.glyph, outcome.success ? "done" : "idle");
    agentMsg.stepperTitleText.textContent = outcome.success ? "Done" : outcome.title;
  } else if (ev.type === "chat_context") {
    if (ev.phase === "end") {
      setLivePhase(agentMsg, "context", ev.reused ? "Reused saved context" : "Context ready", "✓", "done");
      setLivePhase(agentMsg, "answer", "Generating answer", "•", "running");
    }
  } else if (ev.type === "model_request_start") {
    if (!agentMsg.activeRequests) agentMsg.activeRequests = {};
    const requestId = String(ev.request_id || `event-${ev.seq || Date.now()}`);
    agentMsg.activeRequests[requestId] = {
      model: ev.model || "provider",
      attempt: ev.attempt || "request",
      startedAt: Date.now(),
    };
    updateActiveProviderProgress(agentMsg);
    const retry = ev.attempt === "reasoning_retry" ? " (retry without reasoning)" : "";
    label = `Calling ${ev.model || "provider"}${retry}; waiting for the response.`;
    setLivePhase(agentMsg, `model:${requestId}`, label, "•", "running");
    appendRow = false;
    if (!agentMsg.stopRequested) {
      updateActiveProviderProgress(agentMsg);
    }
  } else if (ev.type === "model_request_end") {
    const requests = agentMsg.activeRequests || {};
    let requestId = ev.request_id ? String(ev.request_id) : null;
    if (!requestId || !Object.prototype.hasOwnProperty.call(requests, requestId)) {
      requestId = Object.keys(requests).find((key) =>
        requests[key].model === (ev.model || "provider") &&
        requests[key].attempt === (ev.attempt || "request"));
    }
    if (requestId) delete requests[requestId];
    agentMsg.activeRequests = requests;
    const remainingRequests = Object.keys(requests).length;
    if (remainingRequests) updateActiveProviderProgress(agentMsg);
    else agentMsg.activeRequestAt = null;
    const seconds = Number(ev.duration_s || 0).toFixed(1);
    label = ev.outcome === "response"
      ? `${ev.model || "Provider"} replied HTTP ${ev.http_status} in ${seconds}s.`
      : `${ev.model || "Provider"} request ${ev.outcome || "ended"} after ${seconds}s.`;
    if (requestId) {
      setLivePhase(agentMsg, `model:${requestId}`, label,
        ev.outcome === "response" ? "✓" : "✕", "done");
    }
    appendRow = false;
    if (!agentMsg.stopRequested && !remainingRequests) {
      agentMsg.stepperTitleText.textContent = ev.outcome === "response"
        ? "Assessing the response..." : `Provider request ${ev.outcome || "ended"}.`;
    }
  } else if (ev.type === "provider_http_attempt") {
    const requestId = String(ev.request_id || "");
    const request = (agentMsg.activeRequests || {})[requestId];
    if (request) {
      request.wireAttempt = ev.wire_attempt;
      request.httpPhase = ev.phase;
      request.httpStatus = ev.http_status;
      request.retryReason = ev.retry_reason;
      request.retryDelay = ev.delay_s;
    }
    const model = ev.model || (request && request.model) || "provider";
    const wire = ev.wire_attempt ? ` attempt ${ev.wire_attempt}/${ev.max_wire_attempts || "?"}` : "";
    if (ev.phase === "start") {
      label = `${model}: sending provider request${wire}.`;
      icon = "•";
      active = true;
    } else if (ev.phase === "response") {
      label = `${model}: provider replied HTTP ${ev.http_status}${wire} in ${Number(ev.duration_s || 0).toFixed(1)}s.`;
      icon = Number(ev.http_status) >= 200 && Number(ev.http_status) < 300 ? "✓" : "▲";
    } else if (ev.phase === "retry_wait") {
      label = `${model}: HTTP ${ev.http_status}; retrying ${ev.retry_reason || "transient failure"} after ${Number(ev.delay_s || 0).toFixed(1)}s${wire}.`;
      icon = "•";
      active = true;
      if (!agentMsg.stopRequested) agentMsg.stepperTitleText.textContent = "Waiting before provider retry...";
    } else if (ev.phase === "cancelled") {
      label = `${model}: provider request cancelled${ev.usage_unknown ? "; usage is unknown" : ""}${wire}.`;
      icon = "✕";
    } else if (ev.phase === "error") {
      label = `${model}: provider request failed (${ev.error_type || "network error"})${wire}${ev.usage_unknown ? "; usage is unknown" : ""}.`;
      icon = "✕";
    }
  } else if (ev.type === "provider_usage_unknown") {
    const held = Number(ev.reserved_cost || 0);
    label = `${ev.model || "Provider"}: usage is unknown after dispatch; $${held.toFixed(6)} held against this run's budget.`;
    icon = "⚠";
  } else if (ev.type === "request_route_selected") {
    label = ev.native
      ? `Jev suggested ${ev.selected || "a route"}; using ${ev.effective || "the bounded answer lane"}.`
      : `Jev routing unavailable; using ${ev.effective || "the bounded answer lane"}.`;
    agentMsg.stepperTitleText.textContent = "Choosing the smallest useful context...";
    setLivePhase(agentMsg, "route", label, ev.native ? "✓" : "!", "done");
    setLivePhase(agentMsg, "context", "Gathering context", "•", "running");
    appendRow = false;
  } else if (ev.type === "rotation") {
    const detail = String(ev.note || ev.reason || "provider response unusable").slice(0, 140);
    label = `${ev.model || "Model"} failed: ${detail}`;
    icon = "▲";
    agentMsg.stepperTitleText.textContent = "Trying the next configured model...";
  } else if (ev.type === "answer_judged") {
    const score = Number(ev.confidence);
    const threshold = Number(ev.confidence_threshold);
    const scoreText = Number.isFinite(score)
      ? `; sufficiency ${Math.round(score * 100)}%` : "";
    const thresholdText = Number.isFinite(threshold)
      ? ` (threshold ${Math.round(threshold * 100)}%)` : "";
    const disposition = ev.status === "pass" ? "accepted" :
      ev.status === "unverified" ? "returned without semantic review" :
        ev.status === "needs_iteration" ? "another answer pass requested" :
          "stopped without another answer pass";
    label = `Jev ${disposition} at round ${ev.round || "?"}${scoreText}${thresholdText}.`;
    const accepted = ev.status === "pass";
    const revision = ev.status === "needs_iteration";
    setLivePhase(agentMsg, "answer",
      accepted ? "Answer ready" :
        ev.status === "unverified" ? "Answer returned without review" :
          revision ? "Answer needs revision" :
            "Answer returned with review status",
      accepted ? "✓" : "⚠", accepted ? "done" : revision ? "running" : "done");
    setLivePhase(agentMsg, "review", label,
      ev.status === "pass" ? "✓" : "⚠", "done");
    appendRow = false;
    agentMsg.stepperTitleText.textContent = ev.status === "pass"
      ? "Jev accepted the answer." : ev.status === "unverified"
        ? "Returning the answer without Jev review."
        : revision
          ? "Preparing another bounded answer attempt."
          : "Returning the answer with review status.";
  } else if (ev.type === "chat_escalated") {
    setLivePhase(agentMsg, "handoff", `Handing off to ${ev.target || "another lane"}`, "•", "running");
    label = `Handing off to ${ev.target || "another lane"}: ${String(ev.reason || "").slice(0, 140)}`;
    appendRow = false;
    agentMsg.stepperTitleText.textContent = `Switching to ${ev.target || "another lane"}...`;
  } else if (ev.type === "research_unavailable") {
    label = `Web research stopped before model retries: ${String(ev.reason || "no usable source").slice(0, 160)}`;
    agentMsg.stepperTitleText.textContent = "Web research unavailable; stopping early.";
  } else if (ev.type === "simple_action_route_start") {
    label = "Jev is selecting the request workflow...";
    icon = "⌛";
    active = true;
    agentMsg.stepperTitleText.textContent = "Jev is selecting a bounded action...";
    activateModularAspect(agentMsg, "simple_action_route", "Jev Choice", "⌛");
  } else if (ev.type === "simple_action_route_complete") {
    label = ev.selected === "simple-action"
      ? "Jev selected the one-probe simple-action workflow"
      : `Jev selected ${ev.selected || "no usable workflow"}; no site probe will run`;
    icon = ev.selected === "simple-action" && !ev.fallback ? "✓" : "⚠";
    agentMsg.stepperTitleText.textContent = ev.selected === "simple-action"
      ? "Preparing the site check..." : "Site check stopped before a probe";
    activateModularAspect(agentMsg, "simple_action_route", "Jev Choice", icon);
  } else if (ev.type === "simple_action_route_unavailable") {
    label = "Jev could not select a workflow; no site probe was sent";
    icon = "⚠";
    activateModularAspect(agentMsg, "simple_action_route", "Jev Unavailable", icon);
  } else if (ev.type === "simple_action_start") {
    label = "Preparing one bounded site-availability check";
    icon = "⌛";
    active = true;
    agentMsg.stepperTitleText.textContent = "Checking site availability...";
    activateModularAspect(agentMsg, "simple_action", "Site Check", "⌛");
  } else if (ev.type === "simple_action_preflight_start") {
    label = `Checking public HTTPS target safety for ${ev.target || "the site"}...`;
    icon = "⌛";
    active = true;
    agentMsg.stepperTitleText.textContent = "Checking target safety...";
    activateModularAspect(agentMsg, "simple_action_preflight", "Safety Check", "⌛");
  } else if (ev.type === "simple_action_preflight_complete") {
    label = "Target passed HTTPS and public-address checks; Jev can route the request";
    agentMsg.stepperTitleText.textContent = "Jev is selecting the request workflow...";
    activateModularAspect(agentMsg, "simple_action_preflight", "Safety Check", "✓");
  } else if (ev.type === "simple_action_probe_start") {
    label = `Sending one HTTPS probe to ${ev.target || "the site"}...`;
    icon = "⌛";
    active = true;
    agentMsg.stepperTitleText.textContent = "Checking the HTTPS endpoint...";
    activateModularAspect(agentMsg, "simple_action_probe", "HTTPS Probe", "⌛");
  } else if (ev.type === "simple_action_probe_complete") {
    const status = Number.isInteger(ev.http_status)
      ? `HTTP ${ev.http_status}` : "no HTTP response";
    const details = ev.verdict === "denied" ? " (access denied; endpoint responded)"
      : ev.verdict === "redirect" ? " (redirect; destination not checked)"
      : ev.verdict === "rate_limited" ? " (rate limited)"
      : ev.verdict === "server_error" ? " (server error)" : "";
    const elapsed = Number.isFinite(ev.latency_s)
      ? ` in ${ev.latency_s.toFixed(2)}s` : "";
    label = `HTTPS probe received ${status}${details}${elapsed}`;
    agentMsg.stepperTitleText.textContent = "Jev is checking the observed response...";
    activateModularAspect(agentMsg, "simple_action_probe", `Probe: ${status}`, "✓");
  } else if (ev.type === "simple_action_probe_refused") {
    label = "HTTPS probe stopped by the public-site safety check";
    icon = "⚠";
    activateModularAspect(agentMsg, "simple_action_probe", "Probe Refused", "⚠");
  } else if (ev.type === "simple_action_jev_start") {
    label = "Jev is judging whether the response shows the site is reachable...";
    icon = "⌛";
    active = true;
    agentMsg.stepperTitleText.textContent = "Jev is judging the response...";
    activateModularAspect(agentMsg, "simple_action_jev", "Jev Judgment", "⌛");
  } else if (ev.type === "simple_action_jev_complete") {
    const probability = Number.isFinite(ev.http_response_received)
      ? ev.http_response_received : null;
    if (probability === null) {
      label = "Jev could not provide a usable yes/no judgment; result stays inconclusive";
      icon = "⚠";
    } else {
      const pct = (probability * 100).toFixed(1);
      const thresholdMet = probability >= 0.99;
      label = `Jev yes probability ${pct}%${thresholdMet ? "; 99% threshold met" : "; below 99% threshold"}`;
      icon = thresholdMet ? "✓" : "…";
    }
    agentMsg.stepperTitleText.textContent = "Site-check result ready";
    activateModularAspect(agentMsg, "simple_action_jev", "Jev Judgment", icon);
  } else if (ev.type === "simple_action_jev_unavailable") {
    label = "Jev is unavailable; the site check will remain inconclusive";
    icon = "⚠";
    activateModularAspect(agentMsg, "simple_action_jev", "Jev Unavailable", "⚠");
  } else if (ev.type === "hourglass_complete") {
    const outcome = outcomeForStatus(ev.status || "done");
    label = outcome.success ? `Request complete (${outcome.status || "done"}).`
      : `Request ${outcome.label.toLowerCase()} (${outcome.status || "not complete"}).`;
    icon = outcome.glyph;
    finishRunningPhases(agentMsg, outcome.glyph);
    setLivePhase(agentMsg, "done", outcome.success ? "Done" : outcome.label,
      outcome.glyph, outcome.success ? "done" : "idle");
    agentMsg.stepperTitleText.textContent = outcome.success ? "Done" : outcome.title;
  } else if (ev.type === "run_finished") {
    const outcome = outcomeForStatus(ev.status || "done");
    label = outcome.success ? `Run finished (${outcome.status || "done"}).` :
      outcome.status === "deferred" ? "Run deferred." :
        `${outcome.title} (${outcome.status || "not complete"}).`;
    icon = outcome.glyph;
    finishRunningPhases(agentMsg, outcome.glyph);
    setLivePhase(agentMsg, "done", outcome.success ? "Done" : outcome.label,
      outcome.glyph, outcome.success ? "done" : "idle");
    agentMsg.stepperTitleText.textContent = outcome.success ? "Done" : outcome.title;
  } else if (ev.type === "simple_action_complete") {
    label = ev.status === "ok"
      ? `Site check complete${ev.answer ? `: ${ev.answer}` : ""}`
      : "Site check inconclusive";
    icon = ev.status === "ok" ? "✓" : "⚠";
    agentMsg.stepperTitleText.textContent = "Execution complete";
    activateModularAspect(agentMsg, "simple_action", label, icon);
  } else if (ev.type === "web_search") {
    label = ev.phase === "start" ? `Web search: ${ev.query || ""}` : `Web search completed (${ev.results || 0} results)`;
    icon = "🌐";
    activateModularAspect(agentMsg, "web_search", ev.phase === "start" ? "Web Search" : `Search (${ev.results || 0} hits)`, "🌐");
  } else if (ev.type === "web_fetch") {
    label = ev.phase === "start" ? `Fetching allowlisted page: ${ev.url || ""}` : `Retrieved ${ev.chars || 0} chars from primary source`;
    icon = "📖";
    activateModularAspect(agentMsg, "web_fetch", ev.phase === "start" ? "Fetch Source" : `Source (${ev.chars || 0} chars)`, "📖");
  } else if (ev.type === "script_proposed") {
    const sha = String(ev.sha256 || "").slice(0, 12);
    label = ev.origin === "model"
      ? `Assistant proposed a script (sha ${sha}…, ${ev.chars || 0} chars) — waiting for approval`
      : `Script proposed (sha ${sha}…, ${ev.chars || 0} chars) — waiting for approval`;
    icon = "🔐";
    agentMsg.stepperTitleText.textContent = "Script ready for approval";
    activateModularAspect(agentMsg, "script", "Script proposal", "🔐");
  } else if (ev.type === "script_start") {
    const sha = String(ev.sha256 || "").slice(0, 12);
    label = `Running the approved script (sha ${sha}…, timeout ${ev.timeout_s || "?"}s)`;
    icon = "⚙️";
    active = true;
    agentMsg.stepperTitleText.textContent = "Running the approved script...";
    activateModularAspect(agentMsg, "script", "Script running", "⚙️");
  } else if (ev.type === "script_end") {
    const refused = ev.status === "refused";
    const secs = Number(ev.duration_s || 0).toFixed(2);
    const aligned = ev.aligned === true ? " — Jev aligned" : "";
    // A refusal is terminal evidence too: it has no exit code because no
    // process started, so never render one as null.
    label = refused
      ? `Script refused (${ev.reason || "refused"}) — nothing ran`
      : `Script ${ev.status} (exit ${ev.exit_code}) in ${secs}s${aligned}`;
    icon = ev.status === "ok" ? "✓" : ev.status === "cancelled" ? "⏹" : "▲";
    agentMsg.stepperTitleText.textContent = refused ? "Script refused" : "Script finished";
    activateModularAspect(agentMsg, "script", `Script ${ev.status}`, icon);
  } else if (ev.type === "intent_classified") {
    label = `Classified intent: ${ev.intent || "general"}`;
    activateModularAspect(agentMsg, "intent", `Intent: ${ev.intent || "plan"}`, "🧠");
  } else if (ev.type === "files_discovered") {
    const files = ev.target_files || [];
    label = files.length ? `Identified file scope: ${files.join(", ")}` : "No specific file scope required";
    activateModularAspect(agentMsg, "perception", files.length ? `Scope (${files.length} files)` : "Scope", "👁");
  } else if (ev.type === "context_condensed") {
    label = `Context condensed via AST MicroBrief (~${ev.estimated_tokens || 0} tokens)`;
    activateModularAspect(agentMsg, "context", "AST Context", "📑");
  } else if (ev.type === "dag_planned") {
    label = `Decomposed into ${ev.total_nodes || 1} subtask(s); ceiling $${(ev.total_ceiling || 0).toFixed(4)}`;
    agentMsg.stepperTitleText.textContent = `Executing ${ev.total_nodes || 1} subtask(s)...`;
    activateModularAspect(agentMsg, "plan", `Plan (${ev.total_nodes || 1} subtasks)`, "📋");
    (ev.nodes || []).forEach(n => ensurePhase(agentMsg, n.node_id, n.target, n.instruction));
  } else if (ev.type === "subtask_start") {
    label = `Executing subtask ${ev.node_id || ""}: ${ev.instruction || ""}`;
    icon = "⚙";
    activateModularAspect(agentMsg, `action_${ev.node_id || "step"}`, `Action: ${ev.node_id || "step"}`, "⚙️");
    ensurePhase(agentMsg, ev.node_id, ev.target, ev.instruction);
    setPhase(agentMsg, ev.node_id, "⚙", false);
    agentMsg.stepperTitleText.textContent = `Executing subtask ${ev.node_id || ""}...`;
  } else if (ev.type === "subtask_retry") {
    label = `Verification failed; auto-healing retry: ${ev.error || ""}`;
    icon = "↻";
    activateModularAspect(agentMsg, `action_${ev.node_id || "step"}`, `Retry: ${ev.node_id || ""}`, "↻");
    setPhase(agentMsg, ev.node_id, "↻", false);
  } else if (ev.type === "subtask_finish") {
    label = `Completed subtask ${ev.node_id || ""} [${ev.status || "ok"}]`;
    const ok = PHASE_OK_STATUSES.has(ev.status || "ok");
    activateModularAspect(agentMsg, `action_${ev.node_id || "step"}`, `Subtask ${ev.node_id || ""} [${ev.status || "ok"}]`, ok ? "✓" : "▲");
    setPhase(agentMsg, ev.node_id, ok ? "✓" : "✗", ok);
  } else if (ev.type === "gate_start") {
    label = `Executing verification gate: ${ev.command || ""}`;
    icon = "🔬";
    activateModularAspect(agentMsg, "verify", "Gate Verify", "🔬");
  } else if (ev.type === "gate_end") {
    const ok = Boolean(ev.passed);
    label = `Verification gate ${ok ? "passed (RC 0)" : `failed (RC ${ev.rc})`}`;
    icon = ok ? "✓" : "✗";
    activateModularAspect(agentMsg, "verify", ok ? "Gate Passed" : `Gate Failed (RC ${ev.rc})`, ok ? "✓" : "✗");
  } else if (ev.type === "driver_task_start") {
    label = `Jev Driver initiated request (${ev.max_steps || 5} max steps)`;
    icon = "🚗";
    activateModularAspect(agentMsg, "driver_init", `Driver (${ev.max_steps || 5} steps)`, "🚗");
  } else if (ev.type === "driver_step_start") {
    label = `Jev Driver step #${ev.step}: probing ${ev.schema || "cli"} ➔ ${ev.target || "cli"}`;
    icon = "👁";
    activateModularAspect(agentMsg, `driver_${ev.step}`, `Step ${ev.step}: ${ev.schema || "probe"}`, "👁");
  } else if (ev.type === "driver_step_complete") {
    label = `Jev Driver step #${ev.step} complete (${ev.stopped_at || "verified"})`;
    icon = ev.ok ? "✓" : "▲";
    activateModularAspect(agentMsg, `driver_${ev.step}`, `Step ${ev.step} ${ev.ok ? "Done" : "Refused"}`, ev.ok ? "✓" : "▲");
  } else if (ev.type === "panel_call") {
    label = `Panel seat query sent to ${ev.model || "panel"}`;
    icon = "👥";
    activateModularAspect(agentMsg, "consensus", "Panel Consensus", "👥");
  } else if (ev.type === "panel_vote") {
    label = `Panel vote received from ${ev.model || "panel"}`;
    icon = "🗳️";
    activateModularAspect(agentMsg, "consensus", "Panel Vote", "🗳️");
  } else if (ev.type === "judge_call" || ev.type === "judge_result") {
    label = `Consensus synthesis with judge ${ev.model || "judge"}`;
    icon = "⚖️";
    activateModularAspect(agentMsg, "consensus", "Judge Synthesis", "⚖️");
  } else if (ev.type === "orchestration_round") {
    const goalExcerpt = String(ev.goal || "").slice(0, 80);
    label = `Orchestrator round ${ev.round || "?"}: re-planning remaining scope${goalExcerpt ? `: ${goalExcerpt}` : ""}`;
    icon = "↻";
    activateModularAspect(agentMsg, `orch_${ev.round || 1}`, `Round ${ev.round || 1}`, "↻");
    agentMsg.orchRound = ev.round || (agentMsg.orchRound || 1) + 1;
    agentMsg.stepperTitleText.textContent = `Orchestrator round ${ev.round || "?"}: driving remaining scope...`;
  } else if (ev.type === "orchestration_note") {
    label = ev.note || "";
    icon = "ℹ";
  } else if (ev.type === "paid_consent_required") {
    label = ev.message || "Free tier limits reached. Waiting for paid fallback approval...";
    icon = "⚠️";
    showConsentBanner(currentRunId, ev.message);
  } else if (ev.type === "paid_consent_responded") {
    label = ev.approved ? "Paid fallback approved by operator." : "Paid fallback denied by operator.";
    icon = ev.approved ? "✓" : "✕";
    hideConsentBanner();
  }

  if (label && appendRow) {
    const item = document.createElement("div");
    const rowGlyph = icon || "✓";
    const nonSuccess = ["✕", "▲", "⚠", "⏸", "!"].includes(rowGlyph);
    item.className = active ? "step-item active" : nonSuccess ? "step-item" : "step-item done";
    item.innerHTML = `<span class="step-icon">${esc(rowGlyph)}</span> <span>${esc(label)}</span>`;
    body.appendChild(item);
    scrollToBottom();
  }
}

function showConsentBanner(runId, message) {
  const banner = $("#consent-banner");
  if (!banner) return;
  const msgEl = $("#consent-msg");
  if (msgEl && message) msgEl.textContent = message;
  banner.hidden = false;

  const btnApprove = $("#btn-consent-approve");
  const btnDeny = $("#btn-consent-deny");

  if (btnApprove) {
    btnApprove.onclick = async () => {
      hideConsentBanner();
      if (!runId) return;
      try {
        await api(`/api/runs/${runId}/consent`, {
          method: "POST",
          body: JSON.stringify({ approved: true })
        });
      } catch (_e) {}
    };
  }

  if (btnDeny) {
    btnDeny.onclick = async () => {
      hideConsentBanner();
      if (!runId) return;
      try {
        await api(`/api/runs/${runId}/consent`, {
          method: "POST",
          body: JSON.stringify({ approved: false })
        });
      } catch (_e) {}
    };
  }
}

function hideConsentBanner() {
  const banner = $("#consent-banner");
  if (banner) banner.hidden = true;
}

// Render Final Response
function renderFinalResult(runRecord, agentMsg) {
  hideConsentBanner();
  agentMsg.spinner.hidden = true;
  const status = String(runRecord.status || "");
  const outcome = outcomeForStatus(status);
  const success = outcome.success;
  const outcomeGlyph = outcome.glyph;
  const outcomeLabel = outcome.label;
  const outcomeTitle = outcome.title;
  if (agentMsg.check) {
    agentMsg.check.hidden = false;
    agentMsg.check.textContent = outcomeGlyph;
  }
  if (agentMsg.stepperBody) {
    finishRunningPhases(agentMsg, outcomeGlyph);
    setLivePhase(agentMsg, "done", outcomeLabel, outcomeGlyph,
      success ? "done" : "idle");
  }
  agentMsg.stepperTitleText.textContent = outcomeTitle;

  if (status === "cancelled") {
    const notice = runRecord.error || "Execution cancelled by user.";
    agentMsg.body.innerHTML = `<p style="color:var(--yellow);">${esc(notice)}</p>`;
    return;
  }

  const res = runRecord.result || {};
  const responseText = res.response || runRecord.error ||
    (success ? "Completed." : "No successful result was recorded.");

  if (status === "error" || status === "failed") {
    const kind = String(runRecord.error_kind || "harness_error");
    agentMsg.body.innerHTML = `<p style="color:var(--red);"><strong>${esc(kind)}</strong>: ${esc(responseText)}</p>`;
    if (kind === "provider_spend_limit") {
      const billed = Number(runRecord.known_cost_usd || 0);
      const stopNote = document.createElement("div");
      stopNote.className = "deferred-note";
      stopNote.innerHTML = `<p style="color:var(--yellow); margin:8px 0 0;">
        <strong>Stopped: provider spend limit</strong>${billed > 0 ? `<br><span>Known billed usage: $${billed.toFixed(6)}</span>` : ""}
      </p>`;
      agentMsg.body.appendChild(stopNote);
    }
    return;
  }

  // Governed script: a proposal is a consent card, a result is its receipt.
  // Both live in this message so the run is a first-class step, not a detour.
  if (res.kind === "script" && res.script) {
    agentMsg.body.innerHTML = "";
    if (res.status === "awaiting_consent") {
      renderScriptProposal(agentMsg, res.script);
    } else {
      renderScriptReceipt(agentMsg, res.script);
      if (res.answer) {
        const answer = document.createElement("div");
        answer.style.marginTop = "12px";
        answer.innerHTML = renderSimpleMarkdown(res.answer);
        agentMsg.body.appendChild(answer);
      }
    }
    agentMsg.footer.innerHTML = `
      <span>Model: ${esc(res.model || "script-runner")}</span>
      <span>Spend: ${fmtCost(res.cost ?? 0)}</span>
    `;
    agentMsg.footer.hidden = false;
    scrollToBottom();
    return;
  }

  // Render Markdown Body
  agentMsg.body.innerHTML = renderSimpleMarkdown(responseText);
  // An honest deferral is an outcome, not an error: show the reason and the
  // resume path the lane owes the operator.
  if (res.status === "deferred") {
    const deferNote = document.createElement("div");
    deferNote.className = "deferred-note";
    deferNote.innerHTML = `
      <p style="color:var(--yellow); margin:8px 0 0;">
        <strong>Deferred</strong>${res.defer_reason ? ` — ${esc(res.defer_reason)}` : ""}<br>
        <span style="color:var(--fg); opacity:0.8;">${esc(res.next_step || "resume via the plan lane")}</span>
      </p>`;
    agentMsg.body.appendChild(deferNote);
  }

  // Render Diff if present
  if (res.diff && res.diff.trim()) {
    const diffContainer = document.createElement("div");
    diffContainer.className = "diff-container";
    diffContainer.innerHTML = `
      <div class="diff-header">
        <span>MODIFIED FILES: ${esc((res.target_files || []).join(", ") || "patch")}</span>
        <button type="button" class="btn-ghost" onclick="this.parentElement.nextElementSibling.hidden = !this.parentElement.nextElementSibling.hidden">Toggle Diff</button>
      </div>
      <div class="diff-body">${renderDiffLines(res.diff)}</div>
    `;
    agentMsg.card.appendChild(diffContainer);
  }

  // Footer Spend Pill
  const cost = res.cost ?? 0.0;
  const paidProvenance = res.escalated_model
    ? `<span title="Evidence-bound paid rung used">Escalated: ${esc(res.escalated_model)}`
      + `${res.escalation_family ? ` (${esc(res.escalation_family)})` : ""}</span>`
    : "";
  agentMsg.footer.innerHTML = `
    <span>Model: ${esc(res.model || "Sliding-Scale Multi-Tier")}</span>
    ${paidProvenance}
    ${res.web_used ? `<span title="Live web evidence was retrieved for this answer">🌐 web</span>` : ``}
    <span>Spend: ${fmtCost(cost)}</span>
  `;
  agentMsg.footer.hidden = false;

  // Aspect pipeline completion
  const aspectBar = agentMsg.aspectBar || (agentMsg.card && agentMsg.card.querySelector(".aspect-pipeline-bar"));
  if (aspectBar && !aspectBar.hidden) {
    activateModularAspect(agentMsg, "verdict", res.status === "deferred" ? "Deferred" : "Response", res.status === "deferred" ? "⏸" : "🏁");
    const chips = aspectBar.querySelectorAll(".aspect-chip");
    chips.forEach(c => {
      c.classList.remove("active");
      c.classList.add("done");
    });
  }

  scrollToBottom();
}

// Governed script surfaces (same owner as `harness script` / MCP script_run)
function renderScriptProposal(agentMsg, proposal) {
  const card = document.createElement("div");
  card.className = "script-card";
  const sha = String(proposal.sha256 || "");
  const goal = String(proposal.goal || "").trim();
  const proposedBy = proposal.origin === "model" ? "assistant" : "operator";
  card.innerHTML = `
    <div class="script-head">
      <span class="script-state pending">approval required</span>
      <strong>Run this script once?</strong>
    </div>
    <div class="script-meta">
      <div>proposed by ${esc(proposedBy)}</div>
      ${goal ? `<div>goal: ${esc(goal)}</div>` : ""}
      <div>sha256 <code>${esc(sha)}</code></div>
      <div>${Number(proposal.chars || 0)} characters · root <code>${esc(proposal.root || "")}</code> · timeout ${Number(proposal.timeout_s || 0)}s</div>
    </div>
    <pre class="script-source">${esc(proposal.source || "")}</pre>
    <div class="script-actions">
      <button type="button" class="btn-consent approve" data-role="approve">Approve &amp; run</button>
      <button type="button" class="btn-consent deny" data-role="cancel">Cancel</button>
      <span class="muted small" data-role="status">Nothing runs until you approve the exact source above.</span>
    </div>`;
  agentMsg.body.appendChild(card);

  const approve = card.querySelector('[data-role="approve"]');
  const cancel = card.querySelector('[data-role="cancel"]');
  const status = card.querySelector('[data-role="status"]');

  approve.addEventListener("click", () => {
    approve.disabled = true;
    cancel.disabled = true;
    status.textContent = "Approved — starting the governed run...";
    status.style.color = "var(--fg)";
    runApprovedScript(agentMsg, proposal);
  });
  cancel.addEventListener("click", () => {
    approve.disabled = true;
    cancel.disabled = true;
    card.querySelector(".script-state").textContent = "cancelled";
    card.querySelector(".script-state").className = "script-state";
    status.textContent = "Cancelled — nothing was written or executed.";
  });
}

async function runApprovedScript(agentMsg, proposal) {
  const generation = ++runGeneration;
  currentRunId = null;
  eventSeq = 0;
  activeAgentMessage = agentMsg;
  setInFlight(true);
  try {
    const run = await api("/api/runs", {
      method: "POST",
      body: JSON.stringify({
        kind: "script",
        args: {
          source: proposal.source,
          goal: proposal.goal || "",
          root_dir: proposal.root,
          consent_sha: proposal.sha256,
          allow_exec: true,
          origin: proposal.origin || "user",
          session_id: sessionId,
          score: true,
        },
      }),
    });
    if (generation !== runGeneration || activeAgentMessage !== agentMsg) return;
    currentRunId = run.id;
    pollExecution(run.id, agentMsg, generation);
  } catch (err) {
    if (generation !== runGeneration || activeAgentMessage !== agentMsg) return;
    agentMsg.body.innerHTML = `<p style="color:var(--red);">Could not start the script: ${esc(err.message)}</p>`;
    activeAgentMessage = null;
    setInFlight(false);
  }
}

function renderScriptReceipt(agentMsg, receipt) {
  const card = document.createElement("div");
  card.className = "script-card";
  const status = String(receipt.status || "failed");
  const refused = status === "refused";
  const statusClass = status === "ok" ? "ok" : status === "failed" ? "bad" : "warn";
  const align = receipt.alignment || {};
  const pct = typeof align.sufficient === "number"
    ? ` (${Math.round(align.sufficient * 100)}%)` : "";
  const alignText = align.available
    ? `Jev alignment: ${esc(align.verdict || "")}${pct}`
    : (align.reason ? `Jev unavailable: ${esc(align.reason)}` : "");
  const stdout = String(receipt.stdout || "");
  const stderr = String(receipt.stderr || "");
  const runLine = refused
    ? `not run · timeout ${Number(receipt.timeout_s || 0)}s`
    : `exit ${Number(receipt.exit_code)} · ${Number(receipt.duration_s || 0).toFixed(2)}s · timeout ${Number(receipt.timeout_s || 0)}s`;
  card.innerHTML = `
    <div class="script-head">
      <span class="script-state ${statusClass}">${esc(status)}</span>
      <strong>${refused ? "Script refused" : "Script receipt"}</strong>
      ${receipt.truncated ? `<span class="script-state warn">truncated</span>` : ""}
      ${receipt.cancelled ? `<span class="script-state warn">cancelled</span>` : ""}
    </div>
    <div class="script-meta">
      ${receipt.script_sha256 ? `<div>sha256 <code>${esc(String(receipt.script_sha256))}</code></div>` : ""}
      <div>${runLine}</div>
      ${receipt.root ? `<div>root <code>${esc(String(receipt.root))}</code></div>` : ""}
      ${refused ? `<div>reason <code>${esc(String(receipt.reason || ""))}</code></div>` : ""}
      ${refused && receipt.error ? `<div>${esc(String(receipt.error))}</div>` : ""}
      ${alignText ? `<div>${alignText}</div>` : ""}
    </div>
    ${stdout.trim() ? `<pre class="script-output">${esc(stdout)}</pre>` : ""}
    ${stderr.trim() ? `<pre class="script-output err">${esc(stderr)}</pre>` : ""}
    ${!refused && !stdout.trim() && !stderr.trim() ? `<div class="script-meta">(no output)</div>` : ""}`;
  agentMsg.body.appendChild(card);
}

// DOM Builders
function appendUserMessage(text) {
  const msg = document.createElement("div");
  msg.className = "message user";
  msg.innerHTML = `<div class="bubble">${esc(text)}</div>`;
  $("#chat-feed").appendChild(msg);
  scrollToBottom();
}

function createAgentMessageCard() {
  const card = document.createElement("div");
  card.className = "message agent";

  card.innerHTML = `
    <div class="card">
      <div class="stepper">
        <div class="stepper-header" onclick="this.nextElementSibling.nextElementSibling.hidden = !this.nextElementSibling.nextElementSibling.hidden">
          <div class="stepper-title">
            <span class="spinner"></span>
            <span class="check" hidden>✓</span>
            <span class="stepper-title-text">Starting request...</span>
          </div>
          <span style="font-size:10px; color:var(--dim);">collapse</span>
        </div>
        <div class="aspect-pipeline-bar" hidden></div>
        <div class="stepper-body"></div>
      </div>
      <div class="event-loss-note" role="status" aria-live="polite" hidden
        style="color:var(--yellow); padding:8px 12px;"></div>
      <div class="markdown-body"></div>
      <div class="msg-footer" hidden></div>
    </div>
  `;

  return {
    card: card,
    stepper: card.querySelector(".stepper"),
    aspectBar: card.querySelector(".aspect-pipeline-bar"),
    spinner: card.querySelector(".spinner"),
    check: card.querySelector(".check"),
    stepperTitleText: card.querySelector(".stepper-title-text"),
    stepperBody: card.querySelector(".stepper-body"),
    eventLossNotice: card.querySelector(".event-loss-note"),
    body: card.querySelector(".markdown-body"),
    footer: card.querySelector(".msg-footer"),
    phaseList: null,
    phaseItems: {},
    orchRound: 1,
    activeRequestAt: null,
    activeRequests: {},
    stopRequested: false,
  };
}

function updateActiveProviderProgress(agentMsg) {
  const active = Object.values(agentMsg.activeRequests || {});
  if (!active.length) {
    agentMsg.activeRequestAt = null;
    return;
  }
  const earliest = Math.min(...active.map((request) => request.startedAt));
  agentMsg.activeRequestAt = earliest;
  const models = [...new Set(active.map((request) => request.model || "provider"))];
  const summary = active.length === 1
    ? `${models[0]} (${active[0].attempt})`
    : `${active.length} provider requests (${models.slice(0, 3).join(", ")}${models.length > 3 ? ", ..." : ""})`;
  if (!agentMsg.stopRequested) {
    // State, not a clock: no elapsed timer or countdown animation.
    agentMsg.stepperTitleText.textContent = `Waiting for ${summary}...`;
  }
}

// Simple Markdown & Diff Helpers
function renderSimpleMarkdown(text) {
  let html = esc(text);

  // Code segments are held out of the inline passes entirely (#706). They used
  // to be substituted inline and then a global bold pass ran over the whole
  // assembled string, so `10 ** e[1]` inside a fence turned into
  // `10 <strong> e[1] ... </strong>` and copying the code back out lost the
  // exponent operator. Each segment becomes a token, the inline passes run on
  // the prose only, and the original segment is restored untouched.
  const segments = [];
  const hold = (rendered) => {
    segments.push(rendered);
    return `\u0000C${segments.length - 1}\u0000`;
  };

  // Fenced Code Blocks
  html = html.replace(/```([a-zA-Z0-9_-]*)\n([\s\S]*?)```/g, (_m, _lang, code) => {
    return hold(`<pre><code>${code.trim()}</code></pre>`);
  });

  // Inline Code
  html = html.replace(/`([^`]+)`/g, (_m, code) => hold(`<code>${code}</code>`));

  // Bold
  html = html.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");

  // Paragraphs
  const paragraphs = html.split(/\n\n+/);
  const composed = paragraphs.map(p => {
    if (/^\u0000C\d+\u0000$/.test(p.trim())) return p.trim();
    if (p.startsWith("<pre>") || p.startsWith("<ul>")) return p;
    return `<p>${p.replace(/\n/g, "<br>")}</p>`;
  }).join("");

  return composed.replace(/\u0000C(\d+)\u0000/g, (_m, index) => segments[Number(index)]);
}

function renderDiffLines(diffText) {
  return diffText.split("\n").map(line => {
    let cls = "";
    if (line.startsWith("+") && !line.startsWith("+++")) cls = "add";
    else if (line.startsWith("-") && !line.startsWith("---")) cls = "del";
    else if (line.startsWith("@@")) cls = "hdr";
    return `<div class="diff-line ${cls}">${esc(line)}</div>`;
  }).join("");
}

function setInFlight(inFlight) {
  $("#btn-send").hidden = inFlight;
  $("#btn-stop").hidden = !inFlight;
  $("#btn-stop").disabled = false;
  $("#btn-stop").title = "Stop execution";
  $("#prompt-input").disabled = inFlight;
  if (!inFlight) $("#prompt-input").focus();
}

function scrollToBottom() {
  const c = $("#chat-container");
  c.scrollTop = c.scrollHeight;
}

// Load Persisted History
async function loadHistory() {
  try {
    const data = await api(`/api/chat/history?session_id=${encodeURIComponent(sessionId)}`);
    if (data.history && data.history.length) {
      $("#welcome-hero").hidden = true;
      for (const turn of data.history) {
        if (turn.prompt) appendUserMessage(turn.prompt);
        const card = createAgentMessageCard();
        card.stepper.hidden = true;
        if (turn.kind === "script"
            && (turn.script_state === "ran" || turn.script_state === "refused")
            && turn.script) {
          renderScriptReceipt(card, turn.script);
          if (turn.answer) {
            const answer = document.createElement("div");
            answer.style.marginTop = "12px";
            answer.innerHTML = renderSimpleMarkdown(turn.answer);
            card.body.appendChild(answer);
          }
        } else {
          card.body.innerHTML = renderSimpleMarkdown(turn.response || "");
        }
        if (turn.diff) {
          const diffContainer = document.createElement("div");
          diffContainer.className = "diff-container";
          diffContainer.innerHTML = `
            <div class="diff-header">
              <span>DIFF: ${esc((turn.target_files || []).join(", "))}</span>
            </div>
            <div class="diff-body">${renderDiffLines(turn.diff)}</div>
          `;
          card.card.appendChild(diffContainer);
        }
        card.footer.innerHTML = `<span>Spend: ${fmtCost(turn.cost || 0)}</span>`;
        card.footer.hidden = false;
        $("#chat-feed").appendChild(card.card);
      }
      scrollToBottom();
    }
  } catch (_e) {}
}

// Poll routing posture and budget semantics. A configured paid key does not
// mean every request uses a paid model: free is primary when use_free=true,
// and paid models are entered only on an evidence-backed escalation walk.
async function pollRoute() {
  const requestSeq = ++routeRequestSeq;
  try {
    const data = await api("/api/settings");
    if (requestSeq !== routeRequestSeq) return;
    const s = data.settings || {};
    if (typeof s.use_free !== "boolean") {
      throw new Error("routing posture is incomplete");
    }
    backendSettings = s;
    paidEnabled = typeof s.allow_escalation === "boolean"
      ? s.allow_escalation : null;
    updateRouteDisplay();
  } catch (_e) {
    if (requestSeq !== routeRequestSeq) return;
    const text = $("#route-text");
    const badge = $("#route-badge");
    if (text) text.textContent = "Route: unavailable";
    if (badge) badge.title = "Routing posture unavailable";
  }
}

// Served-code identity (#654): fetch the served version + short commit once
// on load and render it in the header so an operator can tell which build
// is serving. Source is the existing /api/status payload; no new endpoint.
async function fetchIdentity() {
  const el = $("#server-identity");
  if (!el) return;
  try {
    const data = await api("/api/status");
    const version = data && data.version ? String(data.version) : "";
    const commit = data && data.commit ? String(data.commit) : "";
    if (!version && !commit) return;
    // `git describe --always --dirty` appends "-dirty" on a tree with
    // uncommitted changes; slicing it blindly gave "32f8f843-dir". Strip
    // the flag for the badge, keep the full value in the tooltip.
    const dirty = commit.endsWith("-dirty");
    const base = dirty ? commit.slice(0, -6) : commit;
    // A describe string already carries its tag distance
    // ("v0.5.1-177-gcdc72fd"); the hash after "-g" is the part that
    // identifies the commit, so badge that instead of the tag prefix.
    const described = base.match(/-g([0-9a-f]+)$/);
    const short = base === "unknown"
      ? "unknown"
      : (described ? described[1] : base).slice(0, 12);
    const badge = short + (dirty ? "*" : "");
    el.textContent = badge ? (version ? `v${version} · ${badge}` : badge)
      : (version ? `v${version}` : "");
    el.title = `Serving harness v${version || "?"} at commit ${base || "?"}${dirty ? " (dirty: uncommitted changes)" : ""}`;
  } catch (_e) {
    el.title = "Serving version unavailable";
  }
}


// Poll Spend & Quota
async function pollSpend() {
  try {
    const spend = await api("/api/spend");
    // /api/spend answers with {error} rather than throwing when it cannot
    // build the envelope (no key, unverified key). Treating that as a payload
    // left every counter at $0, so the header read "nothing spent" when the
    // truth was "cannot tell". Say which one it is.
    if (spend && spend.error) {
      markSpendUnavailable(spend.error);
      return;
    }
    const s = spend.session || {};
    $("#spend-val").textContent = fmtCost(s.spent || 0);
    $("#spend-limit").textContent = `/ ${fmtCost(s.ceiling || 0.05)}`;
    markSpendAvailable();
    if (spend.jev) {
      const j = spend.jev;
      const elVal = $("#jev-spend-val");
      const elLim = $("#jev-spend-limit");
      const elMeter = $("#jev-spend-meter");
      if (elVal) elVal.textContent = `Jev: ${fmtCost(j.cost || 0)}`;
      if (elLim) elLim.textContent = `/ $${Number(j.monthly_credit || 5.0).toFixed(2)}`;
      if (elMeter) {
        elMeter.title = `TypeSafe Jev: ${fmtCost(j.cost || 0)} spent of $${Number(j.monthly_credit || 5.0).toFixed(2)} monthly credit (${Number(j.input_tokens || 0).toLocaleString()} tokens, ${(j.used_percent || 0).toFixed(1)}% used, $${Number(j.remaining_credit || 5.0).toFixed(4)} remaining)`;
      }
    }
  } catch (err) {
    markSpendUnavailable((err && err.message) || "spend status unavailable");
  }
}

// A spent of $0 and an unreadable spent both used to render as "$0.0000".
// Show "—" and the reason instead, so the header never claims zero spend it
// cannot actually measure.
function markSpendUnavailable(reason) {
  const val = $("#spend-val");
  const limit = $("#spend-limit");
  const jevVal = $("#jev-spend-val");
  const jevLimit = $("#jev-spend-limit");
  if (val) { val.textContent = "—"; val.title = `Spend unavailable: ${reason}`; }
  if (limit) { limit.textContent = "unavailable"; }
  if (jevVal) { jevVal.textContent = "Jev: —"; jevVal.title = `Jev credit unavailable: ${reason}`; }
  if (jevLimit) { jevLimit.textContent = ""; }
}

function markSpendAvailable() {
  const val = $("#spend-val");
  if (val) val.title = "";
  const jevVal = $("#jev-spend-val");
  if (jevVal) jevVal.title = "";
}

// ---- price-cap popover -----------------------------------------------------
// The run ceiling lives in config (max_cost, hard-capped at 1.00); the
// slider covers the practical chat range 0.01..1.00 and the text input
// allows exact values, which the server validates fail-closed.
const CAP_SLIDER_MIN = 0.01;
const CAP_SLIDER_MAX = 1.00;

function openCapPopover() {
  const pop = $("#cap-popover");
  const current = (backendSettings && backendSettings.max_cost) || 0.05;
  $("#cap-text").value = current.toFixed(2);
  $("#cap-slider").max = String(CAP_SLIDER_MAX);
  $("#cap-slider").min = String(CAP_SLIDER_MIN);
  $("#cap-slider").step = "0.01";
  $("#cap-slider").value = String(Math.min(
    CAP_SLIDER_MAX, Math.max(CAP_SLIDER_MIN, current)));
  $("#cap-slider-val").textContent = fmtCost(current);
  $("#cap-hard-max").textContent = fmtCost(CAP_SLIDER_MAX);
  $("#cap-error").textContent = "";
  $("#cap-error").hidden = true;
  pop.hidden = false;
  $("#cap-text").focus();
  $("#cap-text").select();
}

function closeCapPopover() {
  $("#cap-popover").hidden = true;
}

async function saveCap(raw) {
  const errEl = $("#cap-error");
  errEl.hidden = true;
  const v = Number(raw);
  if (!Number.isFinite(v) || v <= 0) {
    errEl.textContent = "Enter a positive dollar amount";
    errEl.hidden = false;
    return;
  }
  try {
    const data = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({ max_cost: v }),
    });
    backendSettings = data.settings || backendSettings;
    if (backendSettings && typeof backendSettings.max_cost === "number") {
      $("#spend-limit").textContent = `/ ${fmtCost(backendSettings.max_cost)}`;
    }
    closeCapPopover();
  } catch (e) {
    errEl.textContent = e.message;
    errEl.hidden = false;
  }
}

// ---- web fetch allowlist popover ------------------------------------------
// The fetch allowlist is a security boundary owned by harness/web.py; the UI
// only tunes the posture (enable / modify / disable) through POST
// /api/settings, which validates fail-closed. Blank hosts means "use the
// built-in defaults". Disabling the allowlist lets any PUBLIC https site be
// fetched -- the SSRF public-address guard still applies.
function openWebPopover() {
  const pop = $("#web-popover");
  if (!pop) return;
  const s = backendSettings || {};
  const enabled = typeof s.fetch_allowlist_enabled === "boolean"
    ? s.fetch_allowlist_enabled : true;
  $("#web-allowlist-enabled").checked = enabled;
  const hosts = Array.isArray(s.fetch_allowlist_hosts)
    ? s.fetch_allowlist_hosts.join(", ") : "";
  $("#web-allowlist-hosts").value = hosts;
  $("#web-allowlist-error").hidden = true;
  pop.hidden = false;
}

function closeWebPopover() {
  const pop = $("#web-popover");
  if (pop) pop.hidden = true;
}

async function saveWebAllowlist() {
  const errEl = $("#web-allowlist-error");
  errEl.hidden = true;
  const enabled = $("#web-allowlist-enabled").checked;
  const raw = $("#web-allowlist-hosts").value || "";
  const hosts = raw.split(",").map((h) => h.trim()).filter(Boolean);
  try {
    const data = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({
        fetch_allowlist_enabled: enabled,
        fetch_allowlist_hosts: hosts.join(","),
      }),
    });
    backendSettings = data.settings || backendSettings;
    closeWebPopover();
  } catch (e) {
    errEl.textContent = e.message;
    errEl.hidden = false;
  }
}

// ---- rankings (read-only mirror for contract pin) -------------------------
async function loadRankings() {
  try {
    const r = await api("/api/rankings");
    const out = $("#rankings-out") || document.createElement("div");
    if (!r.available) {
      out.innerHTML = `<div class="dim">${esc(r.error || r.note)}</div>`;
      return;
    }
    const rep = r.report;
    const w = rep.window || {};
    const head = `<div class="dim" style="margin:6px 0">report ${esc(r.latest)}` +
      ` · window ${esc(w.start || "?")} → ${esc(w.end || "?")} (${esc(String(w.days ?? "?"))} days)` +
      `${(r.reports || []).length > 1 ? ` · ${r.reports.length} report(s) on disk` : ""}</div>`;
    const rows = (rep.top || []).map((t) =>
      `<tr><td>${esc(t.slug)}</td><td class="mono">${esc(String(t.total_tokens ?? ""))}</td>` +
      `<td>${esc(t.trend || "")}</td></tr>`).join("");
    let html = head +
      `<h2>Top by traffic</h2>` +
      (rows ? `<table><tr><th>model</th><th>total tokens</th><th>trend</th></tr>${rows}</table>`
            : `<div class="dim">No ranked models in this report.</div>`);
    const ranked = rep.ranked_in_catalog || [];
    if (ranked.length) {
      html += `<h2>Ranked ∩ live catalog</h2><table><tr><th>slug</th><th>catalog id</th><th>tokens</th><th>trend</th></tr>` +
        ranked.map((c) => `<tr><td>${esc(c.slug)}</td><td>${esc(c.model_id)}</td>` +
          `<td class="mono">${esc(String(c.total_tokens ?? ""))}</td><td>${esc(c.trend || "")}</td></tr>`).join("") +
        `</table>`;
    }
    const proposed = rep.proposed_candidates || [];
    if (proposed.length) {
      html += `<h2>Proposed candidates (advisory)</h2><table><tr><th>catalog id</th><th>tokens</th><th>probe</th></tr>` +
        proposed.map((c) => {
          const p = c.probe;
          const verdict = p ? (p.ok ? `pass (${esc(p.detail)})` : `fail — ${esc(p.detail)}`) : "not probed";
          return `<tr><td>${esc(c.model_id)}</td><td class="mono">${esc(String(c.total_tokens ?? ""))}</td>` +
            `<td>${verdict}</td></tr>`;
        }).join("") + `</table>`;
    }
    out.innerHTML = html;
  } catch (e) {
    const out = $("#rankings-out");
    if (out) out.innerHTML = `<div class="dim">${esc(e.message)}</div>`;
  }
}

// ---- Driver NL intake (#273) -----------------------------------------------
// One-prompt plan, explicit confirm, execute with live step status. The plan
// preview renders synchronously on response (no awaits between fetch resolve
// and DOM update) so the card paints within the 500ms budget; execution
// status arrives through the existing /api/events poll of driver_step_*
// events for this plan id. Run Plan fires on click only -- no keyboard
// shortcut is wired to it.
function setupDriverNl() {
  const section = $("#driver-nl");
  if (!section) return;
  const input = $("#driver-nl-input");
  const planBtn = $("#btn-driver-nl-plan");
  const card = $("#driver-nl-card");
  const stepsEl = $("#driver-nl-steps");
  const runBtn = $("#btn-driver-nl-run");
  const cancelBtn = $("#btn-driver-nl-cancel");
  const statusEl = $("#driver-nl-status");
  let planId = null;
  let pollTimer = null;
  let lastSeq = 0;
  let liveEventLoss = false;

  const setStatus = (msg) => {
    statusEl.textContent = msg + (liveEventLoss
      ? " Live progress may be incomplete; the final step receipt is separate."
      : "");
  };

  function renderPlan(payload) {
    planId = payload.plan_id;
    stepsEl.innerHTML = "";
    for (const step of payload.plan || []) {
      const li = document.createElement("li");
      const name = document.createElement("strong");
      name.textContent = step.action;
      li.appendChild(name);
      const params = document.createElement("span");
      params.className = "driver-nl-params";
      params.textContent = " " + JSON.stringify(step.params || {});
      li.appendChild(params);
      const cls = document.createElement("span");
      cls.className = "driver-nl-class" +
        (step.class === "irreversible" ? " irreversible" : "");
      cls.textContent = step.class || "mutating";
      li.appendChild(cls);
      const state = document.createElement("span");
      state.className = "driver-nl-params";
      state.dataset.stepState = step.action;
      li.appendChild(state);
      stepsEl.appendChild(li);
    }
    card.hidden = false;
    runBtn.disabled = false;
    setStatus("Plan ready — review each step, then Run Plan.");
  }

  function markStep(action, ok, detail) {
    const slots = stepsEl.querySelectorAll("[data-step-state]");
    for (const slot of slots) {
      if (slot.dataset.stepState === action && !slot.dataset.done) {
        slot.dataset.done = "1";
        slot.textContent = ok ? " ✓" : " ▲ " + (detail || "refused");
        return;
      }
    }
  }

  function stopPolling() {
    if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
  }

  // Live status: while the run request is in flight, poll the existing
  // event bus for this plan's driver_step_* events and mark steps as they
  // land. The final response replays the same steps; markStep is idempotent
  // (a marked slot is never overwritten), so the replay only fills gaps.
  async function pollOnce() {
    let data;
    try {
      data = await api(`/api/events?after=${lastSeq}`);
    } catch (_e) { return; }
    if (Number.isSafeInteger(data.last_seq)) lastSeq = Math.max(lastSeq, data.last_seq);
    if (data.gap && !liveEventLoss) {
      liveEventLoss = true;
      setStatus("Running…");
    }
    for (const ev of data.events || []) {
      if (!ev || ev.task_id !== planId) continue;
      if (ev.event_payload_truncated) {
        if (!liveEventLoss) {
          liveEventLoss = true;
          setStatus("Running…");
        }
        continue;
      }
      if (ev.type === "driver_step_complete") {
        markStep(ev.target, ev.ok, ev.reason || ev.detail);
      }
    }
  }

  function startPolling() {
    stopPolling();
    pollTimer = setInterval(() => { pollOnce(); }, 1000);
  }

  planBtn.addEventListener("click", async () => {
    const text = (input.value || "").trim();
    if (!text) { setStatus("Type an instruction first."); return; }
    planBtn.disabled = true;
    setStatus("Planning…");
    card.hidden = true;
    try {
      const payload = await api("/api/driver/nl", {
        method: "POST",
        body: JSON.stringify({ input: text }),
      });
      if (payload.status !== "plan") throw new Error("unexpected plan reply");
      lastSeq = 0;
      liveEventLoss = false;
      renderPlan(payload);
    } catch (e) {
      setStatus(e.message || "Planning failed.");
    } finally {
      planBtn.disabled = false;
    }
  });

  runBtn.addEventListener("click", async () => {
    if (!planId) return;
    runBtn.disabled = true;
    setStatus("Running…");
    startPolling();
    try {
      const payload = await api("/api/driver/nl", {
        method: "POST",
        body: JSON.stringify({ plan_id: planId, confirm: true }),
      });
      for (const step of payload.steps || []) {
        markStep(step.action, step.ok, step.detail);
      }
      const label = { done: "Done.", cancelled: "Cancelled.",
        stopped: "Stopped at the first failed step." }[payload.status];
      setStatus(label || ("Finished: " + payload.status));
    } catch (e) {
      setStatus(e.message || "Execution failed.");
    } finally {
      runBtn.disabled = false;
      stopPolling();
    }
  });

  cancelBtn.addEventListener("click", async () => {
    if (!planId) return;
    try {
      await api("/api/driver/nl", {
        method: "POST",
        body: JSON.stringify({ cancel_plan: planId }),
      });
      setStatus("Cancellation requested — running steps stop between steps.");
    } catch (e) {
      setStatus(e.message || "Cancel failed.");
    }
  });
}
