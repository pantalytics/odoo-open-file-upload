// Browser tests of the drop zone, one command:
//   node tools/e2e/run.cjs [filter]        (E2E_PORT, default 8128; the bucket is on the next port)
// Needs playwright (chromium) and the repo's .venv with uvicorn. Prints PASS or FAIL per
// scenario of docs/SCENARIOS.md and exits 1 on any FAIL. SHOTS=<dir> keeps screenshots.
"use strict";
const { chromium } = require("playwright");
const { spawn } = require("child_process");
const crypto = require("crypto");
const fs = require("fs");
const os = require("os");
const path = require("path");
const { makeBucket } = require("./bucket.cjs");

const PORT = Number(process.env.E2E_PORT || 8128);
const ORIGIN = `http://127.0.0.1:${PORT}`;
const ROOT = path.resolve(__dirname, "../..");
const MB = 1024 * 1024;
const filter = process.argv[2] ? new RegExp(process.argv[2]) : /./;
const S = makeBucket(ORIGIN);
const DIR = fs.mkdtempSync(path.join(os.tmpdir(), "file-upload-e2e-"));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const eq = (a, b, what) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(`${what}: ${JSON.stringify(a)}, expected ${JSON.stringify(b)}`); };
const ok = (v, what) => { if (!v) throw new Error(what); };

// A sparse file with a mark in every MB: no disk used, and every part is different.
function sparse(name, size, dir = "") {
  const file = path.join(DIR, dir, name);
  fs.mkdirSync(path.dirname(file), { recursive: true });
  const fd = fs.openSync(file, "w");
  fs.ftruncateSync(fd, size);
  const step = size > 512 * MB ? 64 * MB : MB;
  for (let at = 0; at + 16 <= size; at += step) fs.writeSync(fd, `mark ${at} `.slice(0, 16), at);
  fs.closeSync(fd);
  return file;
}
function md5s(file, partSize) {
  const fd = fs.openSync(file, "r"), size = fs.fstatSync(fd).size, out = [];
  const buf = Buffer.alloc(partSize);
  for (let at = 0; at < size; at += partSize) {
    const n = fs.readSync(fd, buf, 0, partSize, at);
    out.push(`"${crypto.createHash("md5").update(buf.subarray(0, n)).digest("hex")}"`);
  }
  fs.closeSync(fd);
  return out;
}
const partSize = (size) => Math.max(8 * MB, Math.ceil(size / 1000 / MB) * MB);

let browser;
class Tab {
  constructor(page, ctx) { this.page = page; this.ctx = ctx; }
  async open(o = {}) { await this.page.goto(`${ORIGIN}/?o=${encodeURIComponent(JSON.stringify(o))}`); return this; }
  async pick(files) {
    const more = this.page.locator(".uppy-DashboardContent-addMore");
    if (await more.count()) await more.click();
    await this.page.setInputFiles("input[type=file] >> nth=0", files);
  }
  async start() { await this.page.click(".uppy-StatusBar-actionBtn--upload"); }
  async send(files) { await this.pick(files); await this.start(); }
  events() { return this.page.evaluate(() => window.events); }
  text() { return this.page.innerText("body"); }
  async until(fn, what, ms = 60000) {
    const end = Date.now() + ms;
    for (;;) { if (await fn()) return; if (Date.now() > end) throw new Error(`timeout: ${what}; events ${JSON.stringify(await this.events())}`); await sleep(50); }
  }
  async done(n = 1, ms) { await this.until(async () => (await this.events()).filter((e) => e.type === "done").length >= n, `${n} done`, ms); return (await this.events()).filter((e) => e.type === "done"); }
  async failed(ms) { await this.until(async () => (await this.events()).some((e) => e.type === "error"), "an error event", ms); return (await this.events()).find((e) => e.type === "error"); }
  offline(v) { return this.ctx.setOffline(v); }
}
async function tab(size, ctx) {
  ctx = ctx || (await browser.newContext({ viewport: size || { width: 1440, height: 900 } }));
  const page = await ctx.newPage();
  const t = new Tab(page, ctx);
  page.errors = [];
  page.on("pageerror", (e) => page.errors.push(String(e)));
  page.on("dialog", (d) => d.accept().catch(() => {}));
  return t;
}
const PHONE = { width: 390, height: 844 };
const small = (over = {}) => ({ ...over, options: { multipartFrom: 5 * MB, ...(over.options || {}) } });
const only = () => [...S.objects.values()][0];
function whole(file, count = 1) {
  eq(S.objects.size, count, "objects in the bucket");
  const size = fs.statSync(file).size;
  eq(only().size, size, "stored size");
  if (only().parts) eq(only().md5s, md5s(file, partSize(size)), "the parts' content");
}

const T = {};
const FAST = { retryDelays: [0.1, 0.2, 0.3] };

// -- the way it should go
T["B01 a small file goes in one PUT, private and byte for byte"] = async (t) => {
  await t.open(); const f = sparse("invoice.pdf", 3 * MB); await t.send(f);
  const [d] = await t.done();
  eq([d.name, d.size, d.key.startsWith("jobs/tester/")], ["invoice.pdf", 3 * MB, true], "event");
  whole(f); eq(only().md5s, md5s(f, 3 * MB), "content"); eq([S.count("put"), S.count("create")], [1, 0], "requests");
  ok(/Complete/.test(await t.text()), "says Complete");
};
T["B02 a 3 GB file goes in parts, in order, with no memory or disk for it"] = async (t) => {
  await t.open(); const f = sparse("backup.zip", 3000 * MB); await t.send(f);
  await t.done(1, 300000); whole(f); eq(only().parts, 375, "parts");
};
T["B03 on a phone (390 px): nothing off screen, the upload works"] = async (t) => {
  await t.open(small()); eq(await t.page.evaluate(() => document.documentElement.scrollWidth), 390, "page width");
  const f = sparse("photo with a rather long name for a phone screen.jpg", 12 * MB); await t.send(f); await t.done(); whole(f);
  eq(await t.page.evaluate(() => document.documentElement.scrollWidth), 390, "page width after");
};
T["B03 on a phone (390 px): nothing off screen, the upload works"].size = PHONE;
T["B04 five files at once, big and small"] = async (t) => {
  await t.open(small()); const fs5 = [1, 2, 3, 12, 20].map((n) => sparse(`f${n}.bin`, n * MB)); await t.send(fs5);
  const d = await t.done(5); eq(new Set(d.map((e) => e.key)).size, 5, "keys"); eq(S.objects.size, 5, "objects");
};
T["B05 a hundred small files"] = async (t) => {
  await t.open(); await t.send(Array.from({ length: 100 }, (_, i) => ({ name: `p${i}.txt`, mimeType: "text/plain", buffer: Buffer.from("x" + i) })));
  await t.done(100); eq(S.objects.size, 100, "objects");
};
T["B06 the one-step mode (dragdrop) starts by itself"] = async (t) => {
  await t.open(small({ options: { mode: "dragdrop" } })); const f = sparse("a.zip", 12 * MB); await t.pick(f); await t.done(); whole(f);
};
T["B07 a 12 GB file has at most 1000 parts, so a resume sees them all"] = async (t) => {
  await t.open(); const f = sparse("huge.zip", 12288 * MB); S.delay = 200; await t.send(f);
  await t.until(() => S.count("part") > 20, "parts");
  const asked = await t.page.evaluate(() => { const x = Object.values(up.getState().files)[0]; return x.s3Multipart && x.size; }); ok(asked, "multipart");
  const first = [...S.uploads.values()][0]; ok([...first.parts.values()].every((p) => p.size === 13 * MB), "13 MB parts, 946 of them");
  await t.page.evaluate(() => up.cancelAll()); await t.until(() => S.uploads.size === 0, "aborted");
};
T["B07 a 12 GB file has at most 1000 parts, so a resume sees them all"].heavy = true;

// -- names and odd files
T["B10 zero bytes"] = async (t) => { await t.open(small()); await t.send({ name: "empty.txt", mimeType: "text/plain", buffer: Buffer.alloc(0) }); const [d] = await t.done(); eq([d.size, only().size], [0, 0], "size"); };
const NAMES = { "B11 unicode and emoji": "Överzicht 照片 🚀.pdf", "B12 quotes, &, <b>, %, + and #": "O'Neil & \"co\" <b>x</b> 100%+#?.pdf", "B13 right to left": "\u05e9\u05dc\u05d5\u05dd \u0645\u0631\u062d\u0628\u0627.pdf", "B14 240 characters": "n".repeat(236) + ".pdf", "B15 a path": "../../etc/passwd" };
for (const [title, name] of Object.entries(NAMES)) {
  T[`${title} in the name, also in parts`] = async (t) => {
    await t.open(small());
    for (const size of [100, 6 * MB]) {
      await t.page.evaluate(([n, s]) => up.addFile({ name: n, type: "application/pdf", data: new Blob([new Uint8Array(s)]), meta: { relativePath: String(s) } }), [name, size]);
    }
    await t.start(); const d = await t.done(2);
    for (const e of d) {
      ok(S.objects.has(e.key), `the event's key is the bucket's: ${e.key}`);
      const r = await (await fetch(`${ORIGIN}/check`, { method: "POST", body: JSON.stringify({ key: e.key }) })).json(); eq(r.size, e.size, "the server finds it");
      eq(e.key.split("/").length, 4, "no path of its own in the key");
    }
    eq(await t.page.locator("#drop b", { hasText: /^x$/ }).count(), 0, "no HTML from a name");
  };
}
T["B16 a type that is not ASCII"] = async (t) => { await t.open(); await t.page.evaluate(() => up.addFile({ name: "a.bin", type: "application/é", data: new Blob(["x"]) })); await t.start(); await t.done(); };
T["B17 the same file twice is one upload"] = async (t) => { await t.open(); const f = sparse("twice.pdf", MB); await t.pick(f); await t.pick(f).catch(() => {}); ok(/duplicate/i.test(await t.text()), "says so");
  // Uppy leaves its "Add more" panel open after a refusal; Back closes it.
  const back = t.page.locator(".uppy-DashboardContent-back:visible"); await sleep(400); if (await back.count()) await back.last().click();
  await t.start(); await t.done(); eq(S.objects.size, 1, "objects");
};
T["B18 a dropped folder: every file, with its path"] = async (t) => {
  await t.open(); await dropFolder(t); await t.start(); const d = await t.done(3);
  eq(d.map((e) => e.relativePath).sort(), ["photos/a.txt", "photos/sub/a.txt", "photos/sub/b.txt"], "paths"); eq(S.objects.size, 3, "objects");
};
async function dropFolder(t) {
  // Chromium makes no directory entry for a scripted drop, so the entries are stand-ins.
  await t.page.evaluate(() => {
    const file = (n, p) => ({ isFile: true, isDirectory: false, name: n, fullPath: p, file: (ok) => ok(new File([p], n, { type: "text/plain" })) });
    const dir = (n, p, kids) => ({ isFile: false, isDirectory: true, name: n, fullPath: p, createReader: () => { let left = kids; return { readEntries: (ok) => { const k = left; left = []; ok(k); } }; } });
    const root = dir("photos", "/photos", [file("a.txt", "/photos/a.txt"), dir("sub", "/photos/sub", [file("a.txt", "/photos/sub/a.txt"), file("b.txt", "/photos/sub/b.txt")])]);
    const e = new Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(e, "dataTransfer", { value: { types: ["Files"], files: [], items: [{ kind: "file", webkitGetAsEntry: () => root, getAsFile: () => null }] } });
    document.querySelector(".uppy-Dashboard").dispatchEvent(e);
  });
  await t.until(() => t.page.evaluate(() => up.getFiles().length === 3), "three files");
}

// -- the line
T["B20 offline for a while, then back: goes on by itself, nothing twice"] = async (t) => {
  await t.open(small()); const f = sparse("off.zip", 80 * MB); S.delay = 150; await t.send(f);
  await t.until(() => S.count("part") >= 4, "parts"); await t.offline(true); await sleep(2500);
  ok(!(await t.events()).length, "no error while offline"); ok(!/failed/i.test(await t.text()), "does not say failed"); ok(/continues by itself/.test(await t.text()), "says it goes on");
  if (process.env.SHOTS) await t.page.screenshot({ path: path.join(process.env.SHOTS, "offline.png") });
  await t.offline(false); await t.done(); whole(f); eq(S.count("create"), 1, "one multipart upload"); ok(S.count("part") <= 10 + 7, `parts sent ${S.count("part")}`);
  eq((await t.events()).filter((e) => e.type === "error").length, 0, "errors"); ok(!/continues by itself/.test(await t.text()), "and stops saying so");
};
T["B21 the connection breaks in the middle of parts, onLine stays true"] = async (t) => {
  await t.open(small()); const f = sparse("cut.zip", 60 * MB); S.faults = [{ op: "part", drop: "middle", times: 14, skip: 2 }]; await t.send(f); await t.done(); whole(f);
};
T["B22 the connection breaks under a single PUT"] = async (t) => { await t.open(); const f = sparse("one.pdf", 4 * MB); S.faults = [{ op: "put", drop: "middle", times: 5 }]; await t.send(f); await t.done(); whole(f); };
T["B23 our own server restarts during the upload"] = async (t) => {
  await t.open(small()); const f = sparse("deploy.zip", 60 * MB); S.delay = 100; let n = 0;
  await t.page.route("**/s3/part", (r) => (++n > 2 && n < 9 ? r.fulfill({ status: 502, contentType: "text/html", body: "<html>Bad gateway</html>" }) : r.continue()));
  await t.send(f); await t.until(async () => /continues by itself/.test(await t.text()), "says it goes on"); await t.done(); whole(f); ok(!/continues by itself/.test(await t.text()), "and stops saying so");
};
T["B24 a laptop asleep past the URLs' lifetime signs again"] = async (t) => {
  await t.open(small({ urlExpires: 2 })); const f = sparse("sleep.zip", 40 * MB); await t.pick(f);
  S.faults = [{ op: "part", drop: "after", times: 6, delay: 3000 }]; await t.start(); await t.done(); whole(f); ok(S.log.some((l) => l.refused === "AccessDenied"), "an expired URL was refused on the way");
};
T["B25 frozen tab (sleep) and back"] = async (t) => {
  await t.open(small()); const f = sparse("frozen.zip", 60 * MB); S.delay = 200; await t.send(f); await t.until(() => S.count("part") > 2, "parts");
  const cdp = await t.ctx.newCDPSession(t.page); await cdp.send("Page.setWebLifecycleState", { state: "frozen" }); await sleep(1500); S.server.closeAllConnections(); await sleep(500);
  await cdp.send("Page.setWebLifecycleState", { state: "active" }); await t.done(); whole(f);
};
T["B26 never comes back: gives up, says so in plain words, Retry goes on"] = async (t) => {
  await t.open(small({ options: FAST })); const f = sparse("dead.zip", 40 * MB); S.faults = [{ op: "part", drop: "before", skip: 2 }]; await t.send(f);
  const e = await t.failed(); eq(e.reason, "unreachable", "reason"); const said = await t.text(); ok(/no connection/i.test(said), `plain words: ${said.slice(0, 300)}`); ok(!/s3mini|S3 returned|Network error during/i.test(said), "no jargon");
  if (process.env.SHOTS) await t.page.screenshot({ path: path.join(process.env.SHOTS, "gaveup.png") });
  S.faults = []; await t.page.click(".uppy-StatusBar-actionBtn--retry"); await t.done(); whole(f); eq(S.count("create"), 1, "one multipart upload");
};
T["B27 a slow bucket (2 s per request)"] = async (t) => { await t.open(small()); const f = sparse("slow.zip", 30 * MB); S.delay = 2000; await t.send(f); await t.done(); whole(f); };

// -- the bucket says no
T["B30 503 SlowDown on many parts"] = async (t) => { await t.open(small()); const f = sparse("slowdown.zip", 60 * MB); S.faults = [{ op: "part", status: 503, code: "SlowDown", times: 30 }]; await t.send(f); await t.done(); whole(f); };
T["B31 500 with an HTML body"] = async (t) => { await t.open(); const f = sparse("html.pdf", MB); S.faults = [{ op: "put", status: 500, html: true, times: 6 }]; await t.send(f); await t.done(); whole(f); };
T["B32 403 for good: refused soon, no bucket detail on screen"] = async (t) => {
  await t.open(small({ options: FAST })); S.faults = [{ op: "part", status: 403, code: "AccessDenied" }]; await t.send(sparse("denied.zip", 20 * MB));
  eq((await t.failed()).reason, "denied", "reason"); const said = await t.text(); ok(!/AccessDenied|secret detail|403/.test(said), "no detail"); ok(/upload stopped/i.test(said), "plain words");
};
T["B33 the bucket is busy when the server asks it"] = async (t) => { await t.open(); const f = sparse("busy.pdf", MB); S.faults = [{ op: "listObjects", status: 503, code: "SlowDown", times: 3 }]; await t.send(f); await t.done(); whole(f); };
T["B34 complete done, its answer lost: done, not sent again"] = async (t) => {
  await t.open(small()); const f = sparse("lost.zip", 40 * MB); S.faults = [{ op: "complete", drop: "after", times: 1 }]; await t.send(f); await t.done(); whole(f); eq([S.count("create"), S.count("part")], [1, 5], "create, parts"); await t.until(async () => /Complete/.test(await t.text()), "says Complete", 3000); await t.until(async () => !/failed/i.test(await t.text()), "no word of failure left", 2000);
};
T["B35 the unfinished upload is gone from the bucket: starts over once"] = async (t) => { await t.open(small()); const f = sparse("gone.zip", 60 * MB); S.delay = 100; await t.send(f); await t.until(() => S.count("part") > 3, "parts"); S.uploads.clear(); await t.done(); whole(f); eq(S.count("create"), 2, "creates"); };
T["B36 the server's clock an hour wrong: refused, plain words"] = async (t) => { S.skew = 3600e3 * 2; await t.open({ options: FAST }); await t.send(sparse("clock.pdf", MB)); ok(["denied", "unreachable"].includes((await t.failed()).reason), "reason"); };
T["B37 the browser's clock ten years wrong does not matter"] = async (t) => { await t.page.addInitScript(() => { const real = Date.now; Date.now = () => real() - 10 * 365 * 86400e3; }); await t.open(small()); const f = sparse("oldclock.zip", 20 * MB); await t.send(f); await t.done(); whole(f); };
T["B38 parts arriving out of order are joined in order"] = async (t) => { await t.open(small()); const f = sparse("order.zip", 48 * MB); S.faults = [{ op: "part", part: 1, delay: 1500 }]; await t.send(f); await t.done(); whole(f); };

// -- the token and the caps
T["B40 the token runs out half way; reload, same file: goes on"] = async (t) => {
  await t.open(small({ ttl: 6 })); const f = sparse("expired.zip", 200 * MB); S.delay = 1500; await t.send(f);
  eq((await t.failed()).reason, "expired", "reason"); ok(/Reload it/.test(await t.text()), "says what to do");
  if (process.env.SHOTS) await t.page.screenshot({ path: path.join(process.env.SHOTS, "expired.png") });
  await sleep(1800); const there = [...S.uploads.values()][0].parts.size; ok(there > 3, `${there} parts there, ${S.count("part")} sent`); S.log = []; S.delay = 0;
  await t.open(small()); await t.send(f); await t.done(); whole(f); eq([S.count("create"), S.count("part")], [0, 25 - there], "only what was missing");
};
T["B41 a file over the browser's cap is refused before a byte"] = async (t) => { await t.open({ options: { maxFileSize: MB } }); await t.pick(sparse("big.pdf", 2 * MB)).catch(() => {}); ok(/exceeds/i.test(await t.text()), "says so"); eq(S.log.length, 0, "requests"); };
T["B42 a file over the server's cap: a sentence, and no retry"] = async (t) => { await t.open({ maxFile: MB }); await t.send(sparse("big2.pdf", 2 * MB)); eq((await t.failed()).reason, "too_large", "reason"); ok(/too large/.test(await t.text()), "says so"); eq(S.count("put"), 0, "puts"); };
T["B43 over the batch's total: a sentence, the product's own if given"] = async (t) => { await t.open({ total: 3 * MB, options: { messages: { over_budget: "Your 3 MB are used." } } }); await t.send(sparse("b1.pdf", 2 * MB)); await t.done(); await t.pick(sparse("b2.pdf", 2 * MB)); await t.start(); eq((await t.failed()).reason, "over_budget", "reason"); ok(/Your 3 MB are used/.test(await t.text()), "says so"); };

// -- people
T["B50 reload half way, same file again: goes on where it was"] = async (t) => {
  await t.open(small()); const f = sparse("reload.zip", 120 * MB); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 9, "parts");
  await t.page.reload(); await sleep(1200); const there = [...S.uploads.values()][0].parts.size; S.log = []; S.delay = 0; await t.send(f); await t.done(); whole(f); eq([S.count("create"), S.count("part")], [0, 15 - there], "only what was missing");
  eq(await t.page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith("file-upload:")).length), 0, "nothing remembered after");
};
T["B51 back and forward half way: the browser asks first"] = async (t) => { await t.open(small()); S.delay = 500; await t.send(sparse("leave.zip", 60 * MB)); await t.until(() => S.count("part") > 1, "parts"); let asked = 0; t.page.on("dialog", (d) => { asked += d.type() === "beforeunload"; }); await t.page.goto("about:blank"); eq(asked, 1, "asked"); };
T["B52 a second tab with the same file: two whole uploads, neither broken"] = async (t) => {
  await t.open(small()); const f = sparse("tabs.zip", 60 * MB); S.delay = 200; await t.send(f); await t.until(() => S.count("part") >= 2, "parts");
  const t2 = await (await tab(null, t.ctx)).open(small()); await t2.send(f); await t.done(); await t2.done(); whole(f, 2); eq(S.uploads.size, 0, "nothing left over");
};
T["B53 cancel half way, then again: clean start, nothing left behind"] = async (t) => {
  await t.open(small()); const f = sparse("cancel.zip", 80 * MB); S.delay = 200; await t.send(f); await t.until(() => S.count("part") >= 3, "parts");
  await t.page.click(".uppy-StatusBar-actionCircleBtn[title=Cancel], .uppy-StatusBar-actionCircleBtn[aria-label=Cancel]"); await t.until(() => S.uploads.size === 0, "aborted in the bucket"); S.delay = 0; S.log = [];
  await t.send(f); await t.done(); whole(f); eq(S.count("create"), 1, "creates");
};
T["B54 pause, wait, go on"] = async (t) => { await t.open(small()); const f = sparse("pause.zip", 80 * MB); S.delay = 200; await t.send(f); await t.until(() => S.count("part") >= 3, "parts"); const b = ".uppy-StatusBar-actionCircleBtn >> nth=0"; await t.page.click(b); await sleep(500); const n = S.count("part"); await sleep(1000); eq(S.count("part"), n, "paused"); await t.page.click(b); await t.done(); whole(f); };
T["B55 double click on Upload is one upload"] = async (t) => { await t.open(small()); const f = sparse("dbl.zip", 12 * MB); await t.pick(f); await t.page.dblclick(".uppy-StatusBar-actionBtn--upload"); await t.done(); await sleep(300); whole(f); eq(S.count("create"), 1, "creates"); };
T["B56 the file changes during the upload: stops, says so"] = async (t) => {
  await t.open(small({ options: FAST })); const f = sparse("changing.zip", 200 * MB); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 2, "parts"); await sleep(1100); fs.appendFileSync(f, "more");
  eq((await t.failed()).reason, "file_changed", "reason"); ok(/changed or moved/.test(await t.text()), "says so"); eq(S.objects.size, 0, "no half file");
};
T["B57 the file is deleted during the upload"] = async (t) => { await t.open(small({ options: FAST })); const f = sparse("deleted.zip", 200 * MB); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 2, "parts"); fs.unlinkSync(f); eq((await t.failed()).reason, "file_changed", "reason"); };
T["B58 another file of the same name, size and date starts over"] = async (t) => {
  for (const at of [0, 30 * MB + 100, 60 * MB - 10]) { // first, middle and last MB
    S.reset(); await t.open(small()); const f = sparse("edited.zip", 60 * MB); fs.utimesSync(f, 1.7e9, 1.7e9); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 7, "parts"); await t.page.reload(); await sleep(400);
    eq(await t.page.evaluate(() => Object.keys(localStorage)[0].split("|")[1]), "1700000000000", "the date it is remembered by");
    const fd = fs.openSync(f, "r+"); fs.writeSync(fd, "EDITED", at); fs.closeSync(fd); fs.utimesSync(f, 1.7e9, 1.7e9);
    S.delay = 0; S.log = []; await t.send(f); await t.done(); whole(f); eq(S.count("create"), 1, "creates");
  }
};
T["B59 the next person on this computer does not get my upload"] = async (t) => { await t.open(small()); const f = sparse("shared.zip", 60 * MB); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 7, "parts"); S.delay = 0; await t.open(small({ prefix: "jobs/other/" })); await t.send(f); const [d] = await t.done(); ok(d.key.startsWith("jobs/other/"), "own prefix"); whole(f); };
T["B60 resume switched off"] = async (t) => { await t.open(small({ options: { resume: false } })); const f = sparse("noresume.zip", 60 * MB); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 7, "parts"); eq(await t.page.evaluate(() => localStorage.length), 0, "storage"); };
T["B61 storage and locks switched off (private mode): uploads all the same"] = async (t) => { await t.page.addInitScript(() => { Object.defineProperty(window, "localStorage", { get() { throw new Error("off"); } }); Object.defineProperty(navigator, "locks", { value: undefined }); }); await t.open(small()); const f = sparse("private.zip", 30 * MB); await t.send(f); await t.done(); whole(f); };
T["B62 keyboard alone, and what a screen reader gets"] = async (t) => {
  await t.open(small()); const chooser = t.page.waitForEvent("filechooser"); let hit = false;
  for (let i = 0; i < 8 && !hit; i++) { await t.page.keyboard.press("Tab"); hit = await t.page.evaluate(() => /browse/i.test(document.activeElement.textContent) && document.activeElement.tagName === "BUTTON"); }
  ok(hit, "browse is reachable"); ok(await t.page.evaluate(() => { const s = getComputedStyle(document.activeElement); return s.outlineStyle !== "none" || s.boxShadow !== "none" || s.borderBottomWidth !== "0px"; }), "focus is visible");
  await t.page.keyboard.press("Enter"); const f = sparse("keys.zip", 12 * MB); await (await chooser).setFiles(f);
  hit = false; for (let i = 0; i < 14 && !hit; i++) { await t.page.keyboard.press("Tab"); hit = await t.page.evaluate(() => /^Upload \d/.test(document.activeElement.innerText || "")); }
  ok(hit, "Upload is reachable"); S.delay = 300; await t.page.keyboard.press("Enter");
  await t.page.waitForSelector("[role=progressbar][aria-valuenow]", { state: "attached" }); await t.done(); whole(f);
  const nameless = await t.page.evaluate(() => [...document.querySelectorAll("#drop button")].filter((b) => b.offsetParent && !(b.getAttribute("aria-label") || b.innerText.trim() || b.title)).length); eq(nameless, 0, "buttons without a name");
};
T["B63 leaving out a file from the list before the start"] = async (t) => { await t.open(); await t.pick([sparse("keep.pdf", MB), sparse("drop.pdf", MB)]); await t.page.click(".uppy-Dashboard-Item >> nth=1 >> .uppy-Dashboard-Item-action--remove"); await t.start(); await t.done(); await sleep(300); eq(S.objects.size, 1, "objects"); };
T["B64 after one is done, another in the one-step mode"] = async (t) => { await t.open(small({ options: { mode: "dragdrop" } })); await t.pick(sparse("n1.zip", MB)); await t.done(1); await t.pick(sparse("n2.zip", MB)); await t.done(2); eq(S.objects.size, 2, "objects"); };
T["B68 a refused file says why in the one-step mode too"] = async (t) => { await t.open({ options: { mode: "dragdrop", allowedFileTypes: [".zip"] } }); await t.pick(sparse("photo.jpg", MB)).catch(() => {}); ok(/You can only upload: .zip/.test(await t.text()), "says so"); await t.pick(sparse("fine.zip", MB)); await t.done(); ok(!/You can only/.test(await t.text()), "and stops saying so"); };
T["B69 a product with its own words for a refused file is not doubled"] = async (t) => { await t.open({ options: { mode: "dragdrop", allowedFileTypes: [".zip"] } }); await t.page.evaluate(() => { window.no = 0; up.on("restriction-failed", () => { no++; }); }); await t.pick(sparse("photo.jpg", MB)).catch(() => {}); eq([await t.page.evaluate(() => no), await t.page.innerText(".file-upload-message")], [1, ""], "one voice"); };
T["B70 on a phone, a failure of a file with a very long name stays on screen"] = async (t) => {
  await t.open(small({ options: { retryDelays: [] } })); S.faults = [{ op: "part", drop: "before" }]; await t.send(sparse("x".repeat(180) + ".zip", 12 * MB)); await t.failed();
  ok(/no connection/i.test(await t.page.innerText(".file-upload-message")), "says why"); eq(await t.page.evaluate(() => document.documentElement.scrollWidth), 390, "page width");
  if (process.env.SHOTS) await t.page.screenshot({ path: path.join(process.env.SHOTS, "phone.png") });
};
T["B70 on a phone, a failure of a file with a very long name stays on screen"].size = PHONE;
T["B71 the drop zone is off the page: the product hears the waiting within seconds"] = async (t) => {
  await t.open(small()); await t.page.evaluate(() => { const el = document.getElementById("drop"); window.waits = []; for (const n of ["waiting", "error", "done"]) el.addEventListener("file-upload:" + n, (e) => waits.push([n, e.detail.name, e.detail.waiting, e.detail.message])); });
  const f = sparse("aside.zip", 60 * MB); S.delay = 100; await t.send(f); await t.until(() => S.count("part") >= 2, "parts"); await t.page.evaluate(() => document.getElementById("drop").remove());
  S.faults = [{ op: "part", drop: "before" }]; await t.until(() => t.page.evaluate(() => waits.length > 0), "a waiting event", 5000); S.faults = [];
  await t.until(() => t.page.evaluate(() => waits.some((w) => w[0] === "done")), "done"); whole(f);
  const w = await t.page.evaluate(() => waits); eq(w[0], ["waiting", "aside.zip", true, "Connection lost. The upload continues by itself."], "starts"); eq(w.filter((x) => x[0] === "waiting").at(-1).slice(2), [false, null], "ends");
};
T["B72 the X on a failed or waiting file takes its line away too"] = async (t) => {
  const line = () => t.page.innerText(".file-upload-message"), x = ".uppy-Dashboard-Item-action--remove";
  await t.open(small({ options: { retryDelays: [] } })); S.faults = [{ op: "part", drop: "before" }]; await t.send(sparse("gone1.zip", 12 * MB)); await t.failed(); ok(/no connection/i.test(await line()), "says why"); await t.page.click(x); eq(await line(), "", "after a failure");
  await t.open(small()); await t.send(sparse("gone2.zip", 12 * MB)); await t.until(async () => /continues by itself/.test(await line()), "waits"); await t.page.click(x); eq(await line(), "", "while waiting");
};
T["B76 on a slow line the waiting ends when bytes move again, not when they are all there"] = async (t) => {
  for (const [size, options, op] of [[60, {}, "put"], [24, { multipartFrom: 5 * MB }, "part"]]) { // one PUT, then parts
    S.reset(); await t.open({ options }); await t.page.evaluate(() => { window.waits = []; document.addEventListener("file-upload:waiting", (e) => waits.push(e.detail.waiting)); });
    const cdp = await t.ctx.newCDPSession(t.page); await cdp.send("Network.enable"); await cdp.send("Network.emulateNetworkConditions", { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: 6 * MB });
    S.faults = [{ op, drop: "before", ...(op === "put" ? { times: 5 } : {}) }]; const f = sparse("slowline.zip", size * MB); await t.send(f);
    await t.until(() => t.page.evaluate(() => waits[0] === true), `${op}: waiting`); if (op === "part") S.faults = []; // Uppy itself tries each part four times
    await t.until(() => t.page.evaluate(() => waits.at(-1) === false), `${op}: the end of the waiting`);
    eq([S.objects.size, [...S.uploads.values()].reduce((n, u) => n + u.parts.size, 0)], [0, 0], `${op}: stored by then`); eq(await t.page.innerText(".file-upload-message"), "", "the line"); eq((await t.events()).length, 0, "events by then");
    await t.done(); whole(f); await cdp.detach();
  }
};
T["B77 a page that destroys the drop zone in its error handler keeps the parts"] = async (t) => {
  await t.open(small({ options: FAST })); await t.page.evaluate(() => document.addEventListener("file-upload:error", () => up.destroy())); const f = sparse("kept.zip", 60 * MB); S.faults = [{ op: "part", drop: "before", skip: 4 }]; await t.send(f); await t.failed(); await sleep(500);
  eq(S.count("abort"), 0, "aborts"); const there = [...S.uploads.values()][0].parts.size; ok(there >= 2, `${there} parts there`);
  S.faults = []; S.log = []; await t.page.evaluate(() => { up = FileUpload.mount("#drop", { endpoint, multipartFrom: 5 * 1024 * 1024 }); }); await t.send(f); await t.done(); whole(f); eq([S.count("create"), S.count("part")], [0, 8 - there], "only what was missing");
};
T["B78 a page that destroys the drop zone in its done handler loses nothing"] = async (t) => {
  for (const [size, faults] of [[2, []], [40, []], [40, [{ op: "complete", drop: "after", times: 1 }]]]) { // one PUT, parts, a lost answer
    S.reset(); S.faults = faults; await t.open(small()); await t.page.evaluate(() => document.addEventListener("file-upload:done", () => up.destroy())); const f = sparse("taken.zip", size * MB); await t.send(f); await t.done(); await sleep(500); whole(f); eq(S.count("abort"), 0, `aborts at ${size} MB, ${faults.length} faults`);
  }
};
T["B65 one file fails for good, the others arrive"] = async (t) => { await t.open(small({ maxFile: 10 * MB })); await t.send([sparse("ok1.pdf", MB), sparse("toobig.pdf", 12 * MB), sparse("ok2.pdf", 2 * MB)]); await t.failed(); await t.done(2); eq((await t.events()).length, 3, "events"); eq(S.objects.size, 2, "objects"); };
T["B66 the page takes the drop zone away half way (destroy)"] = async (t) => { await t.open(small()); S.delay = 300; await t.send(sparse("destroy.zip", 60 * MB)); await t.until(() => S.count("part") >= 2, "parts"); await t.page.evaluate(() => up.destroy()); await t.until(() => S.uploads.size === 0, "aborted in the bucket"); const n = S.count("part"); await sleep(600); eq(S.count("part"), n, "no more parts"); };
T["B67 giving up, then the page's own new drop zone with the same file goes on"] = async (t) => { await t.open(small({ options: FAST })); const f = sparse("again.zip", 60 * MB); S.faults = [{ op: "part", drop: "before", skip: 4 }]; await t.send(f); await t.failed(); await t.page.evaluate(() => up.destroy()); const there = [...S.uploads.values()][0].parts.size; ok(there >= 2, "parts there"); S.faults = []; S.log = []; await t.open(small()); await t.send(f); await t.done(); whole(f); eq([S.count("create"), S.count("part")], [0, 8 - there], "only what was missing"); };

// -- round three: answers that are not final, a full bucket, two at once
const kept = () => S.log.filter((l) => l.op === "put" && !l.refused).length;
T["B80 400 RequestTimeout on a slow line's parts: goes on by itself"] = async (t) => { await t.open(small()); const f = sparse("starved.zip", 40 * MB); S.faults = [{ op: "part", status: 400, code: "RequestTimeout", times: 3, skip: 1 }]; await t.send(f); await t.done(); whole(f); eq(S.count("create"), 1, "creates"); };
T["B81 400 RequestTimeout on a single PUT: goes on by itself"] = async (t) => { await t.open(); const f = sparse("starved.pdf", 4 * MB); S.faults = [{ op: "put", status: 400, code: "RequestTimeout", times: 2 }]; await t.send(f); await t.done(); whole(f); };
for (const [title, op, size, status, code] of [["B82 the bucket's disk is full (507)", "part", 20, 507, "XMinioStorageFull"], ["B83 the bucket's quota is used up (403), on a phone", "put", 2, 403, "QuotaExceeded"]]) {
  T[`${title}: says so at once, Retry works when there is room`] = async (t) => {
    await t.open(small()); const f = sparse("full.zip", size * MB); S.faults = [{ op, status, code }]; await t.send(f);
    eq((await t.failed(15000)).reason, "storage_full", "reason"); const said = await t.text(); ok(/storage is full/i.test(said), "says so"); ok(!/Connection lost|QuotaExceeded|507|403/.test(said), "nothing else"); eq(await t.page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true, "fits");
    if (process.env.SHOTS) await t.page.screenshot({ path: path.join(process.env.SHOTS, `full-${status}.png`) });
    S.faults = []; await t.page.click(".uppy-StatusBar-actionBtn--retry"); await t.done(); whole(f);
  };
}
T["B83 the bucket's quota is used up (403), on a phone: says so at once, Retry works when there is room"].size = PHONE;
T["B84 a PUT that arrived but whose answer was lost is stored once"] = async (t) => { await t.open({ total: 5 * MB }); const f = sparse("once.pdf", 3 * MB); S.faults = [{ op: "put", drop: "after", times: 5 }]; await t.send(f); await t.done(); eq(kept(), 6, "puts"); whole(f); };
T["B85 the line goes down right after a PUT arrived: stored once"] = async (t) => {
  await t.open({ total: 5 * MB }); const f = sparse("down.pdf", 3 * MB); S.faults = [{ op: "put", drop: "after", delay: 1500, times: 1 }]; await t.send(f); await t.until(() => S.bytes >= 3 * MB, "sent"); await t.offline(true); await t.until(() => S.objects.size === 1, "stored"); await sleep(1000); await t.offline(false); await t.done(); whole(f);
};
T["B86 a lost answer and then a URL that ran out: signed again, done"] = async (t) => { await t.open({ urlExpires: 1 }); const f = sparse("late.pdf", MB); S.faults = [{ op: "put", drop: "after", delay: 700, times: 4 }]; await t.send(f); const [d] = await t.done(); ok(S.objects.has(d.key), "the key is there"); ok(S.log.some((l) => l.refused === "AccessDenied"), "a URL ran out on the way"); };
T["B87 complete answers 200 with an error in it: asked again, done"] = async (t) => { await t.open(small()); const f = sparse("late200.zip", 20 * MB); S.faults = [{ op: "complete", status: 200, code: "InternalError", times: 1 }]; await t.send(f); await t.done(); whole(f); eq(S.count("create"), 1, "creates"); };
T["B88 two tabs, two files, room for one: the first whole, the second told why"] = async (t) => {
  const o = small({ total: 30 * MB }); await t.open(o); const a = sparse("one.zip", 20 * MB), b = sparse("two.zip", 28 * MB); S.delay = 300; await t.send(a); await t.until(() => S.count("part") >= 2, "parts"); const t2 = await (await tab(null, t.ctx)).open(o); await t2.send(b);
  await t.until(async () => (await t.events()).length && (await t2.events()).length, "both ended"); const ends = [...(await t.events()), ...(await t2.events())].map((e) => e.reason || e.type).sort(); eq(ends, ["done", "over_budget"], "ends"); eq([S.objects.size, S.uploads.size], [1, 0], "objects, leftovers");
};
T["B89 cancel while it waits for the line, then again: clean start"] = async (t) => {
  await t.open(small()); const f = sparse("cw.zip", 40 * MB); S.faults = [{ op: "part", drop: "before", skip: 2 }]; await t.send(f); await t.until(async () => /continues by itself/.test(await t.text()), "waits"); await t.page.click(".uppy-StatusBar-actionCircleBtn[title=Cancel], .uppy-StatusBar-actionCircleBtn[aria-label=Cancel]", { timeout: 5000 });
  await t.until(() => S.uploads.size === 0, "aborted"); S.faults = []; await sleep(1500); eq((await t.events()).length, 0, "events"); await t.send(f); await t.done(); whole(f);
};
T["B90 pause while it waits for the line, then go on"] = async (t) => {
  await t.open(small()); const f = sparse("pw.zip", 40 * MB); S.faults = [{ op: "part", drop: "before", skip: 2 }]; await t.send(f); await t.until(async () => /continues by itself/.test(await t.text()), "waits"); const b = ".uppy-StatusBar-actionCircleBtn >> nth=0"; await t.page.click(b); S.faults = []; await sleep(2500); await t.page.click(b); await t.done(); whole(f); eq(S.count("create"), 1, "creates");
};
T["B91 offline before the start: goes by itself once back"] = async (t) => { await t.open(small()); const f = sparse("ob.zip", 20 * MB); await t.pick(f); await t.offline(true); await t.start(); await sleep(2000); eq((await t.events()).length, 0, "events"); await t.offline(false); await t.done(); whole(f); };
T["B92 a wrong link: a sentence at once, no retry"] = async (t) => { await t.open(); await t.page.evaluate(() => { up.destroy(); up = FileUpload.mount("#drop", { endpoint: endpoint.replace(/.\/s3$/, (m) => (m[0] === "A" ? "B" : "A") + "/s3") }); }); await t.send(sparse("wrong.pdf", MB)); const e = await t.failed(5000); ok(["bad_signature", "malformed"].includes(e.reason), e.reason); ok(/Reload it/.test(await t.text()), "says what to do"); eq(S.log.length, 0, "requests"); };
T["B93 a script in an SVG or HTML file does not run in the page"] = async (t) => { await t.open(); const evil = '<svg xmlns="http://www.w3.org/2000/svg" onload="parent.hit=1;window.hit=1"><script>window.hit=1;parent.hit=1</script></svg>'; await t.send([{ name: "x.svg", mimeType: "image/svg+xml", buffer: Buffer.from(evil) }, { name: "<img src=x onerror=window.hit=1>.html", mimeType: "text/html", buffer: Buffer.from("<script>window.hit=1</script>") }]); await t.done(2); await sleep(500); eq(await t.page.evaluate(() => window.hit === undefined), true, "nothing ran"); };
T["B94 the file is emptied between choosing and Upload"] = async (t) => { await t.open(small({ options: FAST })); const f = sparse("emptied.zip", 12 * MB); await t.pick(f); await sleep(1100); fs.truncateSync(f, 0); await t.start(); eq((await t.failed()).reason, "file_changed", "reason"); eq(S.objects.size, 0, "objects"); };
T["B95 an empty file among others in the one-step mode"] = async (t) => { await t.open(small({ options: { mode: "dragdrop" } })); await t.pick([sparse("e.txt", 0), sparse("big.zip", 12 * MB), sparse("s.pdf", MB)]); await t.done(3); eq([...S.objects.values()].map((o) => o.size).sort((a, b) => a - b), [0, MB, 12 * MB], "sizes"); };
T["B96 sizes on the edge: the limit itself, one byte more, a whole number of parts"] = async (t) => { for (const [size, puts, parts] of [[5 * MB, 1, 0], [5 * MB + 1, 0, 1], [16 * MB, 0, 2], [16 * MB + 1, 0, 3]]) { S.reset(); await t.open(small()); const f = sparse("edge.bin", size); await t.send(f); await t.done(); whole(f); eq([S.count("put"), S.count("part")], [puts, parts], `requests at ${size}`); } };
T["B97 two drop zones on one page, the same file in both"] = async (t) => {
  await t.open(small()); await t.page.evaluate(() => { const d = document.createElement("div"); d.id = "drop2"; document.body.appendChild(d); window.up2 = FileUpload.mount(d, { endpoint, multipartFrom: 5 * 1024 * 1024 }); }); const f = sparse("both.zip", 40 * MB); S.delay = 100;
  await t.page.setInputFiles("#drop input[type=file] >> nth=0", f); await t.page.setInputFiles("#drop2 input[type=file] >> nth=0", f); await t.page.click("#drop .uppy-StatusBar-actionBtn--upload"); await t.page.click("#drop2 .uppy-StatusBar-actionBtn--upload"); await t.done(2); whole(f, 2); eq(S.uploads.size, 0, "left over");
};
T["B98 leaving after it is done: no question"] = async (t) => { await t.open(small()); await t.send(sparse("bye.zip", 12 * MB)); await t.done(); let asked = 0; t.page.on("dialog", () => asked++); await t.page.goto("about:blank"); eq(asked, 0, "asked"); };
T["B99 our own server restarts just as the parts are to be joined"] = async (t) => { await t.open(small()); const f = sparse("join.zip", 20 * MB); let n = 0; await t.page.route("**/s3/complete", (r) => (n++ < 2 ? r.fulfill({ status: 502, contentType: "text/html", body: "<html></html>" }) : r.continue())); await t.send(f); await t.done(); whole(f); eq(S.count("part"), 3, "parts"); };
T["B100 half an upload from the released version goes on in this one"] = async (t) => {
  const old = require("child_process").execFileSync("git", ["show", `${process.env.E2E_OLD || "1358381"}:odoo_open_file_upload/web/upload.js`], { cwd: ROOT }).toString();
  await t.page.route("**/upload.js", (r) => r.fulfill({ contentType: "text/javascript", body: old })); await t.open(small()); const f = sparse("upgrade.zip", 120 * MB); S.delay = 300; await t.send(f); await t.until(() => S.count("part") >= 9, "parts");
  await t.page.unroute("**/upload.js"); await t.open(small()); await sleep(1000); const there = [...S.uploads.values()][0].parts.size; S.log = []; S.delay = 0; await t.send(f); await t.done(); whole(f); eq([S.count("create"), S.count("part")], [0, 15 - there], "only what was missing");
};

(async () => {
  await new Promise((r) => S.server.listen(PORT + 1, "127.0.0.1", r));
  const py = process.env.E2E_PYTHON || path.join(ROOT, ".venv/bin/python");
  const app = spawn(py, [path.join(__dirname, "page.py"), String(PORT), String(PORT + 1)], { cwd: ROOT, stdio: ["ignore", "inherit", "inherit"] });
  for (let i = 0; ; i++) { try { await fetch(ORIGIN); break; } catch (e) { if (i > 100) throw e; await sleep(100); } }
  browser = await chromium.launch();
  let bad = 0, n = 0;
  for (const [name, fn] of Object.entries(T)) {
    if (!filter.test(name)) continue;
    n++; S.reset(); S.delay = 0; const t = await tab(fn.size); const at = Date.now();
    try { await fn(t); eq(t.page.errors, [], "page errors"); console.log(`PASS ${name} (${((Date.now() - at) / 1000).toFixed(1)} s)`); }
    catch (e) { bad++; console.log(`FAIL ${name}: ${e.message}`); if (process.env.SHOTS) await t.page.screenshot({ path: path.join(process.env.SHOTS, `fail-${name.slice(0, 3)}.png`) }).catch(() => {}); }
    await t.ctx.close();
    for (const left of fs.readdirSync(DIR)) fs.rmSync(path.join(DIR, left), { recursive: true });
  }
  await browser.close(); app.kill(); S.server.closeAllConnections(); S.server.close(); fs.rmSync(DIR, { recursive: true, force: true });
  console.log(`${n - bad} passed, ${bad} failed`);
  process.exit(bad ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(2); });
