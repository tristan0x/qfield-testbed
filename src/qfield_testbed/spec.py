"""Deployment spec: which components, from which version source, with which options.

A spec is a YAML document validated into :class:`DeploymentSpec`. Version sources accept a shorthand string
(``release:v26.28``, ``git:master``, ``worktree:/path``, ``artifact:<ref>``, ``build:/path``, ``host``,
``docker:3.44``) or the equivalent mapping (``{kind: release, tag: v26.28}``). ``release`` and ``git`` alone are the
*symbolic* sources, the latest release and the default branch, pinned when a deployment is created
(:mod:`qfield_testbed.revisions.symbolic`). A path alone (``.``, ``/src/x``, ``~/x``) is the local checkout.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import yaml
from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from qfield_testbed.errors import SpecError

# ---------------------------------------------------------------------------------------------------------
# Version sources
# ---------------------------------------------------------------------------------------------------------


class ReleaseSource(BaseModel):
    """An official release identified by its tag; binaries come from GitHub releases or ghcr.io images."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["release"] = "release"
    tag: str

    def __str__(self) -> str:
        return f"release:{self.tag}"


class GitSource(BaseModel):
    """Any git ref (tag, branch, sha) built from a checkout of the component repository."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["git"] = "git"
    ref: str

    def __str__(self) -> str:
        return f"git:{self.ref}"


class WorktreeSource(BaseModel):
    """A local checkout (typically a git worktree) used as-is; edits are picked up live when possible."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["worktree"] = "worktree"
    path: Path

    @field_validator("path")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    def __str__(self) -> str:
        return f"worktree:{self.path}"


class ArtifactSource(BaseModel):
    """A binary produced by the component's own CI for a git ref (GitHub Actions artifact)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["artifact"] = "artifact"
    ref: str

    def __str__(self) -> str:
        return f"artifact:{self.ref}"


class BuildSource(BaseModel):
    """A binary built locally from a checkout with the component's own build scripts."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["build"] = "build"
    path: Path

    @field_validator("path")
    @classmethod
    def _absolute(cls, value: Path) -> Path:
        return value.expanduser().resolve()

    def __str__(self) -> str:
        return f"build:{self.path}"


class HostSource(BaseModel):
    """The version installed on the host (QGIS only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["host"] = "host"

    def __str__(self) -> str:
        return "host"


class DockerSource(BaseModel):
    """A published Docker image tag (QGIS only: ``qgis/qgis:<tag>``)."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["docker"] = "docker"
    tag: str

    def __str__(self) -> str:
        return f"docker:{self.tag}"


class LatestReleaseSource(BaseModel):
    """`release`: the latest stable release of the component, whichever it is when the deployment is created."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["latest-release"] = "latest-release"

    def __str__(self) -> str:
        return "release"


class DefaultBranchSource(BaseModel):
    """`git`: the head of the component's default branch when the deployment is created."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    kind: Literal["default-branch"] = "default-branch"

    def __str__(self) -> str:
        return "git"


VersionSource = (
    ReleaseSource
    | GitSource
    | WorktreeSource
    | ArtifactSource
    | BuildSource
    | HostSource
    | DockerSource
    | LatestReleaseSource
    | DefaultBranchSource
)

_SHORTHAND_FIELDS: dict[str, str | None] = {
    "release": "tag",
    "git": "ref",
    "worktree": "path",
    "artifact": "ref",
    "build": "path",
    "host": None,
    "docker": "tag",
}


_SYMBOLIC: dict[str, str] = {"release": "latest-release", "git": "default-branch"}
_PATH_PREFIXES = (".", "/", "~")


class VersionSourceError(ValueError):
    """A version source that cannot be read; ``hint`` is what to write instead."""

    def __init__(self, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.hint = hint


def parse_version_source(value: Any, *, path_kind: str = "worktree") -> Any:
    """Expand a shorthand into the mapping pydantic expects; a bare path becomes a ``path_kind`` source."""
    if not isinstance(value, str):
        return value
    if value in _SYMBOLIC:
        return {"kind": _SYMBOLIC[value]}
    if value.startswith(_PATH_PREFIXES):
        return {"kind": path_kind, "path": value}
    kind, sep, rest = value.partition(":")
    if kind not in _SHORTHAND_FIELDS:
        raise VersionSourceError(
            f"unknown version source '{value}'; expected a path or one of {', '.join(_SHORTHAND_FIELDS)}",
            None
            if sep or not value
            else f"write `release:{value}` for a release, `git:{value}` for a tag, branch or sha",
        )
    field = _SHORTHAND_FIELDS[kind]
    if field is None:
        if sep:
            raise VersionSourceError(f"version source '{kind}' takes no value")
        return {"kind": kind}
    if not rest:
        raise VersionSourceError(f"version source '{kind}' needs a value, e.g. '{kind}:<{field}>'")
    return {"kind": kind, field: rest}


def _forms(kind: str) -> list[str]:
    """How a source of ``kind`` is written: `release:<tag>`, `host`, `git`; checkouts also as a path."""
    if kind in _SYMBOLIC.values():
        return [next(word for word, symbolic in _SYMBOLIC.items() if symbolic == kind)]
    field = _SHORTHAND_FIELDS[kind]
    forms = [f"{kind}:<{field}>" if field else kind]
    return [*forms, "<path>"] if field == "path" else forms


def _shorthand(*kinds: str) -> BeforeValidator:
    """The shorthands of a component that takes ``kinds``: anything else is refused with the forms it accepts."""
    path_kind = next((kind for kind in kinds if _SHORTHAND_FIELDS.get(kind) == "path"), None)

    def parse(value: Any) -> Any:
        parsed = parse_version_source(value, path_kind=path_kind or "worktree")
        if isinstance(value, str) and parsed["kind"] not in kinds:
            forms = ", ".join(f"`{form}`" for kind in kinds for form in _forms(kind))
            raise VersionSourceError(f"version source '{value}' is not available here", f"write one of {forms}")
        return parsed

    return BeforeValidator(parse)


CodeSource = Annotated[
    Annotated[
        ReleaseSource | GitSource | WorktreeSource | LatestReleaseSource | DefaultBranchSource,
        Field(discriminator="kind"),
    ],
    _shorthand("latest-release", "release", "default-branch", "git", "worktree"),
]
"""Sources for components built from a repository (QFieldCloud, QFieldSync)."""

QgisSource = Annotated[
    Annotated[HostSource | DockerSource, Field(discriminator="kind")],
    _shorthand("host", "docker"),
]

AppSource = Annotated[
    Annotated[
        ReleaseSource | ArtifactSource | BuildSource | LatestReleaseSource | DefaultBranchSource,
        Field(discriminator="kind"),
    ],
    _shorthand("latest-release", "release", "default-branch", "artifact", "build"),
]
"""Sources for QField binaries on Android; the default branch is taken from its CI artifacts."""

SimulatorAppSource = Annotated[BuildSource, _shorthand("build")]
"""iOS: only a simulator build made on the Mac; CI artifacts are device `.ipa` files."""

AppImageSource = Annotated[
    Annotated[ReleaseSource | LatestReleaseSource, Field(discriminator="kind")],
    _shorthand("latest-release", "release"),
]


# ---------------------------------------------------------------------------------------------------------
# Components
# ---------------------------------------------------------------------------------------------------------

NAME_PATTERN = re.compile(r"^[a-z][a-z0-9-]{0,19}$")

RESERVED_NAMES = ("release", "git", "auto")
"""Words of the command line that a deployment name would be confused with."""

COMPONENT_NAMES: tuple[str, ...] = (
    "qfieldcloud",
    "qgis",
    "qfieldsync",
    "qfield-android",
    "qfield-ios",
    "qfield-desktop",
)
"""Component names, in start order: servers first, then the desktop, then the mobile clients."""

CLIENTS = ("qfieldsync", "qfield-android", "qfield-ios", "qfield-desktop")
"""The components that need a QFieldCloud."""


class TestAccountSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = "testbed"
    email: str = "testbed@example.com"
    password: str = Field(default="auto", description="`auto` generates a random password at add time")
    superuser: bool = True
    demo_project: bool = Field(default=True, description="Upload the bundled sample project after provisioning")


class QFieldCloudSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: CodeSource
    repo: str | None = Field(default=None, description="Git URL; defaults to the configured upstream")
    tls: bool = Field(default=False, description="Also start nginx with mkcert certificates")
    worker_replicas: int = Field(default=1, ge=0, le=8)
    test_account: TestAccountSpec = TestAccountSpec()


class PluginSpec(BaseModel):
    """An extra QGIS plugin: a zip URL/path, or a local plugin folder."""

    model_config = ConfigDict(extra="forbid")

    zip: str | None = None
    path: Path | None = None

    @model_validator(mode="after")
    def _one_of(self) -> PluginSpec:
        if (self.zip is None) == (self.path is None):
            raise ValueError("a plugin needs exactly one of `zip` or `path`")
        if self.path is not None:
            self.path = self.path.expanduser().resolve()
        return self


QtPlatform = Literal["session", "xcb", "wayland", "offscreen"]
"""Qt platform plugin of QGIS: `session` follows the desktop session (host) or uses X11 (Docker)."""


class QgisSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: QgisSource = HostSource()
    plugins: list[PluginSpec] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict, description="Extra environment for the QGIS process")
    platform: QtPlatform = Field(
        default="session", description="Qt platform: window-manager-dependent bugs differ between X11 and Wayland"
    )

    @model_validator(mode="after")
    def _platform(self) -> QgisSpec:
        if self.platform == "wayland" and isinstance(self.version, DockerSource):
            raise ValueError("`platform: wayland` needs `version: host`; the Docker QGIS only reaches the X11 socket")
        if self.platform != "session" and "QT_QPA_PLATFORM" in self.env:
            raise ValueError("set the Qt platform with `platform` or with `env.QT_QPA_PLATFORM`, not both")
        return self


class QFieldSyncSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: CodeSource
    repo: str | None = None
    remember_me: bool = Field(default=True, description="Log in to QFieldCloud automatically when QGIS starts")


class QFieldAndroidSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: AppSource
    repo: str | None = Field(
        default=None,
        description="GitHub `owner/name` or URL for releases and artifacts; defaults to repositories.qfield",
    )
    image: str = "budtmo/docker-android:emulator_14.0"
    device: str = Field(default="Samsung Galaxy S10", description="Emulator device profile (EMULATOR_DEVICE)")
    seed_settings: bool = Field(default=True, description="Pre-fill the QFieldCloud URL in the app settings")


class QFieldIosSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: SimulatorAppSource
    host: str = Field(description="Key of an entry in `ios_hosts` of the global config")
    device: str = "iPhone 16"
    runtime: str | None = Field(default=None, description="simctl runtime id; newest available when unset")


class QFieldDesktopSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    version: AppImageSource
    repo: str | None = Field(default=None, description="GitHub `owner/name` or URL; defaults to repositories.qfield")


ComponentSpec = QFieldCloudSpec | QgisSpec | QFieldSyncSpec | QFieldAndroidSpec | QFieldIosSpec | QFieldDesktopSpec


class DeploymentSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str
    description: str = ""
    qfieldcloud: QFieldCloudSpec | None = None
    qgis: QgisSpec | None = None
    qfieldsync: QFieldSyncSpec | None = None
    qfield_android: QFieldAndroidSpec | None = Field(default=None, alias="qfield-android")
    qfield_ios: QFieldIosSpec | None = Field(default=None, alias="qfield-ios")
    qfield_desktop: QFieldDesktopSpec | None = Field(default=None, alias="qfield-desktop")

    @field_validator("name")
    @classmethod
    def _name(cls, value: str, info: ValidationInfo) -> str:
        if not NAME_PATTERN.match(value):
            raise ValueError("name must match [a-z][a-z0-9-]{0,19} (used in container and network names)")
        # a deployment created before these names were reserved must still load, if only to be removed
        if value in RESERVED_NAMES and not (info.context or {}).get("stored"):
            raise ValueError(f"name '{value}' is reserved: it is a word of `qft deployment ensure`")
        return value

    @model_validator(mode="after")
    def _dependencies(self) -> DeploymentSpec:
        """Add what the given components cannot run without: QGIS for QFieldSync, a QFieldCloud for every client."""
        if not self.components():
            raise ValueError("a deployment needs at least one component")
        if self.qfieldsync and not self.qgis:
            self.qgis = QgisSpec()
        if not self.qfieldcloud and any(self.component(client) for client in CLIENTS):
            self.qfieldcloud = QFieldCloudSpec(version=LatestReleaseSource())
        return self

    def component(self, name: str) -> ComponentSpec | None:
        return getattr(self, name.replace("-", "_"))  # type: ignore[no-any-return]

    def components(self) -> dict[str, ComponentSpec]:
        """Enabled components keyed by name, in start order."""
        return {name: spec for name in COMPONENT_NAMES if (spec := self.component(name)) is not None}

    # --- I/O --------------------------------------------------------------------------------------------

    @classmethod
    def from_mapping(cls, data: dict[str, Any], text: str | None = None, *, stored: bool = False) -> DeploymentSpec:
        """Validate ``data``; ``text`` is the YAML it comes from, to locate the errors.

        ``stored``: the spec of a registered deployment, which may bear a name that is reserved since.
        """
        try:
            return cls.model_validate(data, context={"stored": stored})
        except ValidationError as exc:
            raise invalid("invalid spec:", validation_issues(exc, text), hint=version_hint(exc)) from exc

    @classmethod
    def from_yaml(
        cls, text: str, *, overrides: dict[str, str] | None = None, base: Path | None = None
    ) -> DeploymentSpec:
        """A spec from its text; relative paths are resolved against ``base`` (default: the current directory)."""
        data = anchor_paths(load_yaml_mapping(text, "spec"), base or Path.cwd())
        for dotted, value in (overrides or {}).items():
            set_dotted(data, dotted, parse_value(dotted, value))
        return cls.from_mapping(data, text)

    @classmethod
    def from_file(cls, path: Path, *, overrides: dict[str, str] | None = None) -> DeploymentSpec:
        """A spec from a file; its relative paths are resolved against the directory of the file."""
        return cls.from_yaml(read_spec(path), overrides=overrides, base=path.parent)

    def to_yaml(self) -> str:
        data = self.model_dump(mode="json", by_alias=True, exclude_none=True)
        return yaml.safe_dump(data, sort_keys=False)


def with_version_shorthands(schema: dict[str, Any]) -> dict[str, Any]:
    """Teach a generated JSON Schema the ``kind:value`` shorthand that :func:`parse_version_source` accepts.

    Pydantic only sees the object forms (``{kind: release, tag: …}``); every ``version`` property also accepts the
    matching strings (``release:v26.28``, ``host``).
    """
    defs = schema.get("$defs", {})

    def kinds(union: dict[str, Any]) -> list[str]:
        refs = [union["$ref"]] if "$ref" in union else [option["$ref"] for option in union.get("oneOf", [])]
        return [defs[ref.rsplit("/", 1)[1]]["properties"]["kind"]["const"] for ref in refs]

    for definition in defs.values():
        version = definition.get("properties", {}).get("version")
        if version is None:
            continue
        names = kinds(version)
        forms = [form for kind in names for form in _forms(kind)]
        alternatives = ["[./~].*" if form == "<path>" else re.sub(r"<\w+>", ".+", form) for form in forms]
        objects = {key: value for key, value in version.items() if key not in {"default", "title", "description"}}
        shorthand = {
            "type": "string",
            "pattern": "^(?:" + "|".join(alternatives) + ")$",
            "examples": forms,
        }
        kept = {key: value for key, value in version.items() if key in {"default", "title", "description"}}
        definition["properties"]["version"] = {**kept, "anyOf": [shorthand, objects]}
    return schema


def spec_json_schema() -> dict[str, Any]:
    """The JSON Schema of a deployment spec (`qft spec schema`)."""
    return with_version_shorthands(DeploymentSpec.model_json_schema())


def read_spec(path: Path) -> str:
    try:
        return path.read_text()
    except OSError as exc:
        raise SpecError(f"cannot read spec {path}: {exc}") from exc


def anchor_paths(data: dict[str, Any], base: Path) -> dict[str, Any]:
    """``data`` (a spec, or the `deployment:` of a scenario) with its relative paths resolved against ``base``.

    Only what holds a path is touched: checkout versions, `plugins[].path` and local `plugins[].zip`. Values of the
    wrong type are left for the validation to report.
    """
    anchored = dict(data)
    for name in (*COMPONENT_NAMES, *(name.replace("-", "_") for name in COMPONENT_NAMES)):
        component = anchored.get(name)
        if not isinstance(component, dict):
            continue
        component = anchored[name] = dict(component)
        if "version" in component:
            component["version"] = _anchor_version(component["version"], base)
        if isinstance(plugins := component.get("plugins"), list):
            component["plugins"] = [_anchor_plugin(plugin, base) for plugin in plugins]
    return anchored


def _anchor(path: str, base: Path) -> str:
    return str((base / Path(path).expanduser()).resolve())


def _anchor_version(version: Any, base: Path) -> Any:
    if isinstance(version, dict):
        path = version.get("path")
        return {**version, "path": _anchor(path, base)} if isinstance(path, str) else version
    if not isinstance(version, str):
        return version
    if version.startswith(_PATH_PREFIXES):
        return _anchor(version, base)
    kind, _, path = version.partition(":")
    return f"{kind}:{_anchor(path, base)}" if path and _SHORTHAND_FIELDS.get(kind) == "path" else version


def _anchor_plugin(plugin: Any, base: Path) -> Any:
    if not isinstance(plugin, dict):
        return plugin
    return {
        key: _anchor(value, base)
        if isinstance(value, str) and (key == "path" or (key == "zip" and "://" not in value))
        else value
        for key, value in plugin.items()
    }


def parse_value(dotted: str, text: str) -> Any:
    """The value of an option written on the command line: YAML, so that `true` and `3` keep their type."""
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise SpecError(f"cannot set '{dotted}': '{text}' is not a YAML value") from exc


def set_dotted(data: dict[str, Any], dotted: str, value: Any) -> None:
    """Set the option ``a.b`` of ``data``."""
    *parents, leaf = dotted.split(".")
    node = data
    for key in parents:
        node = node.setdefault(key, {})
        if not isinstance(node, dict):
            raise SpecError(f"cannot set '{dotted}': '{key}' is not a mapping")
    node[leaf] = value


@dataclass
class SpecIssue:
    """One problem in a spec or scenario: where (dotted path, 1-based YAML line and column) and what."""

    path: str
    message: str
    line: int | None = None
    column: int | None = None

    def __str__(self) -> str:
        where = f" (line {self.line})" if self.line else ""
        return f"{self.path or '<root>'}: {self.message}{where}"


def load_yaml_mapping(text: str, what: str) -> dict[str, Any]:
    """Parse ``text``; a syntax error or a document that is not a mapping is a located :class:`SpecError`."""
    try:
        data = yaml.safe_load(text) or {}
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark
        issue = SpecIssue(
            "", str(exc.problem or exc), mark.line + 1 if mark else None, mark.column + 1 if mark else None
        )
        raise invalid(f"{what} is not valid YAML:", [issue]) from exc
    except yaml.YAMLError as exc:
        raise invalid(f"{what} is not valid YAML:", [SpecIssue("", str(exc))]) from exc
    if not isinstance(data, dict):
        raise invalid(f"{what} must be a YAML mapping:", [SpecIssue("", f"got {type(data).__name__}", 1, 1)])
    return data


def validation_issues(exc: ValidationError, text: str | None = None) -> list[SpecIssue]:
    """The errors pydantic found, with the YAML line of the deepest key of each error's location."""
    root = _compose(text)
    issues = []
    for error in exc.errors():
        loc = [part for part in error["loc"] if not isinstance(part, str) or not part.startswith("function-")]
        line, column = _locate(root, loc)
        issues.append(SpecIssue(".".join(str(part) for part in loc), error["msg"], line, column))
    return issues


def version_hint(exc: ValidationError) -> str | None:
    """What to write instead of the first unreadable version source among the errors, if there is one."""
    causes = (error.get("ctx", {}).get("error") for error in exc.errors())
    return next((cause.hint for cause in causes if isinstance(cause, VersionSourceError) and cause.hint), None)


def invalid(header: str, issues: list[SpecIssue], hint: str | None = None) -> SpecError:
    lines = [header, *(f"  - {issue}" for issue in issues)]
    return SpecError(
        "\n".join(lines),
        hint=hint or "see `qft spec schema` and `qft spec example`",
        docs="spec",
        details={"issues": [asdict(issue) for issue in issues]},
    )


def _compose(text: str | None) -> yaml.Node | None:
    if text is None:
        return None
    try:
        node: yaml.Node | None = yaml.compose(text)
    except yaml.YAMLError:
        return None
    return node


def _locate(node: yaml.Node | None, loc: list[int | str]) -> tuple[int | None, int | None]:
    """1-based line and column of the deepest node of ``loc`` found in the document (a key for mappings)."""
    found: yaml.Node | None = None
    for part in loc:
        if isinstance(node, yaml.MappingNode):
            entry = next((pair for pair in node.value if getattr(pair[0], "value", None) == str(part)), None)
            if entry is None:
                break
            found, node = entry[0], entry[1]
        elif isinstance(node, yaml.SequenceNode) and isinstance(part, int) and part < len(node.value):
            found = node = node.value[part]
        else:
            break
    if found is None:
        return None, None
    return found.start_mark.line + 1, found.start_mark.column + 1


EXAMPLE_MINIMAL = """\
name: smoke
qfieldcloud:
  version: release:v26.28
qgis:
  version: host
qfieldsync:
  version: release:v4.23.1
"""

EXAMPLE_FULL = """\
name: demo
description: "QFieldSync fix #806 against QFieldCloud master"

qfieldcloud:
  version: worktree:~/src/github.com/opengisch/QFieldCloud   # or release:v26.28 | git:master | git:<sha>
  tls: false                 # plain-HTTP Django port is the client endpoint; true also starts nginx + mkcert
  worker_replicas: 1
  test_account:
    username: testbed
    password: auto           # or a literal password
    superuser: true
    demo_project: true       # upload the bundled sample project

qgis:
  version: host              # or docker:4.2.3 | docker:3.44.15 | docker:ltr
  plugins:
    - zip: https://plugins.qgis.org/plugins/qgis_swiss_locator/version/4.0.3/download/
    - path: ~/src/github.com/opengisch/qgis-swiss-locator/swiss_locator

qfieldsync:
  version: worktree:~/src/github.com/opengisch/qfieldsync-fix-cloud-rm-806   # or release:v4.23.1 | git:v4.22.3
  remember_me: true

qfield-android:
  version: release:v4.3.5    # or artifact:<ref> (CI artifact on `repo`) | build:/path/to/QField
  repo: opengisch/QField
  image: budtmo/docker-android:emulator_14.0
  device: "Samsung Galaxy S10"
  seed_settings: true

qfield-ios:
  version: build:/Users/me/QField/build-ios-simulator   # simulator .app built on the Mac
  host: mac-mini             # key in `ios_hosts` of ~/.config/qfield-testbed/config.yaml
  device: "iPhone 16"

qfield-desktop:
  version: release:v4.3.5    # Linux AppImage
"""
