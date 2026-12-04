const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const { test } = require("node:test");

function setup() {
  const nodes = new Map();
  const requests = [];
  const make = (tag, attrs = {}, ...children) => {
    const node = { tag, ...attrs, children, disabled: false, textContent: "",
      append(...items) { this.children.push(...items); },
      querySelectorAll(tag) {
        return this.children.flatMap(child => typeof child === "object"
          ? [...(child.tag === tag ? [child] : []), ...child.querySelectorAll(tag)] : []);
      },
    };
    if (attrs.id) nodes.set(attrs.id, node);
    return node;
  };
  const request = (url, body) => new Promise((resolve, reject) => requests.push({ url, body, resolve, reject }));
  const source = fs.readFileSync(path.join(__dirname, "../harness/ui/panes.js"), "utf8");
  // Exercise the real watch card independently of the other driver tools.
  const card = source.slice(source.indexOf("  // Laptop Driver Watch operator control card"),
    source.indexOf("  // Section 2: Unified Multi-Step Request Driver"));
  vm.runInNewContext(card, { $: make, root: make("main"), api: request, postJson: request });
  return { nodes, requests };
}

test("watch control errors are visible and buttons recover", async () => {
  const { nodes, requests } = setup();
  requests[0].resolve({ state: "stopped" });
  await new Promise(setImmediate);
  const result = nodes.get("btn-watch-start").onclick();
  assert.equal(nodes.get("btn-watch-start").disabled, true);
  assert.equal(nodes.get("btn-watch-stop").disabled, false);
  requests[1].reject(new Error("owner STOP is active"));
  await result;
  assert.match(nodes.get("driver-watch-error").textContent, /owner STOP is active/);
  assert.equal(nodes.get("btn-watch-start").disabled, false);
});

test("a late start response cannot overwrite a newer pending stop", async () => {
  const { nodes, requests } = setup();
  requests[0].resolve({ state: "stopped" });
  await new Promise(setImmediate);
  const start = nodes.get("btn-watch-start").onclick();
  const stop = nodes.get("btn-watch-stop").onclick();
  requests[2].resolve({ state: "stop-pending", status_detail: "pid 42 is still running",
    child_kill_refusal: "identity not proved", last_error: "tick failed" });
  await stop;
  assert.match(nodes.get("driver-watch-detail").textContent, /pid 42.*identity not proved.*tick failed/);
  requests[1].resolve({ state: "running" });
  await start;
  assert.equal(nodes.get("driver-watch-pill").textContent, "stop-pending");
  assert.equal(nodes.get("btn-watch-start").disabled, false);
});

test("refresh failures are handled without hiding the last known state", async () => {
  const { nodes, requests } = setup();
  requests[0].resolve({ state: "stop-pending", status_detail: "child remains alive" });
  await new Promise(setImmediate);
  const refresh = nodes.get("btn-watch-refresh").onclick();
  requests[1].reject(new Error("connection refused"));
  await refresh;
  assert.equal(nodes.get("driver-watch-pill").textContent, "stop-pending");
  assert.match(nodes.get("driver-watch-error").textContent, /Watch status failed: connection refused/);
  assert.equal(nodes.get("btn-watch-refresh").disabled, false);
});
