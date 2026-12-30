# Component `qgis`

QGIS Desktop with an isolated **profile** per deployment: `<deployment>/qgis` is the deployment's profiles path
and `<deployment>/qgis/profiles/default` the profile (QGIS always maps `QGIS_CUSTOM_CONFIG_PATH` to `default`,
which keeps the headless seeding and the desktop application on the same files). The profile is where
QFieldSync and extra plugins are installed and where the QFieldCloud connection is configured.

## Version sources

| Source | Backend | Notes |
|---|---|---|
| `host` (default) | `qgis-host` | `/usr/bin/qgis --profiles-path <deployment>/qgis --profile default`. Profile seeding uses the system Python with `PYTHONPATH=/usr/share/qgis/python`. |
| `docker:<tag>` | `qgis-docker` | `qft-qgis:<tag>`, built once from `qgis/qgis:<tag>` plus `libxcb-cursor0` (the published image targets CI and cannot open a display as is). The container shares the host network — so an SSH-forwarded `localhost:N.0` display and the deployment's QFieldCloud URL work unchanged — runs as your user, and mounts your home, the testbed home, the cache and any worktree at their own paths. |

## Headless runs

Scripts drive QGIS with `--code`, from an SSH session or CI where there is no display:

```sh
qft deployment run NAME -- qgis --nologo --code ./check.py
```

`qgis` is the launcher `<deployment>/bin/qgis`, which also works on its own.

- `docker:<tag>`: without `DISPLAY`, QGIS runs with the Qt platform `offscreen`; the launcher allocates a TTY only when it has one. The script sees the caller's
  `QFT_*` variables (`qft deployment run` sets them) and those listed in `QFT_FORWARD_ENV=FOO,BAR`; other
  variables stay outside the container. The container sees your home, the testbed home, the cache, the worktrees,
  the current directory and the directory of the `--code` script, each at its own path. QGIS starts in the current
  directory. Write outputs in one of these directories: the container does not share the others, such as `/tmp`.
  QGIS runs behind an init process (`--init`), so killing the launcher (a `timeout`, Ctrl-C) stops it; its
  containers carry the labels `qft.deployment=<name>` and `qft.component=qgis`, and `qft deployment stop|remove`
  remove any that are left.
- `host`: QGIS Desktop refuses to start without a display, whatever `QT_QPA_PLATFORM` says. When neither
  `DISPLAY` nor `WAYLAND_DISPLAY` is set, the launcher runs QGIS under `xvfb-run -a` (package `xvfb`); without
  it, the launcher stops with a hint. `qft doctor` reports `xvfb-run`.

## Qt platform

`qgis.platform` sets the Qt platform plugin QGIS starts with — what decides between X11 and Wayland, and with them
the behaviour of dialogs, focus, modality, `showEvent` and native file dialogs:

| `platform` | `host` | `docker:<tag>` |
|---|---|---|
| `session` (default) | follows the desktop session (Wayland on recent GNOME and KDE) | `xcb` (the container only reaches X11); `offscreen` without `DISPLAY` |
| `xcb` | X11, through XWayland on a Wayland desktop | X11 |
| `wayland` | Wayland | refused |
| `offscreen` | no window, for scripts | no window, for scripts |

It is the launcher's default `QT_QPA_PLATFORM`: the caller's own `QT_QPA_PLATFORM` still wins, so
`QT_QPA_PLATFORM=offscreen <deployment>/bin/qgis --code …` keeps working. `qft deployment show` lists the
platform, `qft deployment launch NAME qgis` prints it, and `qft doctor` shows the desktop session and whether
XWayland is available. Setting both `platform` and `env.QT_QPA_PLATFORM` is refused.

## Launcher

`qft deployment launch <name> qgis` runs `<deployment>/bin/qgis`, which sets `QGIS_AUTH_PASSWORD_FILE` (so the
authentication database opens without a prompt) and the extra `env` from the spec. The host launcher first drops the
caller's virtualenv (`VIRTUAL_ENV`, `PYTHONHOME`, the venv's `bin` on `PATH`), so QGIS keeps its system Python and
PyQt when started through `uv run qft`.

## Extra plugins

```yaml
qgis:
  plugins:
    - zip: https://plugins.qgis.org/plugins/qgis_swiss_locator/version/4.0.3/download/
    - path: ~/src/some-plugin/plugin_dir
```

Zips are downloaded to the cache and extracted into the profile; paths are symlinked. Both are enabled in the
profile's settings file — `QGIS/QGIS3.ini` for QGIS 3, `QGIS/QGIS4.ini` for QGIS 4, which is why the seed script
is told the QGIS version.

## Facts

`launcher`, `profile`, `version`, `backend`.
