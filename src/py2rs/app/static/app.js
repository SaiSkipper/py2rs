"use strict";

const TOKEN = document.querySelector('meta[name="py2rs-token"]').content;
const $ = (id) => document.getElementById(id);
const LINE = 21;   // px, matches --code-line
const PAD_TOP = 12;

const el = {
  source: $("source"), pyHi: $("py-highlight"), pyGutter: $("py-gutter"), pyMeta: $("py-meta"),
  rsCode: $("rs-code"), rsGutter: $("rs-gutter"), rsMeta: $("rs-meta"), rsBody: $("rust-body"),
  modeNote: $("mode-note"), refusal: $("refusal"), refusalMessage: $("refusal-message"), refusalWhere: $("refusal-where"),
  examples: $("examples"), ownCode: $("own-code"), run: $("run"), toolchain: $("toolchain"),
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
                file: "", fileName: "" };  // an opened .py file: its name without and with the extension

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

function highlight(text, lang) {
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

  let html = highlight(mine, RS) + "\n";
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

const seconds = (ms) => (ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${ms} ms`);
const exitText = (code) => (code === null ? "timed out" : `exit code ${code}`);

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
  el.pyRunMeta.textContent = `${exitText(py.code)}, ran in ${seconds(py.ms)}`;
  if (rs.error) {
    renderOutput(el.pyOut, py, -1);
    renderOutput(el.rsOut, { stdout: "", stderr: rs.error }, -1);
    el.rsRunMeta.textContent = "";
    setVerdict("norust", "No Rust", "rustc was not found, so only Python ran");
    return;
  }
  el.rsRunMeta.textContent = `${exitText(rs.code)}, compiled in ${seconds(rs.compile_ms)}, ran in ${seconds(rs.ms)}`;
  const mark = res.verdict === "different" ? firstDifference(py.stdout, rs.stdout) : -1;
  renderOutput(el.pyOut, py, mark);
  renderOutput(el.rsOut, rs, mark, res.verdict === "stopped" ? "stop" : "err");
  const bothFailed = py.code !== 0 && rs.code !== 0;
  if (res.verdict === "same") {
    setVerdict("same", "Same", bothFailed ? "output, and both stopped with an error" : "output, error and exit code");
  }
  else if (res.verdict === "stopped") setVerdict("stopped", "Stopped", "Rust stopped where it could not give Python's answer");
  else setVerdict("different", "Different", "a py2rs bug: the first difference is marked");
}

/* ------------------------------------------------------------ wiring */

let shown = null;  // the example in the editor, or null once the code is the person's own

function markExample(ex) {
  shown = ex;
  if (ex) state.file = state.fileName = "";
  for (const b of el.examples.querySelectorAll("button")) b.setAttribute("aria-current", String(b.dataset.name === ex?.name));
  el.ownCode.hidden = Boolean(ex);
}

async function loadExamples() {
  const { examples } = await api("/api/examples");
  for (const ex of examples) {
    const b = document.createElement("button");
    b.type = "button";
    b.dataset.name = ex.name;
    const title = document.createElement("strong");
    title.textContent = ex.title;
    const note = document.createElement("span");
    note.textContent = ex.note;
    b.append(title, note);
    b.addEventListener("click", () => {
      markExample(ex);
      setSource(ex.source);
      el.source.setSelectionRange(0, 0);
      el.source.focus({ preventScroll: true });
    });
    const li = document.createElement("li");
    li.append(b);
    el.examples.append(li);
  }
  if (examples.length) {
    markExample(examples[0]);
    await setSource(examples[0].source);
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

el.source.addEventListener("input", () => {
  if (shown && shown.source !== el.source.value) markExample(null);
  paintPython();
  resetRun();
  scheduleTranslate();
});
el.source.addEventListener("scroll", syncScroll);
el.source.addEventListener("keydown", onKey);
document.addEventListener("keydown", (e) => {
  if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && e.target !== el.source) { e.preventDefault(); run(); }
});
el.run.addEventListener("click", run);
el.copy.addEventListener("click", async () => {
  await navigator.clipboard.writeText(state.rust);
  el.copy.textContent = "Copied";
  setTimeout(() => { el.copy.textContent = "Copy"; }, 1400);
});
el.save.addEventListener("click", async () => {
  const name = (shown?.name || state.file || "program") + ".rs";
  if (window.showSaveFilePicker) {
    try {
      const handle = await showSaveFilePicker({ suggestedName: name, types: [{ description: "Rust source", accept: { "text/plain": [".rs"] } }] });
      const w = await handle.createWritable();
      await w.write(state.rust);
      await w.close();
      el.save.textContent = "Saved";
      setTimeout(() => { el.save.textContent = "Save .rs"; }, 1400);
    } catch { /* the person closed the dialog */ }
    return;
  }
  const a = document.createElement("a");
  a.href = URL.createObjectURL(new Blob([state.rust], { type: "text/plain" }));
  a.download = name;
  a.click();
  URL.revokeObjectURL(a.href);
});
/* ------------------------------------------------------------ opening a .py file */

async function openPython(file) {
  if (!file) return;
  const text = await file.text();
  markExample(null);
  state.file = file.name.replace(/\.[^.]*$/, "") || "program";
  state.fileName = file.name;
  await setSource(text.replace(/\r\n?/g, "\n"));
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
loadExamples();
