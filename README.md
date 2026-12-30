# qfield-testbed

![qfield-testbed: the QField stack, sandboxed](https://raw.githubusercontent.com/tristan0x/qfield-testbed/main/.github/social-preview.png)

Sandboxed, reproducible deployments of the QField stack — [QFieldCloud](https://github.com/opengisch/QFieldCloud),
QGIS with [QFieldSync](https://github.com/opengisch/qfieldsync), and [QField](https://github.com/opengisch/QField)
on Android, iOS or the desktop — at any combination of versions, wired together through a test account. Several
deployments run side by side. A **bisect** mode swaps one component's revision, `git bisect`-style, until it finds
the one that introduced a regression.

Typical questions it answers:

- *Does my QFieldSync worktree still sync against QFieldCloud `master`?*
- *Which QFieldCloud release broke project packaging in QFieldSync 4.22?*
- *Does QField 4.3.5 on Android log in to a QFieldCloud built from this pull request?*

The vocabulary used in the docs, the CLI and the code is defined once in the [glossary](docs/glossary.md).

## Quick start

Requirements: Linux, Docker with Compose v2, `git`, QGIS on the host (or Docker for `qgis: docker:<tag>`) with
`xvfb-run` to script it without a display, `/dev/kvm` for the Android emulator. To test a published QField
or QFieldSync release, or a QField commit or pull request through the build its CI made, you also need the
[`gh`](https://cli.github.com/) CLI logged in.

```sh
uv tool install git+https://github.com/tristan0x/qfield-testbed@v0.3.0  # or: uv sync && uv run qft …
qft doctor                                                           # what this host can run
qft deployment ensure smoke release                                  # QFieldCloud, QGIS, QFieldSync: latest releases
qft deployment show smoke                                            # URLs, ports, test account
qft deployment launch smoke qgis                                     # QGIS with the deployment's profile, logged in
qft deployment remove smoke
```

In a checkout, name the component to run from it. qft adds the components it needs, from their latest release:

```sh
qft deployment ensure fix qfieldsync=.                   # this QFieldSync checkout, live
qft deployment ensure ref qfieldsync=git                 # the default branch, to compare
qft deployment run fix -- qgis --code ./check.py         # a script in the QGIS of the deployment
qft deployment remove fix ref
```

`qft --install-completion` makes your shell propose names, components and versions.

A YAML **spec** describes a deployment you want to keep or share. `-f SPEC` deploys it. See `qft spec example` and
[docs/spec.md](docs/spec.md):

```yaml
name: fix-806
qfieldcloud:
  version: git:master
qgis:
  version: host
qfieldsync:
  version: worktree:~/src/github.com/opengisch/qfieldsync-fix-cloud-rm-806
qfield-android:
  version: release:v4.3.5
  device: "Samsung Galaxy S10"
```

Version sources: `release` (latest release), `git` (default branch), a path (your checkout), `release:<tag>` (official binaries/images), `git:<ref>` (built from a checkout),
`worktree:<path>` (your local checkout, edits picked up live), `artifact:<ref>` (the component's own CI
artifact), `build:<path>` (built locally with the component's scripts); QGIS uses `host` or `docker:<tag>`.

## Bisect

```sh
qft bisect start examples/bisect-qfieldcloud.yaml   # fixed components + the one that varies + the test
qft bisect run                                      # swaps revisions until the first bad one is found
qft bisect status                                   # verdicts so far; the report names the first bad revision
```

The test is a script (exit 0 = good, 125 = skip, anything else = bad — `git bisect run` semantics) receiving the
deployment as `QFT_*` environment variables, or `manual: true` to be prompted after each swap. See
[docs/bisect.md](docs/bisect.md).

## Components

| Component | Version sources | Runs | Verified |
|---|---|---|---|
| `qfieldcloud` | `release`, `git`, `worktree` | upstream compose stack, one project/network/port block per deployment | releases, concurrent deployments, worker jobs, bisect swaps |
| `qgis` | `host`, `docker:<tag>` | host QGIS or `qgis/qgis:<tag>` with an isolated profile | QGIS 4.2 host, 4.3 image |
| `qfieldsync` | `release`, `git`, `worktree` | plugin in the profile, logged in at startup | release zip, worktree with live edits |
| `qfield-android` | `release`, `artifact`, `build` | `budtmo/docker-android` emulator, app pre-configured | release APK on Android 14 |
| `qfield-desktop` | `release` | Linux AppImage with its own settings | release AppImage |
| `qfield-ios` | `build` | Xcode Simulator on a remote Mac over SSH | unit-tested only (needs a Mac) |

## Commands

| Command | Purpose |
|---|---|
| `qft doctor [--require KEY]` | Check Docker, KVM, `gh`, QGIS, display, `xvfb-run`, iOS hosts, free disk; tell which components and version sources this host can run |
| `qft docs [TOPIC]`, `qft spec schema` | The documentation and the spec JSON Schema of the installed version |
| `qft spec example [--minimal]`, `qft spec validate FILE`, `qft spec suggest [--need …]` | Help writing specs; propose one for the checkout you are in |
| `qft deployment add NAME [WORD…] [-f SPEC] [--start]` | Register a deployment and allocate its slot |
| `qft deployment ensure NAME [WORD…] [-f SPEC] [--replace]` | Create or reuse a ready deployment |
| `qft deployment list \| show \| start \| stop \| restart \| logs NAME`, `qft deployment remove NAME…` | Lifecycle |
| `qft deployment launch NAME qgis\|android\|ios\|qfield-desktop` | Open an interactive client |
| `qft deployment run NAME [--timeout T] -- CMD`, `qft deployment env NAME [--format F]` | Use the deployment from scripts ([`QFT_*` variables](docs/environment.md)) |
| `qft bisect start \| run \| next \| good \| bad \| skip \| status \| log \| reset` | Bisect sessions |
| `qft gc [--expired] [--orphaned] [--dry-run]` | Remove expired deployments and leftovers no deployment owns |
| `qft cache list \| prune` | The shared cache of checkouts, downloads and images |
| `qft mcp serve [--allow-run]` | The MCP server (extra `qfield-testbed[mcp]`) |
| `qft agent install [--scope user\|project]` | Copy the Claude Code skill, when the plugin cannot be installed |
| `qft config show \| path` | Global configuration (`~/.config/qfield-testbed/config.yaml`) |

## Using qft with Claude

Install the [Claude Code](https://code.claude.com/) plugin from this repository:

```text
/plugin install qfield-testbed --marketplace tristan0x/qfield-testbed
```

(Claude Code before 2.1.275: `/plugin marketplace add tristan0x/qfield-testbed`, then
`/plugin install qfield-testbed@qfield-testbed`.) Then open Claude Code in a QFieldCloud, QFieldSync, QField or QGIS
plugin checkout and ask, without naming qft:

> Check end to end that, with my code, QGIS can log in to a QFieldCloud running the latest release and list the
> cloud projects of the test user. Clean up everything afterwards.

The agent installs qft if needed, checks the host, deploys the stack with your checkout live, runs the check and
removes what it created. Its deployments belong to its session and expire on their own. The
[coding agents guide](docs/agents.md) covers the eight use cases, the MCP server, the limits and the safety model.

## Documentation

`qft docs` lists the pages below and `qft docs TOPIC` prints one (`qft docs spec`, `qft docs components/qgis`):
they ship with the package, so they always match the installed version and work offline.

- [Glossary](docs/glossary.md) — the terms, used consistently everywhere
- [Coding agents](docs/agents.md) — the Claude Code plugin, MCP server, use cases and safety model
- [MCP server](docs/mcp.md) — `qft mcp serve`, the same operations as MCP tools
- [Getting started](docs/getting-started.md)
- [Deployment spec](docs/spec.md)
- [Bisect](docs/bisect.md)
- [The `QFT_*` environment](docs/environment.md) of scripts run against a deployment
- [Isolation: slots, ports, names, cache](docs/isolation.md)
- [Machine interface: JSON output, error and exit codes](docs/adr/0001-agent-interface.md), and
  [the JSON data of each command](docs/json-output.md)
- Components: [QFieldCloud](docs/components/qfieldcloud.md), [QGIS](docs/components/qgis.md),
  [QFieldSync](docs/components/qfieldsync.md), [QField on Android](docs/components/qfield-android.md),
  [QField on iOS](docs/components/qfield-ios.md), [QField desktop](docs/components/qfield-desktop.md)

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the [MIT License](LICENSE).
