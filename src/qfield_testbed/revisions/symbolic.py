"""Pinning the symbolic version sources: `release` and `git` become the revision they mean now.

It happens once, when a deployment is created: a new release or a new commit does not change a deployment that
exists. `git ls-remote` is enough, without a clone; only the CI builds of `qfield-android` need `gh`.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from qfield_testbed.config import Repositories
from qfield_testbed.errors import PrerequisiteMissingError
from qfield_testbed.revisions.github import ANDROID_WORKFLOW, latest_built_sha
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

SEMVER_TAG = r"v\d+\.\d+\.\d+"
RELEASE_TAGS = {"qfieldcloud": r"v\d+\.\d+", "qfieldsync": SEMVER_TAG}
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
    """Newest stable tag of ``url``, or None when it has none; an error when the repository does not answer."""
    result = runner.run(["git", "ls-remote", "--tags", "--refs", url], check=False, timeout=60)
    if result.returncode != 0:  # not "no release": that would deploy the default branch instead
        raise PrerequisiteMissingError(f"cannot read the releases of {url}", hint="check the network and the URL")
    tags = [line.split("refs/tags/", 1)[1] for line in result.stdout.splitlines() if "refs/tags/" in line]
    stable = [tag for tag in tags if re.fullmatch(RELEASE_TAGS.get(component, SEMVER_TAG), tag)]
    return max(stable, key=lambda tag: tuple(int(n) for n in re.findall(r"\d+", tag))) if stable else None


def default_branch(runner: Runner, url: str) -> tuple[str, str]:
    """``(branch, sha)`` of the default branch of ``url``."""
    result = runner.run(["git", "ls-remote", "--symref", url, "HEAD"], check=False, timeout=60)
    branch = re.search(r"^ref: refs/heads/(\S+)\s+HEAD$", result.stdout, re.MULTILINE)
    sha = re.search(r"^([0-9a-f]{40})\s+HEAD$", result.stdout, re.MULTILINE)
    if not branch or not sha:
        raise PrerequisiteMissingError(f"cannot read the default branch of {url}", hint="check the network and the URL")
    return branch.group(1), sha.group(1)


@dataclass(frozen=True)
class Pinned:
    """A spec without symbolic sources."""

    spec: DeploymentSpec
    requested: dict[str, str] = field(default_factory=dict)  # `release` or `git`, per component that was pinned
    warnings: list[str] = field(default_factory=list)

    def moved_from(self, existing: DeploymentSpec) -> bool:
        """Whether a symbolic source means another revision now than the one ``existing`` was pinned to."""
        now, before = self.spec.components(), existing.components()
        return any(name not in before or now[name].version != before[name].version for name in self.requested)


def pin(runner: Runner, repositories: Repositories, spec: DeploymentSpec) -> Pinned:
    """``spec`` with each symbolic source replaced by the revision it means now."""
    pinned = Pinned(spec.model_copy(deep=True))
    for name, component in pinned.spec.components().items():
        if isinstance(component.version, LatestReleaseSource | DefaultBranchSource):
            pinned.requested[name] = str(component.version)
            # each component narrows `version` to its own sources; a symbolic one is pinned to one it takes
            component.version = _pinned(runner, repositories, name, component, pinned.warnings)  # pyright: ignore[reportAttributeAccessIssue]
    return pinned


def _pinned(
    runner: Runner, repositories: Repositories, name: str, component: ComponentSpec, warnings: list[str]
) -> ReleaseSource | GitSource | ArtifactSource:
    url = component_url(repositories, name, getattr(component, "repo", None))
    if isinstance(component.version, LatestReleaseSource):
        tag = latest_release(runner, name, url)
        if tag is not None:
            log.info("[%s] latest release: %s", name, tag)
            return ReleaseSource(tag=tag)
        if name.startswith("qfield-"):  # apps: building one is never a silent fallback
            raise PrerequisiteMissingError(f"{url} has no stable release for {name}", hint="check `repo` in the spec")
        warnings.append(f"{url} has no stable release: {name} from its default branch, which is not released")
    branch, sha = default_branch(runner, url)
    if name == "qfield-android":  # the head may be still building, or its build may have failed
        if runner.which("gh") is None:
            raise PrerequisiteMissingError(
                "gh missing (needed to find and download the CI builds of QField)",
                hint="install the GitHub CLI, then `gh auth login`",
            )
        built = latest_built_sha(runner, url, ANDROID_WORKFLOW, branch)
        if built is None:
            raise PrerequisiteMissingError(
                f"no successful {ANDROID_WORKFLOW} run on {branch} of {url}",
                hint="check `gh auth status`, or take a release (`qfield-android=release`)",
            )
        log.info("[%s] last build of %s: %s", name, branch, built[:12])
        return ArtifactSource(ref=built)
    log.info("[%s] head of %s: %s", name, branch, sha[:12])
    return GitSource(ref=sha)
