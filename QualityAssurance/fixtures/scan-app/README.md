# scan-app (QA fixture)

A deliberately out-of-date app for `tests/test_my_apps.py`. `package-lock.json` pins
`lodash` 4.17.20, which has known high-severity problems fixed in 4.17.21, so a code
scanner such as Trivy always has something to report. Nothing here runs or is
installed. Keep it tiny: the scan reads the whole folder.
