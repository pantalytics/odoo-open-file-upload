// A strict S3 stand-in for the browser tests. Unlike moto it checks what a real
// bucket checks: the signature (its own SigV4, not the package's), the expiry,
// the clock, the signed Content-Length and ACL, CORS, part order, part size and
// ETags. It keeps sizes and MD5s, never the bytes, so many GB cost no disk.
"use strict";
const http = require("http");
const crypto = require("crypto");

const KEYS = { id: "AKTEST", secret: "SKTEST" };
const MIN_PART = 5 * 1024 * 1024;
const sha = (s) => crypto.createHash("sha256").update(s).digest("hex");
const hmac = (k, s) => crypto.createHmac("sha256", k).update(s).digest();
const enc = (s) => encodeURIComponent(s).replace(/[!'()*]/g, (c) => "%" + c.charCodeAt(0).toString(16).toUpperCase());
// Entities as Ceph and AWS may write them: numeric for quotes and beyond ASCII.
const esc = (s) => Array.from(s).map((c) => (/[&<>"']/.test(c) || c > "~" ? `&#${c.codePointAt(0)};` : c)).join("");
const parseDate = (s) => Date.parse(s.replace(/(....)(..)(..)T(..)(..)(..)Z/, "$1-$2-$3T$4:$5:$6Z"));

function makeBucket(origin) {
  const S = { objects: new Map(), uploads: new Map(), log: [], faults: [], skew: 0, inflight: 0, bytes: 0, aborted: [] };
  S.reset = () => { S.objects.clear(); S.uploads.clear(); S.log = []; S.faults = []; S.skew = 0; S.bytes = 0; S.aborted = []; };
  S.count = (op) => S.log.filter((l) => l.op === op).length;

  function verify(req, u) {
    const q = [...u.searchParams];
    const query = u.searchParams.has("X-Amz-Signature");
    let signed, sig, date, scope, hash;
    if (query) {
      signed = u.searchParams.get("X-Amz-SignedHeaders"); sig = u.searchParams.get("X-Amz-Signature");
      date = u.searchParams.get("X-Amz-Date"); scope = u.searchParams.get("X-Amz-Credential").split("/").slice(1).join("/");
      hash = "UNSIGNED-PAYLOAD";
    } else {
      const m = /Credential=[^/]+\/(\S+), SignedHeaders=(\S+), Signature=(\S+)/.exec(req.headers.authorization || "");
      if (!m) return [403, "AccessDenied"];
      [, scope, signed, sig] = m; date = req.headers["x-amz-date"]; hash = req.headers["x-amz-content-sha256"];
    }
    const names = signed.split(";");
    for (const n of Object.keys(req.headers)) if (n.startsWith("x-amz-") && !names.includes(n)) return [403, "AccessDenied"];
    const cq = q.filter(([k]) => k !== "X-Amz-Signature").map(([k, v]) => [enc(k), enc(v)]).sort((a, b) => (a[0] < b[0] ? -1 : 1)).map((p) => p.join("=")).join("&");
    const canon = [req.method, u.pathname, cq, names.map((n) => `${n}:${String(req.headers[n] ?? "").trim()}\n`).join(""), signed, hash].join("\n");
    const [day, region] = scope.split("/");
    let k = hmac("AWS4" + KEYS.secret, day);
    for (const s of [region, "s3", "aws4_request"]) k = hmac(k, s);
    if (hmac(k, ["AWS4-HMAC-SHA256", date, scope, sha(canon)].join("\n")).toString("hex") !== sig) return [403, "SignatureDoesNotMatch"];
    const now = Date.now() + S.skew, at = parseDate(date);
    if (at - now > 15 * 60e3 || (!query && now - at > 15 * 60e3)) return [403, "RequestTimeTooSkewed"];
    if (query && now > at + 1000 * Number(u.searchParams.get("X-Amz-Expires"))) return [403, "AccessDenied"];
    return null;
  }

  function opOf(req, u) {
    const p = u.searchParams, key = decodeURIComponent(u.pathname.replace(/^\/uploads\/?/, ""));
    if (!key) return ["listObjects", key];
    if (p.has("uploads")) return ["create", key];
    if (p.has("uploadId")) return [{ PUT: "part", GET: "listParts", POST: "complete", DELETE: "abort" }[req.method], key];
    return [{ PUT: "put", GET: "get", HEAD: "head", DELETE: "delete" }[req.method], key];
  }

  const server = http.createServer((req, res) => {
    const u = new URL(req.url, "http://127.0.0.1");
    const cors = req.headers.origin === origin ? { "access-control-allow-origin": origin, "access-control-expose-headers": "ETag" } : {};
    const say = (status, body = "", headers = {}) => {
      if (res.destroyed || res.headersSent) return;
      res.writeHead(status, { "content-type": "application/xml", "content-length": Buffer.byteLength(body), ...cors, ...headers });
      res.end(req.method === "HEAD" ? undefined : body);
    };
    const fail = (status, code) => say(status, `<?xml version="1.0"?><Error><Code>${code}</Code><Message>secret detail of the bucket</Message></Error>`);
    if (req.method === "OPTIONS") {
      return say(200, "", { "access-control-allow-methods": "GET,PUT,POST,DELETE,HEAD", "access-control-allow-headers": req.headers["access-control-request-headers"] || "", "access-control-max-age": "3600" });
    }
    const [op, key] = opOf(req, u);
    const part = Number(u.searchParams.get("partNumber")) || undefined;
    const entry = { op, key, part, at: Date.now(), browser: !!req.headers.origin, agent: req.headers["user-agent"] };
    S.log.push(entry);
    const fault = S.faults.find((f) => f.op === op && (f.part == null || f.part === part) && f.times !== 0 && !(f.skip && f.skip-- > 0));
    if (fault && fault.times != null) fault.times--;
    if (fault && fault.drop === "before") { entry.dropped = true; return req.socket.destroy(); }
    const bad = verify(req, u);
    if (bad) { entry.refused = bad[1]; req.resume(); return req.on("end", () => fail(...bad)); }
    if (fault && fault.status) { entry.refused = fault.code; req.resume(); return req.on("end", () => (fault.html ? say(fault.status, "<html>busy</html>", { "content-type": "text/html" }) : fail(fault.status, fault.code))); }
    const md5 = crypto.createHash("md5");
    let size = 0, small = [];
    S.inflight++;
    res.on("close", () => S.inflight--);
    req.on("data", (c) => {
      size += c.length; S.bytes += c.length; md5.update(c);
      if (op === "complete") small.push(c);
      if (fault && fault.drop === "middle" && size > (fault.bytes || 1e6)) { entry.dropped = true; req.socket.destroy(); }
    });
    req.on("end", () => {
      if (entry.dropped) return;
      const etag = `"${md5.digest("hex")}"`;
      const go = () => {
        const answer = handle(op, key, part, size, etag, Buffer.concat(small).toString(), u, req);
        if (fault && fault.drop === "after") { entry.dropped = true; return req.socket.destroy(); }
        if (answer[2]) fail(answer[0], answer[2]); else say(answer[0], answer[1], answer[3]);
      };
      const wait = S.delay || (fault && fault.delay) || 0;
      if (wait) setTimeout(go, wait); else go();
    });
  });

  function handle(op, key, part, size, etag, body, u, req) {
    const id = u.searchParams.get("uploadId"), up = S.uploads.get(id);
    if (["part", "listParts", "complete", "abort"].includes(op) && (!up || up.key !== key)) return [404, "", "NoSuchUpload"];
    if (op === "put") {
      if (req.headers["x-amz-acl"] !== "private") return [403, "", "AccessDenied"];
      S.objects.set(key, { size, md5s: [etag], type: req.headers["content-type"] }); return [200, "", null, { etag }];
    }
    if (op === "create") {
      const nid = "u" + crypto.randomBytes(6).toString("hex"); S.uploads.set(nid, { key, parts: new Map() });
      return [200, `<?xml version="1.0"?><InitiateMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Bucket>uploads</Bucket><Key>${esc(key)}</Key><UploadId>${nid}</UploadId></InitiateMultipartUploadResult>`];
    }
    if (op === "part") { up.parts.set(part, { size, etag }); return [200, "", null, { etag }]; }
    if (op === "listParts") {
      const marker = Number(u.searchParams.get("part-number-marker") || 0), max = Math.min(1000, Number(u.searchParams.get("max-parts") || 1000));
      const all = [...up.parts].sort((a, b) => a[0] - b[0]).filter(([n]) => n > marker), some = all.slice(0, max);
      return [200, `<?xml version="1.0"?><ListPartsResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>${all.length > max}</IsTruncated>${all.length > max ? `<NextPartNumberMarker>${some.at(-1)[0]}</NextPartNumberMarker>` : ""}${some.map(([n, p]) => `<Part><PartNumber>${n}</PartNumber><ETag>&quot;${p.etag.slice(1, -1)}&quot;</ETag><Size>${p.size}</Size></Part>`).join("")}</ListPartsResult>`];
    }
    if (op === "complete") {
      const list = [...body.matchAll(/<PartNumber>(\d+)<\/PartNumber><ETag>([^<]*)<\/ETag>/g)].map((m) => [Number(m[1]), m[2].replace(/&quot;|"/g, "")]);
      if (!list.length) return [400, "", "MalformedXML"];
      let last = 0, total = 0; const md5s = [];
      for (const [i, [n, e]] of list.entries()) {
        const p = up.parts.get(n);
        if (n <= last) return [400, "", "InvalidPartOrder"];
        if (!p || p.etag !== `"${e}"`) return [400, "", "InvalidPart"];
        if (i < list.length - 1 && p.size < MIN_PART) return [400, "", "EntityTooSmall"];
        last = n; total += p.size; md5s.push(p.etag);
      }
      S.uploads.delete(id); S.objects.set(key, { size: total, md5s, parts: list.length });
      return [200, `<?xml version="1.0"?><CompleteMultipartUploadResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><Location>http://127.0.0.1/uploads/x</Location><Bucket>uploads</Bucket><Key>${esc(key)}</Key><ETag>&quot;x-${list.length}&quot;</ETag></CompleteMultipartUploadResult>`];
    }
    if (op === "abort") { S.uploads.delete(id); S.aborted.push(id); return [204, ""]; }
    if (op === "listObjects") {
      const pre = u.searchParams.get("prefix") || "";
      return [200, `<ListBucketResult xmlns="http://s3.amazonaws.com/doc/2006-03-01/"><IsTruncated>false</IsTruncated>${[...S.objects].filter(([k]) => k.startsWith(pre)).map(([k, o]) => `<Contents><Key>${esc(k)}</Key><Size>${o.size}</Size></Contents>`).join("")}</ListBucketResult>`];
    }
    if (op === "head") { const o = S.objects.get(key); return o ? [200, "", null, { "content-length": o.size }] : [404, "", "NoSuchKey"]; }
    if (op === "delete") { S.objects.delete(key); return [204, ""]; }
    return [501, "", "NotImplemented"];
  }
  S.server = server;
  return S;
}
module.exports = { makeBucket };
