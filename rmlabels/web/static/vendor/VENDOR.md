# Vendored browser libraries

Static copies of third-party browser code, served as-is (no build step).

| file | library | version | source | sha256 | licence |
|------|---------|---------|--------|--------|---------|
| `interact.min.js` | interact.js | 1.10.29 | https://cdn.jsdelivr.net/npm/interactjs@1.10.29/dist/interact.min.js | 23253ceb2b0c9769261937425c21e54a2933ddb53d931d02a595de479dc71dc4 | MIT, Copyright (c) 2012-present Taye Adeyemi |
| `interact.LICENSE` | interact.js | 1.10.29 | https://cdn.jsdelivr.net/npm/interactjs@1.10.29/LICENSE | e805e2367aed149858263a4ae0a62168146af837a9ba3095aa01d02c8559e7fe | MIT (licence text for `interact.min.js`) |

To update a library: re-download the file from its source URL with `curl -fsSL`,
verify it, replace the file, update the version, URL and sha256 on its row here,
then run `uv run pytest -q tests/test_vendor.py`.
