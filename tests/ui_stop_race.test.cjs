const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

test("Stop clicked before /api/chat returns is sent once the run ID arrives", async () => {
  const handlers = new Map();
  const makeElement = () => ({
    hidden: false,
    disabled: false,
    title: "",
    value: "",
    style: {},
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn; },
    appendChild() {},
    focus() {},
  });
  const elements = new Map([
    ["#welcome-hero", makeElement()],
    ["#prompt-input", makeElement()],
    ["#chat-form", makeElement()],
    ["#btn-stop", makeElement()],
    ["#chat-feed", makeElement()],
  ]);
  const storage = new Map();
  const localStorage = {
    getItem(key) { return storage.get(key) ?? null; },
    setItem(key, value) { storage.set(key, String(value)); },
    removeItem(key) { storage.delete(key); },
  };
  const sessionStorage = {
    getItem(key) { return storage.get(key) ?? null; },
    setItem(key, value) { storage.set(key, String(value)); },
    removeItem(key) { storage.delete(key); },
  };
  const window = { addEventListener(type, fn) { handlers.set(type, fn); } };
  const document = {
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, makeElement());
      return elements.get(selector);
    },
    querySelectorAll() { return []; },
    getElementById(id) { return this.querySelector(`#${id}`); },
    createElement() { return makeElement(); },
  };
  const context = vm.createContext({ window, document, localStorage, sessionStorage, console,
    setInterval() { return 1; }, clearInterval() {} });
  const appPath = path.join(__dirname, "..", "harness", "ui", "app.js");
  const app = fs.readFileSync(appPath, "utf8");
  vm.runInContext(app + `
    window.__test = {
      setup: setupInputHandlers,
      submit: submitPrompt,
      setApi(fn) { api = fn; },
      setHooks(hooks) {
        appendUserMessage = hooks.appendUserMessage;
        createAgentMessageCard = hooks.createAgentMessageCard;
        scrollToBottom = hooks.scrollToBottom;
        setInFlight = hooks.setInFlight;
        if (hooks.pollExecution) pollExecution = hooks.pollExecution;
      },
      poll: pollExecution,
      cancel: requestRunCancellation,
      setRunState(runId, agentMsg, generation) {
        currentRunId = runId;
        activeAgentMessage = agentMsg;
        runGeneration = generation;
      },
      state() { return { currentRunId, activeAgentMessage }; },
    };
  `, context);

  const calls = [];
  let resolveChat;
  window.__test.setApi((url) => {
    calls.push(url);
    if (url === "/api/chat") return new Promise((resolve) => { resolveChat = resolve; });
    if (url.endsWith("/cancel")) return Promise.resolve({ cancel_requested: true });
    throw new Error(`unexpected API request ${url}`);
  });
  const card = {
    card: {}, stepper: {}, body: {}, stepperBody: {},
    stepperTitleText: { textContent: "" }, activeRequests: {},
  };
  window.__test.setHooks({
    appendUserMessage() {},
    createAgentMessageCard() { return card; },
    scrollToBottom() {},
    setInFlight() {},
    pollExecution(runId) { calls.push(`poll:${runId}`); },
  });
  window.__test.setup();

  const submit = window.__test.submit("simple prompt");
  assert.deepEqual(calls, ["/api/chat"]);
  await elements.get("#btn-stop").listeners.click();
  assert.equal(window.__test.state().activeAgentMessage.stopRequested, true);
  assert.deepEqual(calls, ["/api/chat"], "stop is queued before the run ID exists");

  resolveChat({ id: "run-42" });
  await submit;
  assert.deepEqual(calls, ["/api/chat", "/api/runs/run-42/cancel", "poll:run-42"]);
});

test("polls never overlap and late run-A callbacks cannot touch run B", async () => {
  const makeElement = () => ({
    hidden: false, disabled: false, title: "", value: "", style: {},
    addEventListener() {}, appendChild() {}, focus() {},
  });
  const elements = new Map();
  const document = {
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, makeElement());
      return elements.get(selector);
    },
    querySelectorAll() { return []; },
    getElementById(id) { return this.querySelector(`#${id}`); },
    createElement() { return makeElement(); },
  };
  const timers = new Map();
  let nextTimer = 0;
  const intervals = [];
  const window = { addEventListener() {} };
  const context = vm.createContext({
    window, document,
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    console,
    setTimeout(fn) { const id = `timer-${++nextTimer}`; timers.set(id, fn); return id; },
    clearTimeout(id) { timers.delete(id); },
    setInterval(fn) { intervals.push(fn); return `interval-${intervals.length}`; },
    clearInterval() {},
  });
  const appPath = path.join(__dirname, "..", "harness", "ui", "app.js");
  vm.runInContext(fs.readFileSync(appPath, "utf8") + `
    handleLiveEvent = () => {};
    pollSpend = () => {};
    renderFinalResult = () => {};
    refreshSessionList = () => {};
    setInFlight = () => {};
    window.__test = {
      poll: pollExecution,
      cancel: requestRunCancellation,
      setApi(fn) { api = fn; },
      setRunState(runId, agentMsg, generation) {
        currentRunId = runId;
        activeAgentMessage = agentMsg;
        runGeneration = generation;
      },
      state() { return { currentRunId, activeAgentMessage }; },
    };
  `, context);

  let resolveEventsA;
  let resolveResultA;
  let resolveCancelA;
  let resolveEventsB;
  let resolveResultB;
  const urls = [];
  window.__test.setApi((url) => {
    urls.push(url);
    if (url === "/api/runs/A/events?after=0") return new Promise((resolve) => { resolveEventsA = resolve; });
    if (url === "/api/runs/A/result") return new Promise((resolve) => { resolveResultA = resolve; });
    if (url === "/api/runs/A/cancel") return new Promise((resolve) => { resolveCancelA = resolve; });
    if (url === "/api/runs/B/events?after=0") return new Promise((resolve) => { resolveEventsB = resolve; });
    if (url === "/api/runs/B/result") return new Promise((resolve) => { resolveResultB = resolve; });
    throw new Error(`unexpected API request ${url}`);
  });
  const messageA = { stopRequested: false, activeRequests: {}, activeRequestAt: null,
    stepperTitleText: { textContent: "" } };
  const messageB = { stopRequested: false, activeRequests: {}, activeRequestAt: null,
    stepperTitleText: { textContent: "" } };

  window.__test.setRunState("A", messageA, 1);
  window.__test.poll("A", messageA, 1);
  const lateCancel = window.__test.cancel("A", messageA);
  assert.deepEqual(urls, ["/api/runs/A/events?after=0", "/api/runs/A/cancel"]);
  assert.equal(intervals.length, 0, "polling must not use overlapping interval ticks");
  assert.equal(timers.size, 0, "the next poll waits for the active request to finish");

  resolveEventsA({ events: [] });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(urls.at(-1), "/api/runs/A/result");
  resolveResultA({ status: "completed" });
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(window.__test.state().currentRunId, null);

  window.__test.setRunState("B", messageB, 2);
  window.__test.poll("B", messageB, 2);
  resolveCancelA({ cancel_requested: true });
  await lateCancel;
  resolveEventsB({ events: [] });
  await new Promise((resolve) => setImmediate(resolve));
  resolveResultB({ status: "running" });
  await new Promise((resolve) => setImmediate(resolve));

  assert.equal(window.__test.state().currentRunId, "B");
  assert.equal(window.__test.state().activeAgentMessage, messageB);
  assert.equal(messageB.stopRequested, false);
  assert.equal(timers.size, 1, "run B keeps its own scheduled poll");
});

test("renderFinalResult displays provider spend limit notice and billed amount", () => {
  const elements = new Map([
    ["#consent-banner", { hidden: false }],
  ]);
  const document = {
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, { hidden: false, textContent: "", style: {} });
      return elements.get(selector);
    },
    querySelectorAll() { return []; },
    getElementById(id) { return this.querySelector(`#${id}`); },
    createElement(tag) {
      return { tag, className: "", innerHTML: "", style: {}, appendChild() {} };
    },
  };
  const window = { addEventListener() {} };
  const localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
  const context = vm.createContext({
    window, document, localStorage,
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    console, setInterval() {}, clearInterval() {},
  });
  const appPath = path.join(__dirname, "..", "harness", "ui", "app.js");
  const app = fs.readFileSync(appPath, "utf8");
  vm.runInContext(app + `
    window.__test = {
      renderFinalResult,
    };
  `, context);

  const children = [];
  const agentMsg = {
    spinner: { hidden: false },
    stepperTitleText: { textContent: "" },
    body: {
      innerHTML: "",
      appendChild(el) { children.push(el); },
    },
  };

  const runRecord = {
    status: "error",
    error_kind: "provider_spend_limit",
    error: "Upstream provider spend limit exhausted (HTTP 402).",
    known_cost_usd: 0.000015,
  };

  window.__test.renderFinalResult(runRecord, agentMsg);
  assert.equal(agentMsg.spinner.hidden, true);
  assert.equal(agentMsg.stepperTitleText.textContent, "Execution stopped");
  assert.match(agentMsg.body.innerHTML, /provider_spend_limit/);
  assert.match(agentMsg.body.innerHTML, /Upstream provider spend limit exhausted/);
  assert.equal(children.length, 1);
  assert.equal(children[0].className, "deferred-note");
  assert.match(children[0].innerHTML, /Stopped: provider spend limit/);
  assert.match(children[0].innerHTML, /Known billed usage: \$0\.000015/);
});

test("live phases show real running and done states without a timer", () => {
  const makeEl = (tag) => {
    const el = {
      tag, className: "", textContent: "", hidden: false, style: {}, children: [],
      appendChild(child) { this.children.push(child); },
      insertBefore(child) { this.children.unshift(child); },
    };
    Object.defineProperty(el, "innerHTML", {
      set(value) {
        this._html = value;
        this._icon = { textContent: "·" };
        this._label = { textContent: "" };
      },
      get() { return this._html || ""; },
    });
    el.querySelector = (selector) => {
      if (selector === ".step-icon") return el._icon || (el._icon = { textContent: "·" });
      if (selector === ".step-label") return el._label || (el._label = { textContent: "" });
      if (selector === "#chat-container") return el._container || (el._container = { scrollTop: 0, scrollHeight: 0 });
      return null;
    };
    return el;
  };
  const document = {
    querySelector() { return makeEl("div"); },
    querySelectorAll() { return []; },
    getElementById() { return makeEl("div"); },
    createElement(tag) { return makeEl(tag); },
  };
  const window = { addEventListener() {} };
  const localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
  const context = vm.createContext({
    window, document, localStorage,
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    console, setInterval() {}, clearInterval() {},
  });
  const appPath = path.join(__dirname, "..", "harness", "ui", "app.js");
  const app = fs.readFileSync(appPath, "utf8");
  vm.runInContext(app + `
    window.__test = { handleLiveEvent, updateActiveProviderProgress };
  `, context);

  const agentMsg = {
    stepper: { hidden: true },
    stepperBody: makeEl("div"),
    stepperTitleText: { textContent: "" },
    activeRequests: {},
    phaseList: null,
    phaseItems: {},
    stopRequested: false,
    card: null,
    aspectBar: null,
  };
  window.__test.handleLiveEvent({ type: "chat_turn_start" }, agentMsg);
  window.__test.handleLiveEvent({ type: "hourglass_request", intent: "edit", max_rounds: 1 }, agentMsg);
  window.__test.handleLiveEvent({ type: "chat_context", phase: "end", reused: false }, agentMsg);
  assert.equal(agentMsg.phaseItems["live:context"].row.className, "step-item done");
  assert.equal(agentMsg.phaseItems["live:context"].glyph.textContent, "✓");
  assert.equal(agentMsg.phaseItems["live:answer"].row.className, "step-item active");
  const legacyRowsBeforeModels = agentMsg.stepperBody.children.length;
  window.__test.handleLiveEvent({ type: "model_request_start", model: "test-model", request_id: "r1" }, agentMsg);
  window.__test.updateActiveProviderProgress(agentMsg);
  assert.match(agentMsg.stepperTitleText.textContent, /Waiting for test-model/);
  assert.doesNotMatch(agentMsg.stepperTitleText.textContent, /\d+s/);
  const modelPhase = agentMsg.phaseItems["live:model:r1"];
  assert.equal(modelPhase.row.className, "step-item active");
  window.__test.handleLiveEvent({ type: "model_request_start", model: "parallel-model", request_id: "r2" }, agentMsg);
  assert.equal(agentMsg.stepperBody.children.length, legacyRowsBeforeModels);
  assert.equal(agentMsg.phaseItems["live:model:r1"].row.className, "step-item active");
  assert.equal(agentMsg.phaseItems["live:model:r2"].row.className, "step-item active");
  assert.match(agentMsg.stepperTitleText.textContent, /2 provider requests/);
  window.__test.handleLiveEvent({ type: "model_request_end", model: "test-model", request_id: "r1", outcome: "response", http_status: 200, duration_s: 0.4 }, agentMsg);
  assert.equal(agentMsg.phaseItems["live:model:r1"].row.className, "step-item done");
  assert.equal(agentMsg.phaseItems["live:model:r1"].glyph.textContent, "✓");
  assert.equal(agentMsg.phaseItems["live:model:r2"].row.className, "step-item active");
  window.__test.handleLiveEvent({ type: "model_request_end", model: "parallel-model", request_id: "r2", outcome: "response", http_status: 200, duration_s: 0.6 }, agentMsg);
  assert.equal(agentMsg.phaseItems["live:model:r2"].row.className, "step-item done");
  assert.equal(agentMsg.stepperBody.children.length, legacyRowsBeforeModels);
  window.__test.handleLiveEvent({ type: "answer_judged", round: 1, status: "needs_iteration", confidence: 0.2, confidence_threshold: 0.7 }, agentMsg);
  assert.equal(agentMsg.phaseItems["live:answer"].label.textContent, "Answer needs revision");
  assert.equal(agentMsg.phaseItems["live:answer"].row.className, "step-item active");
  assert.equal(agentMsg.phaseItems["live:answer"].glyph.textContent, "⚠");
  assert.equal(agentMsg.stepperBody.children.length, legacyRowsBeforeModels);
  window.__test.handleLiveEvent({ type: "answer_judged", round: 2, status: "pass", confidence: 0.95, confidence_threshold: 0.7 }, agentMsg);
  assert.equal(agentMsg.phaseItems["live:answer"].row.className, "step-item done");
  assert.equal(agentMsg.phaseItems["live:answer"].label.textContent, "Answer ready");
  window.__test.handleLiveEvent({ type: "hourglass_complete", status: "ok" }, agentMsg);
  const donePhase = agentMsg.phaseItems["live:done"];
  assert.equal(donePhase.row.className, "step-item done");
  assert.equal(donePhase.glyph.textContent, "✓");
  assert.equal(donePhase.label.textContent, "Done");
  assert.equal(agentMsg.stepperTitleText.textContent, "Done");
  const stillActive = Object.keys(agentMsg.phaseItems)
    .filter((key) => key.startsWith("live:"))
    .filter((key) => agentMsg.phaseItems[key].row.className.includes("active"));
  assert.deepEqual(stillActive, []);
});

test("renderFinalResult never shows non-success outcomes as success", () => {
  const document = {
    querySelector() { return { hidden: false, textContent: "", style: {}, innerHTML: "", appendChild() {} }; },
    querySelectorAll() { return []; },
    getElementById(id) { return this.querySelector(`#${id}`); },
    createElement() { return { style: {}, className: "", innerHTML: "", appendChild() {} }; },
  };
  const window = { addEventListener() {} };
  const localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
  const context = vm.createContext({
    window, document, localStorage,
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    console, setInterval() {}, clearInterval() {},
  });
  const app = fs.readFileSync(path.join(__dirname, "..", "harness", "ui", "app.js"), "utf8");
  vm.runInContext(app + `window.__test = { renderFinalResult };`, context);
  const cases = [
    ["completed", "✓", "Execution complete"],
    ["complete", "✓", "Execution complete"],
    ["done", "✓", "Execution complete"],
    ["ok", "✓", "Execution complete"],
    ["deferred", "⏸", "Deferred"],
    ["refused", "✕", "Refused"],
    ["cancelled", "✕", "Execution cancelled"],
    ["awaiting_consent", "⏸", "Waiting for consent"],
    ["running", "⏸", "Still running"],
    ["error", "✕", "Execution stopped"],
    ["failed", "✕", "Execution stopped"],
  ];
  for (const [status, glyph, title] of cases) {
    const agentMsg = {
      spinner: { hidden: false },
      check: { hidden: true, textContent: "" },
      stepperTitleText: { textContent: "" },
      body: { innerHTML: "", appendChild() {} },
      footer: { innerHTML: "", hidden: true },
      card: { querySelector() { return null; }, appendChild() {} },
    };
    window.__test.renderFinalResult({ status, result: { status }, error: "detail" }, agentMsg);
    assert.equal(agentMsg.check.textContent, glyph, `${status} glyph`);
    assert.equal(agentMsg.stepperTitleText.textContent, title, `${status} title`);
  }
});

test("run_finished deferred uses deferred context and overall state, not success", () => {
  const makeEl = (tag) => {
    const el = {
      tag, className: "", textContent: "", hidden: false, style: {}, children: [],
      appendChild(child) { this.children.push(child); },
      insertBefore(child, ref) {
        const index = ref ? this.children.indexOf(ref) : -1;
        if (index >= 0) this.children.splice(index, 0, child);
        else this.children.unshift(child);
      },
    };
    Object.defineProperty(el, "innerHTML", {
      set(value) { this._html = value; this._icon = { textContent: "·" }; this._label = { textContent: "" }; },
      get() { return this._html || ""; },
    });
    el.querySelector = (selector) => {
      if (selector === ".step-icon") return el._icon || (el._icon = { textContent: "·" });
      if (selector === ".step-label") return el._label || (el._label = { textContent: "" });
      if (selector === "#chat-container") return { scrollTop: 0, scrollHeight: 0 };
      return null;
    };
    return el;
  };
  const document = {
    querySelector() { return makeEl("div"); },
    querySelectorAll() { return []; },
    getElementById() { return makeEl("div"); },
    createElement(tag) { return makeEl(tag); },
  };
  const window = { addEventListener() {} };
  const localStorage = { getItem() { return null; }, setItem() {}, removeItem() {} };
  const context = vm.createContext({
    window, document, localStorage,
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    console, setInterval() {}, clearInterval() {},
  });
  const app = fs.readFileSync(path.join(__dirname, "..", "harness", "ui", "app.js"), "utf8");
  vm.runInContext(app + `window.__test = { handleLiveEvent };`, context);
  const agentMsg = {
    stepper: { hidden: true },
    stepperBody: makeEl("div"),
    stepperTitleText: { textContent: "" },
    activeRequests: {},
    phaseList: null,
    phaseItems: {},
    stopRequested: false,
    card: null,
    aspectBar: null,
  };
  window.__test.handleLiveEvent({ type: "run_finished", status: "deferred" }, agentMsg);
  const done = agentMsg.phaseItems["live:done"];
  assert.equal(done.glyph.textContent, "⏸");
  assert.equal(done.label.textContent, "Deferred");
  assert.equal(done.row.className, "step-item");
  assert.equal(agentMsg.stepperTitleText.textContent, "Deferred");
  const terminalRow = agentMsg.stepperBody.children[agentMsg.stepperBody.children.length - 1];
  assert.equal(terminalRow.className, "step-item");
  assert.match(terminalRow.innerHTML, /step-icon">⏸/);
  assert.match(terminalRow.innerHTML, /Run deferred\./);
  assert.doesNotMatch(terminalRow.innerHTML, /step-icon">✓/);
});
