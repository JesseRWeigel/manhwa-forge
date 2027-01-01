const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const { test } = require("node:test");
const { runInNewContext } = require("node:vm");

const template = readFileSync(join(__dirname, "../src/manhwa_forge/templates/index.html"), "utf8");
const script = template.match(/<script>([\s\S]*?)<\/script>/)[1];

async function launch(status, nextStartError, {streamConstructionFails = false, rejectNextStart = false, recoverable = false, retryStatus = 429, confirmForget = false} = {}) {
  const elements = new Map();
  const requests = [];
  const saved = new Map();
  function element(id) {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {
        style: {}, value: "fixture", listeners: {},
        classList: {add: x => classes.add(x), remove: x => classes.delete(x), contains: x => classes.has(x)},
        addEventListener(name, fn) { this.listeners[name] = fn; },
      });
    }
    return elements.get(id);
  }
  let stream;
  let starts = 0;
  const startStates = [];
  const startSignals = [];
  const timeoutBudgets = [];
  let lookups = 0;
  const waits = [];
  let release;
  class FakeEventSource {
    static CLOSED = 2;
    constructor() {
      if (streamConstructionFails) throw new Error("SSE unavailable in this view");
      stream = this; this.listeners = {}; this.readyState = 1;
    }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    close() { this.readyState = 2; }
  }
  function node(tag) {
    return {
      tag, children: [],
      appendChild(child) { this.children.push(child); },
      removeChild(child) { this.children.splice(this.children.indexOf(child), 1); },
      get firstChild() { return this.children[0]; },
    };
  }
  const grid = node("div");
  elements.set("grid", grid);
  runInNewContext(script, {
    document: {
      getElementById: id => id.startsWith("slot-") ? grid.children.find(slot => slot.id === id) : element(id),
      createElement: node,
    },
    EventSource: FakeEventSource,
    confirm: () => confirmForget,
    sessionStorage: {
      setItem: (key, value) => saved.set(key, value),
      getItem: key => saved.get(key) ?? null,
      removeItem: key => saved.delete(key),
    },
    crypto: recoverable ? {getRandomValues(bytes) {
      bytes.set(starts === 0 ? [0xd9,0xc1,0xf2,0x40,0x9a,0xa2] : starts === 1 ? [1,2,3,4,5,6] : [7,8,9,10,11,12]);
      return bytes;
    }} : undefined,
    AbortSignal: {timeout(ms) { timeoutBudgets.push(ms); return AbortSignal.timeout(ms); }},
    setTimeout(fn, ms) { waits.push(ms); release = fn; return fn; },
    clearTimeout(fn) { if (release === fn) release = undefined; },
    fetch: async (url, options) => {
      requests.push(url);
      if (url === "/api/generate") {
        if (recoverable) assert.equal(JSON.parse(options.body).job_id,
          starts === 0 ? "d9c1f2409aa2" : "010203040506");
        startStates.push(element("statusPill").textContent);
        startSignals.push(options?.signal);
        if (starts === 1 && rejectNextStart) { ++starts; throw new DOMException("Timed out", "TimeoutError"); }
        if (++starts > 1 && nextStartError) {
          return {ok: false, status: retryStatus, json: async () => ({error: nextStartError})};
        }
        return {ok: true, json: async () => ({job_id: recoverable ? JSON.parse(options.body).job_id : "d9c1f2409aa2"})};
      }
      const value = Array.isArray(status) ? status[Math.min(lookups++, status.length - 1)] : status;
      if (value === "unreachable") throw new Error("offline");
      return {ok: value !== "missing", status: value === "missing" ? 404 : 200, json: async () => ({status: value})};
    },
  });
  await element("f").listeners.submit({preventDefault() {}});
  return {element, stream, requests, saved, waits, startStates, startSignals, timeoutBudgets, hasTimer: () => release !== undefined, advance: async () => {
    assert.equal(typeof release, "function");
    const ready = release; release = undefined; ready();
    await new Promise(setImmediate);
  }};
}

test("a closed stream recovers a chapter already marked done", async () => {
  const {element, stream, requests} = await launch("done");
  stream.close();
  await stream.listeners.error({});
  assert.deepEqual(requests, ["/api/generate", "/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("statusPill").textContent, "done");
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("finalBox").classList.contains("active"), true);
  assert.equal(element("go").disabled, false);
});

test("an interrupted render is not shown as done", async () => {
  const {element, stream} = await launch("interrupted");
  stream.close();
  await stream.listeners.error({});
  assert.match(element("errBox").textContent, /interrupted/i);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.equal(element("go").disabled, false);
});

test("a reconnecting stream performs no fallback request", async () => {
  const {element, stream, requests} = await launch("done");
  stream.readyState = 0;
  await stream.listeners.error({});
  assert.deepEqual(requests, ["/api/generate"]);
  assert.equal(element("go").disabled, true);
});

test("ongoing reconnect errors fall back to status once instead of locking generation", async () => {
  const page = await launch("done");
  const {stream, element, requests, waits} = page;
  stream.readyState = 0;
  await stream.listeners.error({});
  await stream.listeners.error({});
  assert.deepEqual(requests, ["/api/generate"]);
  assert.deepEqual(waits, [15000]);
  assert.equal(element("go").disabled, true);
  await page.advance();
  assert.equal(stream.readyState, 2);
  assert.deepEqual(requests, ["/api/generate", "/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
});

test("a reopened stream cancels fallback and keeps listening for completion", async () => {
  const page = await launch("done");
  const {stream, element, requests} = page;
  stream.readyState = 0;
  await stream.listeners.error({});
  assert.equal(page.hasTimer(), true);
  stream.readyState = 1;
  stream.listeners.open({});
  assert.equal(page.hasTimer(), false);
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  assert.deepEqual(requests, ["/api/generate"]);
  assert.equal(element("finalBox").classList.contains("active"), true);
});

test("replayed progress after reconnect does not duplicate panels or lose previews", async () => {
  const {element, stream, requests, hasTimer} = await launch("done");
  const event = (name, body) => stream.listeners[name]({data: JSON.stringify(body)});
  const script = {title: "Fictional chapter", synopsis: "Synthetic", style: "ink", n_panels: 2};
  const panel = idx => ({idx, url: `/api/image/d9c1f2409aa2/panels/panel_0${idx}.png`, total: 2});
  const grid = element("grid");

  event("script", script);
  event("panel", panel(0));
  assert.equal(element("statusPill").textContent, "1 / 2");
  const existingSlot = grid.children[0];
  const existingImage = existingSlot.children[1];

  stream.readyState = 0;
  await stream.listeners.error({});
  assert.equal(hasTimer(), true);
  stream.readyState = 1;
  stream.listeners.open({});
  assert.equal(hasTimer(), false);
  // If a reconnect arrives without its resume cursor, the Flask endpoint
  // emits the original script and panel again before the new panel.
  event("script", script);
  event("panel", panel(0));
  assert.equal(grid.children.length, 2);
  assert.equal(grid.children[0], existingSlot);
  assert.deepEqual(existingSlot.children.slice(1), [existingImage]);
  assert.equal(element("statusPill").textContent, "1 / 2");

  event("panel", panel(1));
  assert.equal(grid.children[1].children[1].src, panel(1).url);
  assert.equal(element("statusPill").textContent, "2 / 2");
  event("done", {url: "/api/image/d9c1f2409aa2/chapter.png"});
  assert.equal(element("finalBox").classList.contains("active"), true);
  assert.deepEqual(requests, ["/api/generate"]);
});

test("a terminal render event cancels any pending reconnect fallback", async () => {
  const page = await launch("done");
  const {stream, element, requests} = page;
  stream.readyState = 0;
  await stream.listeners.error({});
  assert.equal(page.hasTimer(), true);
  await stream.listeners.error({data: '{"message":"render fixture failed"}'});
  assert.equal(page.hasTimer(), false);
  assert.deepEqual(requests, ["/api/generate"]);
  assert.equal(element("errBox").textContent, "render fixture failed");
  assert.equal(element("go").disabled, false);
});

test("an initially unreachable status can recover without a refresh or duplicate render", async () => {
  const {element, stream, requests, waits, advance} = await launch(["unreachable", "done"]);
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  assert.equal(element("go").disabled, true);
  await element("f").listeners.submit({preventDefault() {}});
  await advance(); await recovery;
  assert.deepEqual(waits, [5000]);
  assert.deepEqual(requests, ["/api/generate", "/api/jobs/d9c1f2409aa2", "/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("statusPill").textContent, "done");
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
});

test("an unreachable status remains visibly uncertain", async () => {
  const {element, stream, requests, waits, advance} = await launch("unreachable");
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  await advance(); await advance(); await recovery;
  assert.deepEqual(waits, [5000, 5000]);
  assert.deepEqual(requests, ["/api/generate", ...Array(3).fill("/api/jobs/d9c1f2409aa2")]);
  assert.match(element("errBox").textContent, /may still be running/i);
  assert.equal(element("go").disabled, false);
});

test("a structured render error is shown directly without a status lookup", async () => {
  const {element, stream, requests} = await launch("done");
  await stream.listeners.error({data: '{"message":"render fixture failed"}'});
  await stream.listeners.error({});
  assert.deepEqual(requests, ["/api/generate"]);
  assert.equal(element("errBox").textContent, "render fixture failed");
  assert.equal(element("statusPill").textContent, "error");
  assert.equal(element("go").disabled, false);
});

test("a rejected new render keeps the preceding chapter available", async () => {
  const {element, stream, startStates} = await launch("done", "A render is already running.");
  stream.listeners.done({data: '{"url":"/api/image/previous/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(element("finalBox").classList.contains("active"), true);
  assert.equal(element("finalLink").href, "/api/image/previous/chapter.png");
  assert.deepEqual(startStates, ["starting render…", "starting render…"]);
  assert.equal(element("statusPill").textContent, "done");
  assert.equal(element("statusPill").classList.contains("ok"), true);
  assert.match(element("errBox").textContent, /^Failed to start: .*already running/);
  assert.equal(element("go").disabled, false);
});

test("a successful new render clears the preceding chapter", async () => {
  const {element, stream} = await launch("done");
  stream.listeners.done({data: '{"url":"/api/image/previous/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.equal(element("statusPill").textContent, "rendering…");
  assert.equal(element("go").disabled, true);
});

test("another submit while rendering does not send a second POST", async () => {
  const {element, requests} = await launch("done");
  await element("f").listeners.submit({preventDefault() {}});
  assert.deepEqual(requests, ["/api/generate"]);
});

test("expired progress recovers a completed chapter without another render", async () => {
  const {element, stream, requests} = await launch("done");
  await stream.listeners["progress-expired"]?.({data: '{"message":"history expired"}'});
  await stream.listeners.error({});
  assert.deepEqual(requests, ["/api/generate", "/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("statusPill").textContent, "done");
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
});

test("expired progress keeps following a running render, even across a short network failure", async () => {
  const {element, stream, requests, waits, advance} = await launch(["running", "unreachable", "done"]);
  const recovery = stream.listeners["progress-expired"]?.({});
  await new Promise(setImmediate);
  assert.equal(element("go").disabled, true);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.match(element("statusPill").textContent, /checking/i);
  await stream.listeners.error({});
  await element("f").listeners.submit({preventDefault() {}});
  await advance(); await advance(); await recovery;
  assert.deepEqual(waits, [5000, 5000]);
  assert.deepEqual(requests, ["/api/generate", ...Array(3).fill("/api/jobs/d9c1f2409aa2")]);
  assert.equal(element("statusPill").textContent, "done");
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
});

test("status checks stop when a previously running render is interrupted", async () => {
  const {element, stream, requests, waits, advance} = await launch(["pending", "interrupted"]);
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  await advance(); await recovery;
  assert.deepEqual(waits, [5000]);
  assert.equal(requests.length, 3);
  assert.match(element("errBox").textContent, /interrupted/i);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.equal(element("go").disabled, false);
});

test("a running render that outlasts recovery stays uncertain and stops polling", async () => {
  const {element, stream, requests, waits, advance} = await launch("running");
  const recovery = stream.listeners["progress-expired"]?.({});
  await new Promise(setImmediate);
  for (let i = 0; i < 120; ++i) await advance();
  await recovery;
  assert.equal(waits.length, 120);
  assert.equal(requests.length, 122);
  assert.equal(element("statusPill").textContent, "disconnected");
  assert.match(element("errBox").textContent, /may still be running/i);
  assert.equal(element("go").disabled, false);
});

async function restoredPage(status, storedId = "d9c1f2409aa2", pendingId = null) {
  const requests = [], elements = new Map();
  let stored = storedId;
  let stream;
  let lookups = 0;
  const waits = [];
  let release;
  function element(id) {
    if (!elements.has(id)) {
      const classes = new Set();
      elements.set(id, {
        style: {}, listeners: {},
        classList: {add: x => classes.add(x), remove: x => classes.delete(x), contains: x => classes.has(x)},
        addEventListener(name, fn) { this.listeners[name] = fn; },
      });
    }
    return elements.get(id);
  }
  class FakeEventSource {
    constructor(url) { requests.push(url); stream = this; this.listeners = {}; }
    addEventListener(name, fn) { this.listeners[name] = fn; }
    close() {}
  }
  runInNewContext(script, {
    document: {getElementById: element},
    sessionStorage: {
      getItem: key => key === "manhwa-forge:last-job" ? stored : pendingId,
      removeItem: key => { if (key === "manhwa-forge:last-job") stored = null; else pendingId = null; },
      setItem: (key, value) => { if (key === "manhwa-forge:last-job") stored = value; else pendingId = value; },
    },
    EventSource: FakeEventSource,
    AbortSignal,
    setTimeout(fn, ms) { waits.push(ms); release = fn; },
    fetch: async url => {
      requests.push(url);
      const value = Array.isArray(status) ? status[Math.min(lookups++, status.length - 1)] : status;
      if (value === "unreachable") throw new Error("offline");
      return {ok: value !== "missing", status: value === "missing" ? 404 : 200, json: async () => ({status: value})};
    },
  });
  await new Promise(setImmediate);
  return {element, requests, waits, get stream() { return stream; }, get stored() { return stored; }, advance: async () => {
    assert.equal(typeof release, "function");
    const ready = release; release = undefined; ready();
    await new Promise(setImmediate);
  }};
}

test("refresh restores a completed chapter without starting another render", async () => {
  const {element, requests, stored} = await restoredPage("done");
  assert.deepEqual(requests, ["/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("finalBox").classList.contains("active"), true);
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
  assert.equal(stored, "d9c1f2409aa2");
});

test("refresh reconnects to running progress and keeps submission disabled", async () => {
  const {element, requests, stream} = await restoredPage("running");
  assert.deepEqual(requests, ["/api/jobs/d9c1f2409aa2", "/api/stream/d9c1f2409aa2"]);
  assert.equal(element("go").disabled, true);
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  assert.equal(element("finalBox").classList.contains("active"), true);
  assert.equal(element("go").disabled, false);
});

test("refresh forgets an unknown job without inventing a render failure", async () => {
  const {element, requests, stored} = await restoredPage("missing");
  assert.deepEqual(requests, ["/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("errBox").classList.contains("active"), false);
  assert.equal(element("go").disabled, false);
  assert.equal(stored, null);
});

test("refresh will not query an invalid stored job ID", async () => {
  const {requests, stored} = await restoredPage("done", "../invalid");
  assert.deepEqual(requests, []);
  assert.equal(stored, null);
});

test("refresh retries temporary status failures, then resumes the same running job", async () => {
  const page = await restoredPage(["unreachable", "unreachable", "running"]);
  assert.equal(page.element("go").disabled, true);
  await page.element("f").listeners.submit({preventDefault() {}});
  assert.deepEqual(page.requests, ["/api/jobs/d9c1f2409aa2"]);
  await page.advance(); await page.advance();
  assert.deepEqual(page.waits, [5000, 5000]);
  assert.deepEqual(page.requests, [
    ...Array(3).fill("/api/jobs/d9c1f2409aa2"), "/api/stream/d9c1f2409aa2",
  ]);
  assert.equal(page.element("go").disabled, true);
  page.stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  assert.equal(page.element("finalBox").classList.contains("active"), true);
  assert.equal(page.element("go").disabled, false);
});

test("refresh can restore a completed chapter after a temporary status failure", async () => {
  const page = await restoredPage(["unreachable", "done"]);
  assert.equal(page.element("go").disabled, true);
  await page.advance();
  assert.deepEqual(page.waits, [5000]);
  assert.deepEqual(page.requests, Array(2).fill("/api/jobs/d9c1f2409aa2"));
  assert.equal(page.element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(page.element("go").disabled, false);
});

test("refresh gives up after bounded retries, without discarding the job ID", async () => {
  const page = await restoredPage("unreachable");
  assert.equal(page.element("go").disabled, true);
  await page.advance(); await page.advance();
  assert.deepEqual(page.waits, [5000, 5000]);
  assert.deepEqual(page.requests, Array(3).fill("/api/jobs/d9c1f2409aa2"));
  assert.match(page.element("errBox").textContent, /may still be running/i);
  assert.equal(page.element("go").disabled, false);
  assert.equal(page.stored, "d9c1f2409aa2");
});

test("an accepted render stores only its ID in the tab and a rejection preserves it", async () => {
  const {element, stream, saved} = await launch("done", "A render is already running.");
  assert.deepEqual([...saved], [["manhwa-forge:last-job", "d9c1f2409aa2"]]);
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.deepEqual([...saved], [["manhwa-forge:last-job", "d9c1f2409aa2"]]);
});

test("a render is recovered by status when the event stream cannot be opened", async () => {
  const {element, stream, requests, saved, waits, advance} =
    await launch(["running", "done"], undefined, {streamConstructionFails: true});
  await new Promise(setImmediate);
  assert.equal(stream, undefined);
  assert.equal(element("go").disabled, true);
  assert.equal(saved.get("manhwa-forge:last-job"), "d9c1f2409aa2");
  assert.equal(element("statusPill").textContent, "checking render…");
  await element("f").listeners.submit({preventDefault() {}});
  await advance();
  assert.deepEqual(waits, [5000]);
  assert.deepEqual(requests, ["/api/generate", "/api/jobs/d9c1f2409aa2", "/api/jobs/d9c1f2409aa2"]);
  assert.equal(element("statusPill").textContent, "done");
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
});

test("check status recovers a disconnected job without generating or reloading", async () => {
  assert.match(template, /<button id="checkStatus"[^>]*type="button"[^>]*hidden/);
  const {element, stream, requests, advance} = await launch(
    ["unreachable", "unreachable", "unreachable", "running", "unreachable", "done"]
  );
  stream.listeners.script({data: '{"n_panels":1}'});
  stream.listeners.panel({data: '{"idx":0,"url":"/synthetic-panel.png"}'});
  const preview = element("grid").firstChild.children[1];
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  await advance(); await advance(); await recovery;
  const retry = element("checkStatus");
  assert.equal(retry.hidden, false);

  const checking = retry.listeners.click();
  await retry.listeners.click();
  await element("f").listeners.submit({preventDefault() {}});
  await new Promise(setImmediate);
  assert.equal(element("go").disabled, true);
  assert.equal(retry.hidden, true);
  await advance(); await advance(); await checking;
  assert.equal(retry.hidden, true);
  assert.equal(element("grid").firstChild.children[1], preview);
  assert.equal(element("errBox").classList.contains("active"), false);
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(element("go").disabled, false);
  assert.deepEqual(requests, ["/api/generate", ...Array(6).fill("/api/jobs/d9c1f2409aa2")]);
});

test("manual following remains bounded and offers another check if the job is still active", async () => {
  const {element, stream, requests, advance} = await launch(
    ["unreachable", "unreachable", "unreachable", "pending", "running"]
  );
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  await advance(); await advance(); await recovery;

  const retry = element("checkStatus");
  const checking = retry.listeners.click();
  await new Promise(setImmediate);
  for (let i = 0; i < 120; ++i) await advance();
  await checking;

  assert.equal(retry.hidden, false);
  assert.equal(retry.disabled, false);
  assert.equal(element("go").disabled, false);
  assert.equal(element("statusPill").textContent, "disconnected");
  assert.match(element("errBox").textContent, /may still be running/i);
  assert.deepEqual(requests, ["/api/generate", ...Array(124).fill("/api/jobs/d9c1f2409aa2")]);
});

test("status retry stops when the disconnected job has been removed", async () => {
  const {element, stream, requests, advance} = await launch(
    ["unreachable", "unreachable", "unreachable", "missing"]
  );
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  await advance(); await advance(); await recovery;
  await element("checkStatus").listeners.click();
  assert.equal(element("checkStatus").hidden, true);
  assert.match(element("errBox").textContent, /no longer available/i);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.deepEqual(requests, ["/api/generate", ...Array(4).fill("/api/jobs/d9c1f2409aa2")]);
});

test("refresh does not offer a broken chapter link for an unavailable output", async () => {
  const {element, requests, stored} = await restoredPage("output_missing");
  assert.equal(element("statusPill").textContent, "unavailable");
  assert.match(element("errBox").textContent, /chapter file is no longer available/i);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.equal(element("go").disabled, false);
  assert.equal(stored, "d9c1f2409aa2");
  assert.deepEqual(requests, ["/api/jobs/d9c1f2409aa2"]);
});

test("disconnected progress stops checking once the completed output is unavailable", async () => {
  const {element, stream, requests} = await launch("output_missing");
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  assert.equal(element("statusPill").textContent, "unavailable");
  await recovery;
  assert.equal(element("checkStatus").hidden, true);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.equal(element("go").disabled, false);
  assert.deepEqual(requests, ["/api/generate", "/api/jobs/d9c1f2409aa2"]);
});

test("manual status check stops without offering a link when the output is unavailable", async () => {
  const {element, stream, requests, advance} = await launch(
    ["unreachable", "unreachable", "unreachable", "output_missing"]
  );
  stream.close();
  const recovery = stream.listeners.error({});
  await new Promise(setImmediate);
  await advance(); await advance(); await recovery;
  await element("checkStatus").listeners.click();
  assert.equal(element("statusPill").textContent, "unavailable");
  assert.equal(element("checkStatus").hidden, true);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.deepEqual(requests, ["/api/generate", ...Array(4).fill("/api/jobs/d9c1f2409aa2")]);
});

test("the first submit immediately reports that the render is starting", async () => {
  const {element, startStates} = await launch("done");
  assert.deepEqual(startStates, ["starting render…"]);
  assert.equal(element("statusPill").textContent, "rendering…");
  assert.equal(element("scriptCard").style.display, "none");
});

test("an unacknowledged render start is bounded and preserves the prior chapter", async () => {
  const {element, stream, requests, saved, startSignals, timeoutBudgets} = await launch("done", null, {rejectNextStart: true});
  stream.listeners.done({data: '{"url":"/api/image/previous/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(startSignals.length, 2);
  assert.deepEqual(timeoutBudgets, [15000, 15000]);
  assert.ok(startSignals.every(signal => signal instanceof AbortSignal));
  assert.equal(element("go").disabled, false);
  assert.equal(element("finalLink").href, "/api/image/previous/chapter.png");
  assert.equal(element("finalBox").classList.contains("active"), true);
  assert.match(element("errBox").textContent, /may have started/i);
  assert.deepEqual(requests, ["/api/generate", "/api/generate"]);
  assert.equal(saved.get("manhwa-forge:last-job"), "d9c1f2409aa2");
});

test("lost start acknowledgment can be recovered by the browser-selected ID without resubmission", async () => {
  const {element, stream, saved, requests} = await launch("done", null, {rejectNextStart: true, recoverable: true});
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(saved.get("manhwa-forge:pending-job"), "010203040506");
  assert.equal(saved.get("manhwa-forge:last-job"), "d9c1f2409aa2");
  assert.equal(element("checkStatus").hidden, false);
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  await element("checkStatus").listeners.click();
  assert.deepEqual(requests, ["/api/generate", "/api/generate", "/api/jobs/010203040506"]);
  assert.equal(element("finalLink").href, "/api/image/010203040506/chapter.png");
  assert.equal(saved.get("manhwa-forge:last-job"), "010203040506");
  assert.equal(saved.has("manhwa-forge:pending-job"), false);
});

test("refresh retains uncertain job ID and checks it without another generation", async () => {
  const page = await restoredPage("done", "d9c1f2409aa2", "010203040506");
  assert.equal(page.element("checkStatus").hidden, false);
  assert.equal(page.element("finalBox").classList.contains("active"), true);
  assert.equal(page.element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  assert.equal(page.element("statusPill").textContent, "disconnected");
  assert.match(page.element("errBox").textContent, /unconfirmed/);
  await page.element("checkStatus").listeners.click();
  assert.deepEqual(page.requests, ["/api/jobs/d9c1f2409aa2", "/api/jobs/010203040506"]);
  assert.equal(page.element("finalLink").href, "/api/image/010203040506/chapter.png");
});

for (const retryStatus of [409, 429]) test(`a manual retry after a lost acknowledgement preserves its original recoverable ID after ${retryStatus}`, async () => {
  const {element, stream, saved, requests} = await launch("done", "Retry refused.", {rejectNextStart: true, recoverable: true, retryStatus});
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  const pending = saved.get("manhwa-forge:pending-job");
  assert.equal(pending, "010203040506");
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(saved.get("manhwa-forge:pending-job"), pending);
  assert.equal(element("checkStatus").hidden, false);
  assert.match(element("errBox").textContent, /original render may still exist/);
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
  await element("checkStatus").listeners.click();
  assert.deepEqual(requests, ["/api/generate", "/api/generate", "/api/generate", "/api/jobs/010203040506"]);
  assert.equal(element("finalLink").href, "/api/image/010203040506/chapter.png");
  assert.equal(saved.get("manhwa-forge:last-job"), pending);
  assert.equal(saved.has("manhwa-forge:pending-job"), false);
});

test("a manual retry can start the same ID when the original POST never arrived", async () => {
  const {element, stream, saved, requests} = await launch("done", null, {rejectNextStart: true, recoverable: true});
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(saved.get("manhwa-forge:pending-job"), "010203040506");
  await element("f").listeners.submit({preventDefault() {}});
  assert.deepEqual(requests, ["/api/generate", "/api/generate", "/api/generate"]);
  assert.equal(saved.get("manhwa-forge:last-job"), "010203040506");
  assert.equal(saved.has("manhwa-forge:pending-job"), false);
  assert.equal(element("checkStatus").hidden, true);
  assert.equal(element("finalBox").classList.contains("active"), false);
  assert.equal(element("go").disabled, true);
});

for (const confirmForget of [false, true]) test(`forgetting an unconfirmed render requires explicit confirmation (${confirmForget})`, async () => {
  const {element, stream, requests, saved} = await launch("done", null, {rejectNextStart: true, recoverable: true, confirmForget});
  stream.listeners.done({data: '{"url":"/api/image/d9c1f2409aa2/chapter.png"}'});
  await element("f").listeners.submit({preventDefault() {}});
  assert.equal(element("forgetStart").hidden, false);
  element("forgetStart").listeners.click();
  assert.deepEqual(requests, ["/api/generate", "/api/generate"]);
  assert.equal(saved.has("manhwa-forge:pending-job"), !confirmForget);
  assert.equal(element("checkStatus").hidden, confirmForget);
  assert.equal(element("forgetStart").hidden, confirmForget);
  assert.equal(saved.get("manhwa-forge:last-job"), "d9c1f2409aa2");
  assert.equal(element("finalLink").href, "/api/image/d9c1f2409aa2/chapter.png");
});

for (const status of ["missing", "output_missing", "running", "unreachable"]) test(`refresh with pending render does not offer an unverified prior chapter (${status})`, async () => {
  const page = await restoredPage(status, "d9c1f2409aa2", "010203040506");
  assert.deepEqual(page.requests, ["/api/jobs/d9c1f2409aa2"]);
  assert.equal(page.element("finalBox").classList.contains("active"), false);
  assert.equal(page.element("go").disabled, false);
  assert.equal(page.element("checkStatus").hidden, false);
  assert.equal(page.element("statusPill").textContent, "disconnected");
  assert.equal(page.stored, "d9c1f2409aa2");
});

test("refresh does not treat an unconfirmed ID as a separate previous chapter", async () => {
  const page = await restoredPage("done", "010203040506", "010203040506");
  assert.deepEqual(page.requests, []);
  assert.equal(page.element("finalBox").classList.contains("active"), false);
  assert.equal(page.element("checkStatus").hidden, false);
});
