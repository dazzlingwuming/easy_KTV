"use strict";

const { test } = require("node:test");
const assert = require("node:assert/strict");
const { execFileSync } = require("node:child_process");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const vm = require("node:vm");
const { files, check } = require("../tools/build-legacy.js");

const read = file => readFileSync(join(__dirname, "..", "web", file), "utf8");
const scripts = Array.from(read("index.html").matchAll(/<script>([\s\S]*?)<\/script>/g), match => match[1]);

// Use the parser bundled with Node, with a hard language-level ceiling. Running
// node --check alone would accept syntax that a factory WebView cannot parse.
function parse(source, edition) {
  const program = [
    "const acorn = require('internal/deps/acorn/acorn/dist/acorn');",
    "acorn.parse(require('node:fs').readFileSync(0,'utf8'), {ecmaVersion:" + edition + "});"
  ].join("\n");
  execFileSync(process.execPath, ["--expose-internals", "-e", program], { input: source });
}

for (const name of files) {
  test(name + " legacy build is current and parses as ES2017", () => {
    check(name);
    parse(read(name + ".legacy.js"), 2017);
  });
}

test("inline bootstrap and runtime shims parse as ES5", () => {
  assert.ok(scripts.length);
  parse(scripts.join("\n") + read("compat.js"), 5);
});

test("appearance is applied before loading the UI and manual choices override automatic detection", () => {
  function boot(userAgent, memory, hour, initial = {}) {
    const classes = new Set();
    const root = {
      dataset: {},
      classList: {
        add: key => classes.add(key),
        toggle: (key, on) => on ? classes.add(key) : classes.delete(key)
      }
    };
    const context = {
      navigator: { userAgent, deviceMemory: memory },
      document: { documentElement: root }, location: { pathname: "/" },
      localStorage: {
        getItem: key => initial[key],
        setItem: (key, value) => { initial[key] = value; }
      },
      Date: class { getHours() { return hour; } },
      setInterval: callback => { context.tick = callback; }
    };
    context.window = context;
    vm.runInNewContext(scripts[0], context);
    return { root, classes, choose: context.ktvAppearance, hour: h => { hour = h; context.tick(); } };
  }
  for (const [ua, memory, lite] of [
    ["Chrome/58", 8, true], ["Chrome/79", 4, true], ["Chrome/80", 4, false],
    ["Chrome/120", 2, true], ["Android TV Chrome/120", 8, true],
    ["Android; wv) Chrome/120", undefined, true]
  ]) {
    const session = boot(ua, memory, 21);
    assert.equal(session.classes.has("lite"), lite);
    assert.equal(session.root.dataset.theme, "fresh");
  }
  const storage = {};
  const session = boot("Chrome/58", 2, 6, storage);
  session.choose("lite", "off");
  session.choose("theme", "auto");
  assert.equal(session.root.dataset.theme, "night");
  session.hour(7);
  assert.equal(session.root.dataset.theme, "fresh");
  session.hour(19);
  assert.equal(session.root.dataset.theme, "night");
  session.choose("theme", "peach");
  const restored = boot("Chrome/58", 2, 21, storage);
  assert.equal(restored.classes.has("lite"), false);
  assert.equal(restored.root.dataset.theme, "peach");
});

test("bootstrap rejects pre-58 and chooses both scripts in dependency order by syntax support", () => {
  function boot(version, modern) {
    const loaded = [];
    const context = {
      navigator: { userAgent: "Android WebView Chrome/" + version },
      CSS: { supports: () => true }, URLSearchParams, fetch() {},
      Function: function (source) {
        if (!modern && source.includes("?.")) throw new SyntaxError();
        return new Function(source);
      },
      document: {
        body: {}, createElement: () => ({}),
        head: { appendChild(script) { loaded.push(script.src); script.onload(); } }
      }
    };
    context.window = context;
    vm.runInNewContext(scripts[scripts.length - 1], context);
    return { loaded, message: context.document.body.innerHTML };
  }
  assert.match(boot(57, true).message, /Chrome 58/);
  assert.deepEqual(boot(58, false).loaded, ["/compat.js", "/player-engine.legacy.js", "/app.legacy.js"]);
  assert.deepEqual(boot(120, false).loaded, boot(58, false).loaded);
  assert.deepEqual(boot(120, true).loaded, ["/compat.js", "/player-engine.js", "/app.js"]);
});
