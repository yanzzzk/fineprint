// FinePrint front end. No framework and no build step: one ES module.
//
// Everything that comes from a document or from the model is inserted with
// textContent / text nodes, never innerHTML, so nothing in a contract or an
// answer can inject markup into the page.

const $ = (id) => document.getElementById(id);
const SVG_NS = "http://www.w3.org/2000/svg";

const state = {
  config: null,
  report: null,
  filename: null,
  history: [], // chat turns already answered: [{role, content}]
  anchors: {}, // "flag-0" | "term-2" -> id of the <mark> that shows it
  busy: false,
  timer: null,
};

// ---------------------------------------------------------------- helpers

/** Create an element. `props.text` sets textContent; `on*` adds listeners. */
function h(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child);
  }
  return node;
}

function svg(tag, attrs = {}, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
}

async function errorMessage(response) {
  try {
    const body = await response.json();
    if (typeof body.detail === "string") return body.detail;
  } catch {
    /* not JSON: fall through */
  }
  return `The request failed (${response.status}). Try again.`;
}

async function getJSON(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) throw new Error(await errorMessage(response));
  return response.json();
}

function postJSON(path, body) {
  return fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

/** Parse a server-sent-event stream from a fetch() response. */
async function* readEvents(response) {
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let boundary;
    while ((boundary = buffer.indexOf("\n\n")) >= 0) {
      const frame = buffer.slice(0, boundary);
      buffer = buffer.slice(boundary + 2);
      let event = "message";
      let data = "";
      for (const line of frame.split("\n")) {
        if (line.startsWith("event:")) event = line.slice(6).trim();
        else if (line.startsWith("data:")) data += line.slice(5).trim();
      }
      if (data) yield { event, data: JSON.parse(data) };
    }
  }
}

function show(view) {
  for (const name of ["input", "loading", "report"]) $(`view-${name}`).hidden = name !== view;
  window.scrollTo(0, 0);
}

let toastTimer = null;
function toast(message) {
  const node = $("toast");
  node.textContent = message;
  node.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (node.hidden = true), 2400);
}

function showInputError(message) {
  const node = $("input-error");
  node.textContent = message || "";
  node.hidden = !message;
}

const wordCount = (text) => (text.trim().match(/\S+/g) || []).length;

// ---------------------------------------------------------------- input view

function updateMeta() {
  const text = $("doc-text").value;
  const limit = state.config?.limits.max_doc_chars ?? Infinity;
  if (!text.trim()) {
    $("doc-meta").textContent = "";
    return;
  }
  const parts = [];
  if (state.filename) parts.push(state.filename);
  parts.push(`${wordCount(text).toLocaleString()} words`);
  if (text.length > limit) parts.push(`over the ${limit.toLocaleString()}-character limit`);
  $("doc-meta").textContent = parts.join(" · ");
}

function setDocument(text, filename) {
  $("doc-text").value = text;
  $("doc-text").scrollTop = 0;
  state.filename = filename || null;
  showInputError("");
  updateMeta();
}

async function loadFile(file) {
  if (!file) return;
  showInputError("");
  $("doc-meta").textContent = `Reading ${file.name}…`;
  const form = new FormData();
  form.append("file", file);
  try {
    const result = await getJSON("/api/extract", { method: "POST", body: form });
    setDocument(result.text, result.filename);
  } catch (error) {
    updateMeta();
    showInputError(error.message);
  }
}

async function loadSample(id) {
  try {
    const sample = await getJSON(`/api/samples/${id}`);
    setDocument(sample.text, `Sample: ${sample.title}`);
  } catch (error) {
    showInputError(error.message);
  }
}

function bindInput() {
  const form = $("doc-form");
  const textarea = $("doc-text");

  form.addEventListener("submit", (event) => {
    event.preventDefault();
    analyze();
  });
  textarea.addEventListener("input", () => {
    state.filename = null;
    updateMeta();
  });
  textarea.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) analyze();
  });

  $("upload-btn").addEventListener("click", () => $("file-input").click());
  $("file-input").addEventListener("change", (event) => {
    loadFile(event.target.files[0]);
    event.target.value = "";
  });

  let depth = 0; // dragenter/leave fire for every child element
  form.addEventListener("dragenter", (event) => {
    event.preventDefault();
    depth += 1;
    $("drop-hint").hidden = false;
  });
  form.addEventListener("dragover", (event) => event.preventDefault());
  form.addEventListener("dragleave", () => {
    depth = Math.max(0, depth - 1);
    if (!depth) $("drop-hint").hidden = true;
  });
  form.addEventListener("drop", (event) => {
    event.preventDefault();
    depth = 0;
    $("drop-hint").hidden = true;
    loadFile(event.dataTransfer.files[0]);
  });
}

function renderConfig() {
  const { config } = state;
  const badge = $("mode-badge");
  badge.hidden = false;
  if (config.ai_enabled) {
    badge.textContent = `${config.provider_label} · ${config.model}`;
  } else {
    badge.textContent = "Demo mode · keyword scan, no AI key";
    badge.classList.add("demo");
    badge.title = "Set ANTHROPIC_API_KEY or OPENAI_API_KEY on the server to turn on real AI analysis.";
  }
  $("sample-list").replaceChildren(
    ...config.samples.map((sample) =>
      h("button", {
        type: "button",
        class: "chip",
        text: sample.title,
        title: sample.blurb,
        onclick: () => loadSample(sample.id),
      }),
    ),
  );
}

// ---------------------------------------------------------------- analysis

function setStep(current) {
  const order = ["reading", "thinking", "writing"];
  for (const item of $("loading-steps").children) {
    const position = order.indexOf(item.dataset.step) - order.indexOf(current);
    item.className = position < 0 ? "done" : position === 0 ? "active" : "";
  }
}

function startTimer(describe) {
  const started = Date.now();
  const tick = () => {
    const seconds = Math.round((Date.now() - started) / 1000);
    $("loading-detail").textContent = [`${seconds}s`, describe()].filter(Boolean).join(" · ");
  };
  tick();
  state.timer = setInterval(tick, 500);
}

function stopTimer() {
  clearInterval(state.timer);
  state.timer = null;
}

async function analyze() {
  if (state.busy) return;
  const text = $("doc-text").value.trim();
  if (text.length < 40) {
    showInputError("Paste the text of a document first (at least a few sentences).");
    return;
  }
  state.busy = true;
  showInputError("");
  $("loading-title").textContent = "Reviewing your document";
  let written = 0;
  show("loading");
  setStep("reading");
  startTimer(() => (written ? `${written.toLocaleString()} characters of the report written` : ""));

  try {
    const response = await postJSON("/api/analyze", { text, filename: state.filename });
    if (!response.ok) throw new Error(await errorMessage(response));
    let report = null;
    for await (const { event, data } of readEvents(response)) {
      if (event === "status") setStep("thinking");
      else if (event === "progress") {
        written = data.chars;
        setStep("writing");
      } else if (event === "report") report = data;
      else if (event === "error") throw new Error(data.message);
    }
    if (!report) throw new Error("The connection closed before the report arrived. Try again.");
    state.report = report;
    history.pushState({}, "", `/r/${report.id}`);
    renderReport();
  } catch (error) {
    show("input");
    showInputError(error.message);
  } finally {
    stopTimer();
    state.busy = false;
  }
}

async function loadReport(id) {
  $("loading-title").textContent = "Opening the report";
  $("loading-detail").textContent = "";
  setStep("reading");
  show("loading");
  try {
    state.report = await getJSON(`/api/reports/${id}`);
    renderReport();
  } catch (error) {
    history.replaceState({}, "", "/");
    show("input");
    showInputError(error.message);
  }
}

// ---------------------------------------------------------------- report view

const RISK_LABEL = { low: "Low risk", moderate: "Moderate risk", high: "High risk" };

function gauge(score, level) {
  const arc = "M 12 62 A 48 48 0 0 1 108 62";
  const base = { d: arc, fill: "none", "stroke-width": 10, "stroke-linecap": "round", pathLength: 100 };
  return h(
    "div",
    { class: `gauge risk-${level}` },
    svg(
      "svg",
      { viewBox: "0 0 120 74", role: "img", "aria-label": `Risk score ${score} out of 100` },
      svg("path", { ...base, class: "track" }),
      svg("path", { ...base, class: "value", "stroke-dasharray": `${Math.max(score, 1)} 100` }),
      svg("text", { x: 60, y: 56, "text-anchor": "middle", class: "score" }, String(score)),
      svg("text", { x: 60, y: 70, "text-anchor": "middle", class: "out-of" }, "RISK / 100"),
    ),
    h("div", { class: "gauge-label", text: RISK_LABEL[level] }),
  );
}

function verdictCard(a) {
  return h(
    "section",
    { class: "card section verdict" },
    gauge(a.risk_score, a.risk_level),
    h("div", {}, h("p", { class: "verdict-text", text: a.verdict }), h("p", { class: "summary", text: a.summary })),
  );
}

function termsCard(a) {
  if (!a.key_terms.length) return null;
  const cards = a.key_terms.map((term, index) => {
    const grounded = Boolean(state.anchors[`term-${index}`]);
    return h(
      grounded ? "button" : "div",
      {
        class: "term-card",
        type: grounded ? "button" : null,
        title: grounded ? "Show in the document" : null,
        onclick: grounded ? () => reveal(`term-${index}`) : null,
      },
      h("div", { class: "term-label", text: term.label }),
      h("div", { class: "term-value", text: term.value }),
      term.detail && h("div", { class: "term-detail", text: term.detail }),
    );
  });
  return h("section", { class: "card section" }, h("h2", { text: "Key terms" }), h("div", { class: "terms" }, cards));
}

function flagCard(flag, index) {
  const grounded = Boolean(state.anchors[`flag-${index}`]);
  const quote = h(
    grounded ? "button" : "div",
    {
      class: "quote",
      type: grounded ? "button" : null,
      title: grounded ? "Show this clause in the document" : null,
      onclick: grounded ? () => reveal(`flag-${index}`) : null,
    },
    `“${flag.quote}”`,
    !grounded && h("span", { class: "quote-note", text: "Not found word for word in the document; check the original." }),
  );
  return h(
    "article",
    { class: `flag sev-${flag.severity}` },
    h(
      "div",
      { class: "flag-head" },
      h("span", { class: "pill", text: flag.severity }),
      h("span", { class: "tag", text: flag.category }),
    ),
    h("h3", { text: flag.headline }),
    quote,
    h(
      "dl",
      {},
      h("div", {}, h("dt", { text: "What it means" }), h("dd", { text: flag.explanation })),
      h("div", {}, h("dt", { text: "What you can ask for" }), h("dd", { text: flag.suggestion })),
    ),
    h(
      "div",
      { class: "flag-actions" },
      h("button", {
        type: "button",
        class: "link-btn",
        text: "Ask about this clause",
        onclick: () => ask(`Explain the clause about "${flag.headline}" and what I can do about it.`),
      }),
    ),
  );
}

function flagsCard(a) {
  const counts = ["high", "medium", "low"]
    .map((severity) => [severity, a.red_flags.filter((flag) => flag.severity === severity).length])
    .filter(([, count]) => count)
    .map(([severity, count]) => `${count} ${severity}`)
    .join(" · ");
  return h(
    "section",
    { class: "card section" },
    h("h2", {}, "Red flags", counts && h("span", { class: "count", text: counts })),
    a.red_flags.length
      ? h("div", { class: "flags" }, a.red_flags.map(flagCard))
      : h("p", { class: "empty", text: "No red flags were found in this document." }),
  );
}

function list(className, items) {
  return h("ul", { class: className }, items.map((item) => h("li", { text: item })));
}

function balanceCard(a) {
  if (!a.good_signs.length && !a.missing.length) return null;
  return h(
    "section",
    { class: "card section two-col" },
    a.good_signs.length ? h("div", {}, h("h2", { text: "In your favour" }), list("ticks", a.good_signs)) : null,
    a.missing.length ? h("div", {}, h("h2", { text: "What is missing" }), list("gaps", a.missing)) : null,
  );
}

function questionsCard(a) {
  if (!a.questions.length) return null;
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(a.questions.map((q, i) => `${i + 1}. ${q}`).join("\n"));
      toast("Questions copied");
    } catch {
      toast("Copying is not available in this browser");
    }
  };
  return h(
    "section",
    { class: "card section" },
    h(
      "h2",
      {},
      "Before you sign, ask",
      h("button", { type: "button", class: "link-btn", text: "Copy", onclick: copy }),
    ),
    h("ol", { class: "asks" }, a.questions.map((question) => h("li", { text: question }))),
  );
}

/** Render the source text with one <mark> per located quote. */
function renderDocument() {
  const { document_text: text, grounding, analysis } = state.report;
  const marks = [];
  grounding.red_flags.forEach((span, index) => {
    if (!span) return;
    const flag = analysis.red_flags[index];
    marks.push({ ...span, key: `flag-${index}`, cls: `sev-${flag.severity}`, label: flag.headline, rank: 0 });
  });
  grounding.key_terms.forEach((span, index) => {
    if (!span) return;
    marks.push({ ...span, key: `term-${index}`, cls: "term", label: analysis.key_terms[index].label, rank: 1 });
  });
  marks.sort((a, b) => a.start - b.start || a.rank - b.rank);

  const view = $("doc-view");
  view.replaceChildren();
  state.anchors = {};
  let cursor = 0;
  let previous = null;
  for (const mark of marks) {
    if (mark.start < cursor) {
      // Overlaps the passage we just highlighted: point at that one instead.
      state.anchors[mark.key] = previous;
      continue;
    }
    view.append(text.slice(cursor, mark.start));
    previous = `mark-${mark.key}`;
    view.append(h("mark", { class: mark.cls, id: previous, title: mark.label }, text.slice(mark.start, mark.end)));
    state.anchors[mark.key] = previous;
    cursor = mark.end;
  }
  view.append(text.slice(cursor));
}

function selectTab(name) {
  for (const tab of ["doc", "ask"]) {
    $(`tab-${tab}`).setAttribute("aria-selected", String(tab === name));
    $(`panel-${tab}`).hidden = tab !== name;
  }
}

function reveal(key) {
  const mark = document.getElementById(state.anchors[key]);
  if (!mark) return;
  selectTab("doc");
  mark.scrollIntoView({ block: "center", behavior: "smooth" });
  mark.classList.remove("flash");
  void mark.offsetWidth; // restart the animation if it is already running
  mark.classList.add("flash");
}

function renderReport() {
  const { report } = state;
  const a = report.analysis;
  document.title = `${a.doc_title} · FinePrint`;
  $("report-kicker").textContent = a.document_type;
  $("report-title").textContent = a.doc_title;
  const meta = [];
  if (a.parties.length) meta.push(a.parties.join(" and "));
  meta.push(`${wordCount(report.document_text).toLocaleString()} words`);
  meta.push(`reviewed ${new Date(report.created_at).toLocaleDateString(undefined, { dateStyle: "medium" })}`);
  $("report-meta").textContent = meta.join(" · ");

  const demo = report.provider === "demo";
  $("demo-note").hidden = !demo;
  if (demo) {
    $("demo-note").textContent =
      "Demo mode: this report comes from a keyword scan, not the AI model. " +
      "It shows how FinePrint works but will miss issues a real review would catch.";
  }

  renderDocument(); // fills state.anchors, which the cards below read
  const cards = [verdictCard(a), termsCard(a), flagsCard(a), balanceCard(a), questionsCard(a)];
  $("report-main").replaceChildren(...cards.filter(Boolean));
  resetChat();
  selectTab("doc");
  show("report");
  $("doc-view").scrollTop = 0;
}

// ---------------------------------------------------------------- chat

const STARTERS = [
  "What is the worst-case cost for me?",
  "How can I get out of this early?",
  "What should I negotiate first?",
];

/** Tiny safe Markdown subset: paragraphs, lists, block quotes, bold, italic, code. */
function renderMarkdown(target, source) {
  target.replaceChildren();
  let group = null; // { kind, node }
  const open = (kind, tag) => {
    if (!group || group.kind !== kind) {
      group = { kind, node: h(tag) };
      target.append(group.node);
    }
    return group.node;
  };
  for (const raw of source.replace(/\r/g, "").split("\n")) {
    const line = raw.trim();
    if (!line) {
      group = null;
      continue;
    }
    let match;
    if ((match = line.match(/^>\s?(.*)$/))) {
      const quote = open("quote", "blockquote");
      if (quote.childNodes.length) quote.append(" ");
      inline(quote, match[1]);
    } else if ((match = line.match(/^[-*•]\s+(.*)$/))) {
      inline(open("ul", "ul").appendChild(h("li")), match[1]);
    } else if ((match = line.match(/^\d+[.)]\s+(.*)$/))) {
      inline(open("ol", "ol").appendChild(h("li")), match[1]);
    } else {
      const paragraph = open("p", "p");
      if (paragraph.childNodes.length) paragraph.append(h("br"));
      inline(paragraph, line.replace(/^#{1,4}\s+/, ""));
    }
  }
}

function inline(parent, text) {
  const pattern = /\*\*([^*]+)\*\*|`([^`]+)`|\*([^*\s][^*]*)\*/g;
  let last = 0;
  for (const match of text.matchAll(pattern)) {
    parent.append(text.slice(last, match.index));
    if (match[1] !== undefined) parent.append(h("strong", { text: match[1] }));
    else if (match[2] !== undefined) parent.append(h("code", { text: match[2] }));
    else parent.append(h("em", { text: match[3] }));
    last = match.index + match[0].length;
  }
  parent.append(text.slice(last));
}

function addMessage(role, text) {
  const bubble = h("div", { class: `msg ${role}` });
  if (text) bubble.textContent = text;
  const log = $("chat-log");
  log.append(bubble);
  log.scrollTop = log.scrollHeight;
  return bubble;
}

function resetChat() {
  state.history = [];
  $("chat-log").replaceChildren(
    h("p", {
      class: "chat-hint",
      text: "Ask anything about this document. Answers quote the sentence they rely on.",
    }),
  );
  $("chat-starters").hidden = false;
  $("chat-starters").replaceChildren(
    ...STARTERS.map((question) =>
      h("button", { type: "button", class: "chip", text: question, onclick: () => ask(question) }),
    ),
  );
}

async function ask(question) {
  question = question.trim();
  if (!question || state.busy) return;
  state.busy = true;
  selectTab("ask");
  $("chat-starters").hidden = true;
  $("chat-input").value = "";
  addMessage("user", question);
  const bubble = addMessage("assistant", "");
  bubble.classList.add("pending");
  const log = $("chat-log");
  let answer = "";

  try {
    const response = await postJSON(`/api/reports/${state.report.id}/chat`, { question, history: state.history });
    if (!response.ok) throw new Error(await errorMessage(response));
    for await (const { event, data } of readEvents(response)) {
      if (event === "delta") {
        answer += data.text;
        renderMarkdown(bubble, answer);
        log.scrollTop = log.scrollHeight;
      } else if (event === "error") throw new Error(data.message);
    }
    if (!answer) throw new Error("No answer came back. Try again.");
    state.history.push({ role: "user", content: question }, { role: "assistant", content: answer });
  } catch (error) {
    bubble.classList.add("failed");
    bubble.textContent = error.message;
  } finally {
    bubble.classList.remove("pending");
    state.busy = false;
  }
}

function bindReport() {
  $("tab-doc").addEventListener("click", () => selectTab("doc"));
  $("tab-ask").addEventListener("click", () => {
    selectTab("ask");
    $("chat-input").focus();
  });
  $("chat-form").addEventListener("submit", (event) => {
    event.preventDefault();
    ask($("chat-input").value);
  });
  $("print-btn").addEventListener("click", () => window.print());
  $("share-btn").addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(location.href);
      toast("Link copied. Anyone with it can view this report.");
    } catch {
      toast("Copy the address from your browser's address bar.");
    }
  });
}

// ---------------------------------------------------------------- start-up

function route() {
  const match = location.pathname.match(/^\/r\/([A-Za-z0-9_-]+)$/);
  if (match) {
    loadReport(match[1]);
  } else {
    state.report = null;
    document.title = "FinePrint: read the fine print before you sign";
    show("input");
  }
}

async function init() {
  bindInput();
  bindReport();
  try {
    state.config = await getJSON("/api/config");
  } catch {
    showInputError("Could not reach the FinePrint server. Reload the page to try again.");
    return;
  }
  renderConfig();
  window.addEventListener("popstate", route);
  route();
}

init();
