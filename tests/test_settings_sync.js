// Run with node tests/test_settings_sync.js. No network or browser storage.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
function element(type = "text") {
  return {
    children: [], type, value: "", checked: false, scrollIntoView() {},
    appendChild(child) { this.children.push(child); },
    set textContent(text) { this.text = text; this.children = []; },
    get textContent() { return this.text; }
  };
}
const context = vm.createContext({document: {createElement: () => element()}});
for (const name of ["schedule", "settings-sync"]) {
  vm.runInContext(fs.readFileSync(path.join(__dirname, "../static/" + name + ".js"), "utf8"), context);
}
const clock = element(), days = element(), startup = element("checkbox"), secret = element("password");
const review = element(), status = element();
const schedule = context.scheduleEditor(clock, [], status, element(), () => "", () => {});
const editor = context.settingsEditor({
  time: [clock, "Schedule"], days: [days, "Days"], startup: [startup, "Startup"], key: [secret, "Key"]
}, "time", schedule, review);
const changes = () => JSON.parse(JSON.stringify(editor.changes(editor.draft())));
const first = {time: "13:00", days: 7, startup: false, key: "old private value"};
editor.refresh(first, true);
assert.deepEqual(changes(), {});
days.value = "9";
const second = {...first, time: "15:00", startup: true};
editor.refresh(second);
assert.equal(clock.value, "15:00");
assert.equal(schedule.dirty(), false);
assert.equal(startup.checked, true);
assert.deepEqual(changes(), {days: "9", settings_base: {days: 7}});
const third = {...second, days: 11};
editor.refresh(third);
assert.equal(editor.ready(), false);
assert.equal(days.value, "9");
review.children[0].children[1].onclick();  // Keep the draft and rebase on 11.
assert.deepEqual(changes(), {days: "9", settings_base: {days: 11}});
const sent = editor.draft(), body = changes();
days.value = "11";
editor.accepted(sent, body, {days: 9});
assert.deepEqual(changes(), {days: "11", settings_base: {days: 9}});
editor.refresh(third);  // Same edit on both devices.
assert.equal(editor.ready(), true);
assert.deepEqual(changes(), {});
clock.value = "16:00";
secret.value = "my private value";
editor.refresh({...third, time: "17:00", key: "their private value"});
assert.equal(review.children.length, 2);
assert(!review.children.some(row => row.textContent.includes("private value")));
review.children[0].children[1].onclick();
assert.equal(schedule.previous, "17:00");
assert.equal(clock.value, "16:00");
assert(schedule.dirty());
review.children[0].children[0].onclick();  // Use the server value for the secret.
assert.equal(secret.value, "their private value");
assert.equal(editor.ready(), true);
assert.deepEqual(changes(), {});
console.log("Settings refresh, pending drafts, conflict choices and secret handling passed");
