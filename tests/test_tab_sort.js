// Run with node tests/test_tab_sort.js. Test the menu, tab memory and requests without a server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const section = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));
const menu = section('<select id="sort"', "</select>");
const options = Array.from(menu.matchAll(/<option value="(\w+)"([^>]*)>([^<]+)<\/option>/g),
  ([, value, attrs, textContent]) => ({
    value, attrs, textContent, hidden: attrs.includes("hidden"), disabled: attrs.includes("disabled"),
  }));
const nodes = Object.fromEntries([...html.matchAll(/ id="([^"]+)"/g)]
  .map(([, id]) => [id, {value: "", style: {}, replaceChildren() {}}]));
const $ = id => nodes[id];
const tabs = Object.fromEntries([...html.matchAll(/ data-view="([^"]+)"/g)]
  .map(([, view]) => [view, {dataset: {view}, classList: {toggle() {}}}]));
const sort = $("sort");
sort.value = options.find(o => o.attrs.includes("selected")).value;
sort.querySelector = selector => options.find(o => selector === '[value="' + o.value + '"]');
sort.querySelectorAll = selector => options.filter(o => o.attrs.includes('class="' + selector.slice(1) + '"'));
const noop = () => {};
let request;
const page = vm.createContext({
  $, window: {}, document: {querySelectorAll: s => s === ".tab" ? Object.values(tabs) : []},
  clearTimeout, setTimeout, URLSearchParams,
  loadSchedule: noop, loadInfo: noop, loadDesktop: noop, loadPhone: noop, loadBackups: noop, banner: noop,
  showCount: noop, checkEmpty: noop, voteWrites: Promise.resolve(), bookmarkWrites: new Set(),
  async api(url) {
    request = Object.fromEntries(new URL(url, "http://localhost").searchParams);
    const end = Math.min(500, Number(request.offset || 0) + 200);
    return {papers: [], has_more: end < 500, total: 500, snapshot: "tab-" + request.view, next_offset: end};
  },
});
vm.runInContext([
  section('let view = "new";', "const $ ="),
  section("const searchKey =", "function appendMatches("),
  section("function reflectVote(", "function relatedActions("),
  section("let loadSeq =", "/* ---------- background jobs"),
  section("function showView(name)", "async function loadBackups()"),
  section('document.querySelectorAll(".tab").forEach((b) => { b.onclick', "async function requestDownload"),
].join("\n"), page);
const tick = () => new Promise(resolve => setImmediate(resolve));
const published = options.filter(o => o.value.startsWith("published"));

async function test() {
  assert.deepEqual(published.map(o => o.value), ["published", "published_asc"]);
  assert(published.every(o => o.hidden && o.disabled));
  const choices = {liked: "published", saved: "published_asc", archive: "date", disliked: "published_asc",
    new: "score_asc", seeds: "date", unvoted: "date_asc"};
  for (const [tab, choice] of Object.entries(choices)) {
    tabs[tab].onclick();
    await tick();
    const saved = tab === "saved", voted = tab === "liked" || tab === "disliked";
    assert.equal(request.sort, saved ? "date" : "score");
    const visible = options.filter(o => !o.hidden && !o.disabled).map(o => o.textContent);
    const expected = saved ? ["Recently saved", "First saved"] : voted ? [] : ["Newest first", "Oldest first"];
    if (voted || saved) expected.push("Newest publication first", "Oldest publication first");
    assert.deepEqual(visible, [...expected, "Best match first", "Worst match first"]);
    assert(options.every(o => o.hidden === o.disabled));
    sort.value = choice;
    sort.onchange();
    await tick();
    assert.equal(request.sort, choice);
    assert.equal(request.view, tab);
    assert(!request.snapshot);
    tabs.settings.onclick();
    assert(sort.hidden);
  }
  for (const [tab, choice] of Object.entries(choices).reverse()) {
    tabs[tab].onclick();
    await tick();
    assert(!sort.hidden);
    assert.equal(sort.value, choice);
    assert.equal(request.sort, choice);
    $("jfilter").value = "Science";
    $("jfilter").onchange();
    await tick();
    assert.equal(request.journal, "Science");
    assert.equal(request.sort, choice);
    if (tab === "saved" || tab === "disliked" || tab === "liked") {
      assert.equal($("more").style.display, "block");
      await $("more").onclick();
      assert.equal(request.snapshot, "tab-" + tab);
      assert.equal(request.offset, "200");
      assert.equal(request.sort, choice);
      if (tab === "liked") {
        const card = {dataset: {id: "p"}};
        $("list").querySelectorAll = () => [card];
        page.reflectVote("p", -1);
        assert(card.hidden);
        page.reflectVote("p", 1); // undo from Similar papers
        assert(!card.hidden);
        page.reflectVote("p", 0);
        assert(card.hidden);
      }
      await $("more").onclick();
      assert.equal(request.offset, "400");
      assert.equal(request.snapshot, "tab-" + tab);
      assert.equal($("more").style.display, "none");
      const next = choice === "published" ? "published_asc" : "published";
      sort.value = next;
      sort.onchange();
      await tick();
      assert.equal(request.sort, next);
      assert(!request.snapshot);
      assert.equal($("more").style.display, "block");
    }
  }
  console.log("Tab sorting, publication options, filters and Show more passed");
}
test().catch(error => { console.error(error); process.exitCode = 1; });
