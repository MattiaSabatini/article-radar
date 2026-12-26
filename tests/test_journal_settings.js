// Run with node tests/test_journal_settings.js. Two independent pages share a fake server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const section = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
const script = [
  section('let view = "new";', "/* ---------- paper cards"),
  section("async function requestDownload(", '$("digTest").onclick'),
  section('$("jreload").onclick', '$("jq").onkeydown'),
].join("\n");
const copy = value => JSON.parse(JSON.stringify(value));
let rows = [{name: "First", id: "S1", enabled: true, days: 7}];
function element() {
  return {
    value: "", style: {}, children: [], scrollIntoView() {},
    set innerHTML(value) { assert.equal(value, ""); this.children = []; },
    append(...items) { this.children.push(...items); },
    appendChild(child) { this.append(child); },
  };
}

async function openPage() {
  const elements = new Map();
  function getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    return elements.get(id);
  }
  const page = vm.createContext({
    document: {getElementById, createElement: element},
    window: {}, load() {}, startPolling() {},
    async fetch(url, options) {
      if (url === "/api/info") {
        return {json: () => ({config: {categories: []}, journals: copy(rows), journal_names: []})};
      }
      const backfill = url === "/api/backfill";
      assert(backfill || url === "/api/config");
      const data = JSON.parse(options.body);
      page.sent = backfill ? data.settings : data;
      if (page.fail) return {json: () => ({error: "Try again"})};
      if ("journals" in page.sent) rows = copy(page.sent.journals);
      const settings = {journals: copy(rows)};
      return {json: () => backfill ? {started: true, settings} : settings};
    },
  });
  vm.runInContext(script, page);
  await page.loadInfo();
  page.field = getElementById;
  page.list = () => getElementById("jlist").children;
  page.toggle = () => {
    const checkbox = page.list()[0].children[0];
    checkbox.checked = !checkbox.checked;
    checkbox.onchange();
  };
  return page;
}

async function test() {
  const pc = await openPage(), phone = await openPage();
  pc.showFound([{name: "Second", id: "S2"}]);
  pc.field("jresults").children[0].children[0].onclick();
  assert(await pc.save(false));
  assert.equal(pc.sent.journals.length, 2);
  assert(await pc.save(true));
  assert(!("journals" in pc.sent));

  // An unrelated save from the old page also picks up the new list.
  phone.toggle();
  phone.toggle();
  phone.field("newDays").value = "6";
  assert(await phone.save(false));
  assert.equal(phone.sent.new_days, "6");
  assert(!("journals" in phone.sent));
  assert.equal(phone.list().length, 2);
  assert.equal(rows[1].id, "S2");

  pc.list()[1].children[2].onclick(); // remove the second journal
  pc.fail = true;
  assert.equal(await pc.save(false), false);
  assert.equal(rows.length, 2);
  pc.fail = false;
  assert(await pc.save(false));
  assert.equal(rows.length, 1);
  assert(await phone.save(true, 3));
  assert(!("journals" in phone.sent));
  assert.equal(phone.list().length, 1);

  // Edits made while the save is pending must be kept, even if they undo the submitted change.
  phone.toggle();
  const saving = phone.save(false);
  phone.toggle();
  assert.equal(await saving, false);
  assert.equal(rows[0].enabled, false);
  assert(await phone.save(false));
  assert.equal(rows[0].enabled, true);

  phone.toggle();
  rows[0].days = 15;
  await phone.field("jreload").onclick();
  assert(await phone.save(true));
  assert(!("journals" in phone.sent));
  assert.equal(rows[0].days, 15);
  phone.list()[0].children[2].onclick();
  assert(await phone.save(true, 3));
  assert.deepEqual(phone.sent.journals, []);
  console.log("Journal settings across tabs, retries, reload and backfill passed");
}
test().catch(error => { console.error(error); process.exitCode = 1; });
