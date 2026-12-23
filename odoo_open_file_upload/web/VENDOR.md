# Vendored code

## Uppy

| | |
|---|---|
| Package | [`uppy`](https://www.npmjs.com/package/uppy) (the standalone bundle) |
| Version | 6.0.9 (its `@uppy/aws-s3` is 6.4.0) |
| Licence | MIT, Copyright (c) 2018 Transloadit: [`vendor/uppy/LICENSE`](vendor/uppy/LICENSE) |
| Files | `dist/uppy.min.js`, `dist/uppy.min.css` from the npm tarball, unchanged |
| Fetched | 2026-12-21 with `npm pack uppy@6.0.9` |

SHA-256:

```
6e7eee27a24570a2092bc2653bf5e9d1aafd55861add7f0a3b4d399a04751a34  vendor/uppy/uppy.min.js
7fc8a97ccab291075dfb7a556ab0afa013aed8f0a9fd5b20b5d97e43729311d4  vendor/uppy/uppy.min.css
```

The bundle includes libraries of its own: classnames, Compressor.js,
Cropper.js, tus-js-client and regenerator-runtime (MIT), and a function taken
from Polyglot.js (BSD-2-Clause). Their notices are kept in the comments at the
end of `uppy.min.js`.

The bundle is served by the product itself: no CDN at runtime.

To update: `npm pack uppy@<version>`, copy `package/dist/uppy.min.js`,
`package/dist/uppy.min.css` and `package/LICENSE` here, update this file, and
check `upload.js` against that version's `@uppy/aws-s3` (`signRequest`, the
request shapes in `s3-client/types.ts`, and that the `headers` it returns are
sent with the request: `x-amz-acl: private` is signed, so a request without it
fails). `tests/test_upload_js.py` pins that last part in the bundle. Then run
`node tools/e2e/run.cjs`: going on after a failure or a reload uses
`uppy.retryUpload` in `upload-error`, a preprocessor, and `file.s3Multipart`
(`{key, uploadId}`), which are Uppy's internals as much as its API.
