# Getting started

## Install

```sh
uv tool install git+https://github.com/tristan0x/qfield-testbed@v0.3.0
# or, from a checkout:
uv sync && alias qft="uv run qft"
```

`qft doctor` tells you what this host can run:

```
✓  docker                 daemon reachable           qfieldcloud, qfield-android, qgis:docker
✓  docker compose         5.6.0                      qfieldcloud, qfield-android
✓  /dev/kvm               usable                     qfield-android
✓  gh                     authenticated              source:release, source:artifact, qfield-desktop
✓  qgis (host)            QGIS 4.2.3                 qgis:host
✓  display                :0                         qgis:gui, qfield-desktop
✗  xvfb-run               missing: needed only …     qgis:headless
✗  ios hosts              none configured            qfield-ios
✓  free disk for builds   34 GiB                     source:build

Can run: qfieldcloud, qgis:host, qgis:docker, qgis:gui, qfieldsync, qfield-android, qfield-desktop, …
Cannot run:
  qgis:headless: missing xvfb-run → install xvfb (it provides xvfb-run)
  qfield-ios: missing ios hosts → configure `ios_hosts` in the config, …
```

Only the rows needed by the components you use have to be green. The last part is the *capability matrix*:
each capability is a component (`qfieldcloud`, `qfield-android`…), a QGIS mode (`qgis:host`, `qgis:docker`,
`qgis:gui`, `qgis:headless`) or a version source (`source:release`, `source:artifact`, `source:git`,
`source:worktree`, `source:build`), with the checks it is missing and how to fix them. A script can require
the capabilities it needs — `qft doctor --require qfield-android --require source:build` exits 3 when one is
missing — and `qft --json doctor` returns the whole matrix.

Install the completion of your shell (bash, zsh or fish), then open a new shell:

```sh
qft --install-completion
```

Tab then proposes the deployments with their status, the components, their options and their versions. fish and zsh
also show what each proposal means. The proposals come from the disk only: qft lists the tags and branches it has
already fetched. In zsh, the first Tab after `qft` in a new shell only loads the completion: press Tab again.

## First deployment

```sh
qft deployment ensure smoke release
```

This registers a deployment named `smoke` and allocates a **slot** (a block of 100 host ports and a Docker
network). Then it brings the components up in order: QFieldCloud from the official images, a QGIS profile on the host
QGIS, and QFieldSync in that profile, logged in to the deployment's QFieldCloud with the test account. `release`
takes the latest release of each one.

```sh
qft deployment show smoke        # URLs, ports, credentials, revisions
qft deployment launch smoke qgis # QGIS with the profile; QFieldSync is already connected
qft deployment stop smoke
qft deployment start smoke
qft deployment remove smoke     # asks for confirmation; from a script (no terminal), add --yes
```

## Your own change

In your checkout, give the component a path as its version:

```sh
cd ~/src/qfieldsync-fix-806
qft deployment ensure fix qfieldsync=.
```

qft adds the components that QFieldSync needs: QGIS, and QFieldCloud at its latest release. Edits to the checkout are
visible on the next start. QFieldCloud rebuilds its images. QFieldSync is symlinked, so a QGIS restart is enough.

After the name come **words**, in any order:

| Word | Meaning |
|---|---|
| `qfieldsync=.` | the version of a component: a path, `release`, `git`, `release:v4.23.1`, `git:my-branch`… |
| `qfieldcloud.worker_replicas=2` | an option of a component ([all of them](spec.md#components)) |
| `release` or `git` | the *default source*: the version of every component that no other word sets, QGIS excepted; with no other component, QFieldCloud, QGIS and QFieldSync |

qft recognizes the checkout in the current directory and deploys it live, without a word for it: in a QFieldSync
checkout, `qft deployment ensure fix qfieldcloud=git` runs your code against the default branch of QFieldCloud. A
default source replaces the checkout, and qft says so. The checkout of another QGIS plugin has no other source: it
stays live, and qft says so too. `--no-detect` ignores the checkout.

Several deployments can run at once, each in its own slot. Deploy the default branch next to your change to compare:

```sh
qft deployment ensure ref qfieldsync=git
qft deployment run ref -- qgis --code ./check.py
qft deployment run fix -- qgis --code ./check.py
qft deployment remove ref fix
```

## Reproducing a bug

Bugs that depend on the window manager — dialogs shown twice, focus, modality, native file dialogs — can appear
under X11 and not under Wayland, or the reverse. opengisch/qfieldsync#753 (a folder picker opened twice) only
reproduces under X11. When such a bug does not reproduce, try the other platform before concluding:

```sh
qft deployment ensure repro-x11 -f spec.yaml qgis.platform=xcb
```

`qft deployment launch repro-x11 qgis` prints the platform in use.

## Scripting

`qft deployment run NAME -- CMD` runs a command with the deployment exposed as environment variables
(`QFT_QFIELDCLOUD_URL`, `QFT_QFIELDCLOUD_USERNAME`, `QFT_QFIELDCLOUD_PASSWORD`, `QFT_QFIELDCLOUD_TOKEN`,
`QFT_QGIS_LAUNCHER`, `QFT_QGIS_PROFILE`, `QFT_REVISION_<COMPONENT>`…); `qft deployment env NAME` prints them.
These are the same variables a bisect [test script](bisect.md) receives.

The command finds the launchers of the deployment first in its `PATH`: `qgis` is the QGIS of the deployment, with its
profile, and not the one of your session. Relative paths start from the current directory.

## Where things live

| What | Where |
|---|---|
| Deployments (spec, state, rendered files, QGIS profile, launchers) | `~/.local/share/qfield-testbed/deployments/<name>/` |
| Bisect sessions | `~/.local/share/qfield-testbed/bisect/<session>/` |
| Shared cache (git mirrors, checkouts, downloads, wheels) | `~/.cache/qfield-testbed/` |
| Global configuration | `~/.config/qfield-testbed/config.yaml` (`qft config show`) |

`QFT_HOME`, `QFT_CACHE_DIR` and `QFT_CONFIG` override these.

## Let qft suggest a spec

`qft deployment ensure` needs no spec file. Write one to keep, to share or to edit a deployment. In a checkout of QFieldSync, QFieldCloud, QField or a QGIS plugin — a fork or a worktree too — `qft spec suggest`
proposes a deployment that runs that checkout live and the rest from releases:

```sh
cd ~/src/qfieldsync-fix-806
qft spec suggest                       # the YAML, with why each choice was made as comments
qft spec suggest --need android --output spec.yaml && qft deployment ensure -f spec.yaml
```

| Checkout | Proposed |
|---|---|
| QFieldSync | `qfieldsync: worktree:<it>`, `qgis: host`, `qfieldcloud` at its latest release |
| QFieldCloud | `qfieldcloud: worktree:<it>`, `qgis: host`, `qfieldsync` at its latest release |
| QField | `qfield-android: build:<it>` (or the CI artifact of its branch when the disk is short), `qfieldcloud` |
| a QGIS plugin | `qgis: host` with the plugin installed from its folder |

`--need` adds what the task needs: `android`, `desktop` (QField apps from their latest release), `sync`
(QFieldCloud + QFieldSync), `worker` and `tls`. `release` and `master` are the default sources `release` and `git` of
`ensure`: they take every component, the checkout included, from its latest release or its default branch.
The proposal follows `qft doctor`: what this host cannot run is left out with a note, and a `--need`
it cannot meet exits 3 with how to fix it. Detection is best effort: the files of the checkout and the name of
its git remote; check the proposal before using it.

## From a script or an agent: `ensure`

`qft deployment ensure NAME` makes sure a deployment of that name exists and is ready, and returns it: it creates
and starts it the first time, reuses it afterwards (starting it if it was stopped), so a script can call it at
every run.

```sh
qft --json deployment ensure fix qfieldsync=.          # data.created tells which case it was
qft deployment ensure -f spec.yaml qfieldcloud.tls=true # a spec file, one value changed; the file gives the name
qft deployment ensure auto qfieldsync=.                # named after its spec: one deployment per spec
qft deployment ensure fix                              # the name alone: reuse `fix` as it is
```

`ensure` fails with exit 6 when the components are not ready after 20 minutes; `--timeout` changes this limit.

Two specs are the same deployment when every option matches and their `git:`/`artifact:` refs point to the same
commit — the name, the description and the host QGIS version don't count. `release` and `git` alone are resolved once,
when the deployment is created: a later `ensure` reuses the deployment even after a new release or a new commit.
`qft deployment show` gives the version they were resolved to. The same `ensure` with `--replace` recreates the
deployment if there is a new one. When a deployment of that name exists with another spec (`git:master` moved on, an
option changed), `ensure` refuses (exit 2) and shows the diff; pass `--replace` to recreate it, or pin a sha to keep
it stable.
