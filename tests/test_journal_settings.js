// Run with node tests/test_journal_settings.js. Two independent pages share a fake server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const section = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
const script = [
  fs.readFileSync(path.join(__dirname, "../static/source-merge.js"), "utf8"),
  fs.readFileSync(path.join(__dirname, "../static/schedule.js"), "utf8"),
  fs.readFileSync(path.join(__dirname, "../static/settings-sync.js"), "utf8"),
  section('let view = "new";', "/* ---------- paper cards"),
  section("function showView(name)", "async function loadBackups()"),
  section("async function requestDownload(", '$("tgDetect").onclick'),
  section('async function loadSchedule()', '$("jq").onkeydown'),
].join("\n");
const copy = value => JSON.parse(JSON.stringify(value));
let rows = [{name: "First", id: "S1", enabled: true, days: 7}];
function element() {
  return {
    value: "", style: {}, children: [], scrollIntoView() {}, reportValidity() { return !!this.value; },
    set innerHTML(value) { assert.equal(value, ""); this.children = []; },
    append(...items) { this.children.push(...items); },
    appendChild(child) { this.append(child); },
  };
}

async function openPage() {
  const elements = new Map();
  const config = {categories: [], auto_fetch_time: "13:00", new_days: 1, hide_below_score: 5,
                  email_enabled: true, telegram_enabled: true, digest_enabled: false, fetch_on_start: false};
  function getElementById(id) {
    if (!elements.has(id)) elements.set(id, element());
    if (["fetchOnStart", "digEnabled", "emailOn", "telegramOn"].includes(id)) elements.get(id).type = "checkbox";
    return elements.get(id);
  }
  const page = vm.createContext({
    document: {getElementById, createElement: element, querySelectorAll: () => []},
    window: {}, load() {}, startPolling() {}, loadSeq: 0, clearTimeout,
    loadPhone() {}, loadDesktop() {}, loadBackups() {},
    async fetch(url, options) {
      if (url === "/api/info") {
        const journals = copy(rows);
        if (page.offline) throw new Error("offline");
        if (page.pause) await page.pause;
        return {json: () => ({config: copy(config), journals, journal_names: []})};
      }
      if (url === "/api/schedule/task") {
        page.scheduleRequest = JSON.parse(options.body);
        if (!page.cancel) config.auto_fetch_time = page.scheduleRequest.value;
        if (page.editDuringApproval) page.field("newDays").value = "17";
        return {json: () => page.cancel ? {error: "Approval canceled"} :
          {value: page.scheduleRequest.value, message: "Schedule updated"}};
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
      for (const key of Object.keys(page.sent.settings_base || {})) config[key] = page.sent[key];
      const settings = {...copy(config), journals: copy(rows)};
      return {json: () => backfill ? {started: true, settings} : settings};
    },
  });
  vm.runInContext(script, page);
  page.loadSchedule = () => {};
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

async function testOpenSettings() {
  const phone = await openPage(), original = copy(rows);
  const tick = () => new Promise(resolve => setImmediate(resolve));
  phone.field("newDays").value = "4";
  rows.push({name: "New", id: "S2", enabled: true});
  phone.showView("settings");
  await tick();
  assert.equal(phone.list().length, 2);
  assert.equal(phone.field("newDays").value, "4");
  assert.equal(phone.sent, undefined);
  rows = [];
  phone.toggle();
  phone.showView("settings");
  await tick();
  assert.equal(phone.list()[0].children[0].checked, false);
  phone.toggle();
  let release;
  phone.pause = new Promise(resolve => { release = resolve; });
  phone.showView("settings");
  phone.toggle();
  release();
  await tick();
  assert.equal(phone.list()[0].children[0].checked, false);
  phone.toggle();
  phone.offline = true;
  phone.showView("settings");
  await tick();
  assert.equal(phone.list().length, 2);
  assert.match(phone.field("banner").textContent, /retry/);
  phone.offline = false;
  phone.showView("settings");
  await tick();
  assert.equal(phone.list().length, 0);
  assert(await phone.save(false));
  assert(!("journals" in phone.sent));
  rows = original;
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
    assert.equal(notice.textContent, id === "autoTime" ? "Schedule updated" : "Settings saved.");
    assert(!("smtp_password" in page.sent) || id === "smtpPass");
    assert(!("telegram_token" in page.sent) || id === "tgToken");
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
  assert(!("new_days" in page.sent));  // Only edits go over the wire.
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
  const editor = await openPage();
  editor.field("autoTime").value = "";
  assert.equal(await editor.save(false), false);
  assert.equal(editor.sent, undefined);
  editor.field("autoTime").value = "15:30";
  editor.cancel = true;
  assert.equal(await editor.save(false), false);
  assert.equal(editor.field("taskResult").textContent, "Approval canceled");
  assert.equal(editor.field("autoTime").value, "15:30");
  assert(!("auto_fetch_time" in editor.sent));
  editor.cancel = false;
  editor.editDuringApproval = true;
  assert(await editor.save(false));
  assert.match(editor.field("saveNotice").textContent, /Save again/);
  editor.editDuringApproval = false;
  assert.deepEqual(editor.scheduleRequest, {action: "update", previous: "13:00", value: "15:30"});
  editor.scheduleRequest = null;
  assert(await editor.save(false));
  assert.equal(editor.scheduleRequest, null);
  await editor.field("taskInstall").onclick();
  assert.equal(editor.scheduleRequest.action, "install");
  await editor.field("taskRemove").onclick();
  assert.equal(editor.scheduleRequest.action, "remove");
  await testOpenSettings();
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
