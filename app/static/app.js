/* Groww · Mutual Fund Facts — chat client.
   No message is persisted: conversation lives in memory for this page view only. */

const transcript = document.getElementById("transcript");
const welcome = document.getElementById("welcome");
const messages = document.getElementById("messages");
const form = document.getElementById("composer");
const input = document.getElementById("input");
const sendBtn = document.getElementById("send");
const howBtn = document.getElementById("howBtn");
const howDialog = document.getElementById("howDialog");
const howClose = document.getElementById("howClose");
const stagesEl = document.getElementById("stages");
const modeBadge = document.getElementById("modeBadge");
const corpusText = document.getElementById("corpusText");

const SCHEMES = ["HDFC Large Cap", "HDFC Flexi Cap", "HDFC ELSS Tax Saver", "HDFC Mid Cap"];

const state = { pending: false, started: false };

/* ---------------------------------------------------------------- privacy
   Checked in the browser first: if a personal identifier is present the message
   is masked on screen and never sent to the server. The API keeps its own guard
   as a backstop for non-browser callers. */
const PII_PATTERNS = [
  { kind: "PAN", re: /\b[A-Z]{5}\d{4}[A-Z]\b/gi },
  { kind: "Aadhaar", re: /\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b/g },
  { kind: "OTP", re: /\b(?:otp|verification code)\b[^\d]{0,15}\d{4,8}\b/gi },
  { kind: "email", re: /[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}/g },
  { kind: "phone", re: /(?<!\d)(?:\+?91[\s-]?)?[6-9]\d{9}(?!\d)/g },
  { kind: "account", re: /\b(?:account|a\/c|folio)\b[^\d]{0,20}\d{9,18}\b/gi },
];

function detectPii(text) {
  for (const pattern of PII_PATTERNS) {
    pattern.re.lastIndex = 0;
    if (pattern.re.test(text)) return pattern.kind;
  }
  return null;
}

function maskPii(text) {
  let masked = text;
  for (const pattern of PII_PATTERNS) {
    pattern.re.lastIndex = 0;
    masked = masked.replace(pattern.re, "••••••");
  }
  return masked;
}

/* ---------------------------------------------------------------- icons */
const ICON = {
  mark: '<svg viewBox="0 0 24 24" fill="none"><path d="M5 15.5 10 10l3.2 3.2L19 7" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/><path d="M14.5 7H19v4.5" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  doc: '<svg viewBox="0 0 24 24" fill="none"><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M14 3v5h5M8.5 13h7M8.5 16.5h4.5" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  go: '<svg viewBox="0 0 24 24" fill="none"><path d="M7 17 17 7M9 7h8v8" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>',
  info: '<svg viewBox="0 0 24 24" fill="none"><circle cx="12" cy="12" r="9" stroke="currentColor" stroke-width="1.6"/><path d="M12 11v5.5M12 7.8v.4" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>',
};

/* ---------------------------------------------------------------- helpers */
function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

function scrollDown() {
  requestAnimationFrame(() => {
    transcript.scrollTop = transcript.scrollHeight;
  });
}

function hideWelcome() {
  if (welcome && welcome.style.display !== "none") welcome.style.display = "none";
}

/* Emphasise figures (₹ amounts, percentages, durations) without changing the text. */
function emphasise(text) {
  const frag = document.createDocumentFragment();
  const pattern = /(₹\s?[\d,]+(?:\.\d+)?(?:\s?(?:Cr|L|Lakh))?|\d[\d,]*(?:\.\d+)?\s?%|\d+(?:\.\d+)?[\s-]?(?:years?|months?|days?)\b)/gi;
  let last = 0;
  let match;
  while ((match = pattern.exec(text)) !== null) {
    if (match.index > last) frag.append(text.slice(last, match.index));
    frag.append(el("strong", null, match[0]));
    last = match.index + match[0].length;
  }
  if (last < text.length) frag.append(text.slice(last));
  return frag;
}

function hostOf(url) {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return "groww.in";
  }
}

/* ---------------------------------------------------------------- rendering */
function addUser(text) {
  const row = el("div", "msg user");
  row.append(el("div", "user-bubble", text));
  messages.append(row);
  scrollDown();
}

function addTyping() {
  const row = el("div", "msg bot");
  const avatar = el("div", "avatar");
  avatar.innerHTML = ICON.mark;
  const body = el("div", "bot-body");
  const typing = el("div", "typing");
  const dots = el("span", "dots");
  dots.innerHTML = "<i></i><i></i><i></i>";
  typing.append(dots, el("span", null, "Checking the official page…"));
  body.append(typing);
  row.append(avatar, body);
  messages.append(row);
  scrollDown();
  return row;
}

function citationCard(citation) {
  const card = el("a", "cite");
  card.href = citation.url;
  card.target = "_blank";
  card.rel = "noopener noreferrer";

  const icon = el("span", "cite-icon");
  icon.innerHTML = ICON.doc;

  const text = el("span", "cite-text");
  text.append(el("span", "cite-title", citation.title || "Groww source"));
  const sub = el("span", "cite-sub", `${citation.section || "Scheme page"} · ${hostOf(citation.url)}`);
  text.append(sub);

  const go = el("span", "cite-go");
  go.innerHTML = ICON.go;

  card.append(icon, text, go);
  return card;
}

function tracePanel(trace) {
  if (!trace || !Array.isArray(trace.retrieved) || trace.retrieved.length === 0) return null;

  const details = el("details", "trace");
  details.append(el("summary", null, "How this answer was found"));

  const list = el("ol", "trace-list");
  for (const item of trace.retrieved) {
    const li = el("li", "trace-item");
    const head = el("div", "trace-head");
    const left = el("span", null, `${item.scheme} · ${item.section}`);
    const score = el("span", "trace-score", item.score.toFixed(2));
    head.append(left, score);

    const bar = el("div", "trace-bar");
    const fill = el("i");
    fill.style.width = `${Math.max(4, Math.min(100, item.score * 100))}%`;
    bar.append(fill);

    const text = el("div", "trace-text", item.text);
    li.append(head, bar, text);
    list.append(li);
  }
  details.append(list);
  return details;
}

function notice(text) {
  const box = el("div", "notice");
  const icon = el("span");
  icon.innerHTML = ICON.info;
  box.append(icon, el("span", null, text));
  return box;
}

function addBot(data) {
  const row = el("div", "msg bot");
  const avatar = el("div", "avatar");
  avatar.innerHTML = ICON.mark;

  const body = el("div", "bot-body");
  const answer = el("p", "answer");
  answer.append(emphasise(data.answer));
  body.append(answer);

  if (data.type === "refuse") {
    body.append(notice("This assistant answers facts only — it never recommends, ranks or advises on suitability."));
  } else if (data.type === "pii_block") {
    body.append(notice("No personal identifiers are accepted, stored or logged by this assistant."));
  } else if (data.type === "not_found") {
    body.append(notice("That fact isn't on the five official pages this demo is limited to."));
  } else if (data.type === "clarify") {
    const quick = el("div", "quick");
    for (const scheme of SCHEMES) {
      const btn = el("button", null, scheme);
      btn.type = "button";
      btn.addEventListener("click", () => {
        const q = data.trace && data.trace.query ? data.trace.query : "expense ratio";
        send(`${scheme} — ${q}`);
      });
      quick.append(btn);
    }
    body.append(quick);
  }

  if (data.citation && data.citation.url) {
    body.append(citationCard(data.citation));
  }

  const meta = el("div", "meta");
  meta.append(el("span", null, `Last updated from sources: ${data.last_updated}`));
  meta.append(el("span", "dot-sep", "·"));
  if (data.mode === "extractive") {
    meta.append(el("span", "mode", "extractive demo"));
  } else if (data.mode === "curated") {
    meta.append(el("span", "mode", "curated note"));
  } else if (data.mode === "guardrail") {
    meta.append(el("span", "mode", "guardrail"));
  }
  body.append(meta);

  const trace = tracePanel(data.trace);
  if (trace) body.append(trace);

  row.append(avatar, body);
  messages.append(row);
  scrollDown();
}

function addError(message) {
  const row = el("div", "msg bot");
  const avatar = el("div", "avatar");
  avatar.innerHTML = ICON.mark;
  const body = el("div", "bot-body");
  body.append(el("p", "answer", "Something went wrong while checking the source page."));
  body.append(notice(message || "Please try again in a moment."));
  row.append(avatar, body);
  messages.append(row);
  scrollDown();
}

/* ---------------------------------------------------------------- send */
function localPiiResponse(kind) {
  return {
    type: "pii_block",
    answer:
      "I can't accept PAN, Aadhaar, account numbers, OTPs, emails, or phone numbers. Please remove " +
      "that and ask your scheme question again — I only need the fund name and the fact you're after.",
    citation: {
      title: "HDFC Mutual Fund",
      url: "https://groww.in/mutual-funds/amc/hdfc-mutual-funds",
      section: "Scheme page",
    },
    last_updated: new Date().toISOString().slice(0, 10),
    refusal_reason: `pii:${kind}`,
    mode: "guardrail",
    trace: { query: "", retrieved: [] },
  };
}

async function send(text) {
  const question = (text || "").trim();
  if (!question || state.pending) return;

  state.pending = true;
  state.started = true;
  sendBtn.disabled = true;
  transcript.setAttribute("aria-busy", "true");
  hideWelcome();

  const pii = detectPii(question);
  if (pii) {
    addUser(maskPii(question));
    addBot(localPiiResponse(pii));
    const box = messages.lastElementChild.querySelector(".notice");
    if (box) box.lastElementChild.textContent = "Checked in your browser — this message was never sent to the server.";
    state.pending = false;
    sendBtn.disabled = false;
    transcript.removeAttribute("aria-busy");
    input.value = "";
    resize();
    input.focus();
    return;
  }

  addUser(question);

  input.value = "";
  resize();

  const typing = addTyping();

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: question }),
    });
    const data = await res.json().catch(() => ({}));
    typing.remove();
    if (!res.ok) {
      addError(data.detail || `Request failed (${res.status}).`);
    } else {
      addBot(data);
    }
  } catch (err) {
    typing.remove();
    addError(err instanceof Error ? err.message : String(err));
  } finally {
    state.pending = false;
    sendBtn.disabled = false;
    transcript.removeAttribute("aria-busy");
    input.focus();
  }
}

/* ---------------------------------------------------------------- composer */
function resize() {
  input.style.height = "auto";
  input.style.height = `${Math.min(input.scrollHeight, 152)}px`;
}

form.addEventListener("submit", (event) => {
  event.preventDefault();
  send(input.value);
});

input.addEventListener("input", resize);

let composing = false;
input.addEventListener("compositionstart", () => { composing = true; });
input.addEventListener("compositionend", () => { composing = false; });

input.addEventListener("keydown", (event) => {
  if (event.key === "Enter" && !event.shiftKey && !composing) {
    event.preventDefault();
    send(input.value);
  }
});

document.getElementById("chips").addEventListener("click", (event) => {
  const chip = event.target.closest(".chip");
  if (chip) send(chip.dataset.question);
});

/* ---------------------------------------------------------------- meta panels */
async function loadHealth() {
  try {
    const res = await fetch("/api/health");
    const data = await res.json();
    if (data.mode === "llm") {
      modeBadge.textContent = `llm · ${data.model}`;
    } else {
      modeBadge.textContent = "extractive fallback";
    }
    if (data.documents) {
      corpusText.textContent = `HDFC Mutual Fund · ${data.documents} pages`;
    }
  } catch {
    modeBadge.textContent = "offline";
  }
}

async function loadStages() {
  if (stagesEl.dataset.loaded === "1") return;
  try {
    const res = await fetch("/api/stages");
    const data = await res.json();
    stagesEl.replaceChildren();
    for (const stage of data.stages) {
      const li = el("li");
      const n = el("span", "stage-n", String(stage.n));
      const mid = el("div");
      mid.append(el("div", "stage-name", stage.name));
      mid.append(el("div", "stage-detail", stage.detail));
      const metric = el("span", "stage-metric", stage.metric);
      li.append(n, mid, metric);
      stagesEl.append(li);
    }
    stagesEl.dataset.loaded = "1";
  } catch {
    stagesEl.replaceChildren(el("li", null, "Could not load stage stats."));
  }
}

howBtn.addEventListener("click", () => {
  loadStages();
  howDialog.showModal();
});
howClose.addEventListener("click", () => howDialog.close());
howDialog.addEventListener("click", (event) => {
  if (event.target === howDialog) howDialog.close();
});

/* ---------------------------------------------------------------- boot */
loadHealth();
resize();
input.focus();
