// Run with node tests/test_search_highlights.js. Exercise the card and search code without a server.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const html = fs.readFileSync(path.join(__dirname, "../templates/index.html"), "utf8");
const section = (start, end) => html.slice(html.indexOf(start), html.indexOf(end, html.indexOf(start)));

function el(tag, cls, text) {
  const classes = new Set((cls || "").split(" "));
  return {
    tag, classes, children: text === undefined ? [] : [text], dataset: {}, style: {},
    classList: {toggle(name, on) { if (on) classes.add(name); else classes.delete(name); }},
    append(...items) { this.children.push(...items); },
    appendChild(item) { this.append(item); },
    replaceChildren() { this.children = []; },
    setAttribute(name, value) { this[name] = value; },
    get textContent() { return this.children.map(c => typeof c === "string" ? c : c.textContent).join(""); },
    set textContent(value) { this.children = [value]; },
  };
}
const fields = {q: {value: "  Qt  "}, list: el("div"), more: el("button"), sort: {}, jfilter: {}};
const page = vm.createContext({
  el, window: {innerWidth: 1200}, view: "new", bookmarkButton: () => el("button"),
  $: id => fields[id], clearTimeout, URLSearchParams, writeSeq: 0, voteWrites: Promise.resolve(),
  bookmarkWrites: new Set(), showCount() {}, checkEmpty() {}, loadInfo() {},
});
vm.runInContext([
  section("const searchKey =", "// Wait until the dialog closes"),
  section("function paperTitle(", "function markVote("),
  section("function card(", "function showCount("),
  section("let loadSeq =", "/* ---------- background jobs"),
].join("\n"), page);
function collect(node, accept) {
  if (typeof node === "string") return [];
  if (accept(node)) return [node.textContent];
  return node.children.flatMap(child => collect(child, accept));
}
const hits = node => collect(node, child => child.tag === "mark");
const key = node => collect(node, child => child.classes.has("key-sentence")).join("");
const size = text => Array.from(text).length;

async function test() {
  const paper = {id: "1", title: "<i>QT</i> and Qt", url: "https://example.org/", published: "2026-01-01",
    authors: "Qt group", has_abstract: false, categories: "Qt", score: 80};
  page.api = async () => {
    fields.q.value = "changed while loading";
    return {papers: [paper]};
  };
  await page.load();
  const [title, sub] = fields.list.children[0].children[1].children;
  assert.equal(title.tag, "a");
  assert.equal(title.href, paper.url);
  assert.equal(title.textContent, paper.title);
  assert.deepEqual(hits(title), ["QT", "Qt"]);
  assert.deepEqual(hits(sub), ["Qt"]); // do not mark the category
  assert.deepEqual(hits(page.paperTitle(paper)), []); // Similar papers

  const intro = "𝛼 ".repeat(310);
  const sentence = "We present a Quantum Computing experiment.";
  const p = {abstract: intro + sentence, hl: [size(intro), size(intro + sentence)]};
  for (const width of [1200, 360]) {
    page.window.innerWidth = width;
    const body = el("div");
    page.addAbstract(body, p, "quantum computing");
    const [box, button] = body.children;
    const preview = box.textContent;
    assert(preview.startsWith("… ") && preview.endsWith(sentence));
    assert(!box.classes.has("clamp") && !/[\uD800-\uDFFF]/u.test(preview));
    assert.deepEqual(hits(box), ["Quantum Computing"]);
    assert.equal(key(box), sentence);
    button.onclick();
    assert.equal(box.textContent, p.abstract);
    assert.equal(key(box), sentence);
    assert.equal(button["aria-expanded"], "true");
    button.onclick();
    assert.equal(box.textContent, preview);
    assert.equal(button["aria-expanded"], "false");
    assert.deepEqual(hits(box), ["Quantum Computing"]);
  }

  const box = el("div");
  page.fillAbstract(box, p, false, "title only");
  assert.equal(box.textContent, "… " + sentence);
  assert.equal(key(box), sentence);
  assert(box.classes.has("clamp"));
  page.fillAbstract(box, p, true, "");
  assert.equal(box.textContent, p.abstract);
  assert.equal(key(box), sentence);

  // The phrase may cross a sentence boundary and contain literal punctuation.
  const short = el("div");
  page.addAbstract(short, {abstract: "𝛼 A_%! B. a_%! b.", hl: [4, 9]}, "a_%! b");
  assert.equal(short.children.length, 1);
  assert.deepEqual(hits(short), ["A_%! B", "a_%! b"]);
  assert.equal(key(short), "%! B.");

  const long = {abstract: intro + "𝛾".repeat(140) + intro + "𝛾".repeat(140)};
  page.fillAbstract(box, long, false, "𝛾".repeat(140));
  assert.deepEqual(hits(box), ["𝛾".repeat(140)]);
  assert(box.textContent.endsWith(" …"));
  page.fillAbstract(box, long, true, "𝛾".repeat(140));
  assert.equal(hits(box).length, 2);
  assert.equal(box.textContent, long.abstract);
  console.log("Search highlights and abstract previews passed");
}
test().catch(error => { console.error(error); process.exitCode = 1; });
