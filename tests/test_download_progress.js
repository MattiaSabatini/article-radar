// Run with node tests/test_download_progress.js. No server, browser or real timers needed.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const script = html.slice(html.indexOf("/* ---------- background jobs"), html.indexOf("/* ---------- wiring"));
const elements = new Map(), timers = new Map(), messages = [];
let timer = 0, reloads = 0, info = 0;
const $ = id => {
  assert(html.includes('id="' + id + '"'));
  if (!elements.has(id)) elements.set(id, {
    style: {}, classList: {toggle() {}},
    setAttribute(k, v) { this[k] = String(v); },
    removeAttribute(k) { delete this[k]; },
  });
  return elements.get(id);
};
const page = vm.createContext({
  $, AbortController, listInUse: false, view: "new",
  banner(message, error) { messages.push({message, error}); },
  load() { reloads++; }, loadInfo() { info++; },
  setTimeout(fn, delay) { timers.set(++timer, {fn, delay}); return timer; },
  clearTimeout(id) { timers.delete(id); },
});
vm.runInContext(script, page);
function next(delay) {
  assert.equal(timers.size, 1);
  const [[id, task]] = timers;
  assert.equal(task.delay, delay);
  timers.delete(id);
  return task.fn();
}
const reply = status => ({ok: true, json: async () => status});
const running = progress => ({running: true, progress, step: "Embeddings", message: "Working"});
const done = {running: false, message: "Done"};
const respond = status => { page.fetch = async () => reply(status); };

async function test() {
  respond(done);
  await page.startPolling(true);
  assert.equal(reloads, 0);
  assert.equal(timers.size, 0);

  // The final batch can be saved before the worker exits.
  respond(running(0.9997));
  await page.startPolling();
  assert.equal($("progressFill").style.width, "99%");
  respond(running(1));
  await next(1000);
  assert.equal($("progressBar")["aria-valuenow"], "99");
  assert($("update").disabled);

  // A dropped request leaves the displayed progress in place. Retry status only.
  page.fetch = async () => { throw new Error("offline"); };
  await next(1000);
  assert(messages.at(-1).error);
  assert.equal($("progressFill").style.width, "99%");
  page.fetch = async () => ({ok: false});
  await next(3000);
  page.fetch = async url => {
    assert.equal(url, "/api/status");
    return reply({...done, background: "Searching"});
  };
  await next(3000);
  assert($("progress").hidden);
  assert.equal($("progressText").textContent, "");
  assert.equal($("progressBar")["aria-valuenow"], undefined);
  assert(!$("update").disabled);
  assert.equal(reloads, 1);

  // A slow background response and an older failure must both lose to a new download.
  let finish, fail;
  page.fetch = () => new Promise(resolve => { finish = resolve; });
  const slow = next(10000);
  page.fetch = () => new Promise((resolve, reject) => { fail = reject; });
  const older = page.startPolling();
  respond(running(0.24));
  await page.startPolling();
  const count = messages.length;
  finish(reply(done));
  fail(new Error("stale"));
  await Promise.all([slow, older]);
  assert.equal(messages.length, count);
  assert.equal($("progressFill").style.width, "24%");
  assert($("update").disabled);

  // Even a connection that hangs indefinitely must recover.
  page.fetch = (url, opts) => new Promise((resolve, reject) => {
    opts.signal.addEventListener("abort", () => reject(new Error("timeout")));
  });
  const stalled = next(1000);
  next(10000);
  await stalled;
  assert(messages.at(-1).error);
  page.listInUse = true;
  respond({...done, background: "Searching"});
  await next(3000);
  await next(10000);
  assert(messages.at(-1).message.includes("Searching"));
  respond(done);
  await next(10000);
  assert.equal(timers.size, 0);
  assert.equal(reloads, 1);
  assert.equal(info, 2);

  respond({...done, error: "Download failed"});
  await page.startPolling();
  assert(messages.at(-1).error);
  assert.equal(info, 2);
  assert.equal(timers.size, 0);

  // An offline rebuild can make new scores available even when both sources failed.
  const recovered = {...done, error: "No source. Restored offline ranking for 4 saved papers.", recovered_papers: 4};
  respond(recovered);
  await page.startPolling();
  assert.equal(info, 3);
  assert.equal(reloads, 1);
  assert(messages.at(-1).error && messages.at(-1).message.includes("Select the tab again"));
  page.listInUse = false;
  await page.startPolling();
  assert.equal(reloads, 2);
  assert.deepEqual(messages.at(-1), {message: recovered.error, error: true});
  await page.startPolling(true);
  await page.startPolling(false, true);
  assert.equal(reloads, 2);
}
test().then(() => console.log("Download progress tests passed")).catch(error => {
  console.error(error);
  process.exitCode = 1;
});
