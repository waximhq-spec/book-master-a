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
let player = null, updateReady = false, busy = 0;
function route() {
  if (player) { player.close(); player = null; }
  const m = location.hash.match(/^#\/read\/(\d+)/);
  if (updateReady && !m && !busy) { location.reload(); return; }   // a newer version was fetched in the background
  if (m) openReader(+m[1]); else if (location.hash === "#/highlights") highlightsPage(); else library();
}
addEventListener("hashchange", route);

// ================================================================== Gemini tidy-up (PDF books)
// Runs in the background, one chunk per request, while any page of the app is open. Progress is
// announced with a "polish" event; the tidied text is used the next time the book is opened.
const polishing = new Map();
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
function polishBook(id) {
  if (polishing.has(id)) return;
  polishing.set(id, null);
  (async () => {
    try {
      for (;;) {
        const r = await post(`/api/books/${id}/polish`, {}, 3);
        if (r.wait) { await sleep(r.wait * 1000); continue; }
        polishing.set(id, r);
        dispatchEvent(new CustomEvent("polish", { detail: { id, ...r } }));
        if (r.finished) break;
      }
    } catch (e) { dispatchEvent(new CustomEvent("polish", { detail: { id, error: e.message } })); }
    finally { polishing.delete(id); }
  })();
}
const polishText = (p) => `Tidying the text with Gemini · ${p.total ? Math.floor((100 * p.done) / p.total) : 0}%`;

// ================================================================== highlights across all books
async function highlightsPage() {
  document.title = "Highlights";
  document.body.className = "lib-page";
  app.innerHTML = `<main class="lib"><a class="hlink" href="#/">← Your books</a><p class="brand">Highlights</p><p class="msg" id="hlmsg">Loading…</p><ul class="marks" id="hls"></ul></main>`;
  let rows;
  try { rows = await api("/api/highlights"); } catch (e) { $("#hlmsg").textContent = e.message; return; }
  if (location.hash !== "#/highlights") return;
  const draw = () => {
    $("#hlmsg").textContent = rows.length ? "" : "Nothing highlighted yet. While listening, tap the highlight button, or select some words.";
    $("#hls").innerHTML = rows.map((m) => `<li data-id="${m.id}"><button class="go" data-b="${m.book_id}" data-id="${m.id}">
      <span class="mm">${esc(m.book)}${m.chapter ? ` · ${esc(m.chapter)}` : ""}</span>
      <span class="q">“${esc(m.text.length > 240 ? m.text.slice(0, 237) + "…" : m.text)}”</span></button>
      ${m.note ? `<span class="note"><span class="nt">${esc(m.note)}</span></span>` : ""}
      <span class="acts"><span class="mm">${ago(m.created)}</span><button class="lnk" data-del="${m.id}">Delete</button></span></li>`).join("");
  };
  draw();
  $("#hls").onclick = async (ev) => {
    const b = ev.target.closest("button");
    if (!b) return;
    if (b.dataset.del) {
      await api(`/api/bookmarks/${b.dataset.del}`, { method: "DELETE" }).catch(() => {});
      rows = rows.filter((r) => String(r.id) !== b.dataset.del); draw(); return;
    }
    const m = rows.find((r) => String(r.id) === b.dataset.id);
    if (!m) return;
    store.set(`goto:${m.book_id}`, { sentence: m.sentence, text: m.text, ch: m.ch, play: true });   // open the book there, and listen
    location.hash = `#/read/${m.book_id}`;
  };
}

// ================================================================== library
let libraryBooks = [];
const LIB_KEY = "lib1";   // the last list seen: shown at once, then replaced by the live one
async function library() {
  document.title = "Book Master";
  document.body.className = "lib-page";
  app.innerHTML = `<main class="lib"><p class="brand">Book Master</p><div id="cont"></div>
    <input class="search" id="search" type="search" placeholder="Search your books" aria-label="Search your books" hidden>
    <p class="label" id="libl" hidden>Your library</p><ul class="books" id="books"></ul>
    <a class="hlink" href="#/highlights">Highlights</a>
    <label class="add" tabindex="0">Add a book<input type="file" id="file" accept=".pdf,.epub,.txt,application/pdf,application/epub+zip,text/plain" hidden></label>
    <p class="msg" id="msg" role="status" aria-live="polite"></p></main>`;
  $("#file").onchange = (e) => e.target.files[0] && addBook(e.target.files[0]);
  $(".add").onkeydown = (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); $("#file").click(); } };
  $("#books").onclick = bookAction;
  const saved = store.get(LIB_KEY, null);
  if (Array.isArray(saved)) { libraryBooks = saved; paintLibrary(); } else $("#msg").textContent = "Loading…";
  let live;
  try { live = await api("/api/books"); }
  catch (e) { if ($("#msg")) $("#msg").textContent = Array.isArray(saved) ? "Could not refresh. Showing your last list." : e.message; return; }
  if (!$("#books")) return;   // moved to another page meanwhile
  libraryBooks = live; store.set(LIB_KEY, live);
  $("#msg").textContent = "";
  paintLibrary();
  for (const b of libraryBooks) if (b.polish?.state === "pending") polishBook(b.id);
}
function paintLibrary() {
  if (!$("#books")) return;
  $("#msg").textContent = "";
  if (!libraryBooks.length) {
    $("#cont").innerHTML = `<p class="hint">PDF, EPUB or text. Drop a file anywhere, or</p>`;
    $("#libl").hidden = true; $("#search").hidden = true; $("#books").innerHTML = "";
    return;
  }
  // the book listened to most recently, unless it is finished
  const last = libraryBooks.filter((b) => b.listened && b.progress < 0.999).sort((a, b) => b.listened - a.listened)[0];
  $("#cont").innerHTML = last ? `<p class="label">Continue listening</p><a class="cont" href="#/read/${last.id}">
      <span class="t">${esc(last.title)}</span>
      <span class="m">${esc([last.author, last.chapter].filter(Boolean).join(" · "))}</span>
      <span class="bar"><i style="width:${(last.progress * 100).toFixed(1)}%"></i></span>
      <span class="row2"><span class="m">${Math.floor(last.progress * 100)}%${last.left != null ? ` · ${dur(last.left)} left` : ""}</span><span class="go">Resume →</span></span></a>` : "";
  $("#libl").hidden = false;
  if (libraryBooks.length >= 6) { $("#search").hidden = false; $("#search").oninput = () => drawBooks(); }
  drawBooks();
}
addEventListener("polish", (e) => {   // keep the library line up to date while Gemini works
  const b = libraryBooks.find((x) => x.id === e.detail.id);
  if (!b || e.detail.error) return;
  b.polish = { state: e.detail.finished ? (e.detail.off ? "off" : "done") : "pending", done: e.detail.done, total: e.detail.total };
  if (!player && $("#books")) drawBooks();
});
function drawBooks() {
  const q = ($("#search")?.value || "").trim().toLowerCase();
  const list = libraryBooks.filter((b) => !q || `${b.title} ${b.author}`.toLowerCase().includes(q));
  $("#books").innerHTML = list.length ? list.map((b) => {
    const p = b.progress || 0;
    const tidy = b.polish?.state === "pending" ? polishText(polishing.get(b.id) || b.polish) : "";
    const info = [b.author, p >= 0.999 ? "Finished" : p ? `${Math.floor(p * 100)}%` : (b.words ? dur((b.words * 0.38)) : ""), tidy].filter(Boolean).join(" · ");
    return `<li data-id="${b.id}"><a href="#/read/${b.id}"><span class="t">${esc(b.title)}</span><span class="m">${esc(info)}</span>
      ${p ? `<span class="bar"><i style="width:${(p * 100).toFixed(1)}%"></i></span>` : ""}</a>
      <span class="acts"><button class="lnk" data-edit="${b.id}">Edit</button><button class="del" data-del="${b.id}" aria-label="Remove ${esc(b.title)}">×</button></span></li>`;
  }).join("") : `<li class="none">No books match “${esc(q)}”.</li>`;
}
async function bookAction(e) {
  const d = e.target.closest("[data-del]"), ed = e.target.closest("[data-edit]"), sv = e.target.closest("[data-save]"), cn = e.target.closest("[data-cancel]");
  if (d) {
    if (!confirm("Remove this book from your library?")) return;
    try {
      await api(`/api/books/${d.dataset.del}`, { method: "DELETE" });
      libraryBooks = libraryBooks.filter((x) => String(x.id) !== d.dataset.del); store.set(LIB_KEY, libraryBooks); paintLibrary();
    } catch (err) { $("#msg").textContent = err.message; }
  } else if (ed) {
    const b = libraryBooks.find((x) => String(x.id) === ed.dataset.edit), li = ed.closest("li");
    li.innerHTML = `<form class="edit" data-form="${b.id}"><input name="title" value="${esc(b.title)}" aria-label="Title" required maxlength="300">
      <input name="author" value="${esc(b.author)}" placeholder="Author" aria-label="Author" maxlength="200">
      <span class="acts"><button class="lnk" data-save>Save</button><button class="lnk" type="button" data-cancel>Cancel</button></span></form>`;
    const f = li.querySelector("form");
    f.title.focus();
    f.onsubmit = async (ev) => {
      ev.preventDefault();
      try {
        await api(`/api/books/${b.id}`, { method: "PATCH", json: { title: f.title.value.trim() || b.title, author: f.author.value.trim() } });
        Object.assign(b, { title: f.title.value.trim() || b.title, author: f.author.value.trim() });
        store.set(LIB_KEY, libraryBooks);
      } catch (err) { $("#msg").textContent = err.message; }
      drawBooks();
    };
  } else if (cn) drawBooks();
  else if (sv) { /* handled by the form's submit */ }
}

addEventListener("dragover", (e) => { if (!player) e.preventDefault(); });
addEventListener("drop", (e) => { if (player) return; e.preventDefault(); const f = e.dataTransfer.files[0]; if (f) addBook(f); });

// ================================================================== reading files in the browser
const hex = (buf) => [...new Uint8Array(buf)].map((x) => x.toString(16).padStart(2, "0")).join("");

async function addBook(f) {
  const msg = $("#msg"), say = (t) => { if (msg) { msg.textContent = t; msg.className = "msg"; } };
  busy++;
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
      if (kind === "pdf") polishBook(start.id);
    }
    location.hash = `#/read/${start.id}`;
  } catch (e) {
    if (msg) { msg.textContent = e.message || String(e); msg.className = "msg err"; }
  } finally { busy--; }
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
function blocks(text, pdf = false) {
  const lines = text.split("\n"), out = [];
  const lens = lines.map((l) => l.trim().length).filter((n) => n > 20).sort((a, b) => a - b);
  const typical = lens.length >= 5 ? lens[Math.floor(lens.length / 2)] : Infinity;   // usual line width on this page
  let cur = [], head = false;   // head: the last block was a heading (a wrapped heading continues it)
  const flush = () => { if (cur.length) { out.push(cur.join(" ")); head = false; } cur = []; };
  for (let k = 0; k < lines.length; k++) {
    const l = lines[k].trim();
    if (!l) { flush(); head = false; continue; }
    const next = (lines[k + 1] || "").trim();
    if (head && !cur.length && /^(\d{1,3}|[IVXLC]{1,6})$/.test(out[out.length - 1]) && l.length <= 90 && !/^[a-z]/.test(l)) { out[out.length - 1] = `Chapter ${out[out.length - 1]}: ${l}`; continue; }   // "3" + "How to Build…"
    if (head && !cur.length && l.length <= 40 && !/[.!?,;:]$/.test(l) && !/^[a-z]/.test(l) && next && !/^[a-z]/.test(next)
        && (out[out.length - 1] + " " + l).length <= 90) { out[out.length - 1] += " " + l; continue; }
    const heading = l.length <= Math.min(70, typical * 0.6) && l.split(/\s+/).length <= 10 && !/[.!?,;:"”’]$/.test(l) && !/^[a-z]/.test(l)
      && (!cur.length || ENDS.test(cur[cur.length - 1])) && (!next || /^[A-Z0-9“"‘'(]/.test(next));
    if (heading) { flush(); out.push(l); head = true; continue; }
    cur.push(l); head = false;
    // PDF: a clearly short line that ends a sentence, followed by a capital, ends the paragraph
    if (pdf && typical !== Infinity && ENDS.test(l) && l.length < typical * 0.75 && /^[A-Z“"‘(]/.test(next)) flush();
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
// One chapter's text. PDF pages are joined first, so a sentence that runs onto the next page stays whole
// (otherwise "…there is" and "no longer a need…" would be read as two separate sentences).
function chapterText(book, first, end) {
  const pages = book.pages.slice(first, end);
  if (book.kind === "pdf") {
    return pages.map((t) => (t || "").replace(/\n\s*\n/g, "\n").trim()).join("\n")   // older uploads: a blank line after every line
      .replace(/(\w)-\n([a-z])/g, "$1$2");                                              // a word hyphenated across lines or pages
  }
  return pages.reduce((all, t) => (!all ? t : all + (/[.!?…"”’)\]]\s*$/.test(all) ? "\n\n" : " ") + t), "");
}
// Text tidied by Gemini: paragraphs separated by blank lines, headings marked with "## ".
const polishedBlocks = (text) => text.split(/\n\s*\n/).map((b) => b.replace(/^#+\s*/, "").replace(/\s*\n\s*/g, " ").trim()).filter(Boolean);
function buildSentences(book) {
  let chapters = (book.chapters || []).filter((c) => c.first < book.pages.length);
  if (!chapters.length || chapters[0].first > 0) chapters = [{ title: book.title, first: 0, matter: !!chapters.length }, ...chapters];
  const sents = [], starts = [];
  let para = 0;   // paragraph number: a storyteller reads a paragraph in one breath
  chapters.forEach((ch, k) => {
    starts.push(sents.length);
    const end = k + 1 < chapters.length ? chapters[k + 1].first : book.pages.length;
    const polished = ch.ord != null && book.polished?.[ch.ord];
    const bl = polished ? polishedBlocks(polished) : blocks(chapterText(book, ch.first, end), book.kind === "pdf");
    for (const b of bl) { para++; for (const s of sentencesOf(tidy(b))) if (/\w/.test(s)) sents.push({ t: s, c: k, p: para }); }
  });
  // passages spoken in one request: a paragraph, or a part of a long one (never across chapters)
  const groups = [], gOf = new Int32Array(sents.length);
  for (let i = 0; i < sents.length; i++) {
    const g = groups[groups.length - 1], prev = sents[i - 1];
    if (!g || prev.p !== sents[i].p || prev.c !== sents[i].c || g.chars + sents[i].t.length > 650 || i - g.a >= 12) groups.push({ a: i, b: i + 1, chars: sents[i].t.length });
    else { g.b = i + 1; g.chars += sents[i].t.length + 1; }
    gOf[i] = groups.length - 1;
  }
  return { sents, chapters, starts, groups, gOf };
}

// ================================================================== voices
// Microsoft Edge "Read aloud" voices (same list as tts.py). Storytellers read a little slower and warmer.
const VOICES = [
  ["en-US-AndrewMultilingualNeural", "Andrew", "US", true], ["en-US-AvaMultilingualNeural", "Ava", "US", true],
  ["en-US-BrianMultilingualNeural", "Brian", "US", true], ["en-US-EmmaMultilingualNeural", "Emma", "US", true],
  ["en-US-ChristopherNeural", "Christopher", "US", true], ["en-GB-ThomasNeural", "Thomas", "UK", true], ["en-GB-LibbyNeural", "Libby", "UK", true],
  ["en-US-AvaNeural", "Ava", "US", false], ["en-US-AndrewNeural", "Andrew", "US", false], ["en-US-EmmaNeural", "Emma", "US", false],
  ["en-US-BrianNeural", "Brian", "US", false], ["en-GB-SoniaNeural", "Sonia", "UK", false], ["en-GB-RyanNeural", "Ryan", "UK", false],
  ["en-IN-NeerjaNeural", "Neerja", "India", false], ["en-IN-PrabhatNeural", "Prabhat", "India", false]];
const DEFAULT_VOICE = VOICES[0][0];
const validVoice = (v) => (VOICES.some((x) => x[0] === v) ? v : DEFAULT_VOICE);
const isStory = (v) => !!VOICES.find((x) => x[0] === v)?.[3];
const mobile = /Android|iPhone|iPad|iPod|Mobile/i.test(navigator.userAgent);
const words = (s) => s.split(/\s+/).length;
const cancelled = () => Object.assign(new Error("stopped"), { cancelled: true });
const SILENCE = "data:audio/wav;base64,UklGRiQAAABXQVZFZm10IBAAAAABAAEAQB8AAIA+AAACABAAZGF0YQAAAAA=";

// The device's built-in voices (Web Speech API): free, offline on most devices.
class SystemEngine {
  constructor(hooks) { this.hooks = hooks; this.voice = null; this.pick(); if ("speechSynthesis" in window) speechSynthesis.onvoiceschanged = () => this.pick(); }
  get available() { return "speechSynthesis" in window; }
  pick() {
    if (!this.available) return;
    const lang = (navigator.language || "en").slice(0, 2);
    const score = (v) => (v.lang.startsWith("en") ? 5 : 0) + (v.lang.startsWith(lang) ? 1 : 0)
      + (/natural|neural|online/i.test(v.name) ? 4 : 0) + (/premium|enhanced|siri/i.test(v.name) ? 3 : 0) + (/google/i.test(v.name) ? 2 : 0) + (v.localService ? 0 : 1);
    this.voice = speechSynthesis.getVoices().sort((a, b) => score(b) - score(a))[0] || null;
  }
  position(i) { return this.cur === i && this.t0 ? ((Date.now() - this.t0) / 1000) * this.rate : 0; }
  speak(i, sents, rate) {
    return new Promise((resolve, reject) => {
      if (!this.available) return reject(new Error("This browser has no built-in voices. Choose a Microsoft voice."));
      if (speechSynthesis.speaking || speechSynthesis.pending) speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(sents[i].t);
      this.u = u;   // keep a reference: Chrome drops the end event of garbage-collected utterances
      if (this.voice) { u.voice = this.voice; u.lang = this.voice.lang; }
      u.rate = rate; this.rate = rate; this.cur = i; this.t0 = 0;
      let done = false, started = false;
      const t0 = Date.now();
      u.onstart = () => { started = true; this.t0 = Date.now(); };
      const finish = (ok, err) => {
        if (done) return; done = true; clearInterval(this.watch);
        if (ok && this.t0) this.hooks.measured(i, ((Date.now() - this.t0) / 1000) * rate, "system");
        this.t0 = 0; ok ? resolve() : reject(err);
      };
      u.onend = () => finish(true);
      u.onerror = (e) => finish(false, Object.assign(new Error(e.error), { cancelled: /interrupted|canceled/.test(e.error) }));
      // some browsers never fire 'end': stop waiting once nothing is speaking any more
      this.watch = setInterval(() => {
        if ((started || Date.now() - t0 > 6000) && !speechSynthesis.speaking && !speechSynthesis.pending) finish(true);
      }, 500);
      speechSynthesis.speak(u);
    });
  }
  stop() { clearInterval(this.watch); this.t0 = 0; if (this.available) speechSynthesis.cancel(); }
}

// Microsoft voices: the server fetches a whole paragraph as one clip, so the voice flows like a narrator,
// together with the time each of its sentences starts. The text on screen changes at those times.
// The next paragraphs are fetched while one is playing.
class MicrosoftEngine {
  constructor(voice, hooks, book) {
    this.voice = voice; this.hooks = hooks; this.book = book; this.cache = new Map(); this.group = -1;
    const a = (this.audio = new Audio());
    a.preservesPitch = true;
    a.onloadedmetadata = () => this.measureGroup();
    // paused by something else (a phone call, headphones unplugged, the system): the player should know
    a.onpause = () => { if (!this.selfPause && !a.ended && this.group >= 0) this.hooks.interrupted(); };
  }
  get canPause() { return true; }
  local(i) { const g = this.book.gOf[i]; return { g, k: i - this.book.groups[g].a }; }
  position(i) {
    const { g, k } = this.local(i), c = this.cache.get(g);
    return g === this.group && c?.starts ? Math.max(0, (this.audio.currentTime || 0) - (c.starts[k] || 0)) : 0;
  }
  seekWithin(i, t) {   // move inside the loaded paragraph without reloading it
    const { g, k } = this.local(i), c = this.cache.get(g);
    if (g !== this.group || !c?.starts || this.audio.src !== c.url) return false;
    this.audio.currentTime = c.starts[k] + t;
    return true;
  }
  measureGroup() {   // real length of every sentence in the paragraph, for an accurate time left
    const g = this.group, c = this.cache.get(g), d = this.audio.duration;
    if (!c?.starts || !isFinite(d)) return;
    const { a } = this.book.groups[g];
    c.starts.forEach((st, k) => this.hooks.measured(a + k, (k + 1 < c.starts.length ? c.starts[k + 1] : d) - st, "ms"));
  }
  request(g) {
    const groups = this.book.groups;
    if (g >= groups.length || this.cache.has(g)) return;
    const { a, b } = groups[g], ctl = new AbortController(), c = { ctl };
    c.p = fetch("/api/tts", { method: "POST", headers: { "Content-Type": "application/json" }, signal: ctl.signal,
      body: JSON.stringify({ sentences: this.book.sents.slice(a, b).map((s) => s.t), voice: this.voice }) })
      .then(async (r) => {
        if (!r.ok) { const d = await r.json().catch(() => ({})); throw new Error(d.detail || `Voice error ${r.status}`); }
        const starts = (r.headers.get("X-Starts") || "0").split(",").map(Number);
        c.starts = Array.from({ length: b - a }, (_, k) => (isFinite(starts[k]) ? starts[k] : starts[starts.length - 1] || 0));
        return (c.url = URL.createObjectURL(await r.blob()));
      });
    c.p.catch(() => { if (this.cache.get(g) === c) this.cache.delete(g); });   // a failed clip can be asked for again
    this.cache.set(g, c);
  }
  async clip(g) {
    for (let k = g; k < g + 3; k++) this.request(k);
    for (let attempt = 0; ; attempt++) {   // up to three tries for one paragraph before giving up
      try { await this.cache.get(g).p; return this.cache.get(g); }
      catch (e) {
        if (e.name === "AbortError" || e.cancelled) throw cancelled();
        if (attempt >= 2) throw e;
        await new Promise((r) => setTimeout(r, 600 * (attempt + 1)));
        this.cache.delete(g); this.request(g);
      }
    }
  }
  async speak(i, sents, rate, startAt = 0) {
    const { g, k } = this.local(i), n = this.book.groups[g].b - this.book.groups[g].a;
    for (const [x, c] of this.cache) if ((x < g - 1 || x > g + 4) && c.url) { URL.revokeObjectURL(c.url); this.cache.delete(x); }
    const slow = setTimeout(() => this.hooks.status("Preparing the voice…"), 700);
    let c;
    const token = (this.token = Symbol());
    try { c = await this.clip(g); } finally { clearTimeout(slow); }
    if (token !== this.token) throw cancelled();
    this.hooks.status("");
    const a = this.audio, st = c.starts[k] || 0, end = k + 1 < n ? c.starts[k + 1] : Infinity;
    const same = this.group === g && a.src === c.url;
    if (!same && this.endedNaturally && isStory(this.voice)) {   // a narrator's breath between paragraphs
      await new Promise((r) => setTimeout(r, 280 / rate));
      if (token !== this.token) throw cancelled();
    }
    this.endedNaturally = false;
    if (!same) { this.selfPause = true; this.group = g; a.src = c.url; }
    if (!same || startAt > 0 || Math.abs((a.currentTime || 0) - st) > 0.6 || a.ended) {
      const to = st + startAt;
      if (a.readyState >= 1) a.currentTime = to; else a.addEventListener("loadedmetadata", () => { a.currentTime = to; }, { once: true });
    }
    a.playbackRate = rate;
    await new Promise((resolve, reject) => {
      let iv = 0;
      const done = () => { clearInterval(iv); a.ontimeupdate = null; this.cancel = null; };
      this.cancel = () => { done(); reject(cancelled()); };
      const check = () => { if (end !== Infinity && a.readyState >= 1 && a.currentTime >= end - 0.03) { done(); resolve(); } };
      iv = setInterval(check, 40);
      a.ontimeupdate = check;
      a.onended = () => { this.endedNaturally = true; done(); resolve(); };
      a.onerror = () => { done(); reject(new Error("This clip could not be played.")); };
      this.selfPause = false;
      if (a.paused) a.play().catch((e) => { done(); reject(e); });
    });
    if (token !== this.token) throw cancelled();
  }
  setRate(r) { this.audio.playbackRate = r; }
  pause() { this.selfPause = true; this.audio.pause(); }
  resume() { this.selfPause = false; return this.audio.play(); }
  stop() {
    this.token = null; this.selfPause = true; this.audio.pause(); this.cancel?.(); this.cancel = null;
    for (const [k, c] of this.cache) if (!c.url) { c.ctl.abort(); this.cache.delete(k); }
  }
  setVoice(v) { this.voice = v; this.stop(); this.clear(); this.group = -1; }
  clear() { for (const c of this.cache.values()) if (c.url) URL.revokeObjectURL(c.url); this.cache.clear(); }
  unlock() { if (this.audio.src && !this.audio.src.startsWith("data:")) return; this.selfPause = true; this.group = -1; this.audio.src = SILENCE; this.audio.play().catch(() => {}); }   // iOS: start audio inside the tap
  destroy() { this.stop(); this.clear(); }
}

// ================================================================== player
const ICON = {
  play: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 4.5v15l13-7.5z" fill="currentColor"/></svg>`,
  pause: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6.5 4.5h4v15h-4zM13.5 4.5h4v15h-4z" fill="currentColor"/></svg>`,
  back: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5V2L7 6l5 4V7a6 6 0 1 1-6 6H4.5a7.5 7.5 0 1 0 7.5-8z" fill="currentColor"/><text x="12" y="16.2" font-size="6.4" text-anchor="middle" fill="currentColor" font-family="system-ui,sans-serif" font-weight="600">15</text></svg>`,
  fwd: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5V2l5 4-5 4V7a6 6 0 1 0 6 6h1.5A7.5 7.5 0 1 1 12 5z" fill="currentColor"/><text x="12" y="16.2" font-size="6.4" text-anchor="middle" fill="currentColor" font-family="system-ui,sans-serif" font-weight="600">15</text></svg>`,
  mark: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3.5h10v17l-5-3.6-5 3.6z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`,
  marked: `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 3.5h10v17l-5-3.6-5 3.6z" fill="currentColor" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/></svg>`,
};
const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2];
const SLEEP_MINUTES = [5, 10, 15, 30, 45, 60];
const SIZES = [["s", "Small"], ["m", "Medium"], ["l", "Large"]];
const SKIP_SEC = 15;
// what the narration does when a chapter ends: [setting, label, seconds of quiet]
const TRANSITIONS = [["now", "Continue immediately", 0], ["2", "Pause 2 seconds", 2], ["3", "Pause 3 seconds", 3], ["5", "Pause 5 seconds", 5], ["stop", "Stop after every chapter", 0]];
const MAX_DEFINE_WORDS = 6;
const session = (crypto.randomUUID ? crypto.randomUUID() : String(Math.random())).slice(0, 36);

// 3725 -> "1h 2m", 400 -> "7 min", 30 -> "under a minute"
function dur(sec) {
  const m = Math.round(sec / 60);
  if (sec < 45) return "under a minute";
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)}h ${m % 60}m`;
}
const clock = (sec) => { sec = Math.max(0, Math.floor(sec)); const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
  return (h ? `${h}:${String(m).padStart(2, "0")}` : `${m}`) + `:${String(s).padStart(2, "0")}`; };
const finishAt = (sec) => new Date(Date.now() + sec * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
function ago(t) {
  const d = new Date(t * 1000), today = new Date();
  const days = Math.round((new Date(today.toDateString()) - new Date(d.toDateString())) / 86400000);
  return days === 0 ? "Saved today" : days === 1 ? "Saved yesterday" : `Saved ${d.toLocaleDateString([], { day: "numeric", month: "short" })}`;
}

async function openReader(id) {
  document.body.className = "read-page";
  app.innerHTML = `<main class="reader"><p class="loading">Opening…</p></main>`;
  let book, marks = [];
  try { [book, marks] = await Promise.all([api(`/api/books/${id}`), api(`/api/books/${id}/bookmarks`).catch(() => [])]); }
  catch (e) { app.innerHTML = `<main class="lib"><p class="msg err">${esc(e.message)}</p><a class="add" href="#/">Back to your books</a></main>`; return; }
  if (!location.hash.startsWith(`#/read/${id}`)) return;
  player = new Player(book, marks);
}

class Player {
  constructor(book, marks) {
    this.book = book; this.marks = marks || [];
    Object.assign(this, buildSentences(book));
    this.n = this.sents.length;
    this.wc = this.sents.map((s) => words(s.t));
    this.after = new Array(this.n + 1).fill(0);   // words from sentence i to the end
    for (let k = this.n - 1; k >= 0; k--) this.after[k] = this.after[k + 1] + this.wc[k];
    this.ends = this.starts.map((s, k) => (k + 1 < this.starts.length ? this.starts[k + 1] : this.n));
    // listening preferences: this book's own, else the last ones used
    const prefs = store.get(`prefs2:${book.id}`, {});
    this.rate = SPEEDS.includes(prefs.rate) ? prefs.rate : store.get("rate", 1);
    this.voice = validVoice(prefs.voice || store.get("voice2", DEFAULT_VOICE));
    this.engineName = (prefs.engine || store.get("engine", "microsoft")) === "system" ? "system" : "microsoft";
    // measured narration length: seconds per sentence at normal speed, and seconds per word as the estimate
    this.dur = new Map();
    this.spw = store.get(`spw:${this.engineName}`, 0.38);
    this.playing = false; this.run = 0; this.lastSave = 0; this.startAt = 0; this.sleep = null; this.dirty = false;
    const tr = store.get("transition", "now");
    this.transition = TRANSITIONS.some((t) => t[0] === tr) ? tr : "now";
    this.defs = new Map(); this.sheet = null;   // answers already looked up, and the open definition sheet
    this.serverUpdated = book.position?.updated || 0;
    this.version = "s2|" + Object.keys(book.polished || {}).sort((a, b) => a - b).join(",");   // which text the sentence numbers refer to
    this.i = this.startPos();
    document.title = book.title;
    this.render();
    this.show(this.i, false);
    this.bind();
    this.media();
    this.syncPrefs();
    if (this.autoplay) setTimeout(() => { if (player === this) this.play(); }, 0);   // arrived from a highlight: carry on listening
    if (book.polish?.state === "pending") {
      polishBook(book.id);
      this.flash("Gemini is tidying this book's text in the background. You'll hear it the next time you open the book.");
    }
  }
  startPos() {
    const go = store.get(`goto:${this.book.id}`, null);
    if (go) {   // a highlight was tapped in the list: go to it
      store.set(`goto:${this.book.id}`, null);
      this.autoplay = !!go.play; this.dirty = true;
      return Math.min(Math.max(0, this.locate(go)), Math.max(0, this.n - 1));
    }
    const local = store.get(`pos:${this.book.id}`), server = this.book.position;
    let saved = null;
    if (local && (!server || local.t / 1000 >= server.updated - 1)) saved = { i: local.i, ch: local.ch, f: local.f, v: local.v };
    else if (server) saved = { i: server.sentence, ch: server.ch, f: server.frac, v: server.v };
    let i = saved ? saved.i : null;
    // the text changed since (tidied by Gemini): same chapter, same distance into it
    if (saved && saved.v !== this.version && saved.ch != null && saved.ch < this.starts.length) {
      i = this.starts[saved.ch] + Math.round((saved.f || 0) * (this.ends[saved.ch] - this.starts[saved.ch]));
    }
    if (i == null) {   // first time: skip the cover, contents and other front matter
      const k = this.chapters.findIndex((c) => !c.matter && !/front matter/i.test(c.title));
      i = k > 0 ? this.starts[k] : 0;
    }
    return Math.min(Math.max(0, i), Math.max(0, this.n - 1));
  }

  // ---------------------------------------------------------------- timing
  est(k) { return this.dur.get(k) ?? this.wc[k] * this.spw; }   // seconds at normal speed
  secondsBetween(a, b) {   // sentences a..b-1, measured where heard, estimated elsewhere
    let s = (this.after[a] - this.after[b]) * this.spw;
    for (const [k, d] of this.dur) if (k >= a && k < b) s += d - this.wc[k] * this.spw;
    return Math.max(0, s);
  }
  offset() { return this.engine().position(this.i); }
  measured(i, seconds, kind) {
    if (!(seconds > 0.2) || kind !== (this.engineName === "system" ? "system" : "ms")) return;
    this.dur.set(i, seconds);
    this.spw = this.spw * 0.9 + (seconds / this.wc[i]) * 0.1;   // learn this voice's pace
    store.set(`spw:${this.engineName}`, this.spw);
    this.meta();
  }

  // ---------------------------------------------------------------- screen
  render() {
    app.innerHTML = `<main class="reader size-${store.get("tsize", "m")}" id="reader">
      <a class="back ui" href="#/" aria-label="Your books">←</a>
      <button class="chap ui" id="chap" aria-label="Contents"></button>
      <button class="top-right ui" id="toc" aria-label="Contents and highlights">Contents</button>
      <div class="stage" id="stage"><p class="now" id="now" aria-live="polite"></p><p class="next" id="next" aria-hidden="true"></p></div>
      <div class="controls ui" id="controls">
        <input class="seek" id="seek" type="range" min="0" max="${Math.max(0, this.n - 1)}" step="1" aria-label="Position in the book">
        <div class="meta-row"><span class="meta" id="chleft"></span><span class="meta right" id="left"></span></div>
        <div class="row">
          <button class="txt" id="sleep" aria-haspopup="true" aria-label="Sleep timer">Sleep</button>
          <button class="txt" id="speed" aria-label="Playback speed"></button>
          <button class="icon" id="rew" aria-label="Back ${SKIP_SEC} seconds">${ICON.back}</button>
          <button class="play" id="play" aria-label="Play">${ICON.play}</button>
          <button class="icon" id="ffw" aria-label="Forward ${SKIP_SEC} seconds">${ICON.fwd}</button>
          <button class="txt" id="voice" aria-haspopup="true" aria-label="Voice and text size"></button>
          <button class="icon" id="mark" aria-label="Highlight this sentence">${ICON.mark}</button>
        </div>
        <p class="status" id="status" role="status"></p>
      </div>
      <div class="menu" id="menu" hidden></div>
      <section class="panel" id="panel" hidden aria-label="Contents and highlights"></section>
    </main>`;
    const ids = ["reader", "now", "next", "chap", "toc", "seek", "chleft", "left", "sleep", "speed", "rew", "play", "ffw", "voice", "mark", "status", "menu", "panel", "stage"];
    this.el = Object.fromEntries(ids.map((k) => [k, $(`#${k}`)]));
    this.el.speed.textContent = `${this.rate}×`;
    this.labelVoice();
    if (!this.n) this.el.now.textContent = "This book has no readable text.";
  }
  labelVoice() { this.el.voice.textContent = this.engineName === "microsoft" ? VOICES.find((x) => x[0] === this.voice)[1] : "Device"; this.el.voice.title = this.engineName === "microsoft" && isStory(this.voice) ? "Storyteller voice" : ""; }
  status(t) { if (this.el) this.el.status.textContent = t || ""; }
  flash(t) { this.status(t); clearTimeout(this.flashT); this.flashT = setTimeout(() => { if (this.el.status.textContent === t) this.status(""); }, Math.max(2200, t.length * 70)); }
  show(i, animate = true) {
    const s = this.sents[i];
    if (!s) return;
    const { now, next, chap, seek } = this.el;
    now.textContent = s.t;
    next.textContent = this.sents[i + 1] && this.sents[i + 1].c === s.c ? this.sents[i + 1].t : "";
    if (animate) { now.classList.remove("in"); next.classList.remove("in"); void now.offsetWidth; now.classList.add("in"); next.classList.add("in"); }
    chap.textContent = this.chapters[s.c]?.title || "";
    seek.value = i;
    seek.style.setProperty("--p", `${this.n > 1 ? (100 * i) / (this.n - 1) : 0}%`);
    this.markIcon();
    this.meta();
  }
  meta() {
    if (!this.n || !this.el) return;
    const c = this.sents[this.i].c, off = this.offset();
    const chLeft = Math.max(0, this.secondsBetween(this.i, this.ends[c]) - off) / this.rate;
    const left = Math.max(0, this.secondsBetween(this.i, this.n) - off) / this.rate;
    const pct = Math.floor((100 * (this.n > 1 ? this.i / (this.n - 1) : 1)));
    this.el.chleft.textContent = `${dur(chLeft)} left in chapter`;
    this.el.left.innerHTML = `${pct}% · ${dur(left)} left<span class="fin"> · done ${finishAt(left)}</span>`;
    if (this.sleep) this.el.sleep.textContent = this.sleep.mode === "chapter" ? "End of ch." : clock((this.sleep.until - Date.now()) / 1000);
  }
  markIcon() {
    const on = this.marks.some((m) => this.covers(m, this.i));
    this.el.mark.innerHTML = on ? ICON.marked : ICON.mark;
    this.el.mark.setAttribute("aria-pressed", on);
  }

  // ---------------------------------------------------------------- engines
  engine() {
    const hooks = { status: (t) => this.status(t), measured: (i, s, k) => this.measured(i, s, k), interrupted: () => this.interrupted() };
    if (this.engineName === "microsoft") return (this.ms ||= new MicrosoftEngine(this.voice, hooks, { sents: this.sents, groups: this.groups, gOf: this.gOf }));
    return (this.system ||= new SystemEngine(hooks));
  }
  wait(ms, run) { return new Promise((r) => { const t = setTimeout(r, ms); this.waitCancel = () => { clearTimeout(t); r(); }; }).then(() => run === this.run); }
  async loop() {
    const run = ++this.run, eng = this.engine();
    while (this.playing && run === this.run && this.i < this.n) {
      if (this.sleep?.mode === "chapter" && this.sents[this.i].c !== this.sleep.chapter) { this.sleepDone(); return; }
      this.show(this.i);
      this.save();
      const startAt = this.startAt; this.startAt = 0;
      try { await eng.speak(this.i, this.sents, this.rate, startAt); }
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
      const next = this.sents[this.i + 1];
      this.i++; this.dirty = true;
      if (next && next.c !== this.sents[this.i - 1].c) {   // the last sentence of a chapter has been heard in full
        if (this.sleep?.mode === "chapter") { this.show(this.i, false); this.sleepDone(); return; }
        if (this.transition === "stop") { this.show(this.i, false); this.pause(); this.flash("End of the chapter"); return; }
        const quiet = (TRANSITIONS.find((t) => t[0] === this.transition) || [0, 0, 0])[2];
        if (quiet && !(await this.wait(quiet * 1000, run))) return;   // a pause that manual moves, pause and closing all cancel
      }
    }
    if (this.i >= this.n) { this.i = this.n - 1; this.setPlaying(false); this.el.next.textContent = ""; this.status("The end."); this.save(true); }
  }
  setPlaying(on) {
    this.playing = on;
    this.el.play.innerHTML = on ? ICON.pause : ICON.play;
    this.el.play.setAttribute("aria-label", on ? "Pause" : "Play");
    this.el.reader.classList.toggle("playing", on);
    if (!on) { clearTimeout(this.idleT); this.idle(false); } else this.wakeUi();
    if ("mediaSession" in navigator) navigator.mediaSession.playbackState = on ? "playing" : "paused";
    try { window.BMApp?.playing(on); } catch { /* only exists inside the Android app */ }
    clearInterval(this.ticker);
    if (on) this.ticker = setInterval(() => this.tick(), 1000);
    this.wake();
  }
  tick() {
    if (this.sleep?.mode === "time" && Date.now() >= this.sleep.until) return this.sleepDone();
    this.meta();
    if (this.playing && Date.now() - this.lastSave > 15000) this.save();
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
    else { this.run++; this.waitCancel?.(); eng.stop(); }
    this.save(true);
  }
  interrupted() {   // the system paused the audio (a call, headphones unplugged): reflect it, resume where it stopped
    if (!this.playing) return;
    this.setPlaying(false); this.paused = this.ms; this.save(true);
  }
  seek(i, keepPlaying = this.playing, startAt = 0) {
    this.i = Math.min(Math.max(0, i), this.n - 1);
    this.paused = null; this.run++; this.waitCancel?.(); this.startAt = startAt; this.dirty = true;
    this.ms?.stop(); this.system?.stop();
    this.status("");
    this.show(this.i);
    this.save(true);
    if (keepPlaying) { this.playing = true; this.loop(); } else this.setPlaying(false);
  }
  skip(delta) {   // move along the audio timeline, across sentences, by real (measured or estimated) time
    let i = this.i, t = this.offset() + delta;
    while (t < 0 && i > 0) { i--; t += this.est(i); }
    if (t < 0) t = 0;
    while (i < this.n - 1 && t >= this.est(i)) { t -= this.est(i); i++; }
    const eng = this.engine();
    if (i === this.i && eng === this.ms && (this.playing || this.paused) && eng.seekWithin(i, t)) { this.meta(); return; }
    this.seek(i, this.playing, eng === this.ms ? t : 0);
  }
  chapter(dir) {
    const c = this.sents[this.i]?.c ?? 0;
    const target = dir < 0 && this.i > this.starts[c] + 1 ? c : c + dir;
    if (target >= 0 && target < this.starts.length) this.seek(this.starts[target]);
  }
  remember() { store.set(`prefs2:${this.book.id}`, { rate: this.rate, voice: this.voice, engine: this.engineName }); }
  speed() {
    this.rate = SPEEDS[(SPEEDS.indexOf(this.rate) + 1) % SPEEDS.length] || 1;
    store.set("rate", this.rate); this.remember();
    this.el.speed.textContent = `${this.rate}×`;
    this.ms?.setRate(this.rate);
    this.meta();
  }

  // ---------------------------------------------------------------- menus: voice + text size, sleep timer
  openMenu(kind) {
    const m = this.el.menu;
    if (!m.hidden && m.dataset.kind === kind) { m.hidden = true; return; }
    m.dataset.kind = kind;
    if (kind === "voice") {
      const size = store.get("tsize", "m");
      const row = ([id, name, accent]) => `<button data-v="${id}" class="${this.engineName === "microsoft" && this.voice === id ? "on" : ""}">${name} <span>${accent}</span></button>`;
      m.innerHTML = `<p class="mh">Storytellers</p>${VOICES.filter((x) => x[3]).map(row).join("")}
        <p class="mh">Clear voices</p>${VOICES.filter((x) => !x[3]).map(row).join("")}
        <p class="mh">On this device</p><button data-v="system" class="${this.engineName === "system" ? "on" : ""}">Device voice</button>
        <p class="mh">Between chapters</p>${TRANSITIONS.map(([k, l]) => `<button data-tr="${k}" class="${this.transition === k ? "on" : ""}">${l}</button>`).join("")}
        <p class="mh">Text size</p><div class="sizes">${SIZES.map(([k, l]) => `<button data-size="${k}" class="${size === k ? "on" : ""}">${l}</button>`).join("")}</div>`;
    } else {
      const on = this.sleep;
      m.innerHTML = `<p class="mh">Sleep timer</p>${SLEEP_MINUTES.map((n) => `<button data-sleep="${n}">${n} min</button>`).join("")}
        <button data-sleep="chapter" class="${on?.mode === "chapter" ? "on" : ""}">End of chapter</button>
        ${on ? `<button data-sleep="off">Turn off</button>` : ""}`;
    }
    m.hidden = false;
  }
  chooseVoice(v) {
    this.el.menu.hidden = true;
    const was = this.playing;
    this.run++; this.paused = null; this.waitCancel?.(); this.ms?.stop(); this.system?.stop();
    if (v === "system") this.engineName = "system";
    else { this.engineName = "microsoft"; this.voice = v; store.set("voice2", v); this.engine().setVoice(v); }
    store.set("engine", this.engineName); this.remember();
    this.dur.clear(); this.spw = store.get(`spw:${this.engineName}`, 0.38);   // a new voice has its own pace
    this.labelVoice(); this.status(""); this.meta();
    if (was) this.play(); else this.setPlaying(false);
  }
  textSize(k) {
    store.set("tsize", k);
    this.el.reader.classList.remove("size-s", "size-m", "size-l"); this.el.reader.classList.add(`size-${k}`);
    this.el.menu.querySelectorAll("[data-size]").forEach((b) => b.classList.toggle("on", b.dataset.size === k));
  }
  setTransition(v) {
    if (!TRANSITIONS.some((t) => t[0] === v)) return;
    this.transition = v; const t = Date.now() / 1000;
    store.set("transition", v); store.set("transition_t", t);
    this.el.menu.querySelectorAll("[data-tr]").forEach((b) => b.classList.toggle("on", b.dataset.tr === v));
    api("/api/prefs", { method: "PUT", json: { transition: v, t } }).catch(() => {});   // other devices pick it up
  }
  async syncPrefs() {   // the newest choice wins, wherever it was made
    try {
      const p = await api("/api/prefs"), mine = store.get("transition_t", 0);
      if (TRANSITIONS.some((t) => t[0] === p.transition) && (p.t || 0) > mine) {
        this.transition = p.transition; store.set("transition", p.transition); store.set("transition_t", p.t);
      } else if (mine > (p.t || 0)) {
        api("/api/prefs", { method: "PUT", json: { transition: this.transition, t: mine } }).catch(() => {});
      }
    } catch { /* offline: keep this device's choice */ }
  }
  setSleep(v) {
    this.el.menu.hidden = true;
    if (v === "off") { this.sleep = null; this.el.sleep.textContent = "Sleep"; this.flash("Sleep timer off"); return; }
    this.sleep = v === "chapter" ? { mode: "chapter", chapter: this.sents[this.i].c } : { mode: "time", until: Date.now() + v * 60000 };
    this.el.sleep.classList.add("on");
    this.flash(v === "chapter" ? "Stopping at the end of this chapter" : `Stopping in ${v} minutes`);
    this.meta();
  }
  sleepDone() {
    this.sleep = null; this.el.sleep.textContent = "Sleep"; this.el.sleep.classList.remove("on");
    if (this.playing) this.pause();
    this.status("Sleep timer: paused. Sleep well.");
  }

  // ---------------------------------------------------------------- highlights
  covers(m, i) { return i >= m.sentence && i <= (m.end_sentence >= 0 ? m.end_sentence : m.sentence); }
  whole(m) { return m.end_sentence < 0 && !m.start_off && m.end_off < 0; }
  locate(m) {   // where a highlight is in this text: the saved sentence number, or by its words if the text was tidied since
    const sample = String(m.text || "").slice(0, 40), has = (k) => !sample || (this.sents[k]?.t || "").includes(sample);
    if (m.sentence < this.n && has(m.sentence)) return m.sentence;
    const lo = m.ch >= 0 && this.starts[m.ch] != null ? this.starts[m.ch] : 0, hi = m.ch >= 0 && this.ends[m.ch] != null ? this.ends[m.ch] : this.n;
    for (let k = lo; k < hi; k++) if (has(k)) return k;
    for (let k = 0; k < this.n; k++) if (has(k)) return k;
    return Math.min(m.sentence || 0, Math.max(0, this.n - 1));
  }
  async toggleMark() {   // the highlight button: the sentence being read
    if (!this.n) return;
    const i = this.i, have = this.marks.find((m) => m.sentence === i && this.whole(m));
    try {
      if (have) {
        await api(`/api/bookmarks/${have.id}`, { method: "DELETE" });
        this.marks = this.marks.filter((m) => m !== have); this.flash("Highlight removed");
      } else await this.addHighlight({ sentence: i, text: this.sents[i].t });
    } catch (e) { this.flash(e.message); }
    this.markIcon();
  }
  async addHighlight({ sentence, text, end_sentence = -1, start_off = 0, end_off = -1 }) {
    const c = this.sents[sentence].c;
    const body = { sentence, end_sentence, text: text.slice(0, 4000), chapter: this.chapters[c]?.title || "", ch: c, start_off, end_off };
    const r = await api(`/api/books/${this.book.id}/bookmarks`, { json: body });
    if (r.duplicate) { this.flash("Already highlighted"); return; }
    this.marks.push({ id: r.id, book_id: this.book.id, note: "", created: Date.now() / 1000, ...body });
    this.flash("Highlighted"); this.markIcon();
  }

  // ---------------------------------------------------------------- tap a word to define it
  selectionIn() {
    const s = getSelection();
    return s && !s.isCollapsed && this.el.now.contains(s.anchorNode) && this.el.now.contains(s.focusNode) ? s : null;
  }
  wordAt(x, y) {   // the word under a tap, if the tap really is on it
    const tn = this.el.now.firstChild;
    if (!tn || tn.nodeType !== 3) return null;
    let node, off;
    if (document.caretPositionFromPoint) { const p = document.caretPositionFromPoint(x, y); node = p?.offsetNode; off = p?.offset; }
    else if (document.caretRangeFromPoint) { const r = document.caretRangeFromPoint(x, y); node = r?.startContainer; off = r?.startOffset; }
    if (node !== tn) return null;
    const t = tn.data, inWord = /[\p{L}\p{N}'\u2019-]/u, edge = /['\u2019-]/;
    let a = off, b = off;
    while (a > 0 && inWord.test(t[a - 1])) a--;
    while (b < t.length && inWord.test(t[b])) b++;
    while (a < b && edge.test(t[a])) a++;
    while (b > a && edge.test(t[b - 1])) b--;
    if (a >= b) return null;
    const rg = document.createRange(); rg.setStart(tn, a); rg.setEnd(tn, b);
    const near = [...rg.getClientRects()].some((r) => x >= r.left - 4 && x <= r.right + 4 && y >= r.top - 4 && y <= r.bottom + 4);
    return near ? { word: t.slice(a, b), start: a, end: b } : null;
  }
  pickedPassage() {   // words selected inside the sentence on screen
    const s = this.selectionIn(), tn = this.el.now.firstChild;
    if (!s || !tn || tn.nodeType !== 3) return null;
    const r = s.getRangeAt(0);
    if (r.startContainer !== tn || r.endContainer !== tn) return null;
    let a = r.startOffset, b = r.endOffset;
    while (a < b && /\s/.test(tn.data[a])) a++;
    while (b > a && /\s/.test(tn.data[b - 1])) b--;
    return a < b ? { word: tn.data.slice(a, b), start: a, end: b, selected: true } : null;
  }
  openDefine(sel) {
    this.sheet = { ...sel, i: this.i, sentence: this.sents[this.i].t };
    if (sel.word.trim().split(/\s+/).length > MAX_DEFINE_WORDS) return this.renderSheet("long");
    this.lookup();
  }
  async lookup() {
    const sh = this.sheet, key = sh.word.trim().toLowerCase().replace(/^\W+|\W+$/g, "") + "|" + sh.sentence;
    if (this.defs.has(key)) return this.renderSheet("ok", this.defs.get(key));
    this.renderSheet("loading");
    this.defCtl?.abort();
    const ctl = (this.defCtl = new AbortController());
    try {   // its own request: the narration never waits for it
      const d = await api("/api/define", { json: { word: sh.word, sentence: sh.sentence, lang: "en" }, signal: ctl.signal });
      this.defs.set(key, d);
      if (this.sheet === sh) this.renderSheet("ok", d);
    } catch (e) { if (!ctl.signal.aborted && this.sheet === sh) this.renderSheet("error", e.message); }
  }
  renderSheet(state, d = {}) {
    let el = $("#sheet");
    if (!el) { el = document.createElement("div"); el.id = "sheet"; el.className = "sheet"; el.setAttribute("role", "dialog"); el.setAttribute("aria-label", "Definition"); this.el.reader.appendChild(el); el.onclick = (ev) => this.sheetClick(ev); }
    const sh = this.sheet, p = (c, t) => (t ? `<p class="${c}">${esc(t)}</p>` : "");
    const act = (k, t) => `<button data-act="${k}">${t}</button>`;
    let body;
    if (state === "ok") body = `${p("sp", [d.pronunciation, d.part_of_speech].filter(Boolean).join(" · "))}${p("sd", d.definition)}${d.contextual_meaning ? `<p class="sc">Here: ${esc(d.contextual_meaning)}</p>` : ""}${p("se", d.example)}`;
    else if (state === "loading") body = `<p class="sd">Looking it up…</p>`;
    else if (state === "long") body = `<p class="sd">Pick up to ${MAX_DEFINE_WORDS} words to look one up.</p>`;
    else body = `<p class="sd">${esc(d && typeof d === "string" ? d : "Couldn't look that up.")}</p>`;
    el.innerHTML = `<p class="sw">${esc(state === "ok" && d.word ? d.word : sh.word.trim())}</p>${body}
      <p class="sa">${state === "error" ? act("retry", "Try again") : ""}${sh.selected ? act("hl", "Highlight") : ""}</p>`;
  }
  async sheetClick(ev) {
    const b = ev.target.closest("button"), sh = this.sheet;
    if (!b || !sh) return;
    if (b.dataset.act === "retry") return this.lookup();
    if (b.dataset.act === "hl") {
      this.closeSheet();
      try { await this.addHighlight({ sentence: sh.i, text: sh.sentence.slice(sh.start, sh.end), start_off: sh.start, end_off: sh.end }); }
      catch (e) { this.flash(e.message); }
    }
  }
  closeSheet() {
    this.defCtl?.abort(); this.sheet = null;
    $("#sheet")?.remove();
    getSelection()?.removeAllRanges();
  }

  // ---------------------------------------------------------------- contents + highlights panel
  openPanel(tab = "contents") {
    const p = this.el.panel;
    this.tab = tab;
    const c = this.sents[this.i]?.c ?? 0;
    let body;
    if (tab === "contents") {
      body = `<ol class="toc">${this.chapters.map((ch, k) => {
        const len = Math.max(1, this.ends[k] - this.starts[k]);
        const pct = k < c ? 1 : k > c ? 0 : (this.i - this.starts[k]) / len;
        const done = pct >= 0.999 || (k < c);
        return `<li class="${k === c ? "cur" : ""}${ch.matter ? " matter" : ""}"><button data-ch="${k}">
          <span class="num">${String(k + 1).padStart(2, "0")}</span><span class="tt">${esc(ch.title)}</span>
          <span class="pc">${done ? "✓" : pct > 0 ? `${Math.floor(pct * 100)}%` : dur(this.secondsBetween(this.starts[k], this.ends[k]) / this.rate)}</span>
          <span class="bar"><i style="width:${(pct * 100).toFixed(1)}%"></i></span></button></li>`;
      }).join("")}</ol>`;
    } else {
      body = this.marks.length ? `<ul class="marks">${this.marks.map((m) => {
        const at = this.locate(m), k = this.sents[at]?.c ?? 0;
        return `<li data-id="${m.id}"><button class="go" data-s="${at}">
          <span class="mm">${esc(m.chapter || `Chapter ${String(k + 1).padStart(2, "0")}`)}</span>
          <span class="q">“${esc(m.text.length > 160 ? m.text.slice(0, 157) + "…" : m.text)}”</span></button>
          <span class="note">${m.note ? `<span class="nt">${esc(m.note)}</span>` : ""}</span>
          <span class="acts"><span class="mm">${ago(m.created)}</span><button class="lnk" data-note="${m.id}">${m.note ? "Edit note" : "Add note"}</button><button class="lnk" data-del-mark="${m.id}" aria-label="Delete highlight">Delete</button></span></li>`;
      }).join("")}</ul>` : `<p class="empty">No highlights yet. Tap the highlight button to keep the sentence you're hearing, or select some words.</p>`;
    }
    p.innerHTML = `<header><div class="tabs"><button data-tab="contents" class="${tab === "contents" ? "on" : ""}">Contents</button>
      <button data-tab="marks" class="${tab === "marks" ? "on" : ""}">Highlights${this.marks.length ? ` · ${this.marks.length}` : ""}</button></div>
      <button class="close" data-close aria-label="Close">×</button></header>
      <p class="sub">${esc(this.book.title)}${tab === "contents" ? ` · ${this.chapters.length} chapters · ${dur(this.secondsBetween(0, this.n) / this.rate)}` : ""}${this.polishNote()}</p>${body}`;
    p.hidden = false;
    this.el.reader.classList.add("panel-open");
    this.idle(false);
    if (tab === "contents") p.querySelector(".cur")?.scrollIntoView({ block: "center" });
  }
  polishNote() {
    const p = polishing.get(this.book.id) || (this.book.polish?.state === "pending" ? this.book.polish : null);
    if (p && !p.finished) return ` · ${polishText(p)}`;
    return Object.keys(this.book.polished || {}).length ? " · Text tidied by Gemini" : "";
  }
  closePanel() { this.el.panel.hidden = true; this.el.reader.classList.remove("panel-open"); }
  async panelClick(ev) {
    const t = ev.target;
    const b = t.closest("button");
    if (!b) return;
    if (b.dataset.close != null) return this.closePanel();
    if (b.dataset.tab) return this.openPanel(b.dataset.tab);
    if (b.dataset.ch) { this.closePanel(); return this.seek(this.starts[+b.dataset.ch]); }
    if (b.dataset.s) { this.closePanel(); this.seek(+b.dataset.s, false); return this.play(); }
    if (b.dataset.delMark) {
      await api(`/api/bookmarks/${b.dataset.delMark}`, { method: "DELETE" }).catch(() => {});
      this.marks = this.marks.filter((m) => String(m.id) !== b.dataset.delMark); this.markIcon(); return this.openPanel("marks");
    }
    if (b.dataset.note) {
      const m = this.marks.find((x) => String(x.id) === b.dataset.note), li = b.closest("li");
      li.querySelector(".note").innerHTML = `<input class="note-in" maxlength="1000" placeholder="Your note" value="${esc(m.note)}" aria-label="Note">`;
      const inp = li.querySelector(".note-in");
      inp.focus();
      const saveNote = async () => {
        if (inp.dataset.done) return; inp.dataset.done = 1;
        m.note = inp.value.trim();
        await api(`/api/bookmarks/${m.id}`, { method: "PATCH", json: { note: m.note } }).catch(() => {});
        this.openPanel("marks");
      };
      inp.onkeydown = (e) => { if (e.key === "Enter") saveNote(); if (e.key === "Escape") { e.stopPropagation(); inp.dataset.done = 1; this.openPanel("marks"); } };
      inp.onblur = saveNote;
    }
  }

  // ---------------------------------------------------------------- saving + syncing the place
  place() {   // chapter and how far into it, so the place survives a change of text
    const c = this.sents[this.i].c, len = Math.max(1, this.ends[c] - this.starts[c]);
    return { ch: c, frac: Math.min(1, (this.i - this.starts[c]) / len), v: this.version };
  }
  save(now = false) {
    if (!this.n) return;
    const pl = this.place();
    store.set(`pos:${this.book.id}`, { i: this.i, t: Date.now(), ch: pl.ch, f: pl.frac, v: pl.v });
    if (!this.dirty) return;   // nothing new here: never overwrite progress made on another device
    if (!now && Date.now() - this.lastSave < 15000) return;
    this.lastSave = Date.now(); this.dirty = false;
    const body = { sentence: this.i, total: this.n, chapter: this.chapters[this.sents[this.i].c]?.title || "",
      left: Math.round(this.secondsBetween(this.i, this.n)), session, ...pl };
    fetch(`/api/books/${this.book.id}/position`, { method: "PUT", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
      .then((r) => r.json()).then((j) => { if (j.updated) this.serverUpdated = j.updated; }).catch(() => {});
  }
  async sync() {   // back on this tab: if another device has listened further since, continue from there
    if (this.playing) return;
    try {
      const { position: p } = await api(`/api/books/${this.book.id}/position`);
      if (p && p.session !== session && p.updated > this.serverUpdated && p.sentence !== this.i && !this.playing) {
        this.serverUpdated = p.updated;
        this.run++; this.paused = null; this.waitCancel?.(); this.ms?.stop(); this.system?.stop();
        this.i = Math.min(p.sentence, this.n - 1); this.show(this.i); this.setPlaying(false);
        const pl = this.place();
        store.set(`pos:${this.book.id}`, { i: this.i, t: Date.now(), ch: pl.ch, f: pl.frac, v: pl.v });
        this.flash("Moved to where you stopped on your other device");
      }
    } catch { /* offline: keep this device's place */ }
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
    set("seekbackward", () => this.skip(-SKIP_SEC)); set("seekforward", () => this.skip(SKIP_SEC));
  }
  idle(on) { this.el.reader.classList.toggle("idle", on && this.playing && this.el.menu.hidden && this.el.panel.hidden); }
  wakeUi() { this.idle(false); clearTimeout(this.idleT); this.idleT = setTimeout(() => this.idle(true), 2800); }
  bind() {
    const e = this.el;
    const touch = mobile || matchMedia("(hover: none)").matches;
    e.play.onclick = () => this.toggle();
    e.rew.onclick = () => this.skip(-SKIP_SEC);
    e.ffw.onclick = () => this.skip(SKIP_SEC);
    e.speed.onclick = () => this.speed();
    e.mark.onclick = () => this.toggleMark();
    e.voice.onclick = (ev) => { ev.stopPropagation(); this.openMenu("voice"); };
    e.sleep.onclick = (ev) => { ev.stopPropagation(); this.openMenu("sleep"); };
    e.chap.onclick = () => this.openPanel("contents");
    e.toc.onclick = () => this.openPanel("contents");
    e.panel.onclick = (ev) => this.panelClick(ev);
    e.menu.onclick = (ev) => {
      const b = ev.target.closest("button");
      if (!b) return;
      if (b.dataset.v) this.chooseVoice(b.dataset.v);
      else if (b.dataset.size) this.textSize(b.dataset.size);
      else if (b.dataset.tr) this.setTransition(b.dataset.tr);
      else if (b.dataset.sleep) this.setSleep(b.dataset.sleep === "chapter" || b.dataset.sleep === "off" ? b.dataset.sleep : +b.dataset.sleep);
    };
    e.reader.addEventListener("click", (ev) => { if (touch && e.reader.classList.contains("idle") && !ev.target.closest("#stage")) this.wakeUi(); });
    e.seek.oninput = () => {   // preview where the slider is
      const i = +e.seek.value, s = this.sents[i];
      e.seek.style.setProperty("--p", `${(100 * i) / Math.max(1, this.n - 1)}%`);
      if (s) { e.chap.textContent = this.chapters[s.c]?.title || ""; e.left.textContent = `${Math.floor((100 * i) / Math.max(1, this.n - 1))}%`; }
    };
    e.seek.onchange = () => this.seek(+e.seek.value);
    e.now.addEventListener("click", (ev) => {   // tap a word: what does it mean here?
      if (ev.defined || this.selectionIn()) return;
      const w = this.wordAt(ev.clientX, ev.clientY);
      if (!w) return;
      ev.defined = true;   // the stage must not take this tap as play/pause
      this.openDefine({ ...w, selected: false });
    });
    e.reader.addEventListener("click", (ev) => {   // with the sheet open, a tap anywhere else only closes it
      if (this.sheet && !ev.target.closest("#sheet")) { this.closeSheet(); ev.stopPropagation(); ev.preventDefault(); }
    }, true);
    this.onSel = () => {   // words selected on screen: define them, or highlight them
      clearTimeout(this.selT);
      this.selT = setTimeout(() => { const w = this.pickedPassage(); if (w && !this.sheet) this.openDefine(w); }, 450);
    };
    document.addEventListener("selectionchange", this.onSel);
    e.stage.onclick = (ev) => { if (ev.defined) return; if (touch) { const hid = e.reader.classList.contains("idle"); this.idle(!hid); if (hid) this.wakeUi(); } else this.toggle(); };
    this.onKey = (ev) => {
      if (ev.target.closest && ev.target.closest("input,textarea")) return;
      if (ev.key === "Escape" && this.sheet) { this.closeSheet(); return; }
      if (!e.panel.hidden) { if (ev.key === "Escape") this.closePanel(); return; }
      if (ev.key === " " || ev.key === "k") { ev.preventDefault(); this.toggle(); }
      else if (ev.key === "ArrowRight") { ev.preventDefault(); ev.shiftKey ? this.chapter(1) : this.seek(this.i + 1); }
      else if (ev.key === "ArrowLeft") { ev.preventDefault(); ev.shiftKey ? this.chapter(-1) : this.seek(this.i - 1); }
      else if (ev.key === "j") this.skip(-SKIP_SEC);
      else if (ev.key === "l") this.skip(SKIP_SEC);
      else if (ev.key === "b") this.toggleMark();
      else if (ev.key === "c") this.openPanel("contents");
      else if (ev.key === "Escape") { if (!e.menu.hidden) e.menu.hidden = true; else location.hash = "#/"; }
      else return;
      this.wakeUi();
    };
    this.onMove = () => this.wakeUi();
    this.onHide = () => { if (document.visibilityState === "hidden") this.save(true); else { if (this.playing) this.wake(); this.sync(); } };
    this.onPolish = (ev) => {
      if (ev.detail.id !== this.book.id) return;
      if (ev.detail.finished && !ev.detail.off && !ev.detail.error) this.flash("Gemini has finished tidying this book. Reopen it to hear the tidied text.");
    };
    addEventListener("polish", this.onPolish);
    this.onDoc = (ev) => { if (!e.menu.hidden && !ev.target.closest("#menu,#voice,#sleep")) e.menu.hidden = true; };
    addEventListener("keydown", this.onKey);
    addEventListener("pointermove", this.onMove);
    addEventListener("click", this.onDoc);
    document.addEventListener("visibilitychange", this.onHide);
    this.wakeUi();
  }
  close() {
    this.save(true);
    this.run++; this.playing = false; this.waitCancel?.();
    clearInterval(this.ticker);
    this.ms?.destroy(); this.system?.stop();
    if (this.lock) this.lock.release();
    clearTimeout(this.idleT);
    this.defCtl?.abort(); clearTimeout(this.selT);
    document.removeEventListener("selectionchange", this.onSel);
    removeEventListener("keydown", this.onKey);
    removeEventListener("pointermove", this.onMove);
    removeEventListener("click", this.onDoc);
    removeEventListener("polish", this.onPolish);
    document.removeEventListener("visibilitychange", this.onHide);
    if ("mediaSession" in navigator) for (const a of ["play", "pause", "previoustrack", "nexttrack", "seekbackward", "seekforward"]) { try { navigator.mediaSession.setActionHandler(a, null); } catch { /* */ } }
  }
}

// ================================================================== installable app
// The service worker keeps a copy of the app on the phone so it opens at once; a newer version it
// finds is used the next time you come back to the library, never in the middle of listening.
if ("serviceWorker" in navigator) {
  navigator.serviceWorker.addEventListener("message", (e) => { if (e.data === "update") updateReady = true; });
  addEventListener("load", () => navigator.serviceWorker.register("/sw.js").catch(() => { /* works without it */ }));
}

route();
