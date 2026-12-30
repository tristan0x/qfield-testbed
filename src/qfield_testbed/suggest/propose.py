"""Build a deployment spec from what is known: a detected checkout, a spec file, the words of the command line.

:func:`compose` serves `qft deployment ensure` and `add`; it keeps `release` and `git` as written, for the identity
of the deployment. :func:`propose` is `qft spec suggest`: the same spec, with the revisions they mean now, checked
against what this host can run. Every choice is explained in ``rationale``; what a person should know, in ``notes``.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from qfield_testbed.deployment import Testbed
from qfield_testbed.doctor import Capability, capabilities, run_checks
from qfield_testbed.errors import PrerequisiteMissingError, SpecError, UsageError
from qfield_testbed.revisions.symbolic import component_url, default_branch, latest_release
from qfield_testbed.spec import CLIENTS, COMPONENT_NAMES, NAME_PATTERN, RESERVED_NAMES, DeploymentSpec
from qfield_testbed.suggest.detect import Detection
from qfield_testbed.words import Words

NEEDS = ("android", "sync", "worker", "tls", "desktop", "master", "release")
STANDARD = ("qfieldcloud", "qgis", "qfieldsync")
"""What a default source deploys when no checkout is detected and no other word names a component but QGIS."""


@dataclass
class Draft:
    """A spec before its validation, and how it came to be."""

    spec: dict[str, Any]
    rationale: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


@dataclass
class Proposal:
    project: str
    path: Path
    spec: dict[str, Any]
    spec_yaml: str
    rationale: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


class _Builder:
    def __init__(
        self,
        testbed: Testbed,
        *,
        base: dict[str, Any] | None = None,
        words: Words | None = None,
        detection: Detection | None = None,
        matrix: dict[str, Capability] | None = None,
    ) -> None:
        self.testbed, self.words, self.detection = testbed, words or Words(), detection
        self._matrix = matrix
        self.has_base = base is not None
        self.spec: dict[str, Any] = {}
        for key, value in copy.deepcopy(base or {}).items():
            name = key.replace("_", "-")
            if value is not None or name not in COMPONENT_NAMES:
                self.spec[name if name in COMPONENT_NAMES else key] = value
        self.added: set[str] = set()  # components the base does not have: their version is ours to choose
        self.rationale = list(detection.evidence) if detection else []
        self.notes: list[str] = []

    # --- this host ---------------------------------------------------------------------------------------

    @property
    def matrix(self) -> dict[str, Capability]:
        """What this host can run; checking takes a moment, so only when a choice depends on it."""
        if self._matrix is None:
            self._matrix = capabilities(run_checks(self.testbed))
        return self._matrix

    def can(self, key: str) -> bool:
        return self.matrix[key].can_run

    def missing(self, what: str, *keys: str) -> PrerequisiteMissingError:
        hints = [hint for key in keys for hint in self.matrix[key].fix_hints]
        checks = sorted({check for key in keys for check in self.matrix[key].missing})
        return PrerequisiteMissingError(
            f"this host cannot run {what} (missing: {', '.join(checks)})",
            hint="; ".join(dict.fromkeys(hints)) or "see `qft doctor`",
            docs="getting-started",
            details={"missing": {key: self.matrix[key].missing for key in keys}},
        )

    # --- components --------------------------------------------------------------------------------------

    def add(self, *components: str) -> None:
        for component in components:
            if component not in self.spec:
                self.spec[component] = {}
                self.added.add(component)

    def live(self, component: str, source: str, why: str) -> None:
        """Deploy the detected checkout as ``component``, unless a word says otherwise."""
        self.add(component)
        if component in self.words.components:
            return
        if self.words.default_source:
            self.notes.append(
                f"the {component} checkout {source.partition(':')[2]} is detected but not deployed: "
                f"`{self.words.default_source}` applies to it (`{component}=.` deploys it)"
            )
            return
        self.spec[component]["version"] = source
        self.rationale.append(why)

    def checkout(self, detection: Detection) -> None:
        root = str(detection.root)
        match detection.project:
            case "qfieldsync":
                self.live("qfieldsync", f"worktree:{root}", "this checkout as qfieldsync, live (worktree:)")
                self.add("qgis", "qfieldcloud")
            case "qfieldcloud":
                self.live("qfieldcloud", f"worktree:{root}", "this checkout as qfieldcloud (worktree:)")
                self.add("qgis", "qfieldsync")
            case "qfield":
                self._qfield(root)
                self.add("qfieldcloud")
            case "qgis-plugin":
                self.add("qgis")
                self.spec["qgis"]["plugins"] = [{"path": str(detection.plugin_dir or detection.root)}]
                self.rationale.append("this plugin installed from its folder into the isolated QGIS profile")
                if self.words.default_source:
                    self.notes.append(
                        f"the plugin of this checkout stays live: `{self.words.default_source}` does not apply to it"
                    )
            case _:
                pass

    def _qfield(self, root: str) -> None:
        source, why = f"build:{root}", "this checkout built for the Android emulator (build:)"
        if "qfield-android" not in self.words.components and not self.words.default_source:
            if not self.can("qfield-android"):
                raise self.missing("QField on Android", "qfield-android")
            if not self.can("source:build"):
                if not self.can("source:artifact"):
                    raise self.missing("a QField build of this checkout", "source:build", "source:artifact")
                branch = self.testbed.runner.run(["git", "-C", root, "rev-parse", "--abbrev-ref", "HEAD"], check=False)
                ref = branch.stdout.strip() or "master"
                source, why = f"artifact:{ref}", f"the CI artifact of branch {ref}"
                self.notes.append(
                    f"not enough disk to build here: the CI artifact of branch {ref} instead (push it first)"
                )
        self.live("qfield-android", source, why)

    def apply_words(self, directory: Path) -> None:
        for key, value in self.words.mapping(directory).items():
            if key not in COMPONENT_NAMES:
                self.spec[key] = value
                continue
            self.add(key)
            if not isinstance(self.spec[key], dict):
                raise SpecError(f"cannot set options of '{key}': it is not a mapping in the spec")
            _merge(self.spec[key], value)

    def complete(self) -> None:
        """Add the implied components, then give each component without a version its own."""
        default = self.words.default_source
        given = {name for name in COMPONENT_NAMES if name in self.spec}
        only_words = self.detection is None and not self.has_base
        if default and (not given or (given == {"qgis"} and only_words)):
            self.add(*STANDARD)
        if "qfieldsync" in self.spec:
            self.add("qgis")
        if any(client in self.spec for client in CLIENTS):
            self.add("qfieldcloud")
        for name in COMPONENT_NAMES:
            component = self.spec.get(name)
            if not isinstance(component, dict):
                continue
            if name == "qgis":
                if name in self.added and "version" not in component:
                    self.spec[name] = {"version": self._qgis(), **component}
            elif name not in self.words.components and (default or (name in self.added and "version" not in component)):
                component["version"] = default or "release"
        if default and self.has_base and set(self.spec) & set(COMPONENT_NAMES) == {"qgis"}:
            self.notes.append(f"`{default}` applies to nothing: the spec has no component but qgis")
        ordered = {name: self.spec.pop(name) for name in COMPONENT_NAMES if name in self.spec}
        self.spec.update(ordered)

    def _qgis(self) -> str:
        if self.can("qgis:host"):
            return "host"
        if self.can("qgis:docker"):
            self.notes.append("no QGIS on this host: QGIS from the docker:ltr image")
            return "docker:ltr"
        raise self.missing("QGIS", "qgis:host", "qgis:docker")


def _merge(target: dict[str, Any], source: dict[str, Any]) -> None:
    for key, value in source.items():
        if isinstance(value, dict) and isinstance(target.get(key), dict):
            _merge(target[key], value)
        else:
            target[key] = value


def compose(
    testbed: Testbed,
    *,
    base: dict[str, Any] | None = None,
    words: Words | None = None,
    detection: Detection | None = None,
    directory: Path | None = None,
) -> Draft:
    """The spec of ``base`` (a spec file), or of a detected checkout, changed and completed by ``words``.

    Relative paths in the words are resolved against ``directory`` (default: the current one).
    """
    build = _Builder(testbed, base=base, words=words, detection=detection)
    if detection is not None:
        build.checkout(detection)
        if detection.project == "qgis-plugin" and build.notes:
            build.notes[-1] += " (`--no-detect` leaves it out)"  # an option that `spec suggest` does not have
    build.apply_words(directory or Path.cwd())
    build.complete()
    return Draft(build.spec, build.rationale, build.notes)


# --- `qft spec suggest` ----------------------------------------------------------------------------------------


def propose(
    testbed: Testbed, detection: Detection, needs: set[str], matrix: dict[str, Capability] | None = None
) -> Proposal:
    unknown = needs - set(NEEDS)
    if unknown:
        raise UsageError(f"unknown need: {', '.join(sorted(unknown))}", hint="one of: " + ", ".join(NEEDS))
    if {"release", "master"} <= needs:
        raise UsageError("`--need release` and `--need master` exclude each other", hint="keep one of them")
    if detection.project == "unknown":
        raise UsageError(
            f"{detection.root} is not a checkout qft recognizes",
            hint="looked for a QFieldCloud, QFieldSync, QField or QGIS plugin remote or layout; "
            "write the spec by hand (`qft spec example`)",
            docs="getting-started",
        )
    words = Words(default_source="git" if "master" in needs else "release" if "release" in needs else None)
    build = _Builder(testbed, words=words, detection=detection, matrix=matrix)
    build.spec["name"] = deployment_name(detection.root)
    build.checkout(detection)
    if needs & {"sync", "worker", "tls"}:
        build.add("qfieldcloud")
    if "sync" in needs:
        build.add("qgis", "qfieldsync")
    if "worker" in needs:
        build.spec["qfieldcloud"]["worker_replicas"] = 1
    if "tls" in needs:
        build.spec["qfieldcloud"]["tls"] = True
    if "android" in needs:
        build.add("qfield-android")
    if "desktop" in needs:
        build.add("qfield-desktop")
    build.complete()
    if "desktop" in needs:
        build.spec["qfield-desktop"]["version"] = "release"  # it has no other source, even with `--need master`
    _check_host(build)
    _name_revisions(build)
    return _finish(build, detection)


def _check_host(build: _Builder) -> None:
    if "qfieldcloud" in build.spec and not build.can("qfieldcloud"):
        raise build.missing("qfieldcloud", "qfieldcloud")
    # seeding the QFieldSync profile needs the host's PyQGIS only with the host's QGIS
    host_qgis = build.spec.get("qgis", {}).get("version") == "host"
    if "qfieldsync" in build.spec and host_qgis and not build.can("qfieldsync"):
        raise build.missing("qfieldsync", "qfieldsync")
    for app in ("qfield-android", "qfield-desktop"):
        source = {"release": "source:release", "git": "source:artifact"}.get(build.spec.get(app, {}).get("version", ""))
        if source and not (build.can(app) and build.can(source)):
            raise build.missing(app, app, source)


def _name_revisions(build: _Builder) -> None:
    """Write the tag or the branch that `release` and `git` mean now: a proposal is read before it is applied."""
    runner = build.testbed.runner
    for name in COMPONENT_NAMES:
        component = build.spec.get(name)
        if component is None or component["version"] not in {"release", "git"}:
            continue
        url = component_url(build.testbed.config.repositories, name)
        if component["version"] == "release":
            try:
                tag = latest_release(runner, name, url)
            except PrerequisiteMissingError:  # offline, a proposal is still useful: it is read before it is applied
                tag = None
            if tag is not None:
                component["version"] = f"release:{tag}"
                build.rationale.append(f"{name} from its latest release, {tag}")
                continue
            if name.startswith("qfield-"):
                raise PrerequisiteMissingError(f"no QField release reachable for {name}", hint="check the network")
            build.notes.append(f"no release of {url} reachable: {name} from its default branch")
        try:
            branch, _ = default_branch(runner, url)
        except PrerequisiteMissingError:
            branch = "master"
        component["version"] = f"{'artifact' if name == 'qfield-android' else 'git'}:{branch}"
        build.rationale.append(f"{name} from its default branch, {branch}")


def _finish(build: _Builder, detection: Detection) -> Proposal:
    try:
        DeploymentSpec.model_validate(build.spec)
    except ValidationError as exc:  # a bug of the builder, not of the user: say so plainly
        raise SpecError(f"the proposed spec is invalid: {exc}") from exc
    spec_yaml = yaml.safe_dump(build.spec, sort_keys=False)
    return Proposal(detection.project, detection.root, build.spec, spec_yaml, build.rationale, build.notes)


def deployment_name(root: Path) -> str:
    """A valid deployment name from the checkout's folder: `qfieldsync-fix-cloud-rm-806` → `qfieldsync-fix-cloud`."""
    slug = re.sub(r"[^a-z0-9-]+", "-", root.name.lower()).strip("-") or "suggested"
    if not slug[0].isalpha() or slug in RESERVED_NAMES:
        slug = f"d-{slug}"
    name = slug[:20].rstrip("-")
    assert NAME_PATTERN.match(name), name  # noqa: S101 - holds by construction
    return name
