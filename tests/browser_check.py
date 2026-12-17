"""Drive the real player in headless Chrome. Not part of the pytest run (needs Chrome + Playwright).

    python tests/browser_check.py          # starts its own server on a temp database

Checks: PDF, EPUB 3 and EPUB 2 upload in the browser; text follows the voice sentence by sentence
(device voice and natural voice, both with test doubles so no network or audio hardware is needed);
pause/resume, seek, speed, saved position; desktop and phone screenshots in tests/shots/.
"""

import io
import os
import socket
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
ROOT = HERE.parent
SHOTS = HERE / "shots"

CH1 = ("Chapter One", ["A brand is a person's gut feeling about a product, service, or organization.",
                       "It is not what you say it is.", "It is what they say it is.",
                       "Mr. Smith, the owner, agreed with every word of that idea and wrote it on the wall.",
                       "Differentiation is the most powerful strategy in branding; when everybody zigs, you should zag, "
                       "because a brand that looks like every other brand in its category gives customers no reason "
                       "to remember it, to talk about it, or to choose it over the cheaper option on the shelf next to it."])
CH2 = ("Chapter Two", ["Collaboration makes great brands.", "Nobody builds one alone.", "Test everything with real people."])


def xhtml(title, paras):
    body = "".join(f"<p>{p}</p>" for p in paras)
    return (f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
            f"<head><title>{title}</title><style>p{{margin:0}}</style></head><body><h1>{title}</h1>{body}"
            f'<p>Footnote here<sup><a epub:type="noteref" href="#n1">1</a></sup>.</p></body></html>')


def make_epub(version=3):
    buf = io.BytesIO()
    z = zipfile.ZipFile(buf, "w")
    z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
    z.writestr("META-INF/container.xml", '<?xml version="1.0"?><container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
               '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
               compress_type=zipfile.ZIP_DEFLATED)
    items = ('<item id="cover" href="text/cover.xhtml" media-type="application/xhtml+xml"/>'
             '<item id="c1" href="text/c1.xhtml" media-type="application/xhtml+xml"/>'
             '<item id="c2" href="text/c2.xhtml" media-type="application/xhtml+xml"/>')
    if version == 3:
        items += '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
        spine = "<spine>"
    else:
        items += '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
        spine = '<spine toc="ncx">'
    opf = (f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="{version}.0"><metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
           f"<dc:title>Zag Test EPUB{version}</dc:title><dc:creator>Test Author</dc:creator></metadata><manifest>{items}</manifest>"
           f'{spine}<itemref idref="cover"/><itemref idref="c1"/><itemref idref="c2"/></spine></package>')
    z.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
    z.writestr("OEBPS/text/cover.xhtml", xhtml("Contents", ["Chapter One", "Chapter Two"]), compress_type=zipfile.ZIP_DEFLATED)
    z.writestr("OEBPS/text/c1.xhtml", xhtml(*CH1), compress_type=zipfile.ZIP_DEFLATED)
    z.writestr("OEBPS/text/c2.xhtml", xhtml(*CH2), compress_type=zipfile.ZIP_STORED)
    if version == 3:
        z.writestr("OEBPS/nav.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops"><body>'
                   '<nav epub:type="toc"><ol><li><a href="text/cover.xhtml">Contents</a></li><li><a href="text/c1.xhtml">Chapter One</a></li>'
                   '<li><a href="text/c2.xhtml#top">Chapter Two</a></li></ol></nav></body></html>', compress_type=zipfile.ZIP_DEFLATED)
    else:
        nav = "".join(f'<navPoint id="n{i}"><navLabel><text>{t}</text></navLabel><content src="text/{f}.xhtml"/></navPoint>'
                      for i, (t, f) in enumerate([("Contents", "cover"), ("Chapter One", "c1"), ("Chapter Two", "c2")]))
        z.writestr("OEBPS/toc.ncx", f'<?xml version="1.0"?><ncx xmlns="http://www.daisy.org/z3986/2005/ncx/"><navMap>{nav}</navMap></ncx>',
                   compress_type=zipfile.ZIP_DEFLATED)
    z.close()
    return buf.getvalue()


# A stand-in for the browser's speech engine: "speaks" each utterance for 25 ms per word and
# records what the screen showed at the moment it started.
FAKE_SPEECH = """
(() => {
  window.__spoken = [];
  let speaking = false, cur = null, timer = null;
  const synth = {
    get speaking() { return speaking; }, get pending() { return false; }, onvoiceschanged: null,
    getVoices() { return [{ name: "Test Voice", lang: "en-US", localService: true }]; },
    speak(u) {
      cur = u; speaking = true;
      window.__spoken.push({ said: u.text, shown: document.querySelector('#now')?.textContent, rate: u.rate });
      setTimeout(() => u.onstart && u.onstart(), 0);
      timer = setTimeout(() => { speaking = false; cur = null; u.onend && u.onend(); }, 25 * u.text.split(' ').length / u.rate);
    },
    cancel() { if (cur) { clearTimeout(timer); const u = cur; cur = null; speaking = false; u.onerror && u.onerror({ error: 'interrupted' }); } },
    pause() {}, resume() {},
  };
  Object.defineProperty(window, 'speechSynthesis', { value: synth, configurable: true });
  window.SpeechSynthesisUtterance = function (t) { this.text = t; };
})();
"""

# A stand-in for the Kokoro worker: answers each sentence with a short silent WAV after a delay.
FAKE_WORKER = """
(() => {
  window.__made = [];
  const Real = window.Worker;
  function wav(ms) {
    const n = Math.round(24 * ms), b = new ArrayBuffer(44 + n * 2), v = new DataView(b), s = (o, t) => [...t].forEach((c, i) => v.setUint8(o + i, c.charCodeAt(0)));
    s(0, 'RIFF'); v.setUint32(4, 36 + n * 2, true); s(8, 'WAVE'); s(12, 'fmt '); v.setUint32(16, 16, true); v.setUint16(20, 1, true); v.setUint16(22, 1, true);
    v.setUint32(24, 24000, true); v.setUint32(28, 48000, true); v.setUint16(32, 2, true); v.setUint16(34, 16, true); s(36, 'data'); v.setUint32(40, n * 2, true);
    return new Blob([b], { type: 'audio/wav' });
  }
  window.Worker = function (url, opts) {
    if (!String(url).includes('tts-worker')) return new Real(url, opts);
    const w = { onmessage: null, onerror: null, q: [] };
    w.postMessage = (m) => {
      if (m.type === 'clear') { w.q = []; return; }
      if (m.type !== 'say') return;
      w.q.push(m);
      setTimeout(() => {
        if (!w.q.includes(m)) return;
        w.q = w.q.filter((x) => x !== m);
        window.__made.push(m.text);
        w.onmessage({ data: { type: 'audio', id: m.id, blob: wav(40 * m.text.split(' ').length) } });
      }, 30);
    };
    w.terminate = () => {};
    setTimeout(() => w.onmessage({ data: { type: 'ready' } }), 10);
    return w;
  };
  // record what the screen shows whenever a clip starts playing
  window.__played = [];
  const play = HTMLMediaElement.prototype.play;
  HTMLMediaElement.prototype.play = function () {
    if (!this.src.startsWith('data:')) window.__played.push(document.querySelector('#now')?.textContent);
    return play.call(this);
  };
})();
"""


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def main():
    SHOTS.mkdir(exist_ok=True)
    tmp = Path(tempfile.mkdtemp())
    (tmp / "zag3.epub").write_bytes(make_epub(3))
    (tmp / "zag2.epub").write_bytes(make_epub(2))
    port = free_port()
    env = {**os.environ, "BOOKMASTER_DATA": str(tmp / "data")}
    for k in ("APP_PASSWORD", "VERCEL", "DATABASE_URL"):
        env.pop(k, None)
    srv = subprocess.Popen([sys.executable, "-m", "uvicorn", "bookmaster.app:app", "--port", str(port), "--log-level", "warning"],
                           cwd=ROOT, env=env)
    base = f"http://127.0.0.1:{port}"
    ok = True

    def check(cond, msg):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + msg)
        ok = ok and bool(cond)

    try:
        for _ in range(50):
            try:
                socket.create_connection(("127.0.0.1", port), 0.2).close()
                break
            except OSError:
                time.sleep(0.2)
        with sync_playwright() as pw:
            br = pw.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--autoplay-policy=no-user-gesture-required"])
            ctx = br.new_context(viewport={"width": 1280, "height": 800})
            ctx.add_init_script(FAKE_SPEECH)
            ctx.add_init_script("localStorage.getItem('engine') || localStorage.setItem('engine', JSON.stringify('system'))")
            page = ctx.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(base + "/")
            page.wait_for_selector(".add")
            page.wait_for_timeout(700)
            page.screenshot(path=str(SHOTS / "library-empty.png"))

            # ---- EPUB 3
            page.set_input_files("#file", str(tmp / "zag3.epub"))
            page.wait_for_selector("#now", timeout=20000)
            page.wait_for_function("document.querySelector('#now').textContent.length > 0")
            check(page.text_content("#chap") == "Chapter One", f"EPUB3 opens at the first real chapter, not the contents ({page.text_content('#chap')!r})")
            check(page.text_content("#now") == "Chapter One", f"heading is its own line ({page.text_content('#now')!r})")
            check(page.text_content("#next").startswith("A brand is"), "next sentence shown faintly")
            page.wait_for_timeout(700)
            page.screenshot(path=str(SHOTS / "reader-desktop.png"))
            page.click("#play")
            page.wait_for_function("window.__spoken.length >= 9", timeout=15000)
            spoken = page.evaluate("window.__spoken")
            check(all(s["said"] == s["shown"] for s in spoken), "device voice: the screen shows exactly the sentence being spoken")
            said = [s["said"] for s in spoken]
            check("It is not what you say it is." in said and "It is what they say it is." in said, "short sentences kept separate")
            check(any(s.startswith("Mr. Smith, the owner") for s in said), "'Mr.' does not end a sentence")
            long_parts = [s for s in said if "zag" in s or "shelf" in s]
            check(len(long_parts) >= 2 and all(len(s) <= 200 for s in long_parts), f"a very long sentence is split for the screen ({[len(s) for s in long_parts]})")
            check(not any(s.endswith("here1.") or "1." == s for s in said) and any(s == "Footnote here." for s in said), "footnote marker not read")
            check(any(s == "Chapter Two" for s in said), "narration continues into the next chapter")
            page.wait_for_function("document.querySelector('#status').textContent === 'The end.'", timeout=15000)
            check(page.get_attribute("#play", "aria-label") == "Play", "stops at the end of the book")

            # ---- seek, speed, saved position
            page.keyboard.press("Home")
            page.evaluate("window.__spoken = []")
            page.click("#speed")
            check(page.text_content("#speed") == "1.25×", "speed button cycles to 1.25×")
            page.evaluate("document.querySelector('#seek').value = 3; document.querySelector('#seek').dispatchEvent(new Event('change'))")
            page.click("#play")
            page.wait_for_function("window.__spoken.length >= 2")
            sp = page.evaluate("window.__spoken")
            check(sp[0]["rate"] == 1.25, "speech uses the chosen speed")
            check(sp[0]["said"] == sp[0]["shown"], "after seeking, text and voice still match")
            page.click("#play")   # pause
            check(page.get_attribute("#play", "aria-label") == "Play", "pause works")
            where = page.text_content("#now")
            page.keyboard.press("ArrowRight")
            after = page.text_content("#now")
            check(after != where, "→ moves to the next sentence")
            page.wait_for_timeout(300)
            page.reload()
            page.wait_for_function("document.querySelector('#now') && document.querySelector('#now').textContent.length > 0")
            check(page.text_content("#now") == after, "reopening the book returns to the same sentence")

            # ---- EPUB 2 (NCX contents) and a PDF
            page.goto(base + "/#/")
            page.wait_for_selector(".books li")
            page.wait_for_timeout(700)
            page.screenshot(path=str(SHOTS / "library.png"))
            page.set_input_files("#file", str(tmp / "zag2.epub"))
            page.wait_for_function("location.hash.startsWith('#/read/') && document.querySelector('#chap')?.textContent === 'Chapter One'", timeout=20000)
            check(True, "EPUB2 (NCX) opens at Chapter One")
            page.goto(base + "/#/")
            page.wait_for_selector(".books li")
            page.set_input_files("#file", str(ROOT / "sample-book.pdf"))
            page.wait_for_function("location.hash.startsWith('#/read/') && document.querySelector('#now')?.textContent.length > 0", timeout=60000)
            check(len(page.text_content("#now")) > 0, f"PDF opens: {page.text_content('#chap')!r} / {page.text_content('#now')[:60]!r}")
            page.evaluate("window.__spoken = []")
            page.click("#play")
            page.wait_for_function("window.__spoken.length >= 12", timeout=20000)
            sp = page.evaluate("window.__spoken")
            check(all(s["said"] == s["shown"] for s in sp), "PDF: text and voice match")
            print("   PDF sample sentences:", [s["said"][:70] for s in sp[:6]])
            page.click("#play")
            page.wait_for_timeout(700)
            page.screenshot(path=str(SHOTS / "reader-pdf.png"))

            # ---- natural voice (Kokoro) with a stand-in worker
            ctx2 = br.new_context(viewport={"width": 1280, "height": 800})
            ctx2.add_init_script(FAKE_WORKER)
            ctx2.add_init_script("localStorage.setItem('engine', JSON.stringify('natural'))")
            p2 = ctx2.new_page()
            p2.on("pageerror", lambda e: errors.append(str(e)))
            p2.goto(base + "/")
            p2.wait_for_selector(".books li a")
            p2.click("text=Zag Test EPUB3")
            p2.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            check(p2.text_content("#voice") == "Heart", "natural voice selected (Heart)")
            p2.evaluate("player.seek(0, false)")   # the short sample book would otherwise end mid-test
            p2.click("#play")
            p2.wait_for_function("window.__played.length >= 6", timeout=20000)
            played = p2.evaluate("window.__played")
            made = p2.evaluate("window.__made")
            check(played == made[: len(played)], "natural voice: each clip starts with its own sentence on screen")
            check(len(made) > len(played), "next sentences are prepared ahead")
            p2.click("#play")
            check(p2.evaluate("document.querySelector('audio') === null"), "no stray audio elements in the page")
            t = p2.text_content("#now")
            p2.wait_for_timeout(400)
            check(p2.text_content("#now") == t, "pause holds the sentence")
            p2.click("#play")
            p2.wait_for_function(f"document.querySelector('#now').textContent !== {t!r}", timeout=5000)
            check(True, "resume continues")
            p2.click("#voice")
            p2.wait_for_selector("#menu:not([hidden])")
            p2.wait_for_timeout(700)
            p2.screenshot(path=str(SHOTS / "voice-menu.png"))
            p2.click("[data-v=am_michael]")
            check(p2.text_content("#voice") == "Michael", "voice switch")

            # ---- natural voice that cannot load falls back to the device voice
            ctx3 = br.new_context(viewport={"width": 1280, "height": 800})
            ctx3.add_init_script(FAKE_SPEECH)
            ctx3.add_init_script("localStorage.setItem('engine', JSON.stringify('natural'))")
            p3 = ctx3.new_page()
            p3.goto(base + "/")
            p3.wait_for_selector(".books li a")
            p3.click("text=Zag Test EPUB3")
            p3.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            p3.click("#play")
            p3.wait_for_function("window.__spoken.length >= 2", timeout=60000)
            check(p3.text_content("#voice") == "Device" and "couldn't load" in p3.text_content("#status"),
                  f"natural voice unavailable -> device voice reads ({p3.text_content('#status')!r})")

            # ---- phone
            ph = br.new_context(viewport={"width": 390, "height": 844}, is_mobile=True, has_touch=True,
                                user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148")
            ph.add_init_script(FAKE_SPEECH)
            pp = ph.new_page()
            pp.goto(base + "/")
            pp.wait_for_selector(".books li")
            pp.wait_for_timeout(700)
            pp.screenshot(path=str(SHOTS / "library-phone.png"))
            pp.click("text=Zag Test EPUB3")
            pp.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            check(pp.text_content("#voice") == "Device", "phones start with the device voice")
            pp.keyboard.press("ArrowRight")
            pp.keyboard.press("ArrowRight")
            pp.keyboard.press("ArrowRight")
            pp.keyboard.press("ArrowRight")
            pp.wait_for_timeout(700)
            pp.screenshot(path=str(SHOTS / "reader-phone.png"))
            box = pp.evaluate("[document.querySelector('#now').scrollWidth, innerWidth]")
            check(box[0] <= box[1], "text fits the phone width")

            check(not errors, f"no page errors {errors}")
            br.close()
    finally:
        srv.terminate()
    print("ALL PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
