# Third-party notices

Locol Content AI is licensed under the GNU General Public License v3.0 — see
[LICENSE](./LICENSE) for the license text and [COPYRIGHT](./COPYRIGHT) for the
project's own copyright notice. This file records the third-party components distributed
**inside this repository** (vendored, not merely declared as dependencies), the
licenses they carry, and where each one sits in the tree.

Packages fetched at build time from npm (`FrontEnd/package-lock.json`) or PyPI
(`BackEnd/uv.lock`, `Web/uv.lock`) are not listed here; their licenses travel
with them in `node_modules/` and the resolved Python environment.

## A note on duplicated paths

`BackEnd/www/` is committed build output that mirrors `FrontEnd/src/`. Every
vendored file below therefore appears twice — once in the FrontEnd source tree
and once in the built assets that `BackEnd` serves. These are the same component,
not two, and each copy carries its own license file.

## Components

| Component | Version | License | Where |
|---|---|---|---|
| [Quill](https://quilljs.com/) | 2.0.2 | BSD-3-Clause | `FrontEnd/src/includes/vendor/`, `BackEnd/www/includes/vendor/` |
| [stencil-quill](https://github.com/KillerCodeMonkey/stencil-quill) | 11.0.0 | MIT | `FrontEnd/` — `src/components/`, and the project scaffolding |

---

### Quill — BSD-3-Clause

Rich-text editor, vendored as a prebuilt bundle and stylesheet.

- Files: `quill.js`, `quill.snow.css`
- In: `FrontEnd/src/includes/vendor/` and `BackEnd/www/includes/vendor/`
- License text: [`FrontEnd/src/includes/vendor/quill.LICENSE`](./FrontEnd/src/includes/vendor/quill.LICENSE)
  (and the identical copy at `BackEnd/www/includes/vendor/quill.LICENSE`)

```
Copyright (c) 2017-2024, Slab
Copyright (c) 2014, Jason Chen
Copyright (c) 2013, salesforce.com
All rights reserved.
```

Redistribution in source and binary form is permitted under the three BSD
conditions; see the license file for the full terms and warranty disclaimer.

---

### stencil-quill — MIT

`FrontEnd/` began as a checkout of stencil-quill, a Stencil.js web-component
wrapper around Quill. The upstream component library under
`FrontEnd/src/components/` is unmodified, and much of the project scaffolding
(`package.json`, `.github/`, `VENDOR_README.md`) is still upstream's.

- License text: [`FrontEnd/LICENSE`](./FrontEnd/LICENSE)
- Upstream README, retained: [`FrontEnd/VENDOR_README.md`](./FrontEnd/VENDOR_README.md)

```
MIT License

Copyright (c) 2018 Bengt Weiße
```

Locol's own code in that folder — `src/index.html` and the Locol files in
`src/includes/` (`auth.js`, `dynamic-*`, `grid-master.*`, `prompt-window.*`,
`quill-editor-window.js`) — is covered by this repository's GPLv3 license, not
by the MIT license above. The vendored Quill files that also live under
`src/includes/vendor/` are covered by their own license as listed here.
