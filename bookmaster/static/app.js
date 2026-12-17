// Book Master — a minimal audiobook reader. Black screen, white text, the voice reads, the text follows.
// No build step. Two routes: #/ (library) and #/read/<id> (player). Every value is escaped before display.
"use strict";

const $ = (s, el = document) => el.querySelector(s);
const app = $("#app");
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const store = {
  get(k, d) { try { const v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem(k, JSON.stringify(v)); } catch { /* private mode */ } },
};

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) { init.method = init.method || "POST"; init.headers = { "Content-Type": "application/json" }; init.body = JSON.stringify(opts.json); }
  const r = await fetch(path, init);
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json().catch(() => ({})) : await r.text();
  if (!r.ok) throw new Error(data && typeof data.detail === "string" ? data.detail : `Error ${r.status}`);
  return data;
}
async function post(path, json, tries = 3) {
  for (let i = 1; ; i++) {
    try { return await api(path, { json }); }
    catch (e) { if (i >= tries || /not open|arrived|readable|unusual|only PDF/i.test(e.message)) throw e; await new Promise((r) => setTimeout(r, 800 * i)); }
  }
}

// ================================================================== routing
let player = null;
function route() {
  if (player) { player.close(); player = null; }
  const m = location.hash.match(/^#\/read\/(\d+)/);
  if (m) openReader(+m[1]); else library();
}
addEventListener("hashchange", route);

// ================================================================== library
async function library() {
  document.title = "Book Master";
  document.body.className = "lib-page";
  app.innerHTML = `<main class="lib"><p class="brand">Book Master</p><ul class="books" id="books"></ul>
    <label class="add" tabindex="0">Add a book<input type="file" id="file" accept=".pdf,.epub,.txt,application/pdf,application/epub+zip,text/plain" hidden></label>
    <p class="msg" id="msg" role="status" aria-live="polite"></p></main>`;
  $("#file").onchange = (e) => e.target.files[0] && addBook(e.target.files[0]);
  $(".add").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file").click(); } };
  let list = [];
  try { list = await api("/api/books"); } catch (e) { $("#msg").textContent = e.message; }
  const ul = $("#books");
  if (!ul) return;
  if (!list.length) { ul.outerHTML = `<p class="hint">PDF, EPUB or text. Drop a file anywhere, or</p>`; return; }
  ul.innerHTML = list.map((b) => {
    const p = Math.round((b.progress || 0) * 100);
    const info = [b.author, p ? `${p}%` : (b.words ? hours(b.words) : "")].filter(Boolean).join(" · ");
    return `<li><a href="#/read/${b.id}"><span class="t">${esc(b.title)}</span><span class="m">${esc(info)}</span></a>
      <button class="del" data-del="${b.id}" aria-label="Remove ${esc(b.title)}">×</button></li>`;
  }).join("");
  ul.onclick = async (e) => {
    const d = e.target.closest("[data-del]");
    if (!d || !confirm("Remove this book from your library?")) return;
    try { await api(`/api/books/${d.dataset.del}`, { method: "DELETE" }); library(); } catch (err) { $("#msg").textContent = err.message; }
  };
}
const hours = (w, rate = 1) => { const m = Math.round(w / (160 * rate)); return m < 60 ? `${Math.max(1, m)} min` : `${Math.floor(m / 60)}h ${m % 60}m`; };

addEventListener("dragover", (e) => { if (!player) e.preventDefault(); });
addEventListener("drop", (e) => { if (player) return; e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) addBook(f); });

// ================================================================== reading files in the browser
const hex = (buf) => [...new Uint8Array(buf)].map((x) => x.toString(16).padStart(2, "0")).join("");

async function addBook(f) {
  const msg = $("#msg"), say = (t) => { if (msg) { msg.textContent = t; msg.className = "msg"; } };
  try {
    const kind = /\.epub$/i.test(f.name) || f.type === "application/epub+zip" ? "epub"
      : /\.pdf$/i.test(f.name) || f.type === "application/pdf" ? "pdf"
      : /\.(txt|md|text)$/i.test(f.name) || f.type.startsWith("text/") ? "text" : null;
    if (!kind) throw new Error("Choose a PDF, EPUB or text file.");
    say(`Opening “${f.name}”…`);
    const buf = await f.arrayBuffer();
    const digest = hex(await crypto.subtle.digest("SHA-256", buf));
    const book = kind === "pdf" ? await readPdf(buf, say) : kind === "epub" ? await readEpub(buf, say) : readText(buf);
    if (!book.pages.length) throw new Error("No text found in this file.");
    const start = await post("/api/ingest/start", { digest, filename: f.name, kind, n_pages: book.pages.length, title: book.title || "", author: book.author || "" });
    if (!start.duplicate) {
      let batch = [], first = 0, chars = 0;
      const flush = async () => { if (batch.length) { await post(`/api/ingest/${start.id}/pages`, { first, pages: batch }); first += batch.length; batch = []; chars = 0; } };
      for (const [k, p] of book.pages.entries()) {
        batch.push(p); chars += p.text.length;
        if (chars > 600000 || batch.length >= 150) { say(`Saving… ${Math.round(100 * k / book.pages.length)}%`); await flush(); }
      }
      await flush();
      await post(`/api/ingest/${start.id}/finish`, { outline: book.outline });
    }
    location.hash = `#/read/${start.id}`;
  } catch (e) {
    if (msg) { msg.textContent = e.message || String(e); msg.className = "msg err"; }
  }
}

// ---- PDF (pdf.js)
async function pageText(page) {
  const tc = await page.getTextContent();
  let out = "", prev = null;
  for (const it of tc.items) {
    if (!("str" in it)) continue;
    const [, , , , x, y] = it.transform, h = it.height || 10;
    if (prev && Math.abs(y - prev.y) > h * 0.5 && !out.endsWith("\n")) out += "\n";
    else if (prev && x - prev.end > h * 0.15 && !/\s$/.test(out) && !/^\s/.test(it.str)) out += " ";
    out += it.str;
    if (it.hasEOL) out += "\n";
    prev = { y, end: x + (it.width || 0) };
  }
  return out;
}
async function readPdf(buf, say) {
  const pdfjs = await import("/vendor/pdf.min.mjs");
  pdfjs.GlobalWorkerOptions.workerSrc = "/vendor/pdf.worker.min.mjs";
  let pdf;
  try { pdf = await pdfjs.getDocument({ data: new Uint8Array(buf) }).promise; }
  catch (e) { throw new Error(e.name === "PasswordException" ? "This PDF is password-protected." : `Could not read this PDF (${e.message || e.name}).`); }
  const info = (await pdf.getMetadata().catch(() => null))?.info || {};
  const labels = (await pdf.getPageLabels().catch(() => null)) || [];
  const pages = [];
  for (let n = 1; n <= pdf.numPages; n++) {
    if (n % 5 === 1) say(`Reading page ${n} of ${pdf.numPages}…`);
    const page = await pdf.getPage(n);
    pages.push({ label: labels[n - 1] || String(n), text: await pageText(page) });
    page.cleanup();
  }
  const outline = [];
  async function walk(list, depth) {
    for (const it of list || []) {
      try {
        let dest = it.dest;
        if (typeof dest === "string") dest = await pdf.getDestination(dest);
        if (Array.isArray(dest) && dest[0] != null && it.title) {
          outline.push({ depth, title: it.title, page: typeof dest[0] === "object" ? await pdf.getPageIndex(dest[0]) : dest[0] });
        }
      } catch { /* a broken bookmark is skipped */ }
      await walk(it.items, depth + 1);
    }
  }
  await walk(await pdf.getOutline().catch(() => null), 0);
  pdf.destroy();
  return { title: info.Title, author: info.Author, pages, outline };
}

// ---- EPUB: a zip of XHTML files. Read with the browser's own deflate, no library.
function unzip(buf) {
  const dv = new DataView(buf), files = new Map();
  let e = buf.byteLength - 22;
  while (e >= 0 && dv.getUint32(e, true) !== 0x06054b50) e--;
  if (e < 0) throw new Error("This EPUB file is damaged (not a zip archive).");
  let p = dv.getUint32(e + 16, true);
  for (let k = dv.getUint16(e + 10, true); k > 0 && dv.getUint32(p, true) === 0x02014b50; k--) {
    const nlen = dv.getUint16(p + 28, true), name = new TextDecoder().decode(new Uint8Array(buf, p + 46, nlen));
    files.set(name, { method: dv.getUint16(p + 10, true), size: dv.getUint32(p + 20, true), at: dv.getUint32(p + 42, true) });
    p += 46 + nlen + dv.getUint16(p + 30, true) + dv.getUint16(p + 32, true);
  }
  return {
    has: (n) => files.has(n),
    async text(name) {
      const f = files.get(name) || files.get(decodeURIComponent(name));
      if (!f) return null;
      const start = f.at + 30 + dv.getUint16(f.at + 26, true) + dv.getUint16(f.at + 28, true);
      const raw = new Uint8Array(buf, start, f.size);
      const bytes = f.method === 0 ? raw : new Uint8Array(await new Response(new Blob([raw]).stream().pipeThrough(new DecompressionStream("deflate-raw"))).arrayBuffer());
      return new TextDecoder().decode(bytes);
    },
  };
}
const parseXml = (s, type = "application/xml") => new DOMParser().parseFromString(s, type);
function resolvePath(base, href) {
  const parts = (base.replace(/[^/]*$/, "") + decodeURIComponent(href.split("#")[0])).split("/"), out = [];
  for (const p of parts) { if (p === "..") out.pop(); else if (p && p !== ".") out.push(p); }
  return out.join("/");
}
const SKIP = new Set(["script", "style", "head", "noscript", "svg", "math", "nav"]);
const BLOCK = new Set(["p", "div", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "section", "article", "tr", "dd", "dt",
  "figcaption", "pre", "header", "footer", "aside", "table", "ul", "ol", "hr", "body", "caption"]);
function domText(root) {
  let out = "";
  (function walk(n) {
    if (n.nodeType === 3) { out += n.data.replace(/\s+/g, " "); return; }
    if (n.nodeType !== 1) return;
    const tag = n.localName.toLowerCase(), type = (n.getAttribute("epub:type") || n.getAttribute("role") || "").toLowerCase();
    if (SKIP.has(tag) || /footnote|endnote|pagebreak|noteref|doc-noteref|doc-pagebreak/.test(type)) return;
    if (tag === "sup" && n.textContent.trim().length <= 3) return;   // footnote markers
    if (tag === "br") { out += "\n"; return; }
    const block = BLOCK.has(tag);
    if (block) out += "\n\n";
    for (const c of n.childNodes) walk(c);
    if (block) out += "\n\n";
  })(root);
  return out.replace(/[ \t]+/g, " ").replace(/ *\n */g, "\n").replace(/\n{3,}/g, "\n\n").trim();
}
async function readEpub(buf, say) {
  const zip = unzip(buf);
  const enc = await zip.text("META-INF/encryption.xml");
  if (enc && /EncryptedData/.test(enc) && !/obfuscation|font/i.test(enc)) throw new Error("This EPUB is DRM-protected, so its text can't be read. Use a DRM-free copy.");
  const container = parseXml(await zip.text("META-INF/container.xml") || "");
  const opfPath = container.querySelector("rootfile")?.getAttribute("full-path");
  if (!opfPath) throw new Error("This EPUB has no package file.");
  const opf = parseXml(await zip.text(opfPath));
  const md = (tag) => opf.getElementsByTagNameNS("*", tag)[0]?.textContent.trim() || "";
  const manifest = new Map();
  for (const it of opf.getElementsByTagNameNS("*", "item")) {
    manifest.set(it.getAttribute("id"), { href: resolvePath(opfPath, it.getAttribute("href")), type: it.getAttribute("media-type") || "", props: it.getAttribute("properties") || "" });
  }
  const spineEl = opf.getElementsByTagNameNS("*", "spine")[0];
  const spine = [...opf.getElementsByTagNameNS("*", "itemref")].map((r) => manifest.get(r.getAttribute("idref"))).filter((m) => m && /html/.test(m.type));
  // table of contents: EPUB 3 nav document, else EPUB 2 NCX
  const toc = [];
  const navItem = [...manifest.values()].find((m) => /\bnav\b/.test(m.props));
  if (navItem) {
    const doc = parseXml(await zip.text(navItem.href) || "", "text/html");
    const nav = [...doc.querySelectorAll("nav")].find((n) => /toc/.test(n.getAttribute("epub:type") || "")) || doc.querySelector("nav");
    (function walk(ol, depth) {
      for (const li of ol?.children || []) {
        const a = li.querySelector(":scope > a, :scope > span > a");
        if (a?.getAttribute("href")) toc.push({ depth, title: a.textContent.replace(/\s+/g, " ").trim(), file: resolvePath(navItem.href, a.getAttribute("href")) });
        walk(li.querySelector(":scope > ol"), depth + 1);
      }
    })(nav?.querySelector("ol"), 0);
  }
  if (!toc.length) {
    const ncxItem = manifest.get(spineEl?.getAttribute("toc")) || [...manifest.values()].find((m) => /ncx/.test(m.type));
    const ncx = ncxItem && parseXml(await zip.text(ncxItem.href) || "<x/>");
    (function walk(parent, depth) {
      for (const np of parent ? [...parent.children].filter((c) => c.localName === "navPoint") : []) {
        const src = np.getElementsByTagNameNS("*", "content")[0]?.getAttribute("src");
        if (src) toc.push({ depth, title: np.getElementsByTagNameNS("*", "text")[0]?.textContent.trim() || "", file: resolvePath(ncxItem.href, src) });
        walk(np, depth + 1);
      }
    })(ncx?.getElementsByTagNameNS("*", "navMap")[0], 0);
  }
  const pages = [], firstPage = new Map();
  for (const [k, item] of spine.entries()) {
    if (k % 5 === 0) say(`Reading section ${k + 1} of ${spine.length}…`);
    const src = await zip.text(item.href);
    if (!src) continue;
    let doc = parseXml(src, "application/xhtml+xml");
    if (doc.querySelector("parsererror")) doc = parseXml(src, "text/html");
    const text = domText(doc.body || doc.documentElement);
    firstPage.set(item.href, pages.length);
    for (const piece of chunk(text, 150000)) pages.push({ label: String(pages.length + 1), text: piece });
  }
  const outline = toc.filter((t) => firstPage.has(t.file) && t.title).map((t) => ({ depth: t.depth, title: t.title, page: firstPage.get(t.file) }));
  return { title: md("title"), author: md("creator"), pages, outline };
}
function chunk(text, max) {
  if (text.length <= max) return text ? [text] : [];
  const out = [];
  let rest = text;
  while (rest.length > max) {
    let cut = rest.lastIndexOf("\n\n", max);
    if (cut < max / 2) cut = rest.lastIndexOf(" ", max);
    if (cut < 1) cut = max;
    out.push(rest.slice(0, cut)); rest = rest.slice(cut).trimStart();
  }
  if (rest) out.push(rest);
  return out;
}

// ---- plain text
function readText(buf) {
  const text = new TextDecoder().decode(buf).replace(/\r\n?/g, "\n");
  return { pages: chunk(text, 4000).map((t, i) => ({ label: String(i + 1), text: t })), outline: [] };
}

// ================================================================== book text -> sentences
const ABBR = /\b(Mr|Mrs|Ms|Dr|St|Prof|Jr|Sr|vs|etc|e\.g|i\.e|cf|No|Fig|pp?|vol|ch|Inc|Ltd|Co|Mt|Gen|Col|Lt|Sgt|U\.S|a\.m|p\.m|[A-Z])\.$/;
const ENDS = /[.!?…:;"”’)\]]$/;

// Split page text into paragraphs and headings. PDF text has a line break at the end of every line,
// so a short line without end punctuation, between complete sentences, is taken as a heading.
function blocks(text) {
  const lines = text.split("\n"), out = [];
  const lens = lines.map((l) => l.trim().length).filter((n) => n > 20).sort((a, b) => a - b);
  const typical = lens.length >= 5 ? lens[Math.floor(lens.length / 2)] : Infinity;   // usual line width on this page
  let cur = [], head = false;   // head: the last block was a heading (a wrapped heading continues it)
  const flush = () => { if (cur.length) { out.push(cur.join(" ")); head = false; } cur = []; };
  for (let k = 0; k < lines.length; k++) {
    const l = lines[k].trim();
    if (!l) { flush(); head = false; continue; }
    const next = (lines[k + 1] || "").trim();
    if (head && !cur.length && l.length <= 40 && !/[.!?,;:]$/.test(l) && !/^[a-z]/.test(l) && next && !/^[a-z]/.test(next)
        && (out[out.length - 1] + " " + l).length <= 90) { out[out.length - 1] += " " + l; continue; }
    const heading = l.length <= Math.min(70, typical * 0.6) && l.split(/\s+/).length <= 10 && !/[.!?,;:"”’]$/.test(l) && !/^[a-z]/.test(l)
      && (!cur.length || ENDS.test(cur[cur.length - 1])) && (!next || /^[A-Z0-9“"‘'(]/.test(next));
    if (heading) { flush(); out.push(l); head = true; continue; }
    cur.push(l); head = false;
  }
  flush();
  return out;
}
function splitLong(s, max = 200) {
  if (s.length <= max) return [s];
  const mid = s.length / 2, re = /[;:—–]\s*|,\s+|\s+/g;
  let best = -1, score = Infinity, m;
  while ((m = re.exec(s))) {
    const at = m.index + m[0].length;
    if (at < 40 || s.length - at < 40) continue;
    const strong = /[;:—–]/.test(m[0]) ? 0.4 : /,/.test(m[0]) ? 0.6 : 1;   // prefer clause breaks
    const sc = Math.abs(at - mid) * strong;
    if (sc < score) { score = sc; best = at; }
  }
  if (best < 0) return [s];
  return [...splitLong(s.slice(0, best).trim(), max), ...splitLong(s.slice(best).trim(), max)];
}
const segmenter = typeof Intl !== "undefined" && Intl.Segmenter ? new Intl.Segmenter("en", { granularity: "sentence" }) : null;
function sentencesOf(block) {
  let parts = segmenter ? [...segmenter.segment(block)].map((x) => x.segment.trim()) : block.match(/[^.!?…]+(?:[.!?…]+["”’)\]]*|$)/g) || [block];
  parts = parts.filter(Boolean);
  const out = [];
  for (const p of parts) {
    const last = out[out.length - 1];
    if (last && (ABBR.test(last) || p.length < 3 || /^[a-z]/.test(p))) out[out.length - 1] = `${last} ${p}`;
    else out.push(p);
  }
  return out.flatMap((s) => splitLong(s));
}
function tidy(t) {
  return t.replace(/([a-z]{3}|[.,;:!?”’"])\d{1,3}(?=\s|$)/g, "$1")   // footnote numbers glued to words
    .replace(/\s+/g, " ").trim();
}
function buildSentences(book) {
  let chapters = (book.chapters || []).filter((c) => c.first < book.pages.length);
  if (!chapters.length || chapters[0].first > 0) chapters = [{ title: book.title, first: 0, matter: !!chapters.length }, ...chapters];
  const sents = [], starts = [];
  chapters.forEach((ch, k) => {
    starts.push(sents.length);
    const end = k + 1 < chapters.length ? chapters[k + 1].first : book.pages.length;
    for (let p = ch.first; p < end; p++) {
      // PDF text has no real paragraph gaps (older uploads have a blank line after every line)
      const text = book.kind === "pdf" ? (book.pages[p] || "").replace(/\n\s*\n/g, "\n") : book.pages[p] || "";
      for (const b of blocks(text)) for (const s of sentencesOf(tidy(b))) if (/\w/.test(s)) sents.push({ t: s, c: k });
    }
  });
  return { sents, chapters, starts };
}

// ================================================================== voices
// Microsoft Edge "Read aloud" voices, fetched one sentence at a time through /api/tts (same list as tts.py).
const VOICES = [["en-US-AvaNeural", "Ava", "US"], ["en-US-AndrewNeural", "Andrew", "US"], ["en-US-EmmaNeural", "Emma", "US"],
  ["en-US-BrianNeural", "Brian", "US"], ["en-GB-SoniaNeural", "Sonia", "UK"], ["en-GB-RyanNeural", "Ryan", "UK"],
  ["en-IN-NeerjaNeural", "Neerja", "India"], ["en-IN-PrabhatNeural", "Prabhat", "India"]];
const DEFAULT_VOICE = VOICES[0][0];
const savedVoice = () => { const v = store.get("mvoice", DEFAULT_VOICE); return VOICES.some((x) => x[0] === v) ? v : DEFAULT_VOICE; };
const mobile = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
const words = (s) => s.split(/\s+/).length;

// The device's built-in voices (Web Speech API): instant, free, offline on most devices.
class SystemEngine {
  constructor() { this.voice = null; this.pick(); if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = () => this.pick(); }
  get available() { return "speechSynthesis" in window; }
  pick() {
    if (!this.available) return;
    const lang = (navigator.language || "en").slice(0, 2);
    const score = (v) => (v.lang.startsWith("en") ? 5 : 0) + (v.lang.startsWith(lang) ? 1 : 0)
      + (/natural|neural|online/i.test(v.name) ? 4 : 0) + (/premium|enhanced|siri/i.test(v.name) ? 3 : 0) + (/google/i.test(v.name) ? 2 : 0) + (v.localService ? 0 : 1);
    this.voice = speechSynthesis.getVoices().sort((a, b) => score(b) - score(a))[0] || null;
  }
  speak(i, sents, rate) {
    return new Promise((resolve, reject) => {
      if (!this.available) return reject(new Error("This browser has no built-in voices. Choose a Microsoft voice."));
      if (speechSynthesis.speaking || speechSynthesis.pending) speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(sents[i].t);
      this.u = u;   // keep a reference: Chrome drops the end event of garbage-collected utterances
      if (this.voice) { u.voice = this.voice; u.lang = this.voice.lang; }
      u.rate = rate;
      let done = false, started = false;
      const t0 = Date.now();
      u.onstart = () => { started = true; };
      const finish = (ok, err) => { if (done) return; done = true; clearInterval(this.watch); ok ? resolve() : reject(err); };
      u.onend = () => finish(true);
      u.onerror = (e) => finish(false, Object.assign(new Error(e.error), { cancelled: /interrupted|canceled/.test(e.error) }));
      // some browsers never fire 'end': stop waiting once nothing is speaking any more
      this.watch = setInterval(() => {
        if ((started || Date.now() - t0 > 6000) && !speechSynthesis.speaking && !speechSynthesis.pending) finish(true);
      }, 500);
      speechSynthesis.speak(u);
    });
  }
  stop() { clearInterval(this.watch); if (this.available) speechSynthesis.cancel(); }
}

// Microsoft voices: the server fetches each sentence's audio. Every sentence is its own short clip, so
// the text on screen changes exactly when the voice moves on. The next few sentences are fetched ahead.
const cancelled = () => Object.assign(new Error("stopped"), { cancelled: true });
class MicrosoftEngine {
  constructor(onStatus) {
    this.onStatus = onStatus; this.voice = savedVoice(); this.cache = new Map();
    this.audio = new Audio(); this.audio.preservesPitch = true;
  }
  get canPause() { return true; }
  request(i, sents) {
    if (i >= sents.length || this.cache.has(i)) return;
    const ctl = new AbortController(), c = { ctl };
    c.p = fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, signal: ctl.signal,
      body: JSON.stringify({ text: sents[i].t.slice(0, 1000), voice: this.voice }) })
      .then(async (r) => {
        if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || `Voice error ${r.status}`); }
        return (c.url = URL.createObjectURL(await r.blob()));
      });
    c.p.catch(() => { if (this.cache.get(i) === c) this.cache.delete(i); });   // a failed clip can be asked for again
    this.cache.set(i, c);
  }
  async clip(i, sents) {
    for (let k = i; k < i + 4; k++) this.request(k, sents);
    try { return await this.cache.get(i).p; }
    catch (e) {
      if (e.name === "AbortError") throw cancelled();
      this.cache.delete(i); this.request(i, sents);   // one more try before giving up
      return await this.cache.get(i).p.catch((e2) => { throw e2.name === "AbortError" ? cancelled() : e2; });
    }
  }
  async speak(i, sents, rate) {
    for (const [k, c] of this.cache) if ((k < i - 1 || k > i + 8) && c.url) { URL.revokeObjectURL(c.url); this.cache.delete(k); }
    const slow = setTimeout(() => this.onStatus("Preparing the voice…"), 700);
    let url;
    try { url = await this.clip(i, sents); } finally { clearTimeout(slow); }
    this.onStatus("");
    const a = this.audio, token = (this.token = Symbol());
    a.src = url; a.playbackRate = rate;
    await new Promise((resolve, reject) => {
      this.cancel = () => reject(cancelled());
      a.onended = () => resolve();
      a.onerror = () => reject(new Error("This clip could not be played."));
      a.play().catch(reject);
    });
    if (token !== this.token) throw cancelled();
  }
  setRate(r) { this.audio.playbackRate = r; }
  pause() { this.audio.pause(); }
  resume() { return this.audio.play(); }
  stop() {
    this.token = null; this.audio.pause(); this.cancel?.(); this.cancel = null;
    for (const [k, c] of this.cache) if (!c.url) { c.ctl.abort(); this.cache.delete(k); }
  }
  setVoice(v) { this.voice = v; store.set("mvoice", v); this.stop(); this.clear(); }
  clear() { for (const c of this.cache.values()) if (c.url) URL.revokeObjectURL(c.url); this.cache.clear(); }
  unlock() { this.audio.src = SILENCE; this.audio.play().catch(() => {}); }   // iOS: start audio inside the tap
  destroy() { this.stop(); this.clear(); }
}
const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=";

// ================================================================== player
const ICON = {
  play: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4.5v15l13-7.5z" fill="currentColor"/></svg>`,
  pause: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.5 4.5h4v15h-4zM13.5 4.5h4v15h-4z" fill="currentColor"/></svg>`,
};
const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2];

async function openReader(id) {
  document.body.className = "read-page";
  app.innerHTML = `<main class="reader"><p class="loading">Opening…</p></main>`;
  let book;
  try { book = await api(`/api/books/${id}`); }
  catch (e) { app.innerHTML = `<main class="lib"><p class="msg err">${esc(e.message)}</p><a class="add" href="#/">Back to your books</a></main>`; return; }
  if (!location.hash.startsWith(`#/read/${id}`)) return;
  player = new Player(book);
}

class Player {
  constructor(book) {
    this.book = book;
    Object.assign(this, buildSentences(book));
    this.n = this.sents.length;
    this.after = new Array(this.n + 1).fill(0);   // words from sentence i to the end
    for (let k = this.n - 1; k >= 0; k--) this.after[k] = this.after[k + 1] + words(this.sents[k].t);
    this.rate = store.get("rate", 1);
    this.engineName = store.get("engine", "microsoft") === "system" ? "system" : "microsoft";
    this.playing = false; this.run = 0; this.lastSave = 0;
    this.i = this.startAt();
    document.title = book.title;
    this.render();
    this.show(this.i, false);
    this.bind();
    this.media();
  }
  startAt() {
    const local = store.get(`pos:${this.book.id}`), server = this.book.position;
    let i = null;
    if (local && (!server || local.t / 1000 >= server.updated - 1)) i = local.i;
    else if (server) i = server.sentence;
    if (i == null) {   // first time: skip the cover, contents and other front matter
      const k = this.chapters.findIndex((c) => !c.matter && !/front matter/i.test(c.title));
      i = k > 0 ? this.starts[k] : 0;
    }
    return Math.min(Math.max(0, i), Math.max(0, this.n - 1));
  }
  render() {
    app.innerHTML = `<main class="reader" id="reader">
      <a class="back ui" href="#/" aria-label="Your books">←</a>
      <p class="chap ui" id="chap"></p>
      <div class="stage" id="stage"><p class="now" id="now" aria-live="polite"></p><p class="next" id="next" aria-hidden="true"></p></div>
      <div class="controls ui" id="controls">
        <input class="seek" id="seek" type="range" min="0" max="${Math.max(0, this.n - 1)}" step="1" aria-label="Position in the book">
        <div class="row">
          <span class="meta" id="pct"></span>
          <button class="txt" id="speed" aria-label="Playback speed"></button>
          <button class="play" id="play" aria-label="Play">${ICON.play}</button>
          <button class="txt" id="voice" aria-haspopup="true" aria-label="Voice"></button>
          <span class="meta right" id="left"></span>
        </div>
        <p class="status" id="status" role="status"></p>
      </div>
      <div class="menu" id="menu" hidden></div>
    </main>`;
    this.el = { reader: $("#reader"), now: $("#now"), next: $("#next"), chap: $("#chap"), seek: $("#seek"), pct: $("#pct"), left: $("#left"),
      play: $("#play"), speed: $("#speed"), voice: $("#voice"), status: $("#status"), menu: $("#menu"), stage: $("#stage") };
    this.el.speed.textContent = `${this.rate}×`;
    this.labelVoice();
    if (!this.n) this.el.now.textContent = "This book has no readable text.";
  }
  labelVoice() {
    this.el.voice.textContent = this.engineName === "microsoft" ? VOICES.find((x) => x[0] === savedVoice())[1] : "Device";
  }
  status(t) { if (this.el) this.el.status.textContent = t || ""; }
  show(i, animate = true) {
    const s = this.sents[i];
    if (!s) return;
    const { now, next, chap, seek, pct, left } = this.el;
    now.textContent = s.t;
    next.textContent = this.sents[i + 1] && this.sents[i + 1].c === s.c ? this.sents[i + 1].t : "";
    if (animate) { now.classList.remove("in"); next.classList.remove("in"); void now.offsetWidth; now.classList.add("in"); next.classList.add("in"); }
    chap.textContent = this.chapters[s.c]?.title || "";
    seek.value = i;
    seek.style.setProperty("--p", `${this.n > 1 ? (100 * i) / (this.n - 1) : 0}%`);
    pct.textContent = `${Math.floor((100 * i) / Math.max(1, this.n))}%`;
    left.textContent = `${hours(this.after[i], this.rate)} left`;
  }
  engine() {
    if (this.engineName === "microsoft") {
      if (!this.ms) this.ms = new MicrosoftEngine((t) => this.status(t));
      return this.ms;
    }
    return (this.system ||= new SystemEngine());
  }
  async loop() {
    const run = ++this.run, eng = this.engine();
    while (this.playing && run === this.run && this.i < this.n) {
      this.show(this.i);
      this.save();
      try { await eng.speak(this.i, this.sents, this.rate); }
      catch (e) {
        if (run !== this.run || e.cancelled) return;
        if (eng === this.ms) {    // the Microsoft voice is not answering: carry on with the device voice
          this.ms.destroy(); this.ms = null;
          this.engineName = "system"; this.labelVoice();
          this.status("The Microsoft voice isn't answering right now, so the device voice is reading.");
          return this.loop();
        }
        this.status(e.message); this.setPlaying(false); return;
      }
      if (run !== this.run) return;
      if (this.el.status.textContent.startsWith("Loading")) this.status("");
      this.i++;
    }
    if (this.i >= this.n) { this.i = this.n - 1; this.setPlaying(false); this.el.next.textContent = ""; this.status("The end."); this.save(true); }
  }
  setPlaying(on) {
    this.playing = on;
    this.el.play.innerHTML = on ? ICON.pause : ICON.play;
    this.el.play.setAttribute("aria-label", on ? "Pause" : "Play");
    this.el.reader.classList.toggle("playing", on);
    if (!on) { clearTimeout(this.idleT); this.idle(false); }   // controls come back whenever reading stops
    else this.wakeUi();
    if ("mediaSession" in navigator) navigator.mediaSession.playbackState = on ? "playing" : "paused";
    this.wake();
  }
  toggle() { this.playing ? this.pause() : this.play(); }
  play() {
    if (!this.n) return;
    if (this.el.status.textContent === "The end.") { this.status(""); if (this.i >= this.n - 1) this.i = 0; }
    const eng = this.engine();
    this.setPlaying(true);
    if (this.paused && eng === this.paused) { this.paused = null; eng.resume().catch(() => this.loop()); return; }
    this.paused = null;
    if (eng.unlock) eng.unlock();
    this.loop();
  }
  pause() {
    const eng = this.engine();
    this.setPlaying(false);
    if (eng.canPause && eng.audio && !eng.audio.paused && eng.audio.src !== SILENCE) { eng.pause(); this.paused = eng; }
    else { this.run++; eng.stop(); }
    this.save(true);
  }
  seek(i, keepPlaying = this.playing) {
    this.i = Math.min(Math.max(0, i), this.n - 1);
    this.paused = null; this.run++;
    this.ms?.stop(); this.system?.stop();
    this.status("");
    this.show(this.i);
    this.save(true);
    if (keepPlaying) { this.playing = true; this.loop(); } else this.setPlaying(false);
  }
  chapter(dir) {
    const c = this.sents[this.i]?.c ?? 0;
    const target = dir < 0 && this.i > this.starts[c] + 1 ? c : c + dir;
    if (target >= 0 && target < this.starts.length) this.seek(this.starts[target]);
  }
  speed() {
    this.rate = SPEEDS[(SPEEDS.indexOf(this.rate) + 1) % SPEEDS.length] || 1;
    store.set("rate", this.rate);
    this.el.speed.textContent = `${this.rate}×`;
    this.ms?.setRate(this.rate);
    this.show(this.i, false);
  }
  menu() {
    const m = this.el.menu;
    if (!m.hidden) { m.hidden = true; return; }
    const v = savedVoice();
    m.innerHTML = `<p class="mh">Microsoft voices</p>${VOICES.map(([id, name, accent]) => `<button data-v="${id}" class="${this.engineName === "microsoft" && v === id ? "on" : ""}">${name} <span>${accent}</span></button>`).join("")}
      <p class="mh">On this device</p><button data-v="system" class="${this.engineName === "system" ? "on" : ""}">Device voice</button>`;
    m.hidden = false;
  }
  chooseVoice(v) {
    this.el.menu.hidden = true;
    const was = this.playing;
    this.run++; this.paused = null; this.ms?.stop(); this.system?.stop();
    if (v === "system") this.engineName = "system";
    else { this.engineName = "microsoft"; this.engine().setVoice(v); }
    store.set("engine", this.engineName);
    this.labelVoice(); this.status("");
    if (was) this.play(); else this.setPlaying(false);
  }
  save(now = false) {
    store.set(`pos:${this.book.id}`, { i: this.i, t: Date.now() });
    if (!now && Date.now() - this.lastSave < 15000) return;
    this.lastSave = Date.now();
    fetch(`/api/books/${this.book.id}/position`, { method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sentence: this.i, total: this.n }) }).catch(() => {});
  }
  async wake() {   // keep the screen on while the text is being read
    try {
      if (this.playing && "wakeLock" in navigator && !this.lock) this.lock = await navigator.wakeLock.request("screen");
      else if (!this.playing && this.lock) { this.lock.release(); this.lock = null; }
    } catch { this.lock = null; }
  }
  media() {
    if (!("mediaSession" in navigator)) return;
    navigator.mediaSession.metadata = new MediaMetadata({ title: this.book.title, artist: this.book.author || "" });
    const set = (a, f) => { try { navigator.mediaSession.setActionHandler(a, f); } catch { /* unsupported action */ } };
    set("play", () => this.play()); set("pause", () => this.pause());
    set("previoustrack", () => this.chapter(-1)); set("nexttrack", () => this.chapter(1));
    set("seekbackward", () => this.seek(this.i - 1)); set("seekforward", () => this.seek(this.i + 1));
  }
  idle(on) { this.el.reader.classList.toggle("idle", on && this.playing && this.el.menu.hidden); }
  wakeUi() { this.idle(false); clearTimeout(this.idleT); this.idleT = setTimeout(() => this.idle(true), 2800); }
  bind() {
    const e = this.el;
    e.play.onclick = () => this.toggle();
    const touch = mobile || matchMedia("(hover: none)").matches;
    e.reader.addEventListener("click", (ev) => { if (touch && e.reader.classList.contains("idle") && !ev.target.closest("#stage")) this.wakeUi(); });
    e.speed.onclick = () => this.speed();
    e.voice.onclick = (ev) => { ev.stopPropagation(); this.menu(); };
    e.menu.onclick = (ev) => { const b = ev.target.closest("[data-v]"); if (b) this.chooseVoice(b.dataset.v); };
    e.seek.oninput = () => {   // preview where the slider is
      const i = +e.seek.value, s = this.sents[i];
      e.seek.style.setProperty("--p", `${(100 * i) / Math.max(1, this.n - 1)}%`);
      e.pct.textContent = `${Math.floor((100 * i) / Math.max(1, this.n))}%`;
      if (s) e.chap.textContent = this.chapters[s.c]?.title || "";
    };
    e.seek.onchange = () => this.seek(+e.seek.value);
    e.stage.onclick = () => { if (touch) { const hid = e.reader.classList.contains("idle"); this.idle(!hid); if (hid) this.wakeUi(); } else this.toggle(); };
    this.onKey = (ev) => {
      if (ev.target.closest && ev.target.closest("input,textarea")) { if (ev.key !== " ") return; }
      if (ev.key === " " || ev.key === "k") { ev.preventDefault(); this.toggle(); }
      else if (ev.key === "ArrowRight") { ev.preventDefault(); ev.shiftKey ? this.chapter(1) : this.seek(this.i + 1); }
      else if (ev.key === "ArrowLeft") { ev.preventDefault(); ev.shiftKey ? this.chapter(-1) : this.seek(this.i - 1); }
      else if (ev.key === "Escape") { if (!e.menu.hidden) e.menu.hidden = true; else location.hash = "#/"; }
      else return;
      this.wakeUi();
    };
    this.onMove = () => this.wakeUi();
    this.onHide = () => { if (document.visibilityState === "hidden") this.save(true); else if (this.playing) this.wake(); };
    this.onDoc = (ev) => { if (!e.menu.hidden && !ev.target.closest("#menu,#voice")) e.menu.hidden = true; };
    addEventListener("keydown", this.onKey);
    addEventListener("pointermove", this.onMove);
    addEventListener("click", this.onDoc);
    document.addEventListener("visibilitychange", this.onHide);
    this.wakeUi();
  }
  close() {
    this.save(true);
    this.run++; this.playing = false;
    this.ms?.destroy(); this.system?.stop();
    if (this.lock) this.lock.release();
    clearTimeout(this.idleT);
    removeEventListener("keydown", this.onKey);
    removeEventListener("pointermove", this.onMove);
    removeEventListener("click", this.onDoc);
    document.removeEventListener("visibilitychange", this.onHide);
    if ("mediaSession" in navigator) for (const a of ["play", "pause", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) { try { navigator.mediaSession.setActionHandler(a, null); } catch { /* */ } }
  }
}

route();
