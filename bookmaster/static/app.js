// Book Master AI — single-page UI. Hash routes, no build step, every value escaped before display.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const main = $("#main"), side = $("#side");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let pollTimer = null, current = { book: null };
let job = null;                 // the analysis running in this tab: {bookId, msg, done, total}
const jobNotes = {};            // last result per book, shown until you leave the page
const isRunning = (b) => !!job && job.bookId === (b.id ?? b);

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) { init.method = init.method || "POST"; init.headers = { "Content-Type": "application/json" }; init.body = JSON.stringify(opts.json); }
  const r = await fetch(path, init);
  const ct = r.headers.get("content-type") || "";
  const data = ct.includes("json") ? await r.json().catch(() => ({})) : await r.text();
  if (!r.ok) {
    if (r.status === 504 || r.status === 502 && typeof data === "string") throw new Error("The server took too long to answer. Try again; finished chapters are kept.");
    throw new Error((data && data.detail) ? (typeof data.detail === "string" ? data.detail : JSON.stringify(data.detail)) : `Error ${r.status}`);
  }
  return data;
}
function toast(msg) {
  if (/API key|AI model set/i.test(msg)) msg = "Add your API key first: click “Set up AI model” at the top right"; const t = $("#toast"); t.textContent = msg; t.classList.add("show"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 3500); }

// Model output can be a plain string or an object such as {text, ref}: turn it into text.
const TEXT_KEYS = ["text", "point", "takeaway", "detail", "content", "statement", "description", "summary", "claim"];
function txt(x) {
  if (x == null) return "";
  if (typeof x === "string") return x;
  if (Array.isArray(x)) return x.map(txt).join(" ");
  if (typeof x === "object") {
    const k = TEXT_KEYS.find((k) => x[k]);
    const body = k ? txt(x[k]) : Object.entries(x).filter(([k, v]) => k !== "ref" && k !== "basis" && typeof v === "string").map(([, v]) => v).join(" ");
    const r = typeof x.ref === "string" ? x.ref.trim() : "";
    return body && r && !body.includes(r) ? `${body} (${r})` : body;
  }
  return String(x);
}
// Inline markup: escape first, then bold, location refs and provenance tags.
function inline(s) {
  return esc(txt(s))
    .replace(/\*\*(.+?)\*\*/g, "<b>$1</b>")
    .replace(/\[(Book)\]/g, '<span class="tag book">Book</span>')
    .replace(/\[(Implied)\]/g, '<span class="tag implied">Implied</span>')
    .replace(/\[(Interpretation)\]/g, '<span class="tag interp">Interpretation</span>')
    .replace(/\(((?:p\.|pp\.|loc) [^)]{1,30})\)/g, '<span class="ref">$1</span>');
}
function md(s) {
  const out = []; let list = false;
  for (const raw of String(s || "").split("\n")) {
    const l = raw.trim();
    const m = l.match(/^[-*•]\s+(.*)$/) || l.match(/^\d+[.)]\s+(.*)$/);
    if (m) { if (!list) { out.push("<ul>"); list = true; } out.push(`<li>${inline(m[1])}</li>`); continue; }
    if (list) { out.push("</ul>"); list = false; }
    const h = l.match(/^#{1,4}\s+(.*)$/);
    if (h) out.push(`<h3>${inline(h[1])}</h3>`); else if (l) out.push(`<p>${inline(l)}</p>`);
  }
  if (list) out.push("</ul>");
  return out.join("");
}
const paras = (s) => String(s || "").split(/\n\s*\n/).filter(Boolean).map((p) => `<p>${inline(p)}</p>`).join("");
const ref = (r) => r ? ` <span class="ref">${esc(r)}</span>` : "";
const basisTag = (b) => /implied/i.test(b) ? '<span class="tag implied">Implied</span>' : /interp/i.test(b) ? '<span class="tag interp">Interpretation</span>' : '<span class="tag book">Book</span>';
const KEY = `<div class="key"><span><span class="tag book">Book</span>the author says it</span><span><span class="tag implied">Implied</span>the text implies it</span><span><span class="tag interp">Interpretation</span>the AI's own view</span></div>`;

// ------------------------------------------------------------------ status + router
async function loadStatus() {
  try {
    const s = (await api("/api/status")).llm, el = $("#model");
    el.textContent = s.configured ? `Model: ${s.model}` : "Set up AI model";
    el.className = "model" + (s.configured && s.provider !== "mock" ? "" : " warn");
    el.title = s.note || "";
    window.LLM = s;
  } catch { /* server down: routes will show the error */ }
}

async function route() {
  clearTimeout(pollTimer);
  side.classList.remove("open"); $("#menu").setAttribute("aria-expanded", "false");
  const parts = location.hash.replace(/^#\/?/, "").split("?")[0].split("/").filter(Boolean);
  try {
    if (parts[0] === "book") {
      const id = +parts[1];
      current.book = await api(`/api/books/${id}`);
      renderSide(current.book, parts.slice(2).join("/"));
      const v = parts[2];
      if (v === "ch") await viewChapter(+parts[3]);
      else if (v === "ask") await viewAsk();
      else if (v === "cards") await viewCards();
      else if (v === "quiz") await viewQuiz();
      else if (v === "notes") await viewNotes();
      else if (v === "concepts") await viewConcepts();
      else viewOverview();
    } else if (parts[0] === "settings") { current.book = null; await viewSettings(); }
    else { current.book = null; await viewLibrary(); }
  } catch (e) { main.innerHTML = `<div class="col"><h1>Something went wrong</h1><p class="err">${esc(e.message)}</p><p><a href="#/">Back to the library</a></p></div>`; }
  main.focus({ preventScroll: true });
}
window.addEventListener("hashchange", () => { window.scrollTo(0, 0); route(); });
$("#menu").onclick = () => { const o = side.classList.toggle("open"); $("#menu").setAttribute("aria-expanded", o); };

function renderSide(b, here) {
  const link = (href, label, extra = "") => `<a href="#/book/${b.id}${href}" class="${here === href.slice(1) ? "on" : ""}">${extra}${esc(label)}</a>`;
  const chs = b.chapters.map((c) => `<a href="#/book/${b.id}/ch/${c.id}" class="${here === "ch/" + c.id ? "on" : ""}" title="${esc(c.status)}">
      <span class="dot ${c.status}"></span><span>${esc(c.title)}</span><span class="pg">${c.from ? esc((b.ref_kind === "loc" ? "loc " : "p. ") + c.from) : ""}</span></a>`).join("");
  side.innerHTML = `<h2>${esc(b.title)}</h2><p class="by">${esc(b.author || (b.full_text ? "" : "metadata only"))}</p>
    ${link("", "Overview & progress")}${link("/ask", "Ask the tutor")}${link("/cards", `Flashcards${b.stats.cards_due ? " (" + b.stats.cards_due + " due)" : ""}`)}
    ${link("/quiz", "Quiz")}${link("/concepts", "Concept connections")}${link("/notes", "Revision notes")}
    ${b.chapters.length ? `<div class="grp">Chapters</div>${chs}` : ""}
    <div class="grp"><a href="#/">← All books</a></div>`;
}

// ------------------------------------------------------------------ library
async function viewLibrary() {
  side.innerHTML = `<h2>Library</h2><p class="by">Upload a book, then study it chapter by chapter.</p>`;
  const books = await api("/api/books");
  const warn = window.LLM && !window.LLM.configured ? `<div class="notice">No AI model is set up yet. <a href="#/settings">Add your API key</a> to analyse books and use the tutor. You can still upload and read books.</div>` : "";
  main.innerHTML = `<div class="col">
    <h1>Your books</h1><p class="sub">Every chapter explained in depth, with the author's claims kept apart from the AI's commentary.</p>${warn}
    <div class="panel"><label class="drop" id="drop" tabindex="0"><input type="file" id="file" accept=".pdf,.txt,.md" hidden>
      <b>Upload a book PDF</b><br><span class="sub">Drop it here or choose a file. Text and Markdown files work too.</span></label>
      <p id="upmsg" class="sub" style="margin:10px 0 0"></p></div>
    <div class="panel"><h3 style="margin-top:0">Or find a book by title</h3>
      <form id="look" class="row"><input type="text" name="title" placeholder="Title" required style="flex:2 1 200px">
      <input type="text" name="author" placeholder="Author (optional)" style="flex:1 1 150px"><button class="btn">Search</button></form>
      <div id="results"></div></div>
    <h2>Library</h2>
    ${books.length ? `<ul class="books">${books.map(bookRow).join("")}</ul>` : `<p class="sub">No books yet. Upload a PDF above to start.</p>`}
  </div>`;
  const file = $("#file"), drop = $("#drop");
  file.onchange = () => file.files[0] && uploadFile(file.files[0]);
  drop.onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); file.click(); } };
  drop.ondragover = (e) => { e.preventDefault(); drop.classList.add("over"); };
  drop.ondragleave = () => drop.classList.remove("over");
  drop.ondrop = (e) => { e.preventDefault(); drop.classList.remove("over"); e.dataTransfer.files[0] && uploadFile(e.dataTransfer.files[0]); };
  $("#look").onsubmit = lookup;
}
function bookRow(b) {
  const prog = b.full_text ? `${b.chapters_done}/${b.chapters_total} chapters analysed` : "Metadata only, no full text";
  return `<li><span class="spine ${b.full_text ? "" : "meta"}"></span><div style="flex:1;min-width:0">
    <a class="t" href="#/book/${b.id}">${esc(b.title)}</a><div class="m">${esc(b.author || "")}${b.author ? " — " : ""}${prog}${b.pages ? `, ${b.pages} ${b.source === "pdf" ? "pages" : "locations"}` : ""}${b.cards_due ? `, ${b.cards_due} cards due` : ""}${isRunning(b) ? ", analysing now" : ""}</div></div>
    <button class="btn" data-del="${b.id}" aria-label="Delete ${esc(b.title)}">Delete</button></li>`;
}
main.addEventListener("click", async (e) => {
  const del = e.target.closest("[data-del]");
  if (!del) return;
  if (!confirm("Delete this book and all its notes, cards and quiz history?")) return;
  try { await api(`/api/books/${del.dataset.del}`, { method: "DELETE" }); toast("Book deleted"); route(); } catch (err) { toast(err.message); }
});
const hex = (buf) => [...new Uint8Array(buf)].map((x) => x.toString(16).padStart(2, "0")).join("");
async function post(path, json, tries = 3) {
  for (let i = 1; ; i++) {
    try { return await api(path, { json }); }
    catch (e) { if (i >= tries || /password|selectable|OCR|not open|arrived/i.test(e.message)) throw e; await new Promise((r) => setTimeout(r, 800 * i)); }
  }
}
async function pageText(page) {
  const tc = await page.getTextContent();
  let out = "", prev = null;
  for (const it of tc.items) {
    if (!("str" in it)) continue;
    const [, , , , x, y] = it.transform, h = it.height || 10;
    if (prev && Math.abs(y - prev.y) > h * 0.5) out += "\n";                     // new line
    else if (prev && x - prev.end > h * 0.15 && !/\s$/.test(out) && !/^\s/.test(it.str)) out += " "; // gap between words
    out += it.str;
    if (it.hasEOL) out += "\n";
    prev = { y, end: x + (it.width || 0) };
  }
  return out;
}
async function flatOutline(pdf) {
  const out = [];
  async function walk(list, depth) {
    for (const it of list || []) {
      try {
        let dest = it.dest;
        if (typeof dest === "string") dest = await pdf.getDestination(dest);
        if (Array.isArray(dest) && dest[0] != null) {
          const idx = typeof dest[0] === "object" ? await pdf.getPageIndex(dest[0]) : dest[0];
          if (it.title) out.push({ depth, title: it.title, page: idx });
        }
      } catch { /* a broken bookmark is skipped */ }
      await walk(it.items, depth + 1);
    }
  }
  await walk(await pdf.getOutline().catch(() => null), 0);
  return out;
}
// The browser reads the PDF itself and sends only its text, in small batches (hosting limits request size).
async function uploadPdf(f, say) {
  say(`Opening “${f.name}”…`);
  const pdfjs = await import("/vendor/pdf.min.mjs");
  pdfjs.GlobalWorkerOptions.workerSrc = "/vendor/pdf.worker.min.mjs";
  const buf = await f.arrayBuffer();
  const digest = hex(await crypto.subtle.digest("SHA-256", buf));
  let pdf;
  try { pdf = await pdfjs.getDocument({ data: new Uint8Array(buf) }).promise; }
  catch (e) { throw new Error(e.name === "PasswordException" ? "this PDF is password-protected" : `could not read this PDF (${e.message || e.name})`); }
  const info = (await pdf.getMetadata().catch(() => null))?.info || {};
  const start = await post("/api/ingest/start", { digest, filename: f.name, n_pages: pdf.numPages, title: info.Title || "", author: info.Author || "" });
  if (start.duplicate) return start;
  const labels = (await pdf.getPageLabels().catch(() => null)) || [];
  let batch = [], first = 0, chars = 0;
  const flush = async () => { if (batch.length) { await post(`/api/ingest/${start.id}/pages`, { first, pages: batch }); first += batch.length; batch = []; chars = 0; } };
  for (let n = 1; n <= pdf.numPages; n++) {
    say(`Reading page ${n} of ${pdf.numPages}…`);
    const page = await pdf.getPage(n);
    const text = await pageText(page);
    page.cleanup();
    batch.push({ label: labels[n - 1] || String(n), text });
    chars += text.length;
    if (chars > 700000 || batch.length >= 150) await flush();
  }
  await flush();
  say("Finding the chapters…");
  const outline = await flatOutline(pdf);
  await post(`/api/ingest/${start.id}/finish`, { outline });
  pdf.destroy();
  return { id: start.id, duplicate: false };
}
async function uploadFile(f) {
  const msg = $("#upmsg");
  const say = (t) => { msg.textContent = t; msg.className = "sub"; };
  try {
    let r;
    if (/\.pdf$/i.test(f.name) || f.type === "application/pdf") r = await uploadPdf(f, say);
    else {
      say(`Reading “${f.name}” and finding its chapters…`);
      const fd = new FormData(); fd.append("file", f);
      r = await api("/api/books/upload", { method: "POST", body: fd });
    }
    if (r.duplicate) toast("This book is already in your library");
    location.hash = `#/book/${r.id}`;
  } catch (e) { msg.textContent = e.message; msg.className = "err"; }
}
async function lookup(e) {
  e.preventDefault();
  const fd = new FormData(e.target), box = $("#results");
  box.innerHTML = `<p class="sub">Searching Project Gutenberg and Open Library…</p>`;
  try {
    const r = await api(`/api/lookup?title=${encodeURIComponent(fd.get("title"))}&author=${encodeURIComponent(fd.get("author"))}`);
    window._results = r.results;
    box.innerHTML = (r.results.length ? r.results.map((x, i) => `<div class="result"><div><b>${esc(x.title)}</b><div class="m sub" style="margin:0">${esc(x.author)}${x.year ? ", " + x.year : ""} —
        ${x.full_text ? "full text available (Project Gutenberg, public domain)" : "metadata only (Open Library): no book text, answers come from general knowledge"}</div></div>
        <button class="btn ${x.full_text ? "primary" : ""}" data-pick="${i}">${x.full_text ? "Import full text" : "Add metadata only"}</button></div>`).join("")
      : `<p class="sub">No matches. If you own the book, upload its PDF instead.</p>`)
      + (r.errors.length ? `<p class="err">${esc(r.errors.join("; "))}</p>` : "");
    box.querySelectorAll("[data-pick]").forEach((b) => b.onclick = async () => {
      b.disabled = true; b.textContent = "Adding…";
      try { const res = await api("/api/books/from-title", { json: window._results[+b.dataset.pick] }); location.hash = `#/book/${res.id}`; }
      catch (err) { toast(err.message); b.disabled = false; b.textContent = "Try again"; }
    });
  } catch (err) { box.innerHTML = `<p class="err">${esc(err.message)}</p>`; }
}

// ------------------------------------------------------------------ overview + dashboard
function jobHtml(b) {
  if (isRunning(b)) {
    const pct = job.total ? Math.round(100 * job.done / job.total) : 3;
    return `<div class="panel job" id="jobbar"><span class="dot running"></span><div style="flex:1"><b>${esc(job.msg)}</b>
      <div class="bar" style="margin-top:6px"><i style="width:${Math.max(pct, 3)}%"></i></div>
      <div class="sub" style="margin:6px 0 0">Keep this tab open until it finishes. Finished chapters are saved as they complete.</div></div><span class="sub" style="margin:0">${job.done}/${job.total}</span></div>`;
  }
  const n = jobNotes[b.id];
  return n ? `<div class="notice">${esc(n)}</div>` : "";
}
const jobBar = jobHtml;
function paintJob() {
  const el = $("#jobbar");
  if (!el || !job || !current.book || current.book.id !== job.bookId) return;
  el.outerHTML = jobHtml(current.book);
}
// Vercel cannot keep background work alive, so this tab asks for one chapter at a time and shows progress.
async function runAnalysis({ chapterId = null, force = false, overview = true, overviewOnly = false } = {}) {
  const b = current.book;
  if (job) return toast("An analysis is already running in this tab");
  const ids = overviewOnly ? [] : chapterId ? [chapterId]
    : b.chapters.filter((c) => ["pending", "error", "running"].includes(c.status)).map((c) => c.id);
  job = { bookId: b.id, done: 0, total: ids.length + (overview || overviewOnly ? 1 : 0), msg: "Starting…" };
  delete jobNotes[b.id];
  const errors = [];
  route();
  try {
    for (const id of ids) {
      const title = b.chapters.find((c) => c.id === id)?.title || "chapter";
      job.msg = `Analysing: ${title}`; paintJob();
      try {
        const r = await post(`/api/books/${b.id}/step`, { chapter_id: id, force }, 2);
        if (r.error) errors.push(`${title}: ${r.error}`);
      } catch (e) {
        if (/API key|AI model/i.test(e.message)) throw e;
        errors.push(`${title}: ${e.message}`);
      }
      job.done++;
    }
    if (overview || overviewOnly) {
      job.msg = "Writing the book overview"; paintJob();
      try { await post(`/api/books/${b.id}/overview`, {}, 2); } catch (e) { errors.push(`overview: ${e.message}`); }
      job.done++;
    }
    jobNotes[b.id] = errors.length ? "Finished with errors: " + errors.join(" | ").slice(0, 700) + " Press the button again to retry only the failed parts." : "";
  } catch (e) { jobNotes[b.id] = `Stopped: ${e.message}`; toast(e.message); }
  job = null;
  if (!jobNotes[b.id]) delete jobNotes[b.id];
  route();
}
function viewOverview() {
  const b = current.book, ov = b.overview, s = b.stats;
  const pending = b.chapters.filter((c) => c.status === "pending" || c.status === "error").length;
  let actions = "";
  if (b.full_text && !isRunning(b)) {
    actions = pending ? `<button class="btn primary" id="all">Analyse ${pending === s.chapters_total ? "the whole book" : `the remaining ${pending} chapters`}</button>`
      : `<button class="btn" id="ovr">${ov ? "Rewrite the overview" : "Write the overview"}</button>`;
  } else if (!b.full_text && !isRunning(b)) actions = `<button class="btn primary" id="ovr">${ov ? "Rewrite" : "Write"} the general overview</button>`;
  const meta = b.meta || {};
  main.innerHTML = `<div class="col">
    <h1>${esc(b.title)}</h1><p class="sub">${esc(b.author)}${b.full_text ? ` ${b.author ? "— " : ""}${meta.pages || "?"} ${b.source === "pdf" ? "pages" : "locations"}, ${b.chapters.length} sections found by ${esc(meta.chapter_method || "headings")}` : ""}${meta.origin ? ", " + esc(meta.origin) : ""}</p>
    ${b.full_text ? "" : `<div class="notice"><b>No full text.</b> This book was added from public catalogue data only. Nothing here is drawn from its pages, and the AI may be wrong about it. Upload the PDF to get a real chapter-by-chapter breakdown.</div>`}
    ${jobBar(b)}<div class="row" style="margin-bottom:8px">${actions}</div>
    ${b.full_text && !isRunning(b) && pending ? `<p class="sub">Each chapter is sent to the model once and cached. Front matter, contents and index pages are skipped.</p>` : ""}
    ${ov ? overviewHtml(ov, b) : b.full_text ? `<p class="sub" style="margin-top:18px">The overview is written after the chapters are analysed. You can also open any chapter from the side panel and analyse just that one.</p>` : ""}
    ${b.full_text ? progressHtml(s) : ""}</div>`;
  $("#all") && ($("#all").onclick = () => runAnalysis());
  $("#ovr") && ($("#ovr").onclick = () => runAnalysis({ overviewOnly: true }));
}
function overviewHtml(ov, b) {
  const list = (a, f) => (a || []).length ? `<ul class="items">${a.map(f).join("")}</ul>` : "";
  return `${ov.metadata_only ? `<p class="sub">How well the AI knows this book, by its own estimate: <b>${esc(ov.familiarity)}</b>. ${esc(ov.caveats || "")}</p>` : ""}
    ${ov.based_on ? `<p class="sub">Based on ${esc(ov.based_on)}.</p>` : ""}
    <h2>Central thesis</h2><div class="thesis">${inline(ov.central_thesis)}</div>
    <h2>The book in brief</h2><div class="prose">${paras(ov.overview)}</div>
    ${(ov.big_ideas || []).length ? `<h2>Big ideas</h2>${list(ov.big_ideas, (i) => `<li><div class="h">${inline(i.idea)}</div><div class="b">${inline(i.explanation)}</div>${(i.chapters || []).length ? `<div class="kind">${esc(i.chapters.join("; "))}</div>` : ""}</li>`)}` : ""}
    ${(ov.structure || []).length ? `<h2>How the argument unfolds</h2>${list(ov.structure, (x) => `<li><div class="h">${esc(x.chapter)}</div><div class="b">${inline(x.role)}</div></li>`)}` : ""}
    ${(ov.practical_applications || []).length ? `<h2>Putting it to use</h2><div class="prose"><ul>${ov.practical_applications.map((x) => `<li>${inline(x)}</li>`).join("")}</ul></div>` : ""}
    ${ov.ai_interpretation ? `<h2>The AI's assessment</h2><div class="interp-block prose"><span class="tag interp">Interpretation</span>${paras(ov.ai_interpretation)}</div>` : ""}`;
}
function progressHtml(s) {
  const acc = s.answered ? Math.round(100 * s.correct / s.answered) + "%" : "–";
  return `<h2>Your progress</h2><div class="stats">
    <div class="stat"><b>${s.chapters_done}/${s.chapters_total}</b><span>chapters analysed</span></div>
    <div class="stat"><b>${s.cards_due}</b><span>flashcards due of ${s.cards_total}</span></div>
    <div class="stat"><b>${acc}</b><span>quiz accuracy (${s.answered} answers)</span></div>
    <div class="stat"><b>${s.asked}</b><span>questions asked</span></div></div>
    ${s.mastery.some((m) => m.attempts) ? `<h3>Understanding by chapter</h3>${s.mastery.map((m) => `<div class="mrow"><span class="n">${esc(m.title)}</span>
      <span class="bar"><i style="width:${Math.round(100 * (m.p_known || 0))}%"></i></span><span class="sub" style="margin:0;width:110px">${m.attempts ? `${Math.round(100 * m.p_known)}% (${m.correct}/${m.attempts})` : "not tested"}</span></div>`).join("")}` : `<p class="sub">Take a quiz to see how well you know each chapter.</p>`}`;
}

// ------------------------------------------------------------------ chapter
const TABS = [["brief", "In brief"], ["explain", "Full explanation"], ["concepts", "Concepts"], ["arguments", "Arguments"], ["evidence", "Evidence & examples"],
  ["details", "Critical details"], ["apply", "Applications"], ["takeaways", "Takeaways"], ["source", "Source text"]];
async function viewChapter(cid) {
  const ch = await api(`/api/chapters/${cid}?text=true`), b = current.book;
  const meta = b.chapters.find((c) => c.id === cid) || {};
  const range = meta.from ? `${b.ref_kind === "loc" ? "loc" : "pages"} ${meta.from}${meta.to !== meta.from ? "–" + meta.to : ""}` : "";
  const a = ch.analysis;
  let head = `<h1>${esc(ch.title)}</h1><p class="sub">${esc(range)}${range ? ", " : ""}${ch.n_words.toLocaleString()} words</p>`;
  if (isRunning(b)) head += jobHtml(b);
  if (!a) {
    const why = ch.status === "skipped" ? `<p class="sub">This section looks like front or back matter, or is very short, so it was skipped to save tokens. You can still analyse it.</p>`
      : ch.status === "error" ? `<p class="err">Last attempt failed: ${esc(ch.error)}</p>` : "";
    main.innerHTML = `<div class="col">${head}${why}${!isRunning(b) ? `<button class="btn primary" id="go">Analyse this chapter</button>` : ""}
      <h2>Source text</h2>${sourceHtml(ch, b)}</div>`;
    $("#go") && ($("#go").onclick = () => runAnalysis({ chapterId: cid, force: true, overview: false }));
    return;
  }
  main.innerHTML = `<div class="col">${head}<div class="thesis">${inline(a.thesis)}</div>${KEY}
    <div class="tabs" role="tablist">${TABS.map(([k, l], i) => `<button role="tab" aria-selected="${i === 0}" data-tab="${k}">${l}</button>`).join("")}</div>
    <div id="pane"></div>
    <div class="row" style="margin-top:26px"><a class="btn" href="#/book/${b.id}/quiz?ch=${cid}">Quiz me on this chapter</a>
      <a class="btn" href="#/book/${b.id}/cards?ch=${cid}">Flashcards for this chapter</a><a class="btn" href="#/book/${b.id}/ask?ch=${cid}">Ask about this chapter</a>
      <button class="btn" id="redo">Re-analyse</button></div></div>`;
  const show = (k) => {
    main.querySelectorAll("[data-tab]").forEach((t) => t.setAttribute("aria-selected", t.dataset.tab === k));
    $("#pane").innerHTML = chapterPane(k, a, ch, b);
  };
  main.querySelectorAll("[data-tab]").forEach((t) => t.onclick = () => show(t.dataset.tab));
  $("#redo").onclick = () => confirm("Send this chapter to the model again? Its flashcards and quiz questions will be replaced.") && runAnalysis({ chapterId: cid, force: true, overview: false });
  show("brief");
}
function chapterPane(k, a, ch, b) {
  const L = (arr, f, empty) => arr.length ? `<ul class="items">${arr.map(f).join("")}</ul>` : `<p class="sub">${empty}</p>`;
  switch (k) {
    case "brief": {
      const S = (h, body) => body ? `<h2>${h}</h2>${body}` : "";
      const pts = (a.takeaways || []).length ? `<ol class="brief">${a.takeaways.map((t) => `<li>${inline(t)}</li>`).join("")}</ol>` : "";
      const terms = (a.concepts || []).length ? `<ul class="items">${a.concepts.map((c) => `<li><div class="h">${esc(c.term)}${ref(c.ref)}</div><div class="b">${inline(c.definition)}</div></li>`).join("")}</ul>` : "";
      const ex = (a.evidence || []).length ? `<ul class="items">${a.evidence.slice(0, 3).map((x) => `<li><div class="kind">${esc(x.kind)}</div><div class="b">${inline(x.description)}${ref(x.ref)}</div></li>`).join("")}</ul>` : "";
      const care = (a.details || []).length ? `<ul class="items">${a.details.map((d) => `<li><div class="b">${inline(d)}</div></li>`).join("")}</ul>` : "";
      const use = (a.applications || []).length ? `<ul class="items">${a.applications.map((x) => `<li><div class="b">${basisTag(/interp/i.test(x.basis) ? "interp" : "book")} ${inline(x.action)}</div></li>`).join("")}</ul>` : "";
      return `<p class="sub">The whole chapter on one screen. Open the other tabs for the full detail.</p>${S("What to remember", pts)}${S("Key terms", terms)}${S("Best examples", ex)}${S("Don't miss", care)}${S("How to use it", use)}`;
    }
    case "explain": return `<div class="prose">${paras(a.explanation)}</div>${a.ai_interpretation ? `<h2>The AI's interpretation</h2><div class="interp-block prose"><span class="tag interp">Interpretation</span>${paras(a.ai_interpretation)}</div>` : ""}`;
    case "concepts": return L(a.concepts, (c) => `<li><div class="h">${esc(c.term)}${ref(c.ref)}</div><div class="b">${inline(c.definition)}</div></li>`, "No defined concepts in this chapter.");
    case "arguments": return L(a.arguments, (x) => `<li><div class="h">${basisTag(x.basis)} ${inline(x.claim)}${ref(x.ref)}</div><div class="b">${inline(x.reasoning)}</div></li>`, "No arguments found.");
    case "evidence": return L(a.evidence, (x) => `<li><div class="kind">${esc(x.kind)}</div><div class="b">${inline(x.description)}${ref(x.ref)}</div>${x.supports ? `<div class="kind">Supports: ${esc(x.supports)}</div>` : ""}</li>`, "No examples or evidence in this chapter.");
    case "details": return L(a.details, (d) => `<li><div class="b">${inline(d)}</div></li>`, "No further details.");
    case "apply": return L(a.applications, (x) => `<li><div class="b">${basisTag(/interp/i.test(x.basis) ? "interp" : "book")} ${inline(x.action)}</div></li>`, "No practical applications.");
    case "takeaways": return L(a.takeaways, (t) => `<li><div class="b">${inline(t)}</div></li>`, "No takeaways.");
    case "source": return sourceHtml(ch, b);
  }
}
function sourceHtml(ch, b) {
  return `<div class="source">${(ch.pages || []).map((p) => `<span class="lab"><span class="ref">${b.ref_kind === "loc" ? "loc" : "p."} ${esc(p.label)}</span></span>${esc(p.text)}`).join("")}</div>`;
}
const qparam = (k) => new URLSearchParams(location.hash.split("?")[1] || "").get(k);

// ------------------------------------------------------------------ tutor
async function viewAsk() {
  const b = current.book, chId = +qparam("ch") || null;
  const hist = (await api(`/api/books/${b.id}/qa`)).reverse();
  const opts = b.chapters.filter((c) => c.status !== "skipped").map((c) => `<option value="${c.id}" ${c.id === chId ? "selected" : ""}>${esc(c.title)}</option>`).join("");
  main.innerHTML = `<div class="col"><h1>Ask the tutor</h1>
    <p class="sub">${b.full_text ? "Answers come from passages of the book, with locations you can check." : "This book has no full text, so answers come from general knowledge and may be wrong."}</p>${KEY}
    <div class="chat" id="chat">${hist.map(turn).join("") || `<p class="sub">Try: “What is the author's main argument in chapter 2?” or “Explain the habit loop simply.”</p>`}</div>
    <form class="ask" id="askf"><textarea name="q" rows="2" required placeholder="Ask anything about the book"></textarea>
      <div class="row">${b.full_text ? `<select name="ch" class="btn"><option value="">Whole book</option>${opts}</select>` : ""}
      <label><input type="checkbox" name="simple"> Explain simply</label><button class="btn primary" style="margin-left:auto">Ask</button></div></form></div>`;
  const f = $("#askf"), ta = f.q;
  ta.onkeydown = (e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); f.requestSubmit(); } };
  f.onsubmit = async (e) => {
    e.preventDefault();
    const q = ta.value.trim(); if (!q) return;
    const chat = $("#chat"), btn = f.querySelector(".primary");
    if (!hist.length) chat.innerHTML = "";
    chat.insertAdjacentHTML("beforeend", `<div class="q">${esc(q)}</div><div class="a sub" id="wait">Reading the relevant passages…</div>`);
    ta.value = ""; btn.disabled = true;
    try {
      const r = await api(`/api/books/${b.id}/ask`, { json: { question: q, chapter_id: f.ch && f.ch.value ? +f.ch.value : null, simple: f.simple.checked } });
      $("#wait").outerHTML = answerHtml(r.answer, r.sources); hist.push(1);
    } catch (err) { $("#wait").outerHTML = `<p class="err">${esc(err.message)}</p>`; }
    btn.disabled = false; ta.focus(); window.scrollTo(0, document.body.scrollHeight);
  };
  window.scrollTo(0, document.body.scrollHeight);
}
const turn = (h) => `<div class="q">${esc(h.question)}</div>${answerHtml(h.answer, h.sources)}`;
const answerHtml = (ans, src) => `<div class="a">${md(ans)}${(src || []).length ? `<details class="srcs"><summary>Passages used (${src.length})</summary>${src.map((s) => `<p><span class="ref">${esc(s.ref)}</span> ${esc(s.snippet)}…</p>`).join("")}</details>` : ""}</div>`;

// ------------------------------------------------------------------ flashcards
async function viewCards() {
  const b = current.book, ch = qparam("ch");
  const cards = await api(`/api/books/${b.id}/cards${ch ? "?chapter_id=" + ch : ""}`);
  let i = 0;
  const empty = (msg) => main.innerHTML = `<div class="col"><h1>Flashcards</h1><p class="sub">${msg}</p>
    <p><a class="btn" href="/api/books/${b.id}/cards.csv">Export all cards for Anki (CSV)</a></p></div>`;
  if (!cards.length) return empty(b.stats.cards_total ? "Nothing due right now. Cards come back when they are due for review." : "Cards are made when chapters are analysed. Analyse a chapter first.");
  const show = (flipped) => {
    if (i >= cards.length) return empty(`Done: ${cards.length} card${cards.length > 1 ? "s" : ""} reviewed. Well kept.`);
    const c = cards[i];
    main.innerHTML = `<div class="col"><h1>Flashcards</h1><p class="sub">${i + 1} of ${cards.length} due${c.chapter ? ", from " + esc(c.chapter) : ""}</p>
      <div class="panel card"><div>${inline(c.front)}</div>${flipped ? `<div class="back">${inline(c.back)}${ref(c.ref)}</div>` : ""}</div>
      ${flipped ? `<p class="sub">How well did you remember it?</p><div class="grades">${["Forgot", "Hard", "Good", "Easy"].map((l, g) => `<button class="btn ${g === 2 ? "primary" : ""}" data-g="${g}">${l}</button>`).join("")}</div>`
        : `<button class="btn primary" id="flip" style="width:100%">Show answer</button>`}
      <p class="sub" style="margin-top:18px">Keys: space to flip, 1–4 to grade.</p></div>`;
    if (!flipped) { $("#flip").onclick = () => show(true); $("#flip").focus(); }
    main.querySelectorAll("[data-g]").forEach((bt) => bt.onclick = () => grade(+bt.dataset.g));
  };
  const grade = async (g) => { try { await api(`/api/cards/${cards[i].id}/review`, { json: { grade: g } }); i++; show(false); } catch (e) { toast(e.message); } };
  document.onkeydown = (e) => {
    if (!location.hash.includes("/cards") || e.target.matches("input,textarea")) return;
    if (e.key === " " && $("#flip")) { e.preventDefault(); show(true); }
    if (["1", "2", "3", "4"].includes(e.key) && $("[data-g]")) grade(+e.key - 1);
  };
  show(false);
}

// ------------------------------------------------------------------ quiz
async function viewQuiz() {
  const b = current.book, ch = qparam("ch");
  const qs = await api(`/api/books/${b.id}/quiz?n=8${ch ? "&chapter_id=" + ch : ""}`);
  const title = ch ? `Quiz: ${esc((b.chapters.find((c) => c.id === +ch) || {}).title || "")}` : "Quiz on the whole book";
  if (!qs.length) { main.innerHTML = `<div class="col"><h1>Quiz</h1><p class="sub">Questions are written when chapters are analysed. Analyse a chapter first.</p></div>`; return; }
  let i = 0, score = 0;
  const show = () => {
    if (i >= qs.length) {
      main.innerHTML = `<div class="col"><h1>${title}</h1><div class="thesis">You got ${score} of ${qs.length} right.</div>
        <p class="sub">Questions you missed come first next time.</p><div class="row"><button class="btn primary" id="again">New round</button><a class="btn" href="#/book/${b.id}">See progress</a></div></div>`;
      $("#again").onclick = () => route(); return;
    }
    const q = qs[i];
    main.innerHTML = `<div class="col"><h1>${title}</h1><p class="sub">Question ${i + 1} of ${qs.length}${q.chapter ? ", " + esc(q.chapter) : ""}${q.kind ? " — " + esc(q.kind) : ""}</p>
      <div class="panel"><div class="prose" style="margin-bottom:6px"><b>${inline(q.question)}</b></div>
      ${q.options.map((o, k) => `<button class="btn opt" data-o="${k}">${inline(o)}</button>`).join("")}<div id="fb"></div></div></div>`;
    main.querySelectorAll("[data-o]").forEach((bt) => bt.onclick = async () => {
      main.querySelectorAll("[data-o]").forEach((x) => x.disabled = true);
      try {
        const r = await api(`/api/questions/${q.id}/answer`, { json: { choice: +bt.dataset.o } });
        if (r.correct) score++;
        main.querySelector(`[data-o="${r.answer}"]`).classList.add("right");
        if (!r.correct) bt.classList.add("wrong");
        $("#fb").innerHTML = `<p><b class="${r.correct ? "" : "err"}">${r.correct ? "Correct." : "Not quite."}</b> ${inline(r.explanation)}${ref(r.ref)}</p>
          <p class="sub">Chapter understanding now ${Math.round(r.mastery * 100)}%.</p><button class="btn primary" id="next">${i + 1 < qs.length ? "Next question" : "See score"}</button>`;
        $("#next").onclick = () => { i++; show(); }; $("#next").focus();
      } catch (e) { toast(e.message); }
    });
  };
  show();
}

// ------------------------------------------------------------------ concepts + notes
async function viewConcepts() {
  const b = current.book, ov = b.overview || {};
  const done = b.chapters.filter((c) => c.status === "done");
  const chs = await Promise.all(done.map((c) => api(`/api/chapters/${c.id}`)));
  const byTerm = {};
  chs.forEach((ch) => (ch.analysis.concepts || []).forEach((c) => {
    const k = String(c.term || "").toLowerCase().trim(); if (!k) return;
    (byTerm[k] = byTerm[k] || { term: c.term, uses: [] }).uses.push({ ch: ch.title, def: c.definition, ref: c.ref });
  }));
  const shared = Object.values(byTerm).sort((x, y) => y.uses.length - x.uses.length);
  main.innerHTML = `<div class="col"><h1>Concept connections</h1><p class="sub">How the book's ideas link across chapters.</p>
    ${(ov.connections || []).length ? `<h2>Links between chapters and ideas</h2><ul class="items">${ov.connections.map((c) => `<li><div class="h">${esc(c.from)} ↔ ${esc(c.to)}</div><div class="b">${inline(c.relationship)}</div></li>`).join("")}</ul>`
      : `<p class="sub">Links between chapters appear once the book overview is written.</p>`}
    <h2>Concepts by chapter</h2>${shared.length ? `<ul class="items">${shared.map((t) => `<li><div class="h">${esc(t.term)}${t.uses.length > 1 ? ` <span class="kind">in ${t.uses.length} chapters</span>` : ""}</div>
      ${t.uses.map((u) => `<div class="b">${inline(u.def)}${ref(u.ref)} <span class="kind">${esc(u.ch)}</span></div>`).join("")}</li>`).join("")}</ul>` : `<p class="sub">Analyse chapters to collect their concepts here.</p>`}</div>`;
}
async function viewNotes() {
  const b = current.book, text = await api(`/api/books/${b.id}/notes.md`);
  main.innerHTML = `<div class="col"><div class="row" style="justify-content:space-between"><h1>Revision notes</h1>
    <div class="row"><button class="btn" id="copy">Copy</button><a class="btn" download="${esc(b.title)} notes.md" href="/api/books/${b.id}/notes.md">Download .md</a></div></div>
    <p class="sub">Condensed from the chapter analyses: concepts, arguments, evidence and takeaways, with locations.</p>${KEY}
    <div class="prose">${md(text.replace(/_\[(explicit|implied),?\s*([^\]]*)\]_/g, (m, k, r) => (k === "implied" ? "[Implied]" : "[Book]") + (r ? ` (${r})` : "")))}</div></div>`;
  $("#copy").onclick = () => navigator.clipboard.writeText(text).then(() => toast("Notes copied"));
}

// ------------------------------------------------------------------ settings
const PROVIDERS = [
  ["gemini", "Google Gemini", "Free tier. Get a key at aistudio.google.com → Get API key. Free-tier prompts may be used by Google for training.", "https://aistudio.google.com/apikey"],
  ["anthropic", "Anthropic Claude", "Paid, very cheap with Haiku. Key from console.anthropic.com.", "https://console.anthropic.com/settings/keys"],
  ["openai", "OpenAI", "Paid per use; a ChatGPT subscription does not include it. Key from platform.openai.com.", "https://platform.openai.com/api-keys"],
  ["ollama", "Ollama (local)", "Free and private, runs on your computer. Needs Ollama installed and a model pulled; slow without a good GPU.", "https://ollama.com"],
];
async function viewSettings() {
  side.innerHTML = `<h2>Settings</h2><p class="by">Your key is saved in this site\u2019s own database, behind the site password.</p><div class="grp"><a href="#/">← All books</a></div>`;
  const st = await api("/api/settings");
  main.innerHTML = `<div class="col"><h1>AI model</h1><p class="sub">Choose a provider, paste your API key and save. It takes effect immediately.</p>
    <form id="setf" class="panel">${PROVIDERS.map(([id, name, note, url]) => `<label class="choice"><input type="radio" name="preset" value="${id}" ${st.preset === id ? "checked" : ""}>
      <span><b>${name}</b><br><span class="sub" style="margin:0">${esc(note)} <a href="${url}" target="_blank" rel="noopener">Open</a></span></span></label>`).join("")}
      <div class="field" id="keyf"><label for="key">API key</label><input type="password" id="key" name="api_key" autocomplete="off" placeholder="${st.key_set ? "Saved (" + esc(st.key_hint) + "). Paste a new one to replace it" : "Paste your key here"}"></div>
      <div class="field"><label for="mdl">Model <span class="sub">(leave empty for the default)</span></label><input type="text" id="mdl" name="model" value="${esc(st.model)}"></div>
      <button class="btn primary">Save</button> <span id="setmsg" class="sub"></span></form></div>`;
  const f = $("#setf");
  const sync = () => { const p = f.preset.value; $("#keyf").hidden = p === "ollama"; $("#mdl").placeholder = st.defaults[p] || ""; };
  f.onchange = sync; sync();
  f.onsubmit = async (e) => {
    e.preventDefault();
    try {
      const r = await api("/api/settings", { json: { preset: f.preset.value, api_key: f.api_key.value, model: f.model.value } });
      f.api_key.value = ""; await loadStatus();
      $("#setmsg").textContent = `Saved. Now using ${r.llm.model}.`; $("#setmsg").className = "sub";
      toast("Settings saved");
    } catch (err) { $("#setmsg").textContent = err.message; $("#setmsg").className = "err"; }
  };
}

// ------------------------------------------------------------------ theme: system → light → dark
const THEMES = ["system", "light", "dark"], THEME_LABEL = { system: "Theme: auto", light: "Theme: light", dark: "Theme: dark" };
function applyTheme(t) {
  if (t === "system") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  const b = $("#theme"); b.textContent = THEME_LABEL[t];
  b.setAttribute("aria-label", `${THEME_LABEL[t]}. Click to change`);
  try { if (t === "system") localStorage.removeItem("theme"); else localStorage.setItem("theme", t); } catch { /* storage blocked */ }
}
let theme = document.documentElement.dataset.theme || "system";
applyTheme(theme);
$("#theme").onclick = () => { theme = THEMES[(THEMES.indexOf(theme) + 1) % 3]; applyTheme(theme); };

loadStatus().then(route);
