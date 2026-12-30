"""Pinning the symbolic version sources: `release` and `git` become the revision they mean now.

It happens once, when a deployment is created: a new release or a new commit does not change a deployment that
exists. Only `git ls-remote` is needed, neither a clone nor `gh`.
"""

from __future__ import annotations

import logging
import re

from qfield_testbed.config import Repositories
from qfield_testbed.errors import PrerequisiteMissingError
from qfield_testbed.runtimes.shell import Runner
from qfield_testbed.spec import (
    ArtifactSource,
    ComponentSpec,
    DefaultBranchSource,
    DeploymentSpec,
    GitSource,
    LatestReleaseSource,
    ReleaseSource,
)

log = logging.getLogger(__name__)

_SEMVER_TAG = r"v\d+\.\d+\.\d+"
RELEASE_TAGS = {"qfieldcloud": r"v\d+\.\d+", "qfieldsync": _SEMVER_TAG}
"""Stable release tags per component; the QField apps follow QField's, `vX.Y.Z`."""


def component_url(repositories: Repositories, component: str, repo: str | None = None) -> str:
    """The Git URL ``component`` is released from: ``repo`` of its spec, else the configured repository."""
    match component:
        case "qfieldcloud":
            return repo or repositories.qfieldcloud
        case "qfieldsync":
            return repo or repositories.qfieldsync
        case _:
            slug = repo or repositories.qfield
            return slug if "://" in slug else f"https://github.com/{slug}"


def latest_release(runner: Runner, component: str, url: str) -> str | None:
    """Newest stable tag of ``url``, or None when there is none or the repository is not reachable."""
    result = runner.run(["git", "ls-remote", "--tags", "--refs", url], check=False, timeout=60)
    tags = [line.split("refs/tags/", 1)[1] for line in result.stdout.splitlines() if "refs/tags/" in line]
    stable = [tag for tag in tags if re.fullmatch(RELEASE_TAGS.get(component, _SEMVER_TAG), tag)]
    return max(stable, key=lambda tag: tuple(int(n) for n in re.findall(r"\d+", tag))) if stable else None


def default_branch(runner: Runner, url: str) -> tuple[str, str]:
    """``(branch, sha)`` of the default branch of ``url``."""
    result = runner.run(["git", "ls-remote", "--symref", url, "HEAD"], check=False, timeout=60)
    branch = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", result.stdout, re.MULTILINE)
    sha = re.search(r"^([0-9a-f]{40})\s+HEAD$", result.stdout, re.MULTILINE)
    if not branch or not sha:
        raise PrerequisiteMissingError(f"cannot read the default branch of {url}", hint="check the network and the URL")
    return branch.group(1), sha.group(1)


def pin(runner: Runner, repositories: Repositories, spec: DeploymentSpec) -> tuple[DeploymentSpec, dict[str, str]]:
    """``spec`` with its symbolic sources pinned, and what was asked for (`release`, `git`) per pinned component."""
    pinned = spec.model_copy(deep=True)
    requested: dict[str, str] = {}
    for name, component in pinned.components().items():
        if isinstance(component.version, LatestReleaseSource | DefaultBranchSource):
            requested[name] = str(component.version)
            # each component narrows `version` to its own sources; a symbolic one is pinned to one it takes
            component.version = _pinned(runner, repositories, name, component)  # pyright: ignore[reportAttributeAccessIssue]
    return pinned, requested


def _pinned(
    runner: Runner, repositories: Repositories, name: str, component: ComponentSpec
) -> ReleaseSource | GitSource | ArtifactSource:
    url = component_url(repositories, name, getattr(component, "repo", None))
    if isinstance(component.version, LatestReleaseSource):
        tag = latest_release(runner, name, url)
        if tag is not None:
            log.info("[%s] latest release: %s", name, tag)
            return ReleaseSource(tag=tag)
        if name.startswith("qfield-"):  # apps: building one is never a silent fallback
            raise PrerequisiteMissingError(f"no release of {url} reachable for {name}", hint="check the network")
        log.warning("no release of %s reachable: %s from its default branch", url, name)
    branch, sha = default_branch(runner, url)
    log.info("[%s] head of %s: %s", name, branch, sha[:12])
    return ArtifactSource(ref=sha) if name == "qfield-android" else GitSource(ref=sha)
