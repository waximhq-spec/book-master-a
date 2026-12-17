// Natural voice: the Kokoro-82M model (Apache-2.0) running in this browser via kokoro-js.
// The page asks for one sentence at a time; this worker answers with a WAV blob per sentence.
// Requests wait in a queue that the page clears when the listener jumps elsewhere in the book.
import { KokoroTTS } from "./vendor/kokoro.web.js";

const MODEL = "onnx-community/Kokoro-82M-v1.0-ONNX";
let tts = null, loading = null, busy = false;
let queue = [];   // [{id, text, voice}]

async function load() {
  if (tts) return tts;
  if (loading) return loading;
  const webgpu = !!(self.navigator && navigator.gpu && await navigator.gpu.requestAdapter().catch(() => null));
  const files = {};
  const progress = (p) => {
    if (p.status !== "progress" || !p.total) return;
    files[p.file] = [p.loaded, p.total];
    const all = Object.values(files), got = all.reduce((s, f) => s + f[0], 0), tot = all.reduce((s, f) => s + f[1], 0);
    postMessage({ type: "progress", value: tot ? got / tot : 0 });
  };
  loading = KokoroTTS.from_pretrained(MODEL, { dtype: webgpu ? "fp32" : "q8", device: webgpu ? "webgpu" : "wasm", progress_callback: progress })
    .then((m) => { tts = m; postMessage({ type: "ready", device: webgpu ? "webgpu" : "wasm" }); return m; })
    .catch((e) => { loading = null; throw e; });
  return loading;
}

async function pump() {
  if (busy) return;
  busy = true;
  try {
    while (queue.length) {
      const job = queue.shift();
      try {
        const model = await load();
        const audio = await model.generate(job.text, { voice: job.voice });
        // the listener may have jumped away while this was being generated
        postMessage({ type: "audio", id: job.id, blob: audio.toBlob() });
      } catch (e) {
        postMessage({ type: "error", id: job.id, message: String(e && e.message || e) });
      }
    }
  } finally { busy = false; }
}

onmessage = (e) => {
  const m = e.data;
  if (m.type === "load") load().catch((err) => postMessage({ type: "error", id: null, message: String(err && err.message || err) }));
  else if (m.type === "clear") queue = [];
  else if (m.type === "say") { queue.push(m); pump(); }
};
