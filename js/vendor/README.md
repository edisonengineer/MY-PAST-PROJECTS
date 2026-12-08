# Third-party libraries, hosted with the site

Copied unchanged from npm so the site doesn't load code from outside CDNs
(a hacked or changed CDN file could otherwise run on every page).

| File | npm package | Licence |
|---|---|---|
| model-viewer-3.5.0.min.js | @google/model-viewer@3.5.0 `dist/model-viewer.min.js` | Apache-2.0 |
| pdf-3.11.174.min.js | pdfjs-dist@3.11.174 `build/pdf.min.js` | Apache-2.0 |
| pdf.worker-3.11.174.min.js | pdfjs-dist@3.11.174 `build/pdf.worker.min.js` | Apache-2.0 |
| page-flip-2.0.7.browser.js | page-flip@2.0.7 `dist/js/page-flip.browser.js` | MIT |

To update one: `npm pack <package>@<version>`, copy the file in under a new
versioned name and change the path in the JS that loads it.
