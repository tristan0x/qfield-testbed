# Glossary

The terms below are used consistently in the documentation, the command line and the code. The third column
gives the identifier that carries the concept in the code base.

| Term | Definition | In the code |
|---|---|---|
| **Testbed** | The tool itself and its on-disk home, `$QFT_HOME` (default `~/.local/share/qfield-testbed`). | package `qfield_testbed`, class `Testbed` |
| **Deployment** | A named, sandboxed set of running components wired together: at most one QFieldCloud and zero or one of each client. Lives in `$QFT_HOME/deployments/<name>/`. | `Deployment`, CLI noun `deployment` |
| **Spec** | The YAML document describing a deployment: its components, their version sources and options. Immutable once the deployment is added, except through a *swap*. | `DeploymentSpec` |
| **Component** | One product taking part in a deployment: `qfieldcloud`, `qgis`, `qfieldsync`, `qfield-android`, `qfield-ios`, `qfield-desktop`. | `Component`, `components/<name>.py` |
| **Backend** | The runtime strategy a component uses to run: `compose` (QFieldCloud), `qgis-host`, `qgis-docker`, `android-emulator`, `ios-simulator`, `appimage`. | `backends/<name>.py` |
| **Version source** | Where a component's code or binary comes from: `release:<tag>`, `git:<ref>`, `worktree:<path>`, `artifact:<ref>`, `build:<path>`; for QGIS, `host` or `docker:<tag>`. | `VersionSource` |
| **Symbolic source** | A version source that names no version: `release` (the latest release) or `git` (the default branch). qft *pins* it to a version source when it creates the deployment. | `LatestReleaseSource`, `DefaultBranchSource`, `revisions/symbolic.py` |
| **Word** | An argument after the name in `deployment ensure` and `add`: `component=version`, `component.option=value`, or a default source. | `Words`, `words.py` |
| **Default source** | The word `release` or `git`: the symbolic source of every component that no other word sets, QGIS excepted. | `Words.default_source` |
| **Revision** | The resolved, immutable identity of a version source: a commit sha when known, a label, and whether the source is dirty. Content-addresses the cache. | `Revision` |
| **Materialization** | The cached, revision-keyed result of fetching or building a revision: a checkout, an APK, a plugin folder, a set of image tags. | `Component.materialize()` |
| **Cache** | The shared store of materializations, `~/.cache/qfield-testbed`, independent of deployments. | `Cache`, CLI noun `cache` |
| **Slot** | The integer identifying a deployment's isolation unit: its port block and the names of its Docker resources. | `slot` |
| **Port block** | The 100 contiguous host ports `port_base + 100 × slot` owned by a slot, with a fixed offset per service. | `PortBlock`, `PORT_OFFSETS` |
| **Profile** | The isolated QGIS user profile created for a deployment (`<deployment>/qgis/profiles/default`, under the deployment's own profiles path), holding QFieldSync, its settings and the authentication database. | `ProfileLayout` |
| **Test account** | The QFieldCloud user provisioned in every deployment, used by all clients; optionally owns a demo project. | `TestAccountSpec`, `Credentials` |
| **Wiring** | The provisioning step that points a client at the deployment's QFieldCloud with the test account. A component whose wiring failed is `wiring failed`. | `Component.wire()`, `WiringError` |
| **Health** | A component's readiness check, awaited after start. | `Component.health()` |
| **Qt platform** | The Qt platform plugin QGIS starts with (`xcb` for X11, `wayland`, `offscreen`), chosen by `qgis.platform`; `session` follows the desktop session on the host and means X11 in Docker. | `QgisSpec.platform`, `qt_platform()` |
| **Launcher** | The script in `<deployment>/bin/` that opens an interactive client (QGIS with the profile, the emulator UI…). | `Deployment.launcher()` |
| **Scenario** | The YAML document describing a bisect: the fixed components, the one that varies with its range and candidate rule, and the test. | `BisectScenario` |
| **Bisect session** | A resumable execution of a scenario, with its dedicated deployment, candidates, verdicts and log, in `$QFT_HOME/bisect/<session>/`. | `BisectSession`, CLI noun `bisect` |
| **Candidate** | One revision in the ordered list a session searches. | `Candidate` |
| **Verdict** | The outcome of testing a candidate: `good`, `bad` or `skip`. | `Verdict` |
| **Test** | What produces a verdict: a `script` (exit code) or a `manual` prompt. | `ScriptTest`, `ManualTest` |
| **Error code** | The stable, upper-case name of a failure kind (`NOT_FOUND`, `PREREQ_MISSING`…), reported with `--json`; each maps to one exit code. | `TestbedError.code`, `errors.py` |
| **JSON envelope** | The single document `qft --json` writes on stdout: `schema_version`, `ok`, `data` or `error`, `warnings`. | `emit()`, `cli/_console.py` |
| **Swap** | Replacing one component's revision inside a running deployment: stop, reset, materialize, render, start, health, wire. The bisect primitive. | `Deployment.swap()` |
| **Agent session** | The identity of one coding-agent conversation (`--agent-session`, `QFT_AGENT_SESSION`). It owns the deployments it creates, which expire 24 h after their last use and which other sessions cannot stop or remove without `--force`. | `CALLER.agent_session`, `RegistryEntry.agent_session` |
| **Skill** | The instructions that teach a coding agent to drive qft: golden path, JSON contract, safety rules. Ships in the Claude Code plugin. | `plugin/skills/qfield-testbed/` |
| **Plugin** | The Claude Code package of this repository's marketplace: the skill, the `testbed-operator` sub-agent and the SessionStart hook. | `plugin/`, `.claude-plugin/marketplace.json` |

Conventions: component names are lowercase with hyphens (`qfield-android`), the same in specs, CLI output,
environment variables (`QFT_QFIELD_ANDROID_*`), directories and documentation. "Server" means QFieldCloud;
"client" means QFieldSync or any QField.
