"use strict";

const TOKEN = document.querySelector('meta[name="py2rs-token"]').content;
const $ = (id) => document.getElementById(id);
const LINE = 21;   // px, matches --code-line
const PAD_TOP = 12;

const el = {
  source: $("source"), pyHi: $("py-highlight"), pyGutter: $("py-gutter"), pyMeta: $("py-meta"),
  rsCode: $("rs-code"), rsGutter: $("rs-gutter"), rsMeta: $("rs-meta"), rsBody: $("rust-body"),
  modeNote: $("mode-note"), refusal: $("refusal"), refusalMessage: $("refusal-message"), refusalWhere: $("refusal-where"),
  examplesButton: $("examples-button"), examplesMenu: $("examples-menu"), exampleName: $("example-name"),
  theme: $("theme"), tip: $("tip"), tipName: $("tip-name"), tipText: $("tip-text"),
  run: $("run"), toolchain: $("toolchain"),
  stdin: $("stdin"), stdinBox: $("stdin-box"),
  pyOut: $("py-out"), rsOut: $("rs-out"), pyRunMeta: $("py-run-meta"), rsRunMeta: $("rs-run-meta"),
  verdict: $("verdict"), verdictWord: $("verdict-word"), verdictNote: $("verdict-note"),
  copy: $("copy"), save: $("save"), open: $("open"), openFile: $("open-file"),
};

const state = { rust: "", plain: false, refusedLine: 0, runtimeOpen: false, translateSeq: 0, running: false,
                ran: false,
                origins: [],   // plain Rust only: the Python line each Rust line came from (0 for none)
                mineLines: 0,  // Rust lines shown above the helpers
                linked: 0,     // the Python line whose Rust lines are marked
                file: "", fileName: "",  // an opened .py file: its name without and with the extension
                notes: {} };   // plain Rust: why each helper it calls exists

async function api(path, body = {}) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Py2rs-Token": TOKEN },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(`${path}: ${r.status}`);
  return r.json();
}

/* ------------------------------------------------------------ highlighting */

const esc = (s) => s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");

const PY = {
  re: /(#[^\n]*)|((?:[rRbBfFuU]{1,2})?(?:"""[\s\S]*?(?:"""|$)|'''[\s\S]*?(?:'''|$)|"(?:\\.|[^"\\\n])*"?|'(?:\\.|[^'\\\n])*'?))|(\b\d[\d_]*(?:\.[\d_]*)?(?:[eE][+-]?\d+)?\b|\.\d[\d_]*)|([A-Za-z_\u00c0-\uffff][\w\u00c0-\uffff]*)/g,
  kw: new Set(("False None True and as assert break class continue def del elif else for from global if import " +
    "in is lambda nonlocal not or pass raise return try while with yield match case").split(" ")),
  bi: new Set(("print len int float str bool list dict set tuple range enumerate zip sorted reversed sum min max " +
    "abs round divmod pow chr ord input any all repr isinstance").split(" ")),
  ty: new Set(), fnAfter: new Set(["def", "class"]),
};

const RS = {
  re: /(\/\/[^\n]*|\/\*[\s\S]*?\*\/)|(b?"(?:\\.|[^"\\])*"|'(?:\\[^']{1,10}|[^'\\])')|(\b\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?(?:_?(?:[iuf](?:8|16|32|64|128|size)))?\b)|([A-Za-z_\u00c0-\uffff][\w\u00c0-\uffff]*!?)/g,
  kw: new Set(("as break const continue crate else enum extern false fn for if impl in let loop match mod move mut " +
    "pub ref return self Self static struct super trait true type unsafe use where while dyn").split(" ")),
  bi: new Set(),
  ty: new Set("i8 i16 i32 i64 i128 isize u8 u16 u32 u64 u128 usize f32 f64 bool char str String Vec Option Some None Ok Err Box Rc RefCell".split(" ")),
  fnAfter: new Set(["fn", "struct", "impl", "trait", "mod"]),
};

function highlight(text, lang, helpers = null) {
  let out = "", last = 0, prevWord = "";
  lang.re.lastIndex = 0;
  for (let m; (m = lang.re.exec(text));) {
    out += esc(text.slice(last, m.index));
    last = lang.re.lastIndex;
    const t = m[0];
    let cls = "";
    if (m[1]) cls = "t-com";
    else if (m[2]) cls = "t-str";
    else if (m[3]) cls = "t-num";
    else if (m[4]) {
      if (t.endsWith("!")) cls = "t-mac";
      else if (lang.fnAfter.has(prevWord)) cls = "t-fn";
      else if (lang.kw.has(t)) cls = "t-kw";
      else if (lang.ty.has(t) || (lang === RS && /^[A-Z]/.test(t))) cls = "t-ty";
      else if (lang.bi.has(t)) cls = "t-bi";
      prevWord = t;
    }
    // a helper call: the name, then "(", and not a method (after ".") or a definition (after "fn")
    if (helpers && m[4] && Object.hasOwn(helpers, t) && text[lang.re.lastIndex] === "(" &&
        (text[m.index - 1] !== "." || text[m.index - 2] === ".") && !/\bfn\s+$/.test(text.slice(Math.max(0, m.index - 4), m.index))) {
      out += `<span class="t-help" data-help="${esc(t)}">${esc(t)}</span>`;
      continue;
    }
    out += cls ? `<span class="${cls}">${esc(t)}</span>` : esc(t);
  }
  return out + esc(text.slice(last));
}

function numbers(from, count, bad = 0) {
  let s = "";
  for (let i = from; i < from + count; i++) s += (i === bad ? `<span class="bad">${i}</span>` : i) + "\n";
  return s;
}

/* ------------------------------------------------------------ Python editor */

function paintPython() {
  const text = el.source.value;
  // A trailing newline would otherwise collapse in the <pre> and the layers would drift apart.
  el.pyHi.innerHTML = highlight(text, PY) + "\n ";
  const lines = text.split("\n").length;
  el.pyGutter.innerHTML = numbers(1, lines, state.refusedLine);
  paintBand();
  syncScroll();
}

function paintBand() {
  let band = document.querySelector(".python .band");
  if (!state.refusedLine) { band?.remove(); return; }
  if (!band) {
    band = document.createElement("div");
    band.className = "band";
    el.pyHi.before(band);
  }
  band.style.top = `${PAD_TOP + (state.refusedLine - 1) * LINE - el.source.scrollTop}px`;
}

function syncScroll() {
  el.pyHi.scrollTop = el.source.scrollTop;
  el.pyHi.scrollLeft = el.source.scrollLeft;
  el.pyGutter.scrollTop = el.source.scrollTop;
  paintBand();
  paintPyLink();
}

function insert(text) {
  // execCommand keeps the editor's undo history, unlike setting .value.
  if (!document.execCommand("insertText", false, text)) {
    el.source.setRangeText(text, el.source.selectionStart, el.source.selectionEnd, "end");
  }
}

function onKey(e) {
  const ta = el.source;
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); run(); return; }
  if (e.key === "Tab" && !e.shiftKey && ta.selectionStart === ta.selectionEnd) {
    e.preventDefault(); insert("    "); return;
  }
  if (e.key === "Tab" && e.shiftKey) {
    e.preventDefault();
    const start = ta.value.lastIndexOf("\n", ta.selectionStart - 1) + 1;
    const lead = /^ {1,4}/.exec(ta.value.slice(start))?.[0].length ?? 0;
    if (lead) {
      const caret = ta.selectionStart;
      ta.setSelectionRange(start, start + lead);
      insert("");
      ta.setSelectionRange(Math.max(start, caret - lead), Math.max(start, caret - lead));
    }
    return;
  }
  if (e.key === "Enter" && !e.shiftKey) {
    e.preventDefault();
    const start = ta.value.lastIndexOf("\n", ta.selectionStart - 1) + 1;
    const line = ta.value.slice(start, ta.selectionStart);
    let indent = /^ */.exec(line)[0];
    if (/:\s*(#.*)?$/.test(line)) indent += "    ";
    insert("\n" + indent);
  }
}

/* ------------------------------------------------------------ translation */

let translateTimer = 0;
function scheduleTranslate() {
  clearTimeout(translateTimer);
  translateTimer = setTimeout(translateNow, 280);
}

async function translateNow() {
  const seq = ++state.translateSeq;
  const source = el.source.value;
  let res;
  try { res = await api("/api/translate", { source }); } catch { return; }
  if (seq !== state.translateSeq) return;   // a newer edit is on its way
  el.stdinBox.open = el.stdinBox.open || /\binput\s*\(/.test(source);
  if (res.error) showRefusal(res.error, source);
  else showRust(res);
}

function showRefusal(err, source) {
  state.rust = "";
  state.origins = [];
  state.plain = false;
  state.refusedLine = err.line || 0;
  el.rsBody.hidden = true;
  el.refusal.hidden = false;
  el.copy.disabled = el.save.disabled = true;
  hideTip();
  el.run.disabled = true;
  el.rsMeta.textContent = err.kind === "syntax" ? "the Python code does not parse yet" : `refused at line ${err.line}`;
  const message = err.kind === "syntax"
    ? `Line ${err.line}: Python syntax error: ${err.message}.`
    : `Line ${err.line}: ${err.message[0].toUpperCase()}${err.message.slice(1)}.`;
  el.refusalMessage.replaceChildren(...withCode(message));
  const code = source.split("\n")[err.line - 1] ?? "";
  const col = Math.max(1, err.column || 1);
  el.refusalWhere.textContent = err.line ? `${err.line} | ${code}\n${" ".repeat(String(err.line).length)} | ${" ".repeat(col - 1)}^` : "";
  el.refusalWhere.hidden = !err.line;
  el.pyMeta.textContent = "Fix the marked line to get Rust.";
  paintPython();
}

const RUNTIME_MARK = "\n#[allow(dead_code, unused_imports)]\nmod py {";
const HELPERS_MARK = "\n// Helpers: the places where Python and Rust behave differently.\n";

// `name` in a message is code: show it as code.
function withCode(message) {
  return message.split(/`([^`]+)`/).map((part, i) => {
    if (i % 2 === 0) return part;
    const c = document.createElement("code");
    c.textContent = part;
    return c;
  });
}

function showRust(res) {
  state.rust = res.rust;
  state.plain = res.plain;
  state.origins = res.plain ? res.origins || [] : [];
  state.notes = res.plain ? res.notes || {} : {};
  state.refusedLine = 0;
  el.modeNote.hidden = res.plain;
  if (!res.plain) {
    const why = res.why;
    el.modeNote.replaceChildren(...withCode(
      `Line ${why.line}: ${why.reason[0].toUpperCase()}${why.reason.slice(1)}. ` +
      "So this program uses the exact runtime (mod py) instead of plain Rust."));
  }
  el.refusal.hidden = true;
  el.rsBody.hidden = false;
  el.copy.disabled = el.save.disabled = false;
  el.run.disabled = state.running;
  el.pyMeta.textContent = (state.fileName ? `${state.fileName}: translated.` : "Translated.") +
    " Press Run both to compare the two programs.";
  paintRust();
  paintPython();
}

function paintRust() {
  const rust = state.rust;
  const helpers = state.plain;
  const cut = rust.indexOf(helpers ? HELPERS_MARK : RUNTIME_MARK);
  const mine = (cut < 0 ? rust : rust.slice(0, cut)).replace(/\n+$/, "");
  const runtime = cut < 0 ? "" : rust.slice(cut + 1).replace(/\n+$/, "");
  const mineLines = mine.split("\n").length;
  state.mineLines = mineLines;
  const runtimeLines = runtime ? runtime.split("\n").length : 0;
  const n = runtimeLines.toLocaleString("en");

  if (helpers) {
    el.rsMeta.textContent = runtime ? `Plain Rust: ${mineLines} lines, and ${n} lines of helpers`
                                    : `Plain Rust: ${mineLines} lines`;
  } else {
    el.rsMeta.textContent = `${mineLines} lines for your program, ${n} lines of runtime`;
  }

  let html = highlight(mine, RS, state.notes) + "\n";
  let gutter = numbers(1, mineLines);
  if (runtime) {
    const label = helpers
      ? (state.runtimeOpen ? "Hide the helpers"
                           : `// Helpers for the places where Python and Rust differ: ${n} lines. Show them`)
      : (state.runtimeOpen ? "Hide the runtime (mod py)"
                           : `mod py { ... }  The runtime that gives Rust Python's rules: ${n} lines. Show it`);
    html += `<button type="button" class="fold" id="fold" aria-expanded="${state.runtimeOpen}">${esc(label)}</button>`;
    gutter += "\n";
    if (state.runtimeOpen) {
      html += highlight(runtime, RS) + "\n";
      gutter += numbers(cut < 0 ? 0 : mineLines + 2, runtimeLines);
    }
  }
  el.rsCode.innerHTML = html;
  el.rsGutter.innerHTML = gutter;
  $("fold")?.addEventListener("click", () => { state.runtimeOpen = !state.runtimeOpen; paintRust(); });
  linkTo(document.activeElement === el.source ? caretLine() : state.linked, false);
}

/* ------------------------------------------------------------ which Rust lines came from which Python line */

const quietMotion = matchMedia("(prefers-reduced-motion: reduce)");

function rustRows(pyLine) {
  const rows = [];
  if (!pyLine) return rows;
  state.origins.forEach((o, i) => { if (o === pyLine && i < state.mineLines) rows.push(i); });
  return rows;
}

// Mark a Python line and the Rust lines it became; scroll the Rust into view if asked.
function linkTo(pyLine, scroll) {
  const rows = rustRows(pyLine);
  state.linked = rows.length ? pyLine : 0;
  const wrap = el.rsCode.parentElement;
  wrap.querySelectorAll(".link").forEach((b) => b.remove());
  for (const i of rows) {
    const b = document.createElement("div");
    b.className = "link";
    b.style.top = `${PAD_TOP + i * LINE}px`;
    b.style.width = `${el.rsCode.offsetWidth}px`;
    wrap.prepend(b);
  }
  paintPyLink();
  if (scroll && rows.length) {
    const box = el.rsCode.closest(".readonly");
    const top = PAD_TOP + rows[0] * LINE;
    const bottom = PAD_TOP + (rows[rows.length - 1] + 1) * LINE;
    if (top < box.scrollTop || bottom > box.scrollTop + box.clientHeight) {
      box.scrollTo({ top: Math.max(0, top - box.clientHeight / 3), behavior: quietMotion.matches ? "auto" : "smooth" });
    }
  }
}

function paintPyLink() {
  let band = document.querySelector(".python .link");
  if (!state.linked) { band?.remove(); return; }
  if (!band) {
    band = document.createElement("div");
    band.className = "link";
    el.pyHi.before(band);
  }
  band.style.top = `${PAD_TOP + (state.linked - 1) * LINE - el.source.scrollTop}px`;
}

function caretLine() {
  return el.source.value.slice(0, el.source.selectionStart).split("\n").length;
}

let hovering = false;
document.addEventListener("selectionchange", () => {
  if (document.activeElement === el.source && !hovering) linkTo(caretLine(), true);
});
el.rsCode.addEventListener("mousemove", (e) => {
  const i = Math.floor((e.clientY - el.rsCode.getBoundingClientRect().top - PAD_TOP) / LINE);
  const o = i >= 0 && i < state.mineLines ? state.origins[i] || 0 : 0;
  hovering = true;
  if (o !== state.linked) linkTo(o, false);
});
el.rsCode.addEventListener("mouseleave", () => {
  hovering = false;
  linkTo(document.activeElement === el.source ? caretLine() : 0, false);
});

/* ------------------------------------------------------------ running */

function setVerdict(stateName, word, note) {
  el.verdict.dataset.state = stateName;
  el.verdictWord.textContent = word;
  el.verdictNote.textContent = note;
}

function firstDifference(a, b) {
  const x = a.split("\n"), y = b.split("\n");
  for (let i = 0; i < Math.max(x.length, y.length); i++) if (x[i] !== y[i]) return i;
  return -1;
}

function renderOutput(target, out, markLine, stderrClass = "err") {
  target.replaceChildren();
  if (!out.stdout && !out.stderr) {
    const s = document.createElement("span");
    s.className = "empty";
    s.textContent = "(no output)";
    target.append(s);
    return;
  }
  const lines = out.stdout.split("\n");
  lines.forEach((line, i) => {
    const text = line + (i < lines.length - 1 ? "\n" : "");
    if (i === markLine) {
      const s = document.createElement("span");
      s.className = "diff";
      s.textContent = text;
      target.append(s);
    } else target.append(text);
  });
  if (out.stderr) {
    const s = document.createElement("span");
    s.className = stderrClass;
    s.textContent = (out.stdout && !out.stdout.endsWith("\n") ? "\n" : "") + out.stderr;
    target.append(s);
  }
}

// Rust's own words for an overflow, said in Python's terms.
function stopText(message) {
  const m = /^attempt to ([a-z ]+?) with overflow$/.exec(message.trim());
  return m ? `Stopped here: a number outgrew Rust's 64-bit i64 (attempt to ${m[1]} with overflow). ` +
             "Python's ints have no such limit."
           : message;
}

const seconds = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`);
const exitText = (out) => (out.unfinished ? "stopped" : `exit code ${out.code}`);

async function run() {
  if (state.running || !state.rust) return;
  state.running = true;
  el.run.disabled = true;
  setVerdict("running", "Running", "Python, and Rust through rustc");
  el.pyRunMeta.textContent = el.rsRunMeta.textContent = "";
  let res;
  try {
    res = await api("/api/run", { source: el.source.value, stdin: el.stdin.value });
  } catch (e) {
    setVerdict("norust", "Error", "the app's server stopped; reopen py2rs");
    state.running = false;
    return;
  }
  state.running = false;
  state.ran = true;
  document.querySelector(".outputs").classList.remove("stale");
  el.run.disabled = !state.rust;
  if (res.error) { showRefusal(res.error, el.source.value); setVerdict("idle", "Run", "to compare both outputs"); return; }

  const py = res.python, rs = res.rust;
  el.pyRunMeta.textContent = `${exitText(py)}, ran in ${seconds(py.ms)}`;
  if (rs.error) {
    renderOutput(el.pyOut, py, -1);
    renderOutput(el.rsOut, { stdout: "", stderr: rs.error }, -1);
    el.rsRunMeta.textContent = "";
    setVerdict("norust", "No Rust", "rustc was not found, so only Python ran");
    return;
  }
  el.rsRunMeta.textContent = `${exitText(rs)}, compiled in ${seconds(rs.compile_ms)}, ran in ${seconds(rs.ms)}`;
  const mark = res.verdict === "different" || res.verdict === "linux" ? firstDifference(py.stdout, rs.stdout) : -1;
  renderOutput(el.pyOut, py, mark);
  const stopped = res.verdict === "stopped";
  renderOutput(el.rsOut, stopped ? { ...rs, stderr: stopText(rs.stderr) } : rs, mark, stopped ? "stop" : "err");
  const bothFailed = py.code !== 0 && rs.code !== 0;
  if (res.verdict === "same") {
    setVerdict("same", "Same", bothFailed ? "output, and both stopped with an error" : "output, error and exit code");
  }
  else if (res.verdict === "stopped") setVerdict("stopped", "Stopped", "Rust stopped where it could not give Python's answer");
  else if (res.verdict === "unfinished") {
    const who = py.unfinished && rs.unfinished ? "Neither program finished" : `${py.unfinished ? "Python" : "Rust"} did not finish`;
    setVerdict("unfinished", "Unfinished", `${who}, so there is nothing whole to compare`);
  }
  else if (res.verdict === "linux") {
    setVerdict("linux", "Same", "as Python on Linux: the last digit of a float ** depends on the system");
  }
  else setVerdict("different", "Different", "a py2rs bug: the first difference is marked");
}

/* ------------------------------------------------------------ examples menu */

let examples = [];
let shown = null;  // the example in the editor, or null once the code is the person's own

function markExample(ex) {
  shown = ex;
  if (ex) state.file = state.fileName = "";
  el.exampleName.textContent = ex ? ex.title : state.fileName || "Your own code";
  document.title = `py2rs: ${el.exampleName.textContent}`;
  for (const b of menuItems()) b.setAttribute("aria-checked", String(b.dataset.name === ex?.name));
}

const menuItems = () => [...el.examplesMenu.querySelectorAll('[role="menuitemradio"]')];

function openMenu() {
  el.examplesMenu.hidden = false;
  el.examplesButton.setAttribute("aria-expanded", "true");
  const items = menuItems();
  (items.find((b) => b.getAttribute("aria-checked") === "true") || items[0])?.focus();
}

function closeMenu(refocus) {
  if (el.examplesMenu.hidden) return;
  el.examplesMenu.hidden = true;
  el.examplesButton.setAttribute("aria-expanded", "false");
  if (refocus) el.examplesButton.focus();
}

function chooseExample(ex) {
  closeMenu(false);
  markExample(ex);
  setSource(ex.source);
  el.source.setSelectionRange(0, 0);
  el.source.focus({ preventScroll: true });
  remember();
}

async function loadExamples() {
  ({ examples } = await api("/api/examples"));
  for (const ex of examples) {
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("role", "menuitemradio");
    b.setAttribute("aria-checked", "false");
    b.dataset.name = ex.name;
    b.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-check"/></svg>';
    const title = document.createElement("strong");
    title.textContent = ex.title;
    const note = document.createElement("span");
    note.textContent = ex.note;
    b.append(title, note);
    b.addEventListener("click", () => chooseExample(ex));
    el.examplesMenu.append(b);
  }
  const foot = document.createElement("p");
  foot.className = "menu-foot";
  foot.textContent = "Or open a .py file of your own, or simply type in the editor.";
  el.examplesMenu.append(foot);
}

el.examplesButton.addEventListener("click", () => (el.examplesMenu.hidden ? openMenu() : closeMenu(true)));
el.examplesButton.addEventListener("keydown", (e) => {
  if (e.key === "ArrowDown" && el.examplesMenu.hidden) { e.preventDefault(); openMenu(); }
});
el.examplesMenu.addEventListener("keydown", (e) => {
  const items = menuItems();
  const i = items.indexOf(document.activeElement);
  const go = (k) => { e.preventDefault(); items[(k + items.length) % items.length].focus(); };
  if (e.key === "ArrowDown") go(i + 1);
  else if (e.key === "ArrowUp") go(i - 1);
  else if (e.key === "Home") go(0);
  else if (e.key === "End") go(items.length - 1);
  else if (e.key === "Escape") { e.preventDefault(); closeMenu(true); }
  else if (e.key === "Tab") closeMenu(false);
});
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".picker")) closeMenu(false);
});

/* ------------------------------------------------------------ remembered between launches */

let rememberTimer = 0;
function remember() {
  if (location.hash === "#run") return;  // the README picture leaves the settings alone
  clearTimeout(rememberTimer);
  rememberTimer = setTimeout(() => {
    api("/api/settings", { set: { source: el.source.value, example: shown?.name || "", file: state.fileName } })
      .catch(() => {});
  }, 600);
}

/* ------------------------------------------------------------ light and dark */

const systemDark = matchMedia("(prefers-color-scheme: dark)");
let chosenTheme = document.documentElement.dataset.theme || "";  // "" follows Windows

function applyTheme() {
  const dark = chosenTheme ? chosenTheme === "dark" : systemDark.matches;
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.querySelector('meta[name="theme-color"]').content = dark ? "#1b2228" : "#dbe1e4";
  el.theme.setAttribute("aria-pressed", String(dark));
  el.theme.title = dark ? "Switch to light mode" : "Switch to dark mode";
  el.theme.querySelector("use").setAttribute("href", dark ? "#i-sun" : "#i-moon");
  el.theme.querySelector(".btn-label").textContent = dark ? "Light" : "Dark";
}
applyTheme();
systemDark.addEventListener("change", applyTheme);
el.theme.addEventListener("click", () => {
  chosenTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  applyTheme();
  api("/api/settings", { set: { theme: chosenTheme } }).catch(() => {});
});

/* ------------------------------------------------------------ why a helper exists */

function showTip(span) {
  const name = span.dataset.help;
  el.tipName.textContent = `${name}()`;
  const em = document.createElement("em");
  em.textContent = "Click to read the helper.";
  el.tipText.replaceChildren(...withCode(state.notes[name] || ""), em);
  el.tip.hidden = false;
  const r = span.getBoundingClientRect();
  const w = el.tip.offsetWidth, h = el.tip.offsetHeight;
  const left = Math.min(Math.max(8, r.left - 12), innerWidth - w - 8);
  const top = r.bottom + 8 + h < innerHeight ? r.bottom + 8 : r.top - h - 8;
  el.tip.style.left = `${left}px`;
  el.tip.style.top = `${top}px`;
}

function hideTip() { el.tip.hidden = true; }

el.rsCode.addEventListener("mouseover", (e) => {
  const span = e.target.closest(".t-help");
  if (span) showTip(span);
});
el.rsCode.addEventListener("mouseout", (e) => {
  if (e.target.closest(".t-help") && !e.relatedTarget?.closest?.(".t-help")) hideTip();
});
el.rsCode.addEventListener("click", (e) => {
  const span = e.target.closest(".t-help");
  if (!span) return;
  hideTip();
  showHelper(span.dataset.help);
});

// Unfold the helpers and bring one into view.
function showHelper(name) {
  if (!state.runtimeOpen) { state.runtimeOpen = true; paintRust(); }
  const cut = state.rust.indexOf(HELPERS_MARK);
  if (cut < 0) return;
  const lines = state.rust.slice(cut + 1).split("\n");
  const j = lines.findIndex((l) => new RegExp(`^(fn|trait|struct) ${name}\\b`).test(l));
  if (j < 0) return;
  let first = j;
  while (first > 0 && lines[first - 1].startsWith("///")) first--;
  const row = state.mineLines + 1 + first;  // the fold button takes one row
  const box = el.rsCode.closest(".readonly");
  box.scrollTo({ top: Math.max(0, PAD_TOP + row * LINE - 60), behavior: quietMotion.matches ? "auto" : "smooth" });
  const wrap = el.rsCode.parentElement;
  wrap.querySelectorAll(".link").forEach((b) => b.remove());
  for (let r = row; r <= state.mineLines + 1 + j; r++) {
    const b = document.createElement("div");
    b.className = "link";
    b.style.top = `${PAD_TOP + r * LINE}px`;
    b.style.width = `${el.rsCode.offsetWidth}px`;
    wrap.prepend(b);
  }
}

/* ------------------------------------------------------------ wiring */

async function start() {
  await loadExamples();
  const saved = location.hash === "#run" ? {} : await api("/api/settings").catch(() => ({}));
  const ex = examples.find((e) => e.name === saved.example);
  if (saved.source && !(ex && ex.source === saved.source)) {
    // The code on screen when the app last closed: the person's own.
    state.fileName = saved.file || "";
    state.file = state.fileName.replace(/\.[^.]*$/, "");
    markExample(null);
    await setSource(saved.source);
  } else if (ex || examples.length) {
    markExample(ex || examples[0]);
    await setSource((ex || examples[0]).source);
  }
  // Opening the app at #run runs the first example at once (used for the README picture).
  if (location.hash === "#run") run();
}

function setSource(text) {
  el.source.value = text;
  el.source.scrollTop = 0;
  state.runtimeOpen = false;
  resetRun();
  paintPython();
  return translateNow();
}

function resetRun() {
  if (!state.ran || el.verdict.dataset.state === "running") return;
  setVerdict("idle", "Run", "the code changed since the last run");
  document.querySelector(".outputs").classList.add("stale");
}

async function heartbeat() {
  try {
    const r = await api("/api/ping");
    if (r.rust) { el.toolchain.textContent = r.rust; delete el.toolchain.dataset.bad; }
    else if (r.rust_missing) { el.toolchain.textContent = "Rust not found"; el.toolchain.dataset.bad = ""; el.toolchain.title = r.rust_missing; }
    else el.toolchain.textContent = "Looking for rustc";
  } catch {
    el.toolchain.textContent = "Server stopped";
    el.toolchain.dataset.bad = "";
  }
}

// A button says what it just did for a moment.
function flash(button, text) {
  const label = button.querySelector(".btn-label");
  const use = button.querySelector("use");
  const was = [label.textContent, use.getAttribute("href")];
  label.textContent = text;
  use.setAttribute("href", "#i-check");
  button.classList.add("done");
  setTimeout(() => {
    [label.textContent] = was;
    use.setAttribute("href", was[1]);
    button.classList.remove("done");
  }, 1400);
}

async function copyRust() {
  if (!state.rust) return;
  await navigator.clipboard.writeText(state.rust);
  flash(el.copy, "Copied");
}

async function saveRust() {
  if (!state.rust) return;
  const name = (shown?.name || state.file || "program") + ".rs";
  if (window.showSaveFilePicker) {
    try {
      const handle = await showSaveFilePicker({ suggestedName: name, types: [{ description: "Rust source", accept: { "text/plain": [".rs"] } }] });
      const w = await handle.createWritable();
      await w.write(state.rust);
      await w.close();
      flash(el.save, "Saved");
    } catch { /* the person closed the dialog */ }
    return;
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([state.rust], { type: "text/plain" }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
}

el.source.addEventListener("input", () => {
  if (shown && shown.source !== el.source.value) markExample(null);
  paintPython();
  resetRun();
  scheduleTranslate();
  remember();
});
el.source.addEventListener("scroll", syncScroll);
el.source.addEventListener("keydown", onKey);
document.addEventListener("keydown", (e) => {
  const mod = e.ctrlKey || e.metaKey;
  if (!mod) return;
  const key = e.key.toLowerCase();
  if (e.key === "Enter" && e.target !== el.source) { e.preventDefault(); run(); }
  else if (key === "o" && !e.shiftKey) { e.preventDefault(); el.openFile.click(); }
  else if (key === "s" && !e.shiftKey) { e.preventDefault(); saveRust(); }
  else if (key === "c" && e.shiftKey) { e.preventDefault(); copyRust(); }
});
el.run.addEventListener("click", run);
el.copy.addEventListener("click", copyRust);
el.save.addEventListener("click", saveRust);
/* ------------------------------------------------------------ opening a .py file */

async function openPython(file) {
  if (!file) return;
  const text = await file.text();
  state.file = file.name.replace(/\.[^.]*$/, "") || "program";
  state.fileName = file.name;
  markExample(null);
  await setSource(text.replace(/\r\n?/g, "\n"));
  remember();
  el.source.setSelectionRange(0, 0);
  el.source.focus({ preventScroll: true });
}

el.open.addEventListener("click", () => el.openFile.click());
el.openFile.addEventListener("change", () => { openPython(el.openFile.files[0]); el.openFile.value = ""; });
const pyEditor = $("editor");
pyEditor.addEventListener("dragover", (e) => {
  if (![...e.dataTransfer.items].some((i) => i.kind === "file")) return;
  e.preventDefault();
  pyEditor.classList.add("dropping");
});
pyEditor.addEventListener("dragleave", () => pyEditor.classList.remove("dropping"));
pyEditor.addEventListener("drop", (e) => {
  const file = e.dataTransfer.files[0];
  pyEditor.classList.remove("dropping");
  if (!file) return;
  e.preventDefault();
  openPython(file);
});

window.addEventListener("pagehide", () => {
  navigator.sendBeacon("/api/bye", new Blob([JSON.stringify({ token: TOKEN })], { type: "application/json" }));
});

paintPython();
heartbeat();
setInterval(heartbeat, 4000);
start();
