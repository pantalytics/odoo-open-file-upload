/*
 * odoo-open-file-upload: the drop zone. MIT licence.
 *
 * Load the vendored Uppy bundle first (it defines window.Uppy), then this file:
 *
 *   <link rel="stylesheet" href="/uploads/assets/vendor/uppy/uppy.min.css">
 *   <link rel="stylesheet" href="/uploads/assets/upload.css">
 *   <script src="/uploads/assets/vendor/uppy/uppy.min.js"></script>
 *   <script src="/uploads/assets/upload.js"></script>
 *   <div id="drop"></div>
 *   <script>
 *     FileUpload.mount("#drop", { endpoint: "/uploads/" + token + "/s3" });
 *     document.addEventListener("file-upload:done", (e) => console.log(e.detail));
 *   </script>
 *
 * Every S3 request Uppy makes is signed by the product's server (signer.py);
 * the file's bytes go from the browser straight to the bucket.
 */
(function () {
  "use strict";

  var MB = 1024 * 1024;
  var PART_SIZE = 8 * MB; // signer.PART_SIZE
  var LIST_PARTS = 1000; // what one ListParts answers: a resume must see them all
  var RETRY_DELAYS = [1, 2, 5, 10, 20, 30, 60, 60, 60]; // seconds, about four minutes
  var RECORD = "file-upload:"; // localStorage: where an unfinished upload is

  // What a person reads. `reason` stays the fixed word; options.messages wins.
  var STOPPED = "The upload stopped. Try again.";
  var RELOAD = "This page is out of date. Reload it and choose the file again.";
  var MESSAGES = {
    expired: RELOAD,
    bad_signature: RELOAD,
    malformed: RELOAD,
    too_large: "The file is too large.",
    over_budget: "There is no room left for this file.",
    storage_full: "The storage is full. Try again later.",
    unreachable: "There is no connection. Try again.",
    file_changed: "The file was changed or moved. Remove it and choose it again.",
    retrying: "Connection lost. The upload continues by itself.",
  };

  function failure(reason, messages, again) {
    var err = new Error((messages && messages[reason]) || MESSAGES[reason] || STOPPED);
    err.reason = reason;
    err.again = again; // worth another try
    return err;
  }

  function post(endpoint, op, body, messages) {
    return fetch(endpoint.replace(/\/$/, "") + "/" + op, {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    }).then(
      function (resp) {
        var busy = resp.status >= 500 || resp.status === 429 || resp.status === 408;
        return resp.json().then(
          function (data) {
            if (resp.ok) return data;
            var reason = (data && data.error) || "refused";
            // 502 is the bucket's answer: denied or refused will not change by asking again.
            throw failure(reason, messages, busy && reason !== "denied" && reason !== "refused");
          },
          function () {
            throw failure("bad_response", messages, busy);
          }
        );
      },
      function () {
        throw failure("unreachable", messages, true);
      }
    );
  }

  // Uppy's errors from the bucket as the package's words; S3's own text is for the log.
  function plain(error, messages) {
    if (error && error.reason) return error;
    var status = error && error.status;
    if (error && error.code === "NETWORK") return failure("unreachable", messages, true);
    if (typeof status === "number") {
      // Uppy reads the code only from exactly `application/xml`; the body has it always.
      var code = error.serviceCode || (/<Code>(\w+)<\/Code>/.exec(error.body || "") || [])[1];
      // No room in the bucket itself: MinIO's 507, Ceph's 403.
      if (status === 507 || code === "QuotaExceeded") return failure("storage_full", messages, false);
      // A 4xx that is about this one try: a slow line starved it, or two crossed.
      if (status === 408 || code === "RequestTimeout" || code === "OperationAborted") {
        return failure("bad_response", messages, true);
      }
      if (status === 404) return failure("not_found", messages, false);
      // 403 is also a URL that ran out while the laptop slept: sign again, twice at most.
      if (status === 401 || status === 403) return failure("denied", messages, 2);
      return failure(status < 500 && status !== 429 ? "refused" : "bad_response", messages, status >= 500 || status === 429);
    }
    if (error && /^\[s3mini\]/.test(error.message)) return failure("bad_response", messages, true);
    console.error("FileUpload:", error);
    return failure("failed", messages, false);
  }

  // The part size for a file: 8 MB, or whole MBs that keep it within one ListParts.
  function partSize(size) {
    return Math.max(PART_SIZE, Math.ceil(size / LIST_PARTS / MB) * MB);
  }

  // A file on disk that changed since it was chosen can no longer be read.
  function readable(data) {
    if (!data || !data.size || !data.slice) return Promise.resolve(true);
    return data
      .slice(0, 1)
      .arrayBuffer()
      .then(
        function () {
          return true;
        },
        function () {
          return false;
        }
      );
  }

  // What is in a file, by a sample: SHA-256 of its first, middle and last MB. Size
  // and date alone are the same for two copies made by a script. Null when it cannot
  // be told (no crypto.subtle on plain http): then an upload is not remembered.
  function sample(data) {
    if (!data || !data.slice || !window.crypto || !window.crypto.subtle) return Promise.resolve(null);
    var middle = Math.floor(data.size / 2);
    var pieces = [data.slice(0, MB), data.slice(middle, middle + MB), data.slice(Math.max(0, data.size - MB))];
    return new Blob(pieces)
      .arrayBuffer()
      .then(function (bytes) {
        return window.crypto.subtle.digest("SHA-256", bytes);
      })
      .then(
        function (hash) {
          return Array.from(new Uint8Array(hash), function (b) {
            return b.toString(16).padStart(2, "0");
          }).join("");
        },
        function () {
          return null;
        }
      );
  }

  // Is a remembered upload whole, and of this very file?
  function matches(was, file, mark) {
    return (
      !!was &&
      typeof was.key === "string" &&
      typeof was.uploadId === "string" &&
      typeof was.sizeSig === "string" &&
      was.size === file.size &&
      (was.partSize === undefined ? PART_SIZE : was.partSize) === partSize(file.size) &&
      was.mark === mark
    );
  }

  // Where an unfinished multipart upload is, so the same file chosen after a
  // reload goes on from there. Storage can be off (private mode): then it does not.
  var records = {
    name: function (file) {
      var data = file.data || {};
      if (!data.lastModified) return null;
      var path = (file.meta && file.meta.relativePath) || file.name;
      return RECORD + [file.size, data.lastModified, path].join("|");
    },
    get: function (name) {
      try {
        return JSON.parse(localStorage.getItem(name));
      } catch (e) {
        return null;
      }
    },
    set: function (name, value) {
      try {
        localStorage.setItem(name, JSON.stringify(value));
      } catch (e) {
        /* full or off */
      }
    },
    drop: function (name) {
      try {
        localStorage.removeItem(name);
      } catch (e) {
        /* off */
      }
    },
    // The bucket drops unfinished uploads after a day or so (ensure_rules).
    sweep: function () {
      try {
        Object.keys(localStorage).forEach(function (name) {
          if (name.indexOf(RECORD) !== 0) return;
          var record = records.get(name);
          if (!record || !(Date.now() - record.at < 7 * 24 * 3600e3)) records.drop(name);
        });
      } catch (e) {
        /* off */
      }
    },
  };

  // One tab at a time goes on with an upload: resolves to a release function,
  // or null when another tab has it (or the browser has no locks).
  function claim(name) {
    if (!navigator.locks) return Promise.resolve(null);
    return new Promise(function (resolve) {
      navigator.locks
        .request(name, { ifAvailable: true }, function (lock) {
          if (!lock) return resolve(null);
          return new Promise(function (release) {
            resolve(release);
          });
        })
        .catch(function () {
          resolve(null);
        });
    });
  }

  /**
   * Mount the drop zone on `target` (element or selector).
   *
   * options:
   *   endpoint            the signer's base URL, token included (required)
   *   mode                "dashboard" (default) or "dragdrop"
   *   multipartFrom       bytes; files larger go multipart (default 100 MB)
   *   maxFileSize         bytes, checked in the browser before asking (optional)
   *   maxTotalFileSize    bytes, the batch (optional)
   *   maxNumberOfFiles    (optional)
   *   allowedFileTypes    e.g. [".zip"] (optional)
   *   note                text under the drop zone (optional)
   *   messages            {reason: text}: what a person reads instead of the
   *                       built-in English, e.g. {too_large: "That file is too
   *                       big."}; `retrying` is shown while it tries again (optional)
   *   retryDelays         seconds between tries after a lost connection or a busy
   *                       server; [] gives up at once (default: about four minutes,
   *                       counted anew after every part that arrives)
   *   resume              false: do not remember an unfinished upload in
   *                       localStorage, so a reload starts over (default true)
   *   locale              an Uppy locale object (optional)
   *   uppy                extra options for the Uppy core (optional)
   *   dashboard           extra options for Uppy's Dashboard, e.g.
   *                       {theme: "auto"} (optional)
   *
   * Returns the Uppy instance; destroy() may be called in the handlers of done and
   * error, and keeps the parts of an upload that failed. Emits on `target`, bubbling:
   *   file-upload:done   detail {key, name, size, relativePath}; relativePath is
   *                      the path in a dropped folder, or null
   *   file-upload:waiting  detail {name, waiting, message}: true when a file waits
   *                      for the connection or a busy server, false when it goes
   *                      on, stops or is removed (message is then null)
   *   file-upload:error  detail {name, reason, message}, once it has given up on
   *                      a file; message is the sentence for people
   */
  function mount(target, options) {
    var U = window.Uppy;
    if (!U || !U.Uppy || !U.AwsS3) {
      throw new Error("FileUpload: load vendor/uppy/uppy.min.js first");
    }
    var opts = options || {};
    if (!opts.endpoint) throw new Error("FileUpload: endpoint is required");
    var el = typeof target === "string" ? document.querySelector(target) : target;
    if (!el) throw new Error("FileUpload: no element for target");
    var threshold = opts.multipartFrom == null ? 100 * MB : opts.multipartFrom;
    var delays = opts.retryDelays || RETRY_DELAYS;
    var said = opts.messages;
    var sealed = new Map(); // S3 key -> {id, size, sizeSig, partSize} from create
    var jobs = new Map(); // Uppy file id -> this mount's own state of that upload
    var mode = opts.mode || "dashboard";

    var coreOptions = Object.assign(
      {
        autoProceed: mode === "dragdrop",
        restrictions: {
          maxFileSize: opts.maxFileSize || null,
          maxTotalFileSize: opts.maxTotalFileSize || null,
          maxNumberOfFiles: opts.maxNumberOfFiles || null,
          allowedFileTypes: opts.allowedFileTypes || null,
        },
      },
      opts.locale ? { locale: opts.locale } : {},
      opts.uppy || {}
    );
    var uppy = new U.Uppy(coreOptions);

    if (mode === "dragdrop") {
      uppy.use(U.DragDrop, { target: el, note: opts.note || null });
      var bar = document.createElement("div");
      bar.className = "file-upload-status";
      el.appendChild(bar);
      uppy.use(U.StatusBar, { target: bar, hideAfterFinish: false });
    } else {
      uppy.use(
        U.Dashboard,
        Object.assign(
          {
            target: el,
            inline: true,
            width: "100%",
            height: opts.height || 420,
            note: opts.note || null,
            proudlyDisplayPoweredByUppy: false,
          },
          opts.dashboard || {}
        )
      );
    }

    // One line under the drop zone for what went wrong: Uppy keeps the reason
    // behind a "?", and the one-step mode has no place for a refused file at all.
    var line = document.createElement("p");
    line.className = "file-upload-message";
    line.setAttribute("role", "status");
    el.appendChild(line);
    var waiting = (said && said.retrying) || MESSAGES.retrying;
    var told = null; // {id, text}: what went wrong, and with which file
    function show() {
      var some = Array.from(jobs.values()).some(function (mine) {
        return mine.waiting;
      });
      line.textContent = told ? told.text : some ? waiting : "";
    }
    function say(text, id) {
      told = text ? { id: id, text: text } : null;
      show();
    }
    function emit(name, detail) {
      el.dispatchEvent(new CustomEvent("file-upload:" + name, { bubbles: true, detail: detail }));
    }
    // The end of a file, once Uppy has let go of it: a page that calls destroy() in
    // its handler would otherwise have Uppy abort the upload, parts and all.
    function end(name, detail) {
      setTimeout(emit, 0, name, detail);
    }
    // A file waits for the line or a busy server, or no longer does.
    function hold(id, on) {
      var mine = jobs.get(id);
      if (!mine || !!mine.waiting === on) return;
      mine.waiting = on;
      mine.sent = null;
      show();
      emit("waiting", { name: mine.name, waiting: on, message: on ? waiting : null });
    }
    function busy() {
      return Object.keys(uppy.getState().currentUploads || {}).length > 0;
    }
    function dropped() {
      var uploads = uppy.getState().currentUploads || {};
      Object.keys(uploads).forEach(function (upload) {
        uploads[upload].fileIDs.forEach(function (id) {
          var file = uppy.getFile(id);
          if (!file || file.error || (file.progress && file.progress.uploadComplete)) return;
          job(id).name = file.name;
          hold(id, true);
        });
      });
    }
    function back() {
      Array.from(jobs.keys()).forEach(function (id) {
        hold(id, false);
      });
    }
    window.addEventListener("offline", dropped);
    window.addEventListener("online", back);
    function clearInfo() {
      uppy.setState({ info: [] });
    }

    records.sweep();

    function job(id) {
      if (!jobs.has(id)) jobs.set(id, { tries: 0, wait: null, key: null, record: null });
      return jobs.get(id);
    }

    function forget(id, dropRecord) {
      var mine = jobs.get(id);
      if (!mine) return;
      hold(id, false);
      jobs.delete(id);
      if (mine.key) sealed.delete(mine.key);
      if (mine.record && dropRecord) records.drop(mine.record);
      if (mine.release) mine.release();
    }

    // Before an upload starts: is this file one that was cut short earlier?
    function recall(id) {
      var file = uppy.getFile(id);
      var mine = job(id);
      if (opts.resume === false || !file || mine.asked || (file.size || 0) <= threshold) return null;
      mine.asked = true;
      var name = records.name(file);
      if (!name) return null;
      return claim(name).then(function (release) {
        if (!release) return;
        return sample(file.data).then(function (mark) {
          // Removed in the meantime, or nothing to know the file by next time.
          if (jobs.get(id) !== mine || !mark) return release();
          mine.record = name;
          mine.release = release;
          mine.mark = mark;
          var was = records.get(name);
          if (!matches(was, file, mark)) return records.drop(name);
          mine.key = was.key;
          mine.resumed = true;
          sealed.set(was.key, {
            id: id,
            size: was.size,
            sizeSig: was.sizeSig,
            partSize: was.partSize,
          });
          uppy.setFileState(id, { s3Multipart: { key: was.key, uploadId: was.uploadId } });
        });
      });
    }
    uppy.addPreProcessor(function (ids) {
      return Promise.all(ids.map(recall));
    });

    // After a failure the next request waits here, so Uppy keeps showing an
    // upload that is under way; the browser coming back online ends the wait.
    function ready(id) {
      var mine = jobs.get(id);
      if (!mine || !mine.wait) return Promise.resolve();
      return mine.wait.then(function () {
        var file = uppy.getFile(id);
        return readable(file && file.data).then(function (ok) {
          if (!ok) throw failure("file_changed", said, false);
        });
      });
    }

    function pause(seconds) {
      return new Promise(function (resolve) {
        function go() {
          clearTimeout(timer);
          window.removeEventListener("online", go);
          resolve();
        }
        var timer = setTimeout(go, seconds * 1000);
        window.addEventListener("online", go);
      });
    }

    uppy.use(U.AwsS3, {
      shouldUseMultipart: function (file) {
        return (file.size || 0) > threshold;
      },
      // Each part URL is signed for exactly this length (`partSize` in create).
      getChunkSize: function (file) {
        return partSize(file.size);
      },
      generateObjectKey: function (file) {
        job(file.id).file = file;
        return file.id;
      },
      signRequest: function (req) {
        var id = req.key;
        if (req.uploadId != null) id = (sealed.get(req.key) || {}).id;
        if (req.method === "DELETE") return sign(req); // the file is already gone from Uppy
        return ready(id).then(function () {
          return sign(req);
        });
      },
    });

    function sign(req) {
      var endpoint = opts.endpoint;
      if (req.uploadId == null) {
        if (req.method !== "PUT" && req.method !== "POST") {
          return Promise.reject(new Error("unsupported"));
        }
        var mine = jobs.get(req.key);
        var file = mine && mine.file;
        if (!file) return Promise.reject(new Error("unknown file"));
        var ask = {
          name: file.name,
          type: /^[\x20-\x7e]{1,255}$/.test(file.type || "") ? file.type : "application/octet-stream",
          size: file.size,
        };
        // The answer to a PUT got lost: send it to the same key, or the file is
        // stored, and counted, twice.
        if (req.method === "PUT" && mine.put) return Promise.resolve(mine.put);
        var length = partSize(file.size);
        if (req.method === "POST" && length !== PART_SIZE) ask.partSize = length;
        return post(endpoint, req.method === "PUT" ? "put" : "create", ask, said).then(function (signed) {
          // Returned as is: Uppy sends `signed.headers` with the request.
          // They hold `x-amz-acl: private`, which the URL signs; without it
          // the bucket refuses the request.
          // create answers the sealed size every part request must carry.
          mine.key = signed.key;
          if (req.method === "PUT") mine.put = signed;
          if (signed.sizeSig) sealed.set(signed.key, Object.assign({ id: req.key }, signed));
          return signed;
        });
      }
      var seal = sealed.get(req.key);
      var body = { key: req.key, uploadId: req.uploadId };
      if (req.method === "PUT") {
        if (!seal) return Promise.reject(new Error("unknown upload"));
        body.partNumber = req.partNumber;
        return post(endpoint, "part", withSize(body, seal), said);
      }
      var op = { GET: "list", POST: "complete", DELETE: "abort" }[req.method];
      if (!op) return Promise.reject(new Error("unsupported"));
      if (op !== "complete" || !seal) return post(endpoint, op, body, said);
      return post(endpoint, op, withSize(body, seal), said).then(function (signed) {
        if (!signed.done) return signed;
        // Joined already: the answer to an earlier complete was lost.
        var err = failure("not_found", said, false);
        err.done = true;
        throw err;
      });
    }

    function withSize(body, seal) {
      body.size = seal.size;
      body.sizeSig = seal.sizeSig;
      if (seal.partSize) body.partSize = seal.partSize;
      return body;
    }

    // Bytes move again: the wait is over, long before a big part or file is there.
    // The first number after a failure is what was there already.
    uppy.on("upload-progress", function (file, progress) {
      var mine = file && jobs.get(file.id);
      if (!mine || !mine.waiting || navigator.onLine === false) return;
      if (mine.sent != null && progress.bytesUploaded > mine.sent) hold(file.id, false);
      else mine.sent = progress.bytesUploaded;
    });

    // The first part that arrived: from here on there is something to go on from.
    uppy.on("s3-multipart:part-uploaded", function (file) {
      var mine = jobs.get(file.id);
      if (!mine) return;
      if (navigator.onLine !== false) hold(file.id, false);
      mine.tries = 0;
      mine.wait = null;
      var state = (uppy.getFile(file.id) || {}).s3Multipart;
      var seal = state && sealed.get(state.key);
      if (!mine.record || !seal || mine.recorded === state.uploadId) return;
      mine.recorded = state.uploadId;
      records.set(mine.record, {
        key: state.key,
        uploadId: state.uploadId,
        size: seal.size,
        sizeSig: seal.sizeSig,
        partSize: seal.partSize,
        mark: mine.mark,
        at: Date.now(),
      });
    });

    function again(id, seconds) {
      var mine = job(id);
      mine.wait = pause(seconds);
      mine.auto = true;
      clearInfo();
      uppy.retryUpload(id).catch(function () {});
    }

    function finished(id) {
      var key = jobs.get(id).key;
      uppy.setFileState(id, { error: null, s3Multipart: undefined });
      uppy.setState({ error: null });
      clearInfo();
      uppy.emit("upload-success", uppy.getFile(id), { status: 200, body: { key: key } });
    }

    uppy.on("upload-success", function (file, response) {
      var mine = jobs.get(file.id);
      // The key the signer gave; the one in S3's answer has been through XML.
      var key = (mine && mine.key) || (response && response.body && response.body.key);
      forget(file.id, true);
      end("done", {
        key: key,
        name: file.name,
        size: file.size,
        relativePath: (file.meta && file.meta.relativePath) || null,
      });
    });

    uppy.on("upload-error", function (file, error) {
      var why = plain(error, said);
      var id = file && file.id;
      var mine = id && uppy.getFile(id) && jobs.get(id);
      if (!mine) return tell(file, why);
      if (why.done) return finished(id);
      if (why.again !== true) mine.put = null; // refused: perhaps the URL ran out
      var state = uppy.getFile(id).s3Multipart;
      var gone = why.reason === "not_found";
      // Another person's, another secret's: what this browser remembered is no use here.
      var foreign = mine.resumed && (why.reason === "bad_key" || why.reason === "bad_request");
      if (state && (gone || foreign) && !mine.restarted) {
        mine.restarted = true;
        var seal = sealed.get(state.key);
        var ask = withSize({ key: state.key, uploadId: state.uploadId }, seal || {});
        (gone && seal ? post(opts.endpoint, "complete", ask, said) : Promise.resolve({}))
          .catch(function () {
            return {};
          })
          .then(function (signed) {
            if (jobs.get(id) !== mine || !uppy.getFile(id)) return;
            if (signed.done) return finished(id);
            sealed.delete(state.key);
            mine.key = null;
            mine.resumed = false;
            if (mine.record) records.drop(mine.record);
            uppy.setFileState(id, { s3Multipart: undefined });
            again(id, 0);
          });
        return;
      }
      var most = why.again === true ? delays.length : Math.min(why.again || 0, delays.length);
      if (mine.tries < most) {
        again(id, delays[mine.tries]);
        mine.tries += 1;
        mine.name = file.name;
        hold(id, true);
        return;
      }
      // Given up. Uppy's own Retry button, or the same file later, starts a new count.
      mine.tries = 0;
      mine.wait = null;
      mine.stopped = true;
      hold(id, false);
      uppy.setFileState(id, { error: why.message });
      uppy.setState({ error: why.message });
      clearInfo();
      say(file.name + ": " + why.message, id);
      tell(file, why);
    });

    uppy.on("upload-retry", function (file) {
      if (file) job(file.id).stopped = false;
    });
    uppy.on("upload", function (upload, files) {
      var mine = (files || []).map(function (file) {
        return job(file.id);
      });
      var auto = mine.length > 0 && mine.every(function (one) {
        return one.auto;
      });
      mine.forEach(function (one) {
        one.auto = false;
      });
      if (!auto) say(""); // a person started it, so what was said is old
    });
    ["retry-all", "cancel-all", "file-added"].forEach(function (name) {
      uppy.on(name, function () {
        say("");
      });
    });

    uppy.on("file-removed", function (file) {
      var mine = jobs.get(file.id);
      // Cancelled on the way: Uppy aborts it in the bucket. One that stopped by
      // itself stays there, for the same file chosen again.
      forget(file.id, !(mine && mine.stopped));
      if (told && told.id === file.id) say("");
    });

    function tell(file, why) {
      end("error", { name: file && file.name, reason: why.reason, message: why.message });
    }

    // Dashboard says itself why a file is refused; the one-step mode does not.
    // A product that listens for it tells the person in its own words.
    if (mode === "dragdrop") {
      var own = false;
      uppy.on("restriction-failed", function (file, error) {
        if (!own) say(error && error.message);
      });
      var on = uppy.on;
      uppy.on = function (name) {
        if (name === "restriction-failed") own = true;
        return on.apply(uppy, arguments);
      };
    }

    // Leaving the page stops an upload: let the browser ask first.
    function leaving(event) {
      if (!busy()) return;
      event.preventDefault();
      event.returnValue = "";
    }
    window.addEventListener("beforeunload", leaving);
    var destroy = uppy.destroy;
    uppy.destroy = function () {
      window.removeEventListener("beforeunload", leaving);
      window.removeEventListener("offline", dropped);
      window.removeEventListener("online", back);
      line.remove();
      return destroy.apply(uppy, arguments);
    };
    return uppy;
  }

  window.FileUpload = { mount: mount };
})();
