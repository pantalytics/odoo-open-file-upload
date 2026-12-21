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

  function post(endpoint, op, body, messages) {
    return fetch(endpoint.replace(/\/$/, "") + "/" + op, {
      method: "POST",
      credentials: "same-origin",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(body),
    }).then(function (resp) {
      return resp.json().then(
        function (data) {
          if (!resp.ok) {
            var reason = data.error || "refused";
            var err = new Error((messages && messages[reason]) || reason);
            err.reason = reason;
            throw err;
          }
          return data;
        },
        function () {
          var err = new Error("bad_response");
          err.reason = "bad_response";
          throw err;
        }
      );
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
   *   messages            {reason: text}: what a person reads when the signer
   *                       refuses, e.g. {too_large: "That file is too big."};
   *                       without one Uppy shows the reason word (optional)
   *   locale              an Uppy locale object (optional)
   *   uppy                extra options for the Uppy core (optional)
   *   dashboard           extra options for Uppy's Dashboard, e.g.
   *                       {theme: "auto"} (optional)
   *
   * Returns the Uppy instance. Emits on `target`, bubbling:
   *   file-upload:done   detail {key, name, size}
   *   file-upload:error  detail {name, reason}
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
    var PART_SIZE = 8 * MB;
    var sizes = new Map(); // S3 key -> {size, sizeSig} from create
    var mode = opts.mode || "dashboard";
    var files = new Map(); // requested key (the Uppy file id) -> file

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

    uppy.use(U.AwsS3, {
      shouldUseMultipart: function (file) {
        return (file.size || 0) > threshold;
      },
      // Each part URL is signed for exactly this length (signer.PART_SIZE).
      getChunkSize: function () {
        return PART_SIZE;
      },
      generateObjectKey: function (file) {
        files.set(file.id, file);
        return file.id;
      },
      signRequest: function (req) {
        var endpoint = opts.endpoint;
        if (req.uploadId == null) {
          if (req.method !== "PUT" && req.method !== "POST") {
            return Promise.reject(new Error("unsupported"));
          }
          var file = files.get(req.key);
          if (!file) return Promise.reject(new Error("unknown file"));
          return post(
            endpoint,
            req.method === "PUT" ? "put" : "create",
            { name: file.name, type: file.type || "application/octet-stream", size: file.size },
            opts.messages
          ).then(function (signed) {
            // Returned as is: Uppy sends `signed.headers` with the request.
            // They hold `x-amz-acl: private`, which the URL signs; without it
            // the bucket refuses the request.
            // create answers the sealed size every part request must carry.
            if (signed && signed.sizeSig) sizes.set(signed.key, signed);
            return signed;
          });
        }
        var body = { key: req.key, uploadId: req.uploadId };
        if (req.method === "PUT") {
          var sealed = sizes.get(req.key);
          if (!sealed) return Promise.reject(new Error("unknown upload"));
          body.partNumber = req.partNumber;
          body.size = sealed.size;
          body.sizeSig = sealed.sizeSig;
          return post(endpoint, "part", body, opts.messages);
        }
        var op = { GET: "list", POST: "complete", DELETE: "abort" }[req.method];
        if (!op) return Promise.reject(new Error("unsupported"));
        return post(endpoint, op, body, opts.messages);
      },
    });

    uppy.on("upload-success", function (file, response) {
      files.delete(file.id);
      var key = response && response.body && response.body.key;
      if (key) sizes.delete(key);
      el.dispatchEvent(
        new CustomEvent("file-upload:done", {
          bubbles: true,
          detail: { key: key, name: file.name, size: file.size },
        })
      );
    });
    uppy.on("upload-error", function (file, error) {
      el.dispatchEvent(
        new CustomEvent("file-upload:error", {
          bubbles: true,
          detail: {
            name: file && file.name,
            reason: (error && (error.reason || error.message)) || "failed",
          },
        })
      );
    });
    return uppy;
  }

  window.FileUpload = { mount: mount };
})();
