"""What a caller asks `ensure` or `add` for, and the spec it amounts to; shared by the CLI and the MCP server."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from qfield_testbed.deployment import Testbed
from qfield_testbed.errors import UsageError
from qfield_testbed.spec import (
    COMPONENT_NAMES,
    BuildSource,
    DeploymentSpec,
    anchor_paths,
    load_yaml_mapping,
    read_spec,
)
from qfield_testbed.suggest.detect import Detection, detect
from qfield_testbed.suggest.propose import compose, deployment_name
from qfield_testbed.words import Words


@dataclass(frozen=True)
class SpecRequest:
    """What a caller says of the deployment it wants: a name, a spec file or text, words. Any part may be missing."""

    name: str | None = None  # `auto`: after the identity of the spec
    words: Words = field(default_factory=Words)
    spec_yaml: str | None = None
    base: Path | None = None  # where the relative paths of `spec_yaml` start; None: the current directory
    detect: bool = True  # deploy the checkout in the current directory live; a spec file stands on its own

    @classmethod
    def of_file(cls, file: Path, *, name: str | None = None, words: Words | None = None) -> SpecRequest:
        return cls(name=name, words=words or Words(), spec_yaml=read_spec(file), base=file.parent)


@dataclass(frozen=True)
class PreparedSpec:
    spec: DeploymentSpec
    auto_name: bool
    warnings: list[str]


def reusable(testbed: Testbed, request: SpecRequest) -> str | None:
    """The existing deployment that a request of a name and nothing else designates, to reuse as it is."""
    if request.name is None or request.words or request.spec_yaml is not None:
        return None
    return request.name if request.name in testbed.registry.load().deployments else None


def prepare_spec(testbed: Testbed, request: SpecRequest) -> PreparedSpec:
    """The spec of ``request``: its file or the detected checkout, changed by its words, with the implied components."""
    auto = request.name == "auto"
    base: dict[str, Any] | None = None
    detection: Detection | None = None
    if request.spec_yaml is not None:
        base = anchor_paths(load_yaml_mapping(request.spec_yaml, "spec"), request.base or Path.cwd())
    else:
        _check_name(request.name)
        if request.detect:
            # only a checkout is deployed unasked, not any folder that happens to hold a plugin
            found = detect(testbed.runner, Path.cwd(), checkout_only=True)
            detection = found if found.project != "unknown" else None
    draft = compose(testbed, base=base, words=request.words, detection=detection)
    components = [name for name in COMPONENT_NAMES if name in draft.spec]
    if base is None and not components:
        if request.name in testbed.registry.names():  # a name alone reuses it: here it is to be replaced
            raise UsageError(
                f"nothing to replace '{request.name}' with: no component given, no checkout detected here",
                hint=f"say what to deploy, e.g. `qft deployment ensure {request.name} qfieldsync=git --replace`, "
                "or give a spec file with `-f`",
                docs="getting-started",
            )
        existing = ", ".join(testbed.registry.names()) or "none"
        raise UsageError(
            f"nothing to deploy as '{request.name}': no such deployment, no component given, no checkout detected here",
            hint=f"say what to deploy, e.g. `qft deployment ensure {request.name} qfieldsync=git`; "
            f"existing deployments: {existing}",
            docs="getting-started",
        )
    if auto and base is None:
        given = [name for name in components if name in request.words.mapping(Path.cwd())]
        draft.spec["name"] = deployment_name(detection.root) if detection else (given or components)[0]
    elif request.name is not None and not auto:
        draft.spec["name"] = request.name
    spec = DeploymentSpec.from_mapping(draft.spec, request.spec_yaml)
    warnings = list(draft.notes)
    android = spec.qfield_android
    if android and isinstance(android.version, BuildSource) and spec.name not in testbed.registry.names():
        path = android.version.path
        branch = testbed.runner.run(["git", "-C", str(path), "rev-parse", "--abbrev-ref", "HEAD"], check=False)
        warnings.append(
            f"QField is compiled from {path}: this is long and needs disk space; "
            f"`qfield-android=artifact:{branch.stdout.strip() or '<branch>'}` takes the build of its CI instead"
        )
    return PreparedSpec(spec, auto, warnings)


def _check_name(name: str | None) -> None:
    if name is None:
        raise UsageError(
            "a deployment needs a name", hint="give it first (`auto` names it after its spec), or a spec file with `-f`"
        )
    if name == "-" or "/" in name or name.endswith((".yaml", ".yml")):
        raise UsageError(f"'{name}' is not a deployment name", hint=f"a spec file goes after `-f`: `-f {name}`")
