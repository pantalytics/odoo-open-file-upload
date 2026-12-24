// Drives web/upload.js through failures with a stand-in for Uppy that keeps state,
// one scenario per run: node upload_js_states.js <upload.js> <scenario>. Prints JSON.
"use strict";
const fs = require("fs");
const [, , source, scenario] = process.argv;
const MB = 1024 * 1024;
const NAME = "file-upload:" + [20 * MB, 7, "a.zip"].join("|");
const out = { events: [], posts: [], retries: 0, logged: [] };
const tick = () => new Promise((r) => setTimeout(r, 15));

let s3 = null, up = null, answer = () => ({ url: "signed", key: "p/k", size: 20 * MB, sizeSig: "S" });
class FakeUppy {
  constructor() { this.on_ = {}; this.files = {}; this.state = { currentUploads: {} }; this.pre = []; up = this; }
  use(plugin, opts) { if (plugin === "AwsS3") s3 = opts; return this; }
  on(name, fn) { (this.on_[name] = this.on_[name] || []).push(fn); }
  emit(name, ...args) { (this.on_[name] || []).forEach((fn) => fn(...args)); }
  addPreProcessor(fn) { this.pre.push(fn); }
  getFile(id) { return this.files[id]; }
  getState() { return this.state; }
  setState(s) { Object.assign(this.state, s); }
  setFileState(id, s) { Object.assign(this.files[id], s); }
  retryUpload(id) { out.retries++; this.emit("upload-retry", this.files[id]); this.emit("upload", "u", [this.files[id]]); return Promise.resolve(); }
  destroy() {}
  add(id, size, data) { this.files[id] = { id, name: id + ".zip", type: "application/zip", size, data, meta: {}, progress: {} }; this.emit("file-added", this.files[id]); s3.generateObjectKey(this.files[id]); return this.files[id]; }
  drop(id) { const f = this.files[id]; delete this.files[id]; this.emit("file-removed", f); }
  async begin(...ids) { this.state.currentUploads = { u: { fileIDs: ids } }; this.emit("upload", "u", ids.map((i) => this.files[i])); for (const fn of this.pre) await fn(ids); }
}
const line = { setAttribute() {}, remove() {}, textContent: "" };
const el = { appendChild() {}, dispatchEvent(e) { out.events.push({ type: e.type.slice(12), ...e.detail }); } };
const win = {};
const store = new Map();
global.localStorage = new Proxy({}, {
  get: (_, k) => ({ getItem: (n) => store.get(n) ?? null, setItem: (n, v) => store.set(n, v), removeItem: (n) => store.delete(n) })[k],
  ownKeys: () => [...store.keys()],
  getOwnPropertyDescriptor: (_, k) => (store.has(k) ? { enumerable: true, configurable: true } : undefined),
});
global.window = { crypto: globalThis.crypto, addEventListener(n, f) { win[n] = f; }, removeEventListener() {}, Uppy: { Uppy: FakeUppy, AwsS3: "AwsS3", Dashboard: "D", DragDrop: "D", StatusBar: "S" } };
Object.defineProperty(global, "navigator", { value: { onLine: true, locks: { request: (n, o, fn) => Promise.resolve(fn({})) } }, configurable: true });
global.document = { querySelector: () => el, createElement: () => line };
global.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
global.fetch = (url, init) => { const op = url.split("/").pop(); out.posts.push(op); return Promise.resolve({ ok: true, json: () => Promise.resolve(answer(op, JSON.parse(init.body))) }); };
console.error = (...a) => out.logged.push(a.map(String).join(" "));
eval(fs.readFileSync(source, "utf8"));
window.FileUpload.mount("#drop", { endpoint: "/s3", multipartFrom: 5 * MB, retryDelays: [0, 0] });

const network = () => Object.assign(new Error("raw network text"), { code: "NETWORK" });
const bytes = (at) => { const b = new Uint8Array(20 * MB); if (at != null) b[at] = 1; return Object.assign(new Blob([b]), { lastModified: 7 }); };
async function multipart(id) {
  const signed = await s3.signRequest({ method: "POST", key: id });
  up.setFileState(id, { s3Multipart: { key: signed.key, uploadId: "U" } });
}
// One visit: the file goes on or starts over, a part arrives, the page is gone.
async function visit(data) {
  const f = up.add("a", 20 * MB, data); f.name = "a.zip";
  await up.begin("a");
  const resumed = !!f.s3Multipart;
  if (!resumed) await multipart("a");
  up.emit("s3-multipart:part-uploaded", f);
  return resumed;
}
async function again(data) {
  up.on_ = {}; window.FileUpload.mount("#drop", { endpoint: "/s3", multipartFrom: 5 * MB });
  return visit(data);
}

const scenarios = {
  async waiting() {
    const f = up.add("a", MB); await up.begin("a");
    up.emit("upload-error", f, network()); out.first = line.textContent;
    up.emit("s3-multipart:part-uploaded", f); out.after = line.textContent;
    for (let i = 0; i < 3; i++) { up.emit("upload-error", f, network()); await tick(); }
    out.last = line.textContent;
  },
  async progress() {
    const f = up.add("a", MB), sent = (n) => { up.emit("upload-progress", f, { bytesUploaded: n, bytesTotal: MB }); out.lines.push(line.textContent); };
    out.lines = []; await up.begin("a"); sent(900);
    up.emit("upload-error", f, network()); sent(500); sent(500); sent(100); sent(101); // 500 was there already
    up.emit("upload-error", f, network()); sent(200); navigator.onLine = false; sent(300); navigator.onLine = true; sent(400);
    await tick(); up.emit("upload-error", f, network()); // two delays: bytes alone do not count anew
  },
  async destroyed_in_handler() {
    const f = up.add("a", MB); await up.begin("a"); let inside = true, within = [];
    el.dispatchEvent = (e) => within.push([e.type.slice(12), inside]);
    up.emit("upload-error", f, { status: 400 }); up.emit("upload-success", f, {}); inside = false; await tick(); out.within = within;
  },
  async offline() {
    up.add("a", MB); up.add("b", MB); await up.begin("a", "b");
    navigator.onLine = false; win.offline(); out.first = line.textContent;
    navigator.onLine = true; win.online(); out.after = line.textContent;
  },
  async removed_waiting() {
    const f = up.add("a", MB), g = up.add("b", MB); await up.begin("a", "b");
    up.emit("upload-error", f, network()); up.emit("upload-error", g, network());
    up.drop("a"); out.first = line.textContent; up.drop("b"); out.after = line.textContent;
  },
  async removed_failed() {
    const f = up.add("a", MB); up.add("b", MB); await up.begin("a", "b");
    up.emit("upload-error", f, { status: 400 }); up.drop("b"); out.first = line.textContent;
    up.drop("a"); out.after = line.textContent;
  },
  async other_file_retries() {
    const f = up.add("a", MB), g = up.add("b", MB); await up.begin("a", "b");
    up.emit("upload-error", f, { status: 400 }); up.emit("upload-error", g, network());
    out.first = line.textContent;
  },
  async counts_per_part() {
    const f = up.add("a", 20 * MB); await up.begin("a"); await multipart("a");
    for (let i = 0; i < 6; i++) { up.emit("upload-error", f, network()); await tick(); up.emit("s3-multipart:part-uploaded", f); }
  },
  async raw_text() { const f = up.add("a", MB); await up.begin("a"); up.emit("upload-error", f, new TypeError("x is not a function")); out.last = line.textContent; },
  async bucket_says() {
    // Uppy's error for each answer: does it go on, and what is said if not.
    const xml = (code) => ({ body: `<Error><Code>${code}</Code></Error>` });
    out.said = [];
    for (const error of [{ status: 400, ...xml("RequestTimeout") }, { status: 400, serviceCode: "RequestTimeout" }, { status: 409, ...xml("OperationAborted") }, { status: 408 }, { status: 507 }, { status: 403, ...xml("QuotaExceeded") }, { status: 400, ...xml("InvalidPart") }]) {
      const f = up.add("a", MB); await up.begin("a"); const before = out.retries;
      up.emit("upload-error", f, error); out.said.push(out.retries > before ? "goes on" : line.textContent); up.drop("a");
    }
  },
  async put_again() {
    const f = up.add("a", MB); await up.begin("a"); let n = 0; answer = () => ({ url: "u" + ++n, key: "p/" + n }); out.urls = [];
    const put = async () => out.urls.push((await s3.signRequest({ method: "PUT", key: "a" })).url);
    await put(); up.emit("upload-error", f, network()); await put(); // the answer got lost
    up.emit("upload-error", f, { status: 403 }); await put(); // the URL ran out
    up.emit("upload-success", f, {});
  },
  async done_already() {
    const f = up.add("a", 20 * MB); await up.begin("a"); await multipart("a"); out.posts = [];
    answer = () => ({ url: "x", key: "p/k", done: true });
    try { await s3.signRequest({ method: "POST", key: "p/k", uploadId: "U" }); } catch (e) { up.emit("upload-error", f, e); }
    await tick();
  },
  async resume_same() { await visit(bytes()); out.record = JSON.parse(store.get(NAME)); out.resumed = await again(bytes()); },
  async resume_first() { await visit(bytes()); out.resumed = await again(bytes(5)); },
  async resume_middle() { await visit(bytes()); out.resumed = await again(bytes(10 * MB + 5)); },
  async resume_last() { await visit(bytes()); out.resumed = await again(bytes(20 * MB - 1)); },
  async resume_no_crypto() { await visit(bytes()); window.crypto = {}; out.resumed = await again(bytes()); },
  async record_no_crypto() { window.crypto = {}; await visit(bytes()); out.record = store.size; },
  async resume_tampered() {
    out.resumed = []; out.left = [];
    await visit(bytes()); const good = JSON.parse(store.get(NAME));
    for (const bad of [{ key: 5 }, { key: { a: 1 } }, { uploadId: ["U"] }, { sizeSig: null }, { size: "20971520" }, { partSize: 16 * MB }, { partSize: "8" }, { partSize: 0 }, { mark: undefined }]) {
      store.set(NAME, JSON.stringify({ ...good, ...bad }));
      up.on_ = {}; window.FileUpload.mount("#drop", { endpoint: "/s3", multipartFrom: 5 * MB });
      const f = up.add("a", 20 * MB, bytes()); f.name = "a.zip"; await up.begin("a");
      out.resumed.push(!!f.s3Multipart); out.left.push(store.has(NAME));
    }
  },
};
scenarios[scenario]().then(tick).then(() => { console.log(JSON.stringify(out)); process.exit(0); }, (e) => { console.log(e.stack); process.exit(1); });
