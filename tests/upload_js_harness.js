// Runs web/upload.js in node with a stand-in for Uppy, the DOM and fetch,
// and prints which signer operation each Uppy request is sent to.
"use strict";
const fs = require("fs");
const path = process.argv[2];
const calls = [];
const events = [];
let s3opts = null;
const handlers = {};
class FakeUppy {
  constructor(opts) { this.opts = opts; }
  use(plugin, opts) { if (plugin === "AwsS3") s3opts = opts; return this; }
  on(name, fn) { handlers[name] = fn; }
  addPreProcessor() {}
  getFile() { return null; }
}
const el = { appendChild() {}, dispatchEvent(e) { events.push(e); } };
global.window = { addEventListener() {}, removeEventListener() {}, Uppy: { Uppy: FakeUppy, AwsS3: "AwsS3", Dashboard: "Dashboard", DragDrop: "DragDrop", StatusBar: "StatusBar" } };
global.document = { querySelector: () => el, createElement: () => ({ setAttribute() {} }) };
global.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init.detail; } };
global.fetch = (url, init) => {
  calls.push({ url, body: JSON.parse(init.body) });
  const op = url.split("/").pop();
  const acl = op === "put" || op === "create" ? { headers: { "x-amz-acl": "private" } } : {};
  return Promise.resolve({ ok: true, json: () => Promise.resolve({ url: "signed", key: "p/k", size: 9, sizeSig: "S", ...acl }) });
};
eval(fs.readFileSync(path, "utf8"));
window.FileUpload.mount("#drop", { endpoint: "/uploads/T/s3/" });
const file = { id: "uppy-a/pdf-1", name: "a.pdf", type: "application/pdf", size: 5 };
const key = s3opts.generateObjectKey(file);
(async () => {
  const sent = {};
  sent.put = await s3opts.signRequest({ method: "PUT", key });
  sent.create = await s3opts.signRequest({ method: "POST", key });
  sent.part = await s3opts.signRequest({ method: "PUT", key: "p/k", uploadId: "U", partNumber: 2 });
  await s3opts.signRequest({ method: "GET", key: "p/k", uploadId: "U" });
  await s3opts.signRequest({ method: "POST", key: "p/k", uploadId: "U" });
  await s3opts.signRequest({ method: "DELETE", key: "p/k", uploadId: "U" });
  let refused = false;
  try { await s3opts.signRequest({ method: "DELETE", key }); } catch (e) { refused = true; }
  handlers["upload-success"](file, { body: { key: "p/k" } });
  global.fetch = () => Promise.resolve({ ok: false, json: () => Promise.resolve({ error: "too_large" }) });
  const said = [];
  for (const messages of [undefined, { too_large: "That file is too big." }]) {
    window.FileUpload.mount("#drop", { endpoint: "/uploads/T/s3", messages });
    s3opts.generateObjectKey(file);
    try { await s3opts.signRequest({ method: "PUT", key }); } catch (e) { said.push([e.reason, e.message]); }
  }
  await new Promise((r) => setTimeout(r, 5)); // done comes once Uppy has let go of the file
  console.log(JSON.stringify({
    calls, refused, events, said,
    // What Uppy's send() spreads into the request's headers.
    headers: Object.fromEntries(Object.entries(sent).map(([k, v]) => [k, v.headers || {}])),
    multipartSmall: s3opts.shouldUseMultipart({ size: 100 * 1024 * 1024 }),
    multipartBig: s3opts.shouldUseMultipart({ size: 100 * 1024 * 1024 + 1 }),
  }));
})();
