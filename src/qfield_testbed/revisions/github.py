"""GitHub releases and Actions artifacts through the authenticated ``gh`` CLI."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from qfield_testbed.errors import MaterializationUnavailableError, UsageError
from qfield_testbed.runtimes.shell import Runner

log = logging.getLogger(__name__)

ANDROID_WORKFLOW = "android.yml"
"""The workflow of QField that builds its APKs."""


def owner_repo(url_or_slug: str) -> str:
    """``https://github.com/opengisch/QField`` or ``opengisch/QField`` → ``opengisch/QField``."""
    tail = url_or_slug.rstrip("/").removesuffix(".git")
    parts = tail.split("/")
    if len(parts) < 2:  # noqa: PLR2004
        raise UsageError(f"expected owner/name or a GitHub URL, got '{url_or_slug}'")
    return "/".join(parts[-2:])


def release_download(runner: Runner, repo: str, tag: str, pattern: str, dest: Path) -> Path:
    """Download the release asset matching ``pattern`` into ``dest`` and return its path."""
    dest.mkdir(parents=True, exist_ok=True)
    result = runner.run(
        [
            "gh",
            "release",
            "download",
            tag,
            "--repo",
            owner_repo(repo),
            "--pattern",
            pattern,
            "--dir",
            str(dest),
            "--clobber",
        ],
        check=False,
        timeout=1800,
    )
    if result.returncode != 0:
        raise MaterializationUnavailableError(
            f"no asset '{pattern}' in release {tag} of {repo}: {result.stderr.strip().splitlines()[-1:]}"
        )
    files = sorted(dest.glob(pattern))
    if not files:
        raise MaterializationUnavailableError(f"release {tag} of {repo}: asset '{pattern}' not found after download")
    return files[0]


def _latest_run(runner: Runner, repo: str, workflow: str, **filters: str) -> dict[str, Any] | None:
    """The latest successful run of ``workflow`` that matches ``filters``, or None."""
    query = [arg for key, value in filters.items() for arg in ("-f", f"{key}={value}")]
    path = f"repos/{owner_repo(repo)}/actions/workflows/{workflow}/runs"
    # `--method GET`: with parameters, `gh api` sends a POST otherwise
    cmd = ["gh", "api", "--method", "GET", path, *query, "-f", "status=success", "-f", "per_page=1"]
    result = runner.run(cmd, check=False)
    if result.returncode != 0:
        return None
    runs = json.loads(result.stdout or "{}").get("workflow_runs", [])
    return runs[0] if runs else None


def workflow_run_id(runner: Runner, repo: str, workflow: str, sha: str) -> int | None:
    """Id of the latest successful run of ``workflow`` for ``sha``, or None."""
    run = _latest_run(runner, repo, workflow, head_sha=sha)
    return int(run["id"]) if run else None


def latest_built_sha(runner: Runner, repo: str, workflow: str, branch: str) -> str | None:
    """The newest commit of ``branch`` that ``workflow`` built, or None; the pull requests of forks do not count."""
    run = _latest_run(runner, repo, workflow, branch=branch, event="push")
    return str(run["head_sha"]) if run else None


def artifact_download(runner: Runner, repo: str, run_id: int, name_pattern: str, dest: Path) -> Path:
    """Download the artifact whose name matches ``name_pattern`` and return its directory."""
    dest.mkdir(parents=True, exist_ok=True)
    result = runner.run(
        [
            "gh",
            "run",
            "download",
            str(run_id),
            "--repo",
            owner_repo(repo),
            "--pattern",
            name_pattern,
            "--dir",
            str(dest),
        ],
        check=False,
        timeout=1800,
    )
    if result.returncode != 0:
        raise MaterializationUnavailableError(
            f"artifact '{name_pattern}' of run {run_id} in {repo} unavailable (expired?): {result.stderr.strip()[-200:]}"
        )
    return dest
