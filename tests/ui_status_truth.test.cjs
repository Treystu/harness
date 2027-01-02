const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const test = require("node:test");

function appContext(extra = "") {
  const elements = new Map();
  const makeElement = () => ({
    hidden: false, className: "", innerHTML: "", textContent: "",
    style: {}, dataset: {},
    children: [],
    appendChild(el) { this.children.push(el); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
  });
  const document = {
    querySelector(selector) {
      if (!elements.has(selector)) elements.set(selector, makeElement());
      return elements.get(selector);
    },
    querySelectorAll() { return []; },
    getElementById(id) { return this.querySelector(`#${id}`); },
    createElement() { return makeElement(); },
  };
  const window = { addEventListener() {} };
  const context = vm.createContext({
    window, document, console,
    localStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    sessionStorage: { getItem() { return null; }, setItem() {}, removeItem() {} },
    setInterval() { return 1; }, clearInterval() {}, setTimeout() { return 1; },
    clearTimeout() {},
  });
  const app = fs.readFileSync(path.join(__dirname, "..", "harness", "ui", "app.js"), "utf8");
  vm.runInContext(app + `
    window.__test = {
      renderFinalResult,
      handleLiveEvent,
      makeAgentMsg() {
        return {
          spinner: { hidden: false },
          stepper: { hidden: true },
          stepperBody: document.createElement("div"),
          stepperTitleText: { textContent: "" },
          body: document.createElement("div"),
          card: document.createElement("div"),
          footer: { innerHTML: "", hidden: true },
          activeRequests: {},
        };
      },
    };
    ${extra}
  `, context);
  return window.__test;
}

test("a running turn never reads finished, failed, stopped or delivered", () => {
  const testApi = appContext();
  const agentMsg = testApi.makeAgentMsg();
  testApi.renderFinalResult({ status: "running" }, agentMsg);
  assert.equal(agentMsg.stepperTitleText.textContent, "Still running");
  assert.doesNotMatch(agentMsg.body.innerHTML, /Completed\.|Execution complete|Execution stopped/);
  assert.match(agentMsg.body.innerHTML, /still running/i);
});

test("a missing status is unknown, not Execution complete / Completed.", () => {
  const testApi = appContext();
  const agentMsg = testApi.makeAgentMsg();
  testApi.renderFinalResult({}, agentMsg);
  assert.match(agentMsg.stepperTitleText.textContent, /unknown/i);
  assert.notEqual(agentMsg.stepperTitleText.textContent, "Execution complete");
  assert.doesNotMatch(agentMsg.body.innerHTML, /Completed\./);
});

test("refused before dispatch never reads done and keeps the reason", () => {
  const testApi = appContext();
  const agentMsg = testApi.makeAgentMsg();
  testApi.renderFinalResult({
    status: "refused",
    refused_before_dispatch: true,
    stop_reason: "budget cap refused before dispatch",
  }, agentMsg);
  assert.equal(agentMsg.stepperTitleText.textContent, "Refused before dispatch");
  assert.match(agentMsg.body.innerHTML, /budget cap/);
  assert.doesNotMatch(agentMsg.body.innerHTML, /Completed\.|Execution complete/);
});

test("an early-stopped run says why instead of Completed.", () => {
  const testApi = appContext();
  const agentMsg = testApi.makeAgentMsg();
  testApi.renderFinalResult({
    status: "max_steps_reached",
    stop_reason: "Driver stopped at the $0.05 cost cap after 2 step(s)",
    result: { status: "max_steps_reached" },
  }, agentMsg);
  assert.equal(agentMsg.stepperTitleText.textContent, "Stopped early");
  assert.match(agentMsg.body.innerHTML, /cost cap/);
  assert.doesNotMatch(agentMsg.body.innerHTML, /Completed\./);
});

test("recovered interrupted run reads interrupted, never Completed.", () => {
  const testApi = appContext();
  const agentMsg = testApi.makeAgentMsg();
  testApi.renderFinalResult({
    status: "interrupted",
    stop_reason: "no live owner: the process that started it is gone",
    next_step: "start a fresh request; nothing was replayed",
  }, agentMsg);
  assert.match(agentMsg.stepperTitleText.textContent, /Interrupted/);
  assert.match(agentMsg.body.innerHTML, /no live owner/);
  assert.doesNotMatch(agentMsg.body.innerHTML, /Completed\./);
});

test("deferred is not complete and names the reason", () => {
  const testApi = appContext();
  const agentMsg = testApi.makeAgentMsg();
  testApi.renderFinalResult({
    status: "deferred",
    result: { status: "deferred", defer_reason: "provider unreachable" },
  }, agentMsg);
  assert.match(agentMsg.stepperTitleText.textContent, /Deferred/);
  assert.notEqual(agentMsg.stepperTitleText.textContent, "Execution complete");
  assert.match(agentMsg.body.innerHTML, /provider unreachable/);
});

test("events report truthful status for deferred, failed, stopped and refused", () => {
  const testApi = appContext();
  let msg = testApi.makeAgentMsg();
  testApi.handleLiveEvent({ type: "simple_action_complete", status: "deferred", reason_code: "no_site_target" }, msg);
  assert.notEqual(msg.stepperTitleText.textContent, "Execution complete");
  assert.match(msg.stepperBody.children.at(-1).innerHTML, /not completed/);

  msg = testApi.makeAgentMsg();
  testApi.handleLiveEvent({ type: "script_end", status: "failed", exit_code: 2, duration_s: 0.1 }, msg);
  assert.equal(msg.stepperTitleText.textContent, "Script failed");

  msg = testApi.makeAgentMsg();
  testApi.handleLiveEvent({ type: "script_end", status: "cancelled", exit_code: null, duration_s: 0.1 }, msg);
  assert.equal(msg.stepperTitleText.textContent, "Script cancelled");

  msg = testApi.makeAgentMsg();
  testApi.handleLiveEvent({ type: "driver_step_complete", step: 1, ok: false, stopped_at: "capture", reason: "no_capture" }, msg);
  assert.match(msg.stepperBody.children.at(-1).innerHTML, /stopped/);
  assert.doesNotMatch(msg.stepperBody.children.at(-1).innerHTML, /complete/);

  msg = testApi.makeAgentMsg();
  testApi.handleLiveEvent({ type: "simple_request_complete", status: "deferred", refused_before_dispatch: true, stop_reason: "cap refused" }, msg);
  assert.equal(msg.stepperTitleText.textContent, "Refused before dispatch");
  assert.doesNotMatch(msg.stepperBody.children.at(-1).innerHTML, /complete/);
});
