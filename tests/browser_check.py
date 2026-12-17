"""Drive the real player in headless Chrome. Not part of the pytest run (needs Chrome + Playwright).

    python tests/browser_check.py          # starts its own server on a temp database

Checks: PDF, EPUB 3 and EPUB 2 upload in the browser; text follows the voice sentence by sentence
(device voice and Microsoft voice, both with test doubles so no network or audio hardware is needed);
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
                       "to remember it, to talk about it, or to choose it over the cheaper option on the shelf next to it.",
                       "Good brands make a promise. Great brands keep it, every single time. That is the whole job."])
CH2 = ("Chapter Two", ["Collaboration makes great brands. Nobody builds one alone. Test everything with real people.",
                       "Designers, writers and strategists each see a different part of the problem. Put them in one room early."])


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

# A stand-in for the Microsoft voice: /api/tts answers with a short silent WAV (40 ms per word).
def silent_wav(words):
    import struct
    n = 24 * 40 * words
    return (b"RIFF" + struct.pack("<I", 36 + n * 2) + b"WAVEfmt " + struct.pack("<IHHIIHH", 16, 1, 1, 24000, 48000, 2, 16)
            + b"data" + struct.pack("<I", n * 2) + b"\0" * (n * 2))


def fake_voice(route, made, fail=False):
    """A paragraph comes back as one clip, 40 ms per word, with each sentence's start time."""
    import json as _json
    body = _json.loads(route.request.post_data)
    if fail:
        return route.fulfill(status=502, content_type="application/json", body='{"detail": "not answering"}')
    made.append(body)
    time.sleep(0.03)
    counts = [len(t.split()) for t in body["sentences"]]
    starts = [round(0.04 * sum(counts[:k]), 3) for k in range(len(counts))]
    route.fulfill(status=200, content_type="audio/wav", body=silent_wav(sum(counts)),
                  headers={"X-Starts": ",".join(map(str, starts)), "Access-Control-Expose-Headers": "X-Starts"})


# record, whenever the screen changes during playback, how far the clip is from that sentence's start
WATCH_SYNC = """
window.__sync = [];
(function hook() {
  if (typeof player === 'undefined' || !player || !player.show) return setTimeout(hook, 50);
  const show = player.show.bind(player);
  player.show = (i, a) => {
    const ms = player.ms, g = player.gOf[i];
    if (player.playing && ms && ms.group === g && !ms.audio.paused) {
      const c = ms.cache.get(g);
      window.__sync.push([i, +(ms.audio.currentTime - c.starts[i - player.groups[g].a]).toFixed(3)]);
    }
    show(i, a);
  };
})();
"""


# record what the screen shows whenever a clip starts playing
RECORD_PLAY = """
window.__played = [];
const _play = HTMLMediaElement.prototype.play;
HTMLMediaElement.prototype.play = function () {
  if (!this.src.startsWith('data:')) window.__played.push(document.querySelector('#now')?.textContent);
  return _play.call(this);
};
"""



WATCH_FLOW = """
window.__shows = []; window.__adv = [];
(function hook() {
  if (typeof player === 'undefined' || !player || !player.show) return setTimeout(hook, 50);
  const show = player.show.bind(player);
  player.show = (i, a) => { window.__shows.push([i, performance.now()]); show(i, a); };
  let last = player.i;
  setInterval(() => { if (player && player.i !== last) { last = player.i; window.__adv.push([player.i, performance.now()]); } }, 15);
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
    srv = subprocess.Popen([sys.executable, str(HERE / "serve_fake_gemini.py"), str(port)], cwd=ROOT, env={**env, "PYTHONPATH": str(ROOT)})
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
            page.wait_for_function("document.querySelector('#status').textContent === 'The end.'", timeout=30000)
            said = [s["said"] for s in page.evaluate("window.__spoken")]
            check(not any(s.endswith("here1.") or "1." == s for s in said) and any(s == "Footnote here." for s in said), "footnote marker not read")
            check(any(s == "Chapter Two" for s in said), "narration continues into the next chapter")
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
            pdf_id = page.evaluate("player.book.id")
            pdf_chap = page.text_content("#chap")

            # ---- Microsoft voice, with a stand-in for the voice service
            made = []
            ctx2 = br.new_context(viewport={"width": 1280, "height": 800})
            ctx2.add_init_script(RECORD_PLAY)
            ctx2.route("**/api/tts", lambda route: fake_voice(route, made))
            p2 = ctx2.new_page()
            p2.on("pageerror", lambda e: errors.append(str(e)))
            p2.goto(base + "/")
            p2.wait_for_selector(".books li a")
            p2.click("text=Zag Test EPUB3")
            p2.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            check(p2.text_content("#voice") == "Andrew" and p2.get_attribute("#voice", "title") == "Storyteller voice",
                  "a storyteller voice is the default everywhere (Andrew)")
            p2.evaluate(WATCH_SYNC)
            p2.evaluate("player.seek(0, false)")   # the short sample book would otherwise end mid-test
            p2.click("#play")
            p2.wait_for_function("window.__sync.length >= 4", timeout=30000)
            sync = p2.evaluate("window.__sync")
            groups = [m["sentences"] for m in made]
            check(any(len(g) > 1 for g in groups), f"whole paragraphs are narrated in one go ({[len(g) for g in groups]})")
            check(all(abs(d) <= 0.12 for _, d in sync), f"text changes when each sentence starts inside the clip (offsets {[d for _, d in sync]})")
            played = p2.evaluate("window.__played")
            check(len(groups) > len(played), "next paragraphs are fetched ahead")
            check(all(m["voice"] == "en-US-AndrewMultilingualNeural" for m in made), "requests use the chosen voice")
            p2.click("#play")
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
            n_before = len(made)
            p2.click("[data-v=en-GB-RyanNeural]")
            check(p2.text_content("#voice") == "Ryan", "voice switch")
            p2.wait_for_function(f"window.__played.length >= {len(played) + 1}", timeout=10000)
            check(all(m["voice"] == "en-GB-RyanNeural" for m in made[n_before:]), "new voice used straight away")
            p2.click("#play")

            # ---- Microsoft voice down: the device voice takes over
            ctx3 = br.new_context(viewport={"width": 1280, "height": 800})
            ctx3.add_init_script(FAKE_SPEECH)
            ctx3.route("**/api/tts", lambda route: fake_voice(route, [], fail=True))
            p3 = ctx3.new_page()
            p3.goto(base + "/")
            p3.wait_for_selector(".books li a")
            p3.click("text=Zag Test EPUB3")
            p3.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            p3.click("#play")
            p3.wait_for_function("window.__spoken.length >= 2", timeout=20000)
            check(p3.text_content("#voice") == "Device" and "isn't answering" in p3.text_content("#status"),
                  f"Microsoft voice down -> device voice reads ({p3.text_content('#status')!r})")

            # ---- new features: contents, skip, sleep timer, bookmarks, time left, text size, sync, library
            ctx4 = br.new_context(viewport={"width": 1280, "height": 800})
            ctx4.add_init_script(RECORD_PLAY)
            ctx4.route("**/api/tts", lambda route: fake_voice(route, []))
            p4 = ctx4.new_page()
            p4.on("pageerror", lambda e: errors.append(str(e)))
            p4.goto(base + "/")
            p4.wait_for_selector(".books li a")
            p4.click("text=Zag Test EPUB3")
            p4.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            p4.evaluate("player.seek(player.starts[1] + 1, false)")
            # contents
            p4.click("#toc")
            p4.wait_for_selector("#panel:not([hidden]) .toc")
            titles = p4.eval_on_selector_all(".toc .tt", "els => els.map(e => e.textContent)")
            check(titles == ["Contents", "Chapter One", "Chapter Two"], f"contents lists the chapters ({titles})")
            check(p4.text_content(".toc li.cur .tt") == "Chapter One", "current chapter is highlighted")
            p4.wait_for_timeout(500)
            p4.screenshot(path=str(SHOTS / "contents.png"))
            p4.click(".toc li:nth-child(3) button")
            check(p4.is_hidden("#panel") and p4.text_content("#chap") == "Chapter Two" and p4.text_content("#now") == "Chapter Two",
                  "choosing a chapter jumps there and closes the list")
            p4.click("#toc")
            check(p4.text_content(".toc li:nth-child(2) .pc") == "✓", "finished chapters get a check mark")
            p4.click("[data-close]")
            # time left
            check("left in chapter" in p4.text_content("#chleft") and " left · done " in p4.text_content("#left"),
                  f"time left shown ({p4.text_content('#chleft')!r} / {p4.text_content('#left')!r})")
            # skip 15 s along the timeline
            p4.evaluate("player.seek(12, false)")
            p4.click("#rew")
            back_i = p4.evaluate("player.i")
            p4.click("#ffw")
            fwd_i = p4.evaluate("player.i")
            check(back_i < 12 and fwd_i > back_i, f"−15 s goes back, +15 s goes forward (12 → {back_i} → {fwd_i})")
            # bookmarks
            p4.evaluate("player.seek(player.sents.findIndex(s => s.t.startsWith('Mr. Smith')), false)")
            p4.click("#mark")
            p4.wait_for_function("document.querySelector('#mark').getAttribute('aria-pressed') === 'true'")
            check("Highlighted" in p4.text_content("#status"), "highlight saved")
            p4.click("#toc")
            p4.click("[data-tab=marks]")
            check(p4.text_content(".marks .q").startswith("“Mr. Smith"), "highlight listed with its sentence")
            p4.click("[data-note]")
            p4.fill(".note-in", "Read this again")
            p4.keyboard.press("Enter")
            p4.wait_for_selector(".marks .nt")
            check(p4.text_content(".marks .nt") == "Read this again", "note added to the highlight")
            p4.wait_for_timeout(600)
            p4.screenshot(path=str(SHOTS / "bookmarks.png"))
            p4.click("[data-close]")
            p4.evaluate("player.seek(0, false)")
            p4.reload()
            p4.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            p4.evaluate("player.seek(player.sents.findIndex(s => s.t.startsWith('Mr. Smith')), false)")
            check(p4.get_attribute("#mark", "aria-pressed") == "true", "highlight kept after reload")
            p4.click("#toc"); p4.click("[data-tab=marks]"); p4.click(".marks .go")
            check(p4.text_content("#now").startswith("Mr. Smith") and p4.is_hidden("#panel"), "tapping a highlight jumps to it")
            # sleep timer: end of chapter
            p4.evaluate("player.seek(player.starts[1] + 1, false)")
            p4.click("#sleep")
            p4.click("[data-sleep=chapter]")
            check(p4.text_content("#sleep") == "End of ch.", "sleep timer set to end of chapter")
            p4.click("#play")
            p4.wait_for_function("document.querySelector('#status').textContent.startsWith('Sleep timer')", timeout=20000)
            check(not p4.evaluate("player.playing") and p4.evaluate("player.sents[player.i].c") == 2 and p4.text_content("#sleep") == "Sleep",
                  "playback stops when the chapter ends")
            # sleep timer: minutes
            p4.evaluate("player.seek(1, false)")
            p4.click("#sleep"); p4.click("[data-sleep='5']")
            check(":" in p4.text_content("#sleep"), f"countdown shown ({p4.text_content('#sleep')})")
            p4.evaluate("player.sleep.until = Date.now() + 600")
            p4.click("#play")
            p4.wait_for_function("document.querySelector('#status').textContent.startsWith('Sleep timer')", timeout=10000)
            check(not p4.evaluate("player.playing"), "timer pauses after the chosen time")
            # interruption (a call): the system pauses the audio, the player follows, play resumes
            p4.evaluate("player.seek(1, false)")
            p4.click("#play")
            p4.wait_for_function("player.ms && player.ms.group >= 0 && !player.ms.audio.paused && !player.ms.audio.src.startsWith('data:')", timeout=10000)
            p4.evaluate("player.ms.audio.pause()")
            check(p4.get_attribute("#play", "aria-label") == "Play", "an outside pause (phone call) is reflected")
            p4.click("#play")
            p4.wait_for_function("player.playing", timeout=5000)
            p4.click("#play")
            # text size
            before = p4.evaluate("parseFloat(getComputedStyle(document.querySelector('#now')).fontSize)")
            p4.click("#voice"); p4.click("[data-size=l]")
            after = p4.evaluate("parseFloat(getComputedStyle(document.querySelector('#now')).fontSize)")
            check(after > before * 1.15, f"text size Large ({before:.0f}px → {after:.0f}px)")
            p4.click("[data-size=m]"); p4.keyboard.press("Escape") if not p4.is_hidden("#menu") else None
            # speed remembered per book
            p4.evaluate("player.rate = 1.25; player.speed()")   # -> 1.5
            # another device moves ahead: coming back to this tab picks it up
            p4.evaluate("player.seek(2, false)")
            p4.wait_for_timeout(300)
            p4.evaluate(f"fetch('/api/books/' + player.book.id + '/position', {{method: 'PUT', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{sentence: 9, total: player.n, chapter: 'Chapter One', session: 'other-device'}})}})")
            p4.wait_for_timeout(1200)
            p4.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
            p4.wait_for_function("player.i === 9", timeout=5000)
            check("other device" in p4.text_content("#status"), "progress from another device is picked up")
            p4.goto(base + "/#/")
            p4.wait_for_selector("#cont .cont")
            check(p4.text_content("#cont .t") == "Zag Test EPUB3" and "Resume" in p4.text_content("#cont"), "Continue listening shows the last book")
            check(p4.locator(".books .bar").count() >= 1, "library shows progress lines")
            p4.wait_for_timeout(500)
            p4.screenshot(path=str(SHOTS / "library-continue.png"))
            # edit title
            p4.hover(".books li:first-child")
            p4.click(".books li:first-child [data-edit]")
            p4.fill(".edit input[name=title]", "Renamed Book")
            p4.click("[data-save]")
            p4.wait_for_selector("text=Renamed Book")
            p4.reload()
            p4.wait_for_selector(".books li")
            check(p4.locator("text=Renamed Book").count() >= 1, "title edit saved")
            # search appears with six or more books
            for k in range(4):
                p4.evaluate(f"""(async () => {{
                  const s = await (await fetch('/api/ingest/start', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{digest: '{k}'.repeat(64), filename: 'Extra {k}.txt', kind: 'text', n_pages: 1, title: 'Extra Book {k}'}})}})).json();
                  await fetch('/api/ingest/' + s.id + '/pages', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: JSON.stringify({{first: 0, pages: [{{label: '1', text: 'Words here. '.repeat(80)}}]}})}});
                  await fetch('/api/ingest/' + s.id + '/finish', {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: '{{}}'}});
                }})()""")
            p4.reload()
            p4.wait_for_selector("#search:not([hidden])")
            p4.fill("#search", "extra book 2")
            check(p4.locator(".books li").count() == 1, "search filters the library")
            # speed per book: this book 1.5×, another 0.75×
            p4.fill("#search", "")
            p4.click("text=Renamed Book")
            p4.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            check(p4.text_content("#speed") == "1.5×", "speed remembered for this book")

            # ---- speed: the saved library shows at once; installable app; opens without the network
            ic = br.new_context(viewport={"width": 1280, "height": 800})
            ic.add_init_script(FAKE_SPEECH)
            ip = ic.new_page()
            ip.on("pageerror", lambda e: errors.append(str(e)))
            ip.goto(base + "/")
            ip.wait_for_selector(".books li")
            n_books = ip.locator(".books li").count()
            ip.evaluate("navigator.serviceWorker.ready.then(() => true)")
            ip.wait_for_function("navigator.serviceWorker.controller || navigator.serviceWorker.ready.then(() => false)", timeout=10000)
            ip.reload()
            ip.wait_for_function("!!navigator.serviceWorker.controller", timeout=10000)
            check(ip.evaluate("!!navigator.serviceWorker.controller"), "service worker is controlling the page")
            held = []
            ic.route("**/api/books", lambda route: held.append(route))   # the live list is slow to come back
            ip.reload()
            ip.wait_for_selector(".books li", timeout=1500)
            check(ip.locator(".books li").count() == n_books, "library appears from the saved list before the server answers")
            check(len(held) == 1, "and the live list is still fetched meanwhile")
            held[0].continue_()
            ic.unroute("**/api/books")
            ip.wait_for_function("document.querySelector('#msg').textContent === ''")
            check(ip.locator(".books li").count() == n_books, "the live list replaces it without flicker or loss")
            ic.set_offline(True)
            ip.reload()
            ip.wait_for_selector(".books li", timeout=5000)
            check("last list" in ip.text_content("#msg") and ip.locator(".books li").count() == n_books,
                  "offline: the app still opens and shows the last list")
            ic.set_offline(False)
            # a newer version found in the background is used when you come back to the library, not mid-listening
            ip.reload()
            ip.wait_for_selector(".books li")
            first_id = ip.evaluate("libraryBooks[0].id")
            ip.evaluate("window.__same = 1; navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {data: 'update'}))")
            ip.evaluate(f"location.hash = '#/read/{first_id}'")
            ip.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            check(ip.evaluate("window.__same") == 1, "no reload while a book is open")
            ip.evaluate("location.hash = '#/'")
            ip.wait_for_function("window.__same === undefined && document.querySelector('.books li')", timeout=10000)
            check(True, "back in the library the newer version loads")
            mf = ip.evaluate("fetch(document.querySelector('link[rel=manifest]').href, {credentials: 'include'}).then(r => r.json())")
            check(mf["display"] == "standalone" and len(mf["icons"]) == 3, "manifest is linked and valid")
            ic.close()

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
            check(pp.text_content("#voice") == "Andrew", "phones also start with the storyteller voice")
            pp.keyboard.press("ArrowRight")
            pp.keyboard.press("ArrowRight")
            pp.keyboard.press("ArrowRight")
            pp.keyboard.press("ArrowRight")
            pp.wait_for_timeout(700)
            pp.screenshot(path=str(SHOTS / "reader-phone.png"))
            box = pp.evaluate("[document.querySelector('#now').scrollWidth, innerWidth]")
            check(box[0] <= box[1], "text fits the phone width")

            # ---- Gemini tidy-up of the PDF (stand-in Gemini on the test server)
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errors.append(str(e)))
            pg.goto(base + "/#/")
            pg.wait_for_selector(".books li")
            pg.wait_for_function(f"fetch('/api/books/{pdf_id}').then(r => r.json()).then(b => b.polish.state === 'done')", timeout=90000, polling=1000)
            check(True, "the PDF is tidied in the background from the library")
            pg.goto(base + f"/#/read/{pdf_id}")
            pg.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            n_tidied = pg.evaluate("player.sents.filter(s => s.t === 'Tidied').length")
            check(n_tidied >= 1 and pg.text_content("#chap") == pdf_chap,
                  f"reopened book uses the tidied text and keeps the chapter ({n_tidied} tidied headings, {pg.text_content('#chap')!r})")
            pg.click("#toc")
            check("Text tidied by Gemini" in pg.text_content("#panel .sub"), "contents says the text was tidied")
            pg.close()


            # ---- chapter pause, tap-to-define, highlights
            fake_gemini = {"fail": False, "calls": []}

            def gemini_route(route):
                import json as _j
                fake_gemini["calls"].append(_j.loads(route.request.post_data))
                if fake_gemini["fail"]:
                    return route.fulfill(status=502, content_type="application/json", body='{"detail": "Gemini could not be reached"}')
                w = fake_gemini["calls"][-1]["word"]
                route.fulfill(status=200, content_type="application/json", body=_j.dumps(
                    {"word": w, "pronunciation": "/tɛst/", "part_of_speech": "noun", "definition": f"meaning of {w}",
                     "contextual_meaning": "as used here", "example": "An example.", "cached": False}))

            def new_player(engine):
                c = br.new_context(viewport={"width": 1280, "height": 800})
                c.add_init_script(WATCH_FLOW + RECORD_PLAY + FAKE_SPEECH)
                c.add_init_script(f"localStorage.setItem('engine', JSON.stringify('{engine}'))")
                c.route("**/api/tts", lambda route: fake_voice(route, []))
                c.route("**/api/define", gemini_route)
                pg_ = c.new_page()
                pg_.on("pageerror", lambda e: errors.append(str(e)))
                pg_.goto(base + "/")
                pg_.wait_for_selector(".books li a")
                pg_.click("text=Zag Test EPUB3")
                pg_.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
                pg_.evaluate("setTimeout(() => {}, 0)")
                return c, pg_

            def gap(pg_, target):   # ms between the chapter's last sentence ending and the next one showing
                return pg_.evaluate("t => { const a = window.__adv.find(x => x[0] === t), s = window.__shows.filter(x => x[0] === t).pop();"
                                    " return a && s ? s[1] - a[1] : null; }", target)

            def spoken_count(pg_, text):
                return pg_.evaluate("t => (window.__spoken || []).filter(x => x.said === t).length + (window.__played || []).filter(x => x === t).length", text)

            for engine in ("microsoft", "system"):
                tag = "neural voice" if engine == "microsoft" else "device voice"
                cx, pt = new_player(engine)
                t2 = pt.evaluate("player.starts[2]")
                first2 = pt.evaluate("player.sents[player.starts[2]].t")
                n_all = pt.evaluate("player.n")
                check(pt.evaluate("player.transition") == "now", f"chapters continue immediately by default ({tag})")
                for mode, want in (("now", 0), ("2", 2000), ("3", 3000)):
                    pt.evaluate("([m, t]) => { player.setTransition(m); window.__adv.length = 0; window.__shows.length = 0; player.seek(t - 1, false); }", [mode, t2])
                    pt.click("#play")
                    pt.wait_for_function("t => window.__shows.some(x => x[0] === t)", arg=t2, timeout=20000)
                    g = gap(pt, t2)
                    check((g is None or g < 400) if want == 0 else (g is not None and want - 150 <= g <= want + 700),   # 'now': too quick for the 15 ms poll to even see
                          f"mode {mode}: {g and round(g)} ms between chapters ({tag})")
                    pt.click("#play")
                # the whole last sentence is heard, the next chapter's first sentence once
                pt.evaluate("player.setTransition('2'); window.__spoken = []; window.__played = []; player.seek(player.starts[2] - 1, false)")
                last1 = pt.evaluate("player.sents[player.starts[2] - 1].t")
                pt.click("#play")
                pt.wait_for_function("t => window.__shows.some(x => x[0] === t + 1)", arg=t2, timeout=20000)
                pt.wait_for_timeout(1500)
                check(spoken_count(pt, last1) + spoken_count(pt, first2) >= 1 and spoken_count(pt, first2) <= 1, f"each sentence read once around the chapter break ({tag})")
                pt.click("#play")
                # stop after every chapter
                pt.evaluate("player.setTransition('stop'); window.__spoken = []; window.__played = []; window.__adv.length = 0; player.seek(player.starts[2] - 1, false)")
                pt.click("#play")
                pt.wait_for_function("t => window.__adv.some(x => x[0] === t)", arg=t2, timeout=20000)
                pt.wait_for_timeout(1500)
                check(not pt.evaluate("player.playing") and pt.evaluate("player.i") == t2 and pt.text_content("#now") == first2,
                      f"stop mode waits at the start of the next chapter ({tag})")
                check(spoken_count(pt, first2) == 0, f"stop mode did not read the next chapter yet ({tag})")
                pt.click("#play")
                pt.wait_for_timeout(1200)
                check(spoken_count(pt, first2) == 1, f"play continues with the next chapter's first sentence once ({tag})")
                pt.click("#play")
                # a pending pause: pausing, skipping and leaving cancel it
                pt.evaluate("player.setTransition('5'); window.__shows.length = 0; window.__adv.length = 0; player.seek(player.starts[2] - 1, false)")
                pt.click("#play")
                pt.wait_for_function("t => window.__adv.some(x => x[0] === t)", arg=t2, timeout=20000)
                pt.click("#play")   # pause during the pending pause
                pt.wait_for_timeout(5800)
                check(not pt.evaluate("player.playing") and not pt.evaluate("t => window.__shows.some(x => x[0] === t)", t2),
                      f"pausing during the pause cancels it ({tag})")
                pt.evaluate("player.setTransition('5'); window.__shows.length = 0; window.__adv.length = 0; player.seek(player.starts[2] - 1, false)")
                pt.click("#play")
                pt.wait_for_function("t => window.__adv.some(x => x[0] === t)", arg=t2, timeout=20000)
                pt.evaluate("t => player.seek(t + 2)", t2)
                pt.wait_for_timeout(5800)
                shown_after = pt.evaluate("t => window.__shows.map(x => x[0]).filter(i => i >= t).slice(0, 6)", t2)
                check(t2 not in shown_after and shown_after[:1] == [t2 + 2], f"skipping during the pause overrides it ({tag}: {shown_after})")
                pt.click("#play")
                # the last chapter of the book
                pt.evaluate("player.setTransition('5'); player.seek(player.n - 1, false)")
                pt.click("#play")
                pt.wait_for_function("document.querySelector('#status').textContent === 'The end.'", timeout=20000)
                check(not pt.evaluate("player.playing"), f"the last chapter just ends, no pause ({tag})")
                # leaving the player cancels a pending pause
                pt.evaluate("player.setTransition('5'); window.__adv.length = 0; player.seek(player.starts[2] - 1, false)")
                pt.click("#play")
                pt.wait_for_function("t => window.__adv.some(x => x[0] === t)", arg=t2, timeout=20000)
                before = pt.evaluate("(window.__spoken || []).length + (window.__played || []).length")
                pt.evaluate("location.hash = '#/'")
                pt.wait_for_timeout(5800)
                after = pt.evaluate("(window.__spoken || []).length + (window.__played || []).length")
                check(before == after, f"leaving the player cancels the pending pause ({tag})")
                if engine == "microsoft":
                    pt.evaluate("player = null")
                    pt.goto(base + "/")
                    pt.wait_for_selector(".books li a")
                    # the choice is shared: a second device (empty storage) picks it up
                    cx2, p2 = new_player("microsoft")
                    p2.wait_for_function("player.transition === '5'", timeout=8000)
                    check(p2.evaluate("JSON.parse(localStorage.getItem('transition'))") == "5", "the chapter pause follows you to another device")
                    with p2.expect_response("**/api/prefs") as _r:
                        p2.evaluate("player.setTransition('now')")
                    cx2.close()
                cx.close()

            # tap a word: its meaning, while the book keeps playing
            cx, pt = new_player("microsoft")
            pt.evaluate("player.seek(player.sents.findIndex(s => s.t.startsWith('Mr. Smith')), false)")
            WORD_XY = """w => { const tn = document.querySelector('#now').firstChild, i = tn.data.indexOf(w);
              const r = document.createRange(); r.setStart(tn, i); r.setEnd(tn, i + w.length); const b = r.getBoundingClientRect();
              return [b.left + b.width / 2, b.top + b.height / 2]; }"""
            x, y = pt.evaluate(WORD_XY, "Smith")
            pt.click("#play")
            pt.wait_for_function("player.playing && player.ms && !player.ms.audio.paused", timeout=10000)
            pt.mouse.click(x, y)
            pt.wait_for_selector("#sheet .sd")
            pt.wait_for_function("document.querySelector('#sheet .sd').textContent.startsWith('meaning of')")
            req = fake_gemini["calls"][-1]
            check(req["word"] == "Smith" and req["sentence"].startswith("Mr. Smith"), f"tapping a word sends the word and its sentence only ({req['word']!r})")
            check(pt.evaluate("player.playing") and pt.text_content("#sheet .sw") == "Smith" and "/tɛst/" in pt.text_content("#sheet .sp"),
                  "definition shown with pronunciation while playback carries on")
            pt.screenshot(path=str(SHOTS / "define.png"))
            n_calls = len(fake_gemini["calls"])
            pt.keyboard.press("Escape")
            check(pt.is_hidden("#sheet") if pt.query_selector("#sheet") else True, "Escape closes the definition")
            check(pt.evaluate("player.playing"), "closing the definition leaves playback running")
            pt.click("#play")
            i_before = pt.evaluate("player.i")
            x, y = pt.evaluate(WORD_XY, "Smith") if pt.evaluate("player.sents[player.i].t.includes('Smith')") else (None, None)
            if x is not None:
                pt.mouse.click(x, y); pt.wait_for_selector("#sheet .sd")
                check(len(fake_gemini["calls"]) == n_calls, "the same word in the same sentence is answered from the cache")
                pt.mouse.click(30, 400)   # outside the sheet
                check(pt.query_selector("#sheet") is None and not pt.evaluate("player.playing") and pt.evaluate("player.i") == i_before,
                      "tapping outside closes it and nothing else happens (position kept, no play/pause toggle)")
            # a failure, then retry
            pt.evaluate("player.seek(player.sents.findIndex(s => s.t.startsWith('A brand is')), false)")
            x, y = pt.evaluate(WORD_XY, "gut")
            fake_gemini["fail"] = True
            pt.mouse.click(x, y)
            pt.wait_for_selector("#sheet button[data-act=retry]")
            check("could not be reached" in pt.text_content("#sheet .sd"), "a Gemini failure is shown with a Try again button")
            fake_gemini["fail"] = False
            pt.click("#sheet button[data-act=retry]")
            pt.wait_for_function("document.querySelector('#sheet .sd')?.textContent === 'meaning of gut'")
            check(True, "Try again fetches the definition")
            pt.keyboard.press("Escape")
            # a phrase: select words, define them, highlight them
            pt.evaluate("""() => { const tn = document.querySelector('#now').firstChild, a = tn.data.indexOf('gut feeling');
              getSelection().setBaseAndExtent(tn, a, tn, a + 'gut feeling'.length); }""")
            pt.wait_for_selector("#sheet .sd")
            check(fake_gemini["calls"][-1]["word"] == "gut feeling" and pt.query_selector("#sheet button[data-act=hl]") is not None,
                  "selecting a phrase defines it and offers Highlight")
            pt.click("#sheet button[data-act=hl]")
            pt.wait_for_function("player.marks.some(m => m.text === 'gut feeling')")
            m = pt.evaluate("player.marks.find(m => m.text === 'gut feeling')")
            check(m["start_off"] == pt.evaluate("player.sents[player.i].t.indexOf('gut feeling')") and m["end_off"] == m["start_off"] + 11 and m["ch"] == 1,
                  f"a selected passage is saved with its offsets and chapter ({m['start_off']}-{m['end_off']})")
            # too many words
            pt.evaluate("""() => { const tn = document.querySelector('#now').firstChild;
              getSelection().setBaseAndExtent(tn, 0, tn, tn.data.length); }""")
            pt.wait_for_selector("#sheet .sd")
            check("up to 6 words" in pt.text_content("#sheet .sd"), "a long selection is not sent to Gemini")
            pt.keyboard.press("Escape")

            # highlights: the sentence, the list, the way back into the book
            pt.evaluate("player.marks.length = 0")
            pt.reload()
            pt.wait_for_function("document.querySelector('#now')?.textContent.length > 0")
            check(pt.evaluate("player.marks.length") >= 1, "highlights are kept on the server")
            pt.evaluate("player.seek(player.sents.findIndex(s => s.t.startsWith('Differentiation')), false)")
            pt.click("#mark")
            pt.wait_for_function("document.querySelector('#mark').getAttribute('aria-pressed') === 'true'")
            pt.click("#mark")
            pt.wait_for_function("document.querySelector('#mark').getAttribute('aria-pressed') === 'false'")
            check("removed" in pt.text_content("#status"), "the highlight button toggles")
            pt.click("#mark")
            pt.wait_for_function("document.querySelector('#mark').getAttribute('aria-pressed') === 'true'")
            pt.click("#toc"); pt.click("[data-tab=marks]")
            check(pt.text_content(".marks li:last-child .mm") == "Chapter One" and "Saved today" in pt.text_content(".marks li:last-child .acts"),
                  "the list shows chapter title, text and date, oldest first")
            check(pt.evaluate("document.querySelector('.panel .tabs').textContent").count("Highlights") == 1, "the tab is called Highlights")
            pt.click("[data-close]")
            pt.evaluate("location.hash = '#/highlights'")
            pt.wait_for_selector("#hls li")
            items = pt.eval_on_selector_all("#hls .q", "els => els.map(e => e.textContent)")
            check(len(items) >= 2 and any(t.startswith("“Differentiation") for t in items), f"the Highlights page lists every highlight ({len(items)})")
            # a second device sees them, and tapping one opens the book there and listens
            cx3 = br.new_context(viewport={"width": 1280, "height": 800})
            cx3.add_init_script(FAKE_SPEECH + "localStorage.setItem('engine', JSON.stringify('system'))")
            p3b = cx3.new_page()
            p3b.on("pageerror", lambda e: errors.append(str(e)))
            p3b.goto(base + "/#/highlights")
            p3b.wait_for_selector("#hls li")
            p3b.click("#hls li:has-text('Differentiation') .go")
            p3b.wait_for_function("document.querySelector('#now')?.textContent.startsWith('Differentiation')")
            check(p3b.text_content("#chap") == "Chapter One" and p3b.evaluate("player.playing"),
                  "a highlight opens its book at the right chapter and carries on listening")
            p3b.click("#play")
            p3b.goto(base + "/#/highlights")
            p3b.wait_for_selector("#hls li")
            n0 = p3b.eval_on_selector_all("#hls li", "els => els.length")
            p3b.click("#hls li:first-child [data-del]")
            p3b.wait_for_function("n => document.querySelectorAll('#hls li').length === n - 1", arg=n0)
            check(True, "a highlight can be deleted from the list")
            cx3.close()
            cx.close()

            check(not errors, f"no page errors {errors}")
            br.close()
    finally:
        srv.terminate()
    print("ALL PASSED" if ok else "SOME CHECKS FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
