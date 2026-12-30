# Working on QFieldSync

A QFieldSync checkout runs inside QGIS with an isolated profile, connected to a QFieldCloud of the deployment.

```sh
qft --json deployment ensure fix qfieldsync=.     # this checkout, the host QGIS, the latest QFieldCloud release
qft --json deployment ensure ref qfieldsync=git   # the default branch of QFieldSync, to compare
```

- `worktree:` symlinks the plugin folder into the profile: edits are live **after a QGIS restart**. A headless
  script started with `qft deployment run` starts a fresh QGIS, so it always sees the current code.
- The profile already holds an authentication configuration for the test account
  (`$QFT_QFIELDSYNC_AUTHCFG`) and the server URL; `remember_me: true` logs the plugin in at startup.
- Drive QGIS headless: `qft --json deployment run NAME --timeout 10m -- qgis --code DIR/scratch/check.py`
  (without a display it uses `xvfb-run`). The script can import
  `qfieldsync` and `libqfieldsync`, and read `QFT_QFIELDCLOUD_URL`, `QFT_QFIELDCLOUD_TOKEN`. **QGIS stays open
  after a `--code` script**: end it with `print(…, flush=True)` then `os._exit(0)` (non-zero on failure), or the
  run lasts until its timeout.
- Against QFieldCloud master instead of the latest release: add the word `qfieldcloud=git`.
- A human wants to look: `qft deployment launch NAME qgis` (needs a display).

Details: `qft docs components/qfieldsync`, `qft docs components/qgis`, `qft docs environment`.
