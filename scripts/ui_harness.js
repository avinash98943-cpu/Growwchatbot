/* Headless DOM harness for Phase 6's browser-side checks.
 *
 * Runs app.js in a Node VM with a minimal DOM and a stubbed fetch, then reports
 * what the client actually did. The gate calls this with APP_JS and INDEX_HTML
 * set; no real browser or network is needed.
 */
const fs = require("fs");
const vm = require("vm");

const js = fs.readFileSync(process.env.APP_JS, "utf8");
const html = fs.readFileSync(process.env.INDEX_HTML, "utf8");
const chipQuestions = [...html.matchAll(/data-question="([^"]+)"/g)].map((m) => m[1]);

class N {
  constructor(tag) {
    this.tag = tag;
    this.children = [];
    this.style = {};
    this.dataset = {};
    this.attrs = {};
    this.className = "";
    this._text = "";
    this.listeners = {};
    this.disabled = false;
    this.value = "";
    this.scrollHeight = 40;
    this.scrollTop = 0;
    this._parent = null;
  }
  append(...items) {
    for (const item of items) {
      const node = item instanceof N ? item : new N("#text");
      if (!(item instanceof N)) node._text = String(item);
      node._parent = this;
      this.children.push(node);
    }
  }
  appendChild(node) { this.append(node); }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map((c) => c.textContent).join(""); }
  set innerHTML(value) { this._html = String(value); }
  addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
  dispatch(type, event) { for (const fn of this.listeners[type] || []) fn(event); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  removeAttribute(k) { delete this.attrs[k]; }
  get lastElementChild() { return this.children[this.children.length - 1] || null; }
  descendants() {
    const out = [];
    for (const child of this.children) { out.push(child); out.push(...child.descendants()); }
    return out;
  }
  querySelector(selector) {
    const cls = selector.replace(/^\./, "");
    return this.descendants().find((c) => c.className.split(/\s+/).includes(cls)) || null;
  }
  remove() {
    if (this._parent) {
      const i = this._parent.children.indexOf(this);
      if (i >= 0) this._parent.children.splice(i, 1);
    }
  }
  focus() {}
}

const ids = [
  "transcript", "welcome", "messages", "composer", "input", "send", "howBtn",
  "howDialog", "howClose", "stages", "modeBadge", "corpusText", "chips",
];
const nodes = {};
for (const id of ids) nodes[id] = new N("div");
nodes.input.tag = "textarea";
nodes.transcript.scrollHeight = 1000;
nodes.howDialog.showModal = () => {};
nodes.howDialog.close = () => {};
chipQuestions.forEach((question) => {
  const chip = new N("button");
  chip.className = "chip";
  chip.dataset.question = question;
  nodes.chips.append(chip);
});

const document = {
  getElementById: (id) => nodes[id] || null,
  createElement: (tag) => new N(tag),
  createDocumentFragment: () => new N("#fragment"),
};

const calls = [];
const errors = [];
const ok = (data) => ({ ok: true, status: 200, json: async () => data });

async function fetchStub(url, opts) {
  calls.push({ url, opts });
  if (url === "/api/health") return ok({ documents: 5, mode: "extractive", model: "all-MiniLM-L6-v2" });
  if (url === "/api/stages") return ok({ stages: [{ n: 1, name: "Loading", detail: "d", metric: "m" }] });
  return ok({
    type: "answer",
    answer: "The expense ratio is 0.74%.",
    citation: {
      title: "HDFC Flexi Cap Direct Plan Growth",
      url: "https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth",
      section: "Fund details",
    },
    last_updated: "2026-11-29",
    mode: "llm",
    trace: { query: "expense ratio", retrieved: [{ scheme: "Flexi Cap", section: "Fund details", score: 0.8, text: "A fact." }] },
  });
}

const sandbox = {
  document, fetch: fetchStub, URL, Date, JSON, Math, String, Number, Array, Object,
  Promise, setTimeout, clearTimeout,
  requestAnimationFrame: (fn) => fn(),
  console: { log() {}, warn() {}, error: (...args) => errors.push(args.join(" ")) },
};
vm.createContext(sandbox);
vm.runInContext(
  js + "\n;globalThis.__api = { send, detectPii, maskPii, form, input, messages, state, document };",
  sandbox,
);
const api = sandbox.__api;
const chatCalls = () => calls.filter((c) => c.url === "/api/chat");
const pause = () => new Promise((r) => setTimeout(r, 20));

(async () => {
  await pause(); // let the boot-time /api/health fetch resolve

  await api.send("My PAN is ABCDE1234F, check my folio");
  const piiCalls = chatCalls().length;
  const transcriptText = api.messages.textContent;
  const masked = transcriptText.includes("••••••") && !transcriptText.includes("ABCDE1234F");
  const notice = api.messages.lastElementChild ? api.messages.lastElementChild.textContent : "";
  const neverSent = notice.includes("never sent");

  const beforeChip = chatCalls().length;
  const chips = api.document.getElementById("chips");
  chips.dispatch("click", { target: { closest: () => chips.children[0] } });
  await pause();
  const chipDelta = chatCalls().length - beforeChip;
  const chipMessage = chipDelta ? JSON.parse(chatCalls().at(-1).opts.body).message : null;

  const beforeKey = chatCalls().length;
  api.input.value = "expense ratio of HDFC Flexi Cap";
  api.input.dispatch("keydown", { key: "Enter", shiftKey: false, preventDefault() {} });
  await pause();
  const keyDelta = chatCalls().length - beforeKey;

  const beforeShift = chatCalls().length;
  api.input.dispatch("keydown", { key: "Enter", shiftKey: true, preventDefault() {} });
  await pause();
  const shiftDelta = chatCalls().length - beforeShift;

  process.stdout.write(JSON.stringify({
    chipQuestions, piiCalls, masked, neverSent, chipDelta, chipMessage,
    keyDelta, shiftDelta, errors,
    healthCalls: calls.filter((c) => c.url === "/api/health").length,
  }));
})();
