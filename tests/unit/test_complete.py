"""Completion: what Tab proposes, from the disk only, and silently nothing when it cannot tell."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
from typer.testing import CliRunner

from qfield_testbed.cli import app
from qfield_testbed.config import GlobalConfig
from qfield_testbed.deployment import Testbed
from qfield_testbed.doctor import run_checks
from qfield_testbed.runtimes.shell import FakeRunner, SubprocessRunner
from tests.unit.test_cli_deployment import fake_components, invoke, isolate  # noqa: F401


class LocalGit(SubprocessRunner):
    """The real `git` on the disk; anything else, or a command that uses the network, fails the test."""

    def run(self, cmd, **options):  # type: ignore[no-untyped-def]
        assert cmd[0] == "git", cmd
        assert not {"fetch", "clone", "ls-remote"} & set(cmd), cmd
        return super().run(cmd, **options)


@pytest.fixture
def testbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> Testbed:
    testbed = isolate(tmp_path, monkeypatch, runner)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    return testbed


def complete(line: str) -> dict[str, str]:
    """What fish receives for ``line``: each proposal with its explanation."""
    result = CliRunner().invoke(
        app,
        [],
        prog_name="qft",
        env={"_QFT_COMPLETE": "complete_fish", "_TYPER_COMPLETE_FISH_ACTION": "get-args", "_TYPER_COMPLETE_ARGS": line},
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), result.output
    entries = (entry.partition("\t") for entry in result.output.splitlines() if entry)
    return {value: text for value, _, text in entries}


@pytest.fixture
def mirror(testbed: Testbed, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A cached mirror of QFieldCloud, and a runner that refuses the network."""
    path = testbed.paths.git_mirrors / "opengisch-QFieldCloud.git"
    git = ["git", "-C", str(path)]
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(path)], check=True)
    tree = subprocess.run([*git, "mktree"], input="", capture_output=True, text=True, check=True).stdout.strip()
    identity = ["-c", "user.name=t", "-c", "user.email=t@t"]
    commit = subprocess.run(
        [*git, *identity, "commit-tree", tree, "-m", "x"], capture_output=True, text=True, check=True
    ).stdout.strip()
    for ref in ("refs/heads/master", "refs/heads/fix", "refs/tags/v26.9", "refs/tags/v26.28", "refs/tags/v27.0rc1"):
        subprocess.run([*git, "update-ref", ref, commit], check=True)
    monkeypatch.setattr("qfield_testbed.deployment.SubprocessRunner", LocalGit)
    return path


@pytest.mark.usefixtures("fake_components", "testbed")
def test_deployment_names() -> None:
    assert invoke(["deployment", "add", "fix", "qgis=host", "--ttl", "8h"]).exit_code == 0
    assert invoke(["deployment", "ensure", "ref", "qgis=host"]).exit_code == 0
    names = complete("qft deployment show ")
    assert names["ref"] == "running · qgis"
    assert names["fix"].startswith("created · qgis · expires ")
    assert set(complete("qft deployment remove fix r")) == {"ref"}
    assert set(complete("qft deployment ensure ")) == {"fix", "ref", "auto"}
    assert "qfieldsync=" in complete("qft deployment ensure -f spec.yaml ")
    assert complete("qft deployment start ref --component ") == {"qgis": "running"}
    assert complete("qft deployment launch ref ") == {"qgis": "QGIS with the profile of the deployment"}
    assert complete("qft deployment launch nope ") == {}


@pytest.mark.usefixtures("testbed")
def test_words_come_in_two_steps() -> None:
    first = complete("qft deployment ensure fix ")
    assert {"qfieldsync=", "qfieldcloud=", "qgis=", "release", "git"} <= set(first)
    assert set(complete("qft deployment ensure fix qfieldc")) == {"qfieldcloud="}
    options = complete("qft deployment ensure fix qfieldcloud.")
    assert options["qfieldcloud.worker_replicas="].endswith("(default: 1)")
    assert "qfieldcloud.test_account.demo_project=" in options
    assert set(complete("qft deployment ensure fix qfieldcloud.tls=")) == {
        "qfieldcloud.tls=true",
        "qfieldcloud.tls=false",
    }
    assert "qfieldcloud.test_account.superuser=true" in complete(
        "qft deployment ensure fix qfieldcloud.test_account.superuser="
    )
    assert set(complete("qft deployment ensure fix qgis.platform=x")) == {"qgis.platform=xcb"}
    assert complete("qft deployment ensure fix qfieldcloud.tls.x=") == {}
    assert complete("qft deployment ensure fix qfieldcloud.nope=") == {}


@pytest.mark.usefixtures("mirror")
def test_versions_from_the_cache() -> None:
    versions = complete("qft deployment ensure fix qfieldcloud=")
    assert versions["qfieldcloud=release"] == "latest release: v26.28"
    assert versions["qfieldcloud=git"] == "default branch: master"
    assert versions["qfieldcloud=."] == "this directory"
    assert {"qfieldcloud=release:v26.9", "qfieldcloud=git:fix"} <= set(versions)
    assert "qfieldcloud=release:v27.0rc1" not in versions
    unknown = complete("qft deployment ensure fix qfieldsync=")  # no mirror of it
    assert (unknown["qfieldsync=release"], unknown["qfieldsync=git"]) == ("latest release", "default branch")


def test_versions_of_each_component(testbed: Testbed) -> None:
    (testbed.paths.cache / "qgis-images" / "3.44").mkdir(parents=True)
    assert set(complete("qft deployment ensure x qgis=")) == {"qgis=host", "qgis=docker:ltr", "qgis=docker:3.44"}
    android = complete("qft deployment ensure x qfield-android=")
    assert android["qfield-android=."] == "builds this directory (long)"
    assert "CI" in android["qfield-android=git"]
    assert set(complete("qft deployment ensure x qfield-desktop=")) == {"qfield-desktop=release"}
    assert set(complete("qft deployment ensure x qfield-ios=")) == {"qfield-ios=build:"}


@pytest.mark.usefixtures("mirror")
def test_the_checkout_and_other_directories(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    root = tmp_path / "work" / "qfieldsync"
    (root / "qfieldsync").mkdir(parents=True)
    (root / "qfieldsync" / "metadata.txt").write_text("[general]\nname=QFieldSync\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (tmp_path / "work" / "other").mkdir()
    monkeypatch.chdir(root)
    here = complete("qft deployment ensure x qfieldsync=")
    assert here["qfieldsync=."] == "this directory: qfieldsync checkout detected"
    assert complete("qft deployment ensure x qfieldsync=../") == {
        "qfieldsync=../other": "",
        "qfieldsync=../qfieldsync": "checkout",
    }


@pytest.mark.usefixtures("mirror")
@pytest.mark.parametrize(
    ("typed", "proposed"),
    [
        # never a single proposal that ends with `=` or `:`: bash would add a space after it
        (["qfield-d"], ["qfield-desktop=", "qfield-desktop=release"]),
        (["qfieldcloud.w"], ["qfieldcloud.worker_replicas=", "qfieldcloud.worker_replicas=VALUE"]),
        (["qfield-ios", "="], ["build:", "build:VALUE"]),
        (["qfieldcloud", "="], [".", "git", "git:fix", "git:master", "release", "release:v26.28", "release:v26.9"]),
        (["qfieldcloud", "=", "rel"], ["release", "release:v26.28", "release:v26.9"]),
        (["qfieldcloud", "=", "git", ":", "ma"], ["master"]),
        (["qgis", "=", "host", "qfieldcloud.tls", "="], ["false", "true"]),
    ],
)
def test_bash_cuts_words_at_equals_and_colon(typed: list[str], proposed: list[str]) -> None:
    line = ["qft", "deployment", "ensure", "fix", *typed]
    env = {"_QFT_COMPLETE": "complete_bash", "COMP_WORDS": " ".join(line), "COMP_CWORD": str(len(line) - 1)}
    result = CliRunner().invoke(app, [], prog_name="qft", env=env)
    assert sorted(result.output.split()) == proposed


@pytest.mark.usefixtures("mirror")
def test_bash_new_word_after_equals_and_a_space() -> None:
    env = {
        "_QFT_COMPLETE": "complete_bash",
        "COMP_WORDS": "qft deployment ensure fix qfieldcloud = ",
        "COMP_CWORD": "6",
    }
    result = CliRunner().invoke(app, [], prog_name="qft", env=env)
    assert "qfieldsync=" in result.output.split()  # words, not versions of qfieldcloud


@pytest.mark.usefixtures("mirror")
@pytest.mark.parametrize(
    ("typed", "proposed"),
    [
        # never a single proposal that ends with `=` or `:`: zsh would add a space after it
        ("qfield-d", ["qfield-desktop=", "qfield-desktop=release"]),
        ("qfieldcloud.w", ["qfieldcloud.worker_replicas=", "qfieldcloud.worker_replicas=VALUE"]),
        ("qfield-ios=", ["qfield-ios=build:", "qfield-ios=build:VALUE"]),
        ("qfieldcloud=git:ma", ["qfieldcloud=git:master"]),
    ],
)
def test_zsh_adds_no_space_before_a_value(typed: str, proposed: list[str]) -> None:
    env = {"_QFT_COMPLETE": "complete_zsh", "_TYPER_COMPLETE_ARGS": f"qft deployment ensure fix {typed}"}
    result = CliRunner().invoke(app, [], prog_name="qft", env=env)
    values = re.findall(r'^(?:_arguments .*\(\()?"([^"]+)"', result.output, re.MULTILINE)
    assert sorted(value.replace("\\", "") for value in values) == proposed


@pytest.mark.usefixtures("testbed")
def test_other_values(tmp_path: Path) -> None:
    assert "20m" in complete("qft deployment ensure x --timeout ")
    assert set(complete("qft deployment keep x --ttl ")) == {"8h", "3d", "none"}
    assert complete("qft docs sp") == {"spec": "Deployment spec"}
    (tmp_path / "config.yaml").write_text("{broken")
    assert complete("qft deployment show ") == {}  # no traceback in the middle of a command line


def test_doctor_reports_a_missing_completion(
    config: GlobalConfig, runner: FakeRunner, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    testbed = Testbed(config, runner)
    monkeypatch.setenv("HOME", str(tmp_path))

    def check() -> list[tuple[bool, str]]:
        return [(c.ok, c.detail) for c in run_checks(testbed) if c.name == "shell completion"]

    monkeypatch.setenv("SHELL", "/usr/bin/fish")
    assert check() == [(False, "fish, not installed (`qft --install-completion`)")]
    installed = tmp_path / ".config" / "fish" / "completions" / "qft.fish"
    installed.parent.mkdir(parents=True)
    installed.write_text("")
    assert check() == [(True, "fish, installed")]
    monkeypatch.setenv("SHELL", "/bin/sh")
    assert check() == []
