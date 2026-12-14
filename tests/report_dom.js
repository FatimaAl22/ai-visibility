// Runs the report's script on a built report, with a tiny stand-in for the
// browser's DOM, and prints the text the reader would see (one element per line).
// Used by tests/test_failures.py: node tests/report_dom.js <report.html>
// Only what the report needs is real (elements, text, classes, querySelector by
// class); everything else (canvas, events, scrolling) is a harmless no-op.
"use strict";
const fs = require("fs");
const vm = require("vm");

const html = fs.readFileSync(process.argv[2], "utf8");
const dataJson = html.match(/<script id="data" type="application\/json">([\s\S]*?)<\/script>/)[1];
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);

// Anything not modelled: callable, and every property is another stub.
const stub = () => new Proxy(function () {}, {
  get: (t, k) => (k === Symbol.toPrimitive ? () => "" : k === "then" ? undefined : stub()),
  apply: () => stub(),
  construct: () => stub(),
});

function makeEl(tag) {
  const node = {
    tag, className: "", children: [], parent: null, _text: "", attrs: {},
    style: {}, dataset: {},
    get classList() {
      const names = () => node.className.split(/\s+/).filter(Boolean);
      return {
        add: (...c) => { node.className = [...new Set([...names(), ...c])].join(" "); },
        remove: (...c) => { node.className = names().filter(n => !c.includes(n)).join(" "); },
        toggle: (c, on) => { (on ?? !names().includes(c)) ? node.classList.add(c) : node.classList.remove(c); },
        contains: c => names().includes(c),
      };
    },
    get textContent() {
      return node._text + node.children.map(c => (typeof c === "string" ? c : "\n" + c.textContent)).join("");
    },
    set textContent(v) { node._text = String(v); node.children = []; },
    set innerHTML(v) { node._text = ""; node.children = []; },  // parts are made on demand
    get innerHTML() { return ""; },
    append(...items) {
      for (const it of items) {
        if (it && typeof it === "object") { it.parent = node; node.children.push(it); }
        else node.children.push(String(it));
      }
    },
    appendChild(it) { node.append(it); return it; },
    prepend(...items) { const old = node.children; node.children = []; node.append(...items); node.children.push(...old); },
    replaceChildren(...items) { node.children = []; node.append(...items); },
    after(...items) {
      const p = node.parent, i = p.children.indexOf(node.self);
      for (const it of items) if (typeof it === "object") it.parent = p;
      p.children.splice(i + 1, 0, ...items);
    },
    remove() { if (node.parent) node.parent.children.splice(node.parent.children.indexOf(node.self), 1); },
    setAttribute(k, v) { node.attrs[k] = String(v); },
    getAttribute(k) { return node.attrs[k] ?? null; },
    querySelectorAll(sel) {
      const out = [], cls = sel.startsWith(".") ? sel.slice(1) : null;
      const walk = n => { for (const c of n.children) if (typeof c === "object") {
        if (cls ? c.classList.contains(cls) : c.tag === sel) out.push(c);
        walk(c);
      } };
      walk(node);
      return out;
    },
    querySelector(sel) {
      const found = node.querySelectorAll(sel)[0];
      if (found) return found;
      // A part written with innerHTML: make it now, as a child, so text and .after work.
      const made = makeEl("div");
      if (sel.startsWith(".")) made.className = sel.slice(1);
      node.append(made);
      return made;
    },
    matches: () => false,
  };
  node.self = new Proxy(node, {
    get: (t, k) => (k in t ? t[k] : stub()),
    set: (t, k, v) => { t[k] = v; return true; },
  });
  return node.self;
}

const byId = {};
const document = {
  getElementById(id) {
    if (id === "data") return { textContent: dataJson };
    return byId[id] || (byId[id] = makeEl("div"));
  },
  createElement: tag => makeEl(tag),
  querySelector: () => makeEl("div"),
  querySelectorAll: () => [],
  addEventListener() {},
  body: makeEl("body"),
  documentElement: makeEl("html"),
};
const window = new Proxy({ document, scrollY: 0, innerHeight: 800 },
  { get: (t, k) => (k in t ? t[k] : stub()) });
const context = {
  document, window, console, JSON, Math, Date, Set, Map, Object, Array, String, Number,
  RegExp, Error, isNaN, parseInt, parseFloat, encodeURIComponent, decodeURIComponent,
  URL, history: stub(), location: stub(), navigator: stub(), Image: function () { return stub(); },
  IntersectionObserver: function () { return stub(); }, setTimeout: () => 0, clearTimeout() {},
  requestAnimationFrame: () => 0, getComputedStyle: () => stub(), matchMedia: () => stub(),
};
vm.createContext(context);
for (const code of scripts) vm.runInContext(code, context);

// --links: every link the script built, as JSON [href, target, rel] (tests/test_ask.py).
if (process.argv.includes("--links")) {
  const out = [];
  const walk = n => { for (const c of n.children) if (typeof c === "object") {
    if (c.tag === "a" && typeof c.href === "string") out.push([c.href, c.target, c.rel]);
    walk(c);
  } };
  walk(document.getElementById("sections"));
  process.stdout.write(JSON.stringify(out));
  process.exit(0);
}

const lines = document.getElementById("sections").textContent
  .split("\n").map(l => l.replace(/\s+/g, " ").trim()).filter(Boolean);
process.stdout.write(lines.join("\n"));
