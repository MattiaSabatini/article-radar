// Run with node tests/test_journal_settings.js. Two independent pages share a fake server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const section = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
const script = [
  fs.readFileSync(path.join(__dirname, "../static/source-merge.js"), "utf8"),
  section('let view = "new";', "/* ---------- paper cards"),
  section("async function requestDownload(", '$("tgDetect").onclick'),
  section('async function loadSchedule()', '$("jq").onkeydown'),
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
      if (page.conflict) {
        const plan = page.conflict;
        page.conflict = null;
        return {json: () => ({error: "Conflict", source_merge: plan})};
      }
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

async function testDraftChanges() {
  const page = await openPage();
  const field = page.field, notice = field("saveNotice");
  assert(html.includes('id="saveNotice" role="status"'));
  const controls = {
    cats: "math.AG,cs.LG", okey: "sample-key", hideBelow: "10", newDays: "6",
    autoTime: "14:00", fetchOnStart: true, digEnabled: true, digEvery: "2", digTop: "8",
    digMin: "12", emailOn: false, telegramOn: false, emailTo: "reader@example.org",
    smtpHost: "example.org", smtpPort: "465", smtpSec: "ssl", smtpUser: "reader",
    smtpPass: "sample-password", tgToken: "sample-token", tgChat: "123",
  };
  for (const [id, value] of Object.entries(controls)) {
    const key = typeof value === "boolean" ? "checked" : "value";
    const saving = field("saveCfg").onclick();
    assert(field("saveCfg").disabled);
    field(id)[key] = value;
    assert.equal(await saving, false, id);
    assert.match(notice.textContent, /Press Save settings again/);
    assert(!notice.textContent.includes("sample-"));
    assert.equal(field(id)[key], value);
    assert(!field("saveCfg").disabled);
    assert(await page.save(false));
    assert.equal(notice.textContent, "Settings saved.");
    assert.deepEqual(page.sent, copy(page.settingsDraft()));
  }

  // Changing a value back and typing in a search box do not create unsaved settings.
  const unchanged = page.save(false);
  field("newDays").value = "7";
  field("newDays").value = "6";
  field("jfind").value = "search";
  assert(await unchanged);
  field("jfind").value = "";

  // Follow-up requests must not run with the old settings. The fake server rejects them.
  for (const action of ["digTest", "taskInstall", "taskRemove", "okeycheck"]) {
    const pending = field(action).onclick();
    field("fetchOnStart").checked = !field("fetchOnStart").checked;
    await pending;
    assert.match(notice.textContent, /Press Save settings again/);
  }

  const backfill = page.save(true, 3);
  field("newDays").value = "8";
  assert.equal(await backfill, false);
  page.banner("Download in progress", false);
  assert.match(notice.textContent, /Backfill started.*Press Save settings again/);
  assert.equal(page.sent.new_days, "6");
  assert(await page.save(false));
  assert.equal(page.sent.new_days, "8");
}

async function testReview() {
  const phone = await openPage();
  const original = copy(rows);
  const added = {name: "New", id: "S9", enabled: true};
  phone.toggle();
  rows = [added]; // the first journal was removed on another device
  const plan = {current: copy(rows), rows: [added, {conflict: true, saved: [], mine: [{...original[0], enabled: false}]}]};
  phone.conflict = plan;
  phone.reviewSources = async () => null;
  assert.equal(await phone.save(false), false);
  assert.deepEqual(phone.sent.journals_base, original);
  assert.deepEqual(rows, [added]);
  assert.equal(phone.list()[0].children[0].checked, false);
  assert.match(phone.field("saveNotice").textContent, /canceled/);
  phone.conflict = plan;
  phone.reviewSources = async (conflict, backfill) => {
    assert(backfill);
    return [conflict.rows[0], ...conflict.rows[1].mine];
  };
  assert(await phone.save(true, 3));
  assert.deepEqual(phone.sent.journals_base, [added]);
  assert.deepEqual(rows, [added, {...original[0], enabled: false}]);
  assert.equal(phone.list().length, 2);
  rows = original;
}

async function test() {
  await testReview();
  await testDraftChanges();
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

  // A new edit to another field keeps the server's normalized journal list on retry.
  phone.toggle();
  const pending = phone.save(false);
  phone.field("newDays").value = "7";
  assert.equal(await pending, false);
  assert.equal(rows[0].enabled, false);
  assert(await phone.save(false));
  assert.equal(phone.sent.new_days, "7");
  assert(!("journals" in phone.sent));
  phone.toggle();
  assert(await phone.save(false));

  pc.list()[1].children[2].onclick(); // remove the second journal
  pc.fail = true;
  assert.equal(await pc.save(false), false);
  assert.equal(pc.field("saveNotice").textContent, "Try again");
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
  console.log("Settings edits during save, journal lists across tabs, retries and backfill passed");
}
test().catch(error => { console.error(error); process.exitCode = 1; });
