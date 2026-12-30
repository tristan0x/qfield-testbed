"""`release` and `git`: what they mean is settled when a deployment is created, and does not move afterwards."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from qfield_testbed.bisect.scenario import BisectScenario
from qfield_testbed.bisect.session import BisectSession
from qfield_testbed.cli import main
from qfield_testbed.deployment import Testbed
from qfield_testbed.errors import ComponentFailureError, PrerequisiteMissingError, UnsupportedComponentError
from qfield_testbed.identity import normalize, spec_hash
from qfield_testbed.revisions.symbolic import component_url, default_branch, latest_release, pin
from qfield_testbed.runtimes.shell import FakeRunner
from qfield_testbed.spec import DeploymentSpec
from tests.unit.test_cli_deployment import CliQgis, fake_components, invoke, isolate  # noqa: F401

CLOUD = "name: demo\nqfieldcloud: {version: %s}\nqgis: {version: host}\n"


def has_releases(runner: FakeRunner, repo: str, tags: str) -> None:
    """`git ls-remote --tags` of ``repo`` answers ``tags`` from now on."""
    lines = "".join(f"{'0' * 40}\trefs/tags/{tag}\n" for tag in tags.split())
    runner.reply_when(lambda a: a[:3] == ("git", "ls-remote", "--tags") and a[-1].endswith(repo), stdout=lines)


def has_head(runner: FakeRunner, repo: str, sha: str, branch: str = "master") -> None:
    runner.reply_when(
        lambda a: a[:3] == ("git", "ls-remote", "--symref") and a[-2].endswith(repo),
        stdout=f"ref: refs/heads/{branch}\tHEAD\n{sha}\tHEAD\n",
    )


@pytest.fixture
def testbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> Testbed:
    return isolate(tmp_path, monkeypatch, runner)


def _pin(testbed: Testbed, text: str) -> tuple[dict[str, str], dict[str, str]]:
    pinned = pin(testbed.runner, testbed.config.repositories, DeploymentSpec.from_yaml(text))
    return {name: str(component.version) for name, component in pinned.spec.components().items()}, pinned.requested


def test_latest_release_is_the_newest_stable_tag(runner: FakeRunner) -> None:
    has_releases(runner, "QFieldCloud", "v26.9 v26.28 v27.0rc1 v26.3")
    assert latest_release(runner, "qfieldcloud", "https://github.com/opengisch/QFieldCloud") == "v26.28"
    assert latest_release(runner, "qfieldsync", "https://github.com/opengisch/qfieldsync") is None


def test_default_branch(runner: FakeRunner) -> None:
    has_head(runner, "QFieldCloud", "a" * 40, "main")
    assert default_branch(runner, "https://github.com/me/QFieldCloud") == ("main", "a" * 40)
    with pytest.raises(PrerequisiteMissingError, match="default branch"):
        default_branch(runner, "https://github.com/me/other")


def test_pin_every_component(testbed: Testbed, runner: FakeRunner) -> None:
    has_releases(runner, "QFieldCloud", "v26.28")
    has_releases(runner, "QField", "v4.4.0")
    has_head(runner, "me/qfieldsync", "b" * 40)
    has_head(runner, "opengisch/QField", "d" * 40)
    android = "name: a\nqfieldcloud: {version: release}\nqfield-android: {version: git}\n"
    with pytest.raises(PrerequisiteMissingError, match=r"no successful android\.yml run on master"):
        _pin(testbed, android)
    runner.available.discard("gh")
    with pytest.raises(PrerequisiteMissingError, match="gh missing"):
        _pin(testbed, android)
    runner.available.add("gh")
    runner.reply_when(  # the head is not built yet
        lambda a: a[:2] == ("gh", "api") and {"branch=master", "event=push"} <= set(a),
        stdout=json.dumps({"workflow_runs": [{"id": 7, "head_sha": "c" * 40}]}),
    )
    versions, requested = _pin(
        testbed,
        "name: a\nqfieldsync: {version: git, repo: 'https://github.com/me/qfieldsync'}\n"
        "qfield-android: {version: git}\nqfield-desktop: {version: release}\n",
    )
    assert versions == {
        "qfieldcloud": "release:v26.28",  # added as a dependency
        "qgis": "host",
        "qfieldsync": "git:" + "b" * 40,
        "qfield-android": "artifact:" + "c" * 40,
        "qfield-desktop": "release:v4.4.0",
    }
    assert requested == {
        "qfieldcloud": "release",
        "qfieldsync": "git",
        "qfield-android": "git",
        "qfield-desktop": "release",
    }


def test_without_a_release_the_default_branch(testbed: Testbed, runner: FakeRunner) -> None:
    has_head(runner, "QFieldCloud", "a" * 40)
    assert _pin(testbed, CLOUD % "release")[0]["qfieldcloud"] == "git:" + "a" * 40
    with pytest.raises(PrerequisiteMissingError, match="no stable release"):  # an app is not built instead
        _pin(testbed, "name: a\nqfieldcloud: {version: git}\nqfield-desktop: {version: release}\n")


def test_urls_of_the_apps(testbed: Testbed) -> None:
    repositories = testbed.config.repositories
    assert component_url(repositories, "qfield-android", "me/QField") == "https://github.com/me/QField"
    assert component_url(repositories, "qfield-desktop") == "https://github.com/opengisch/QField"


@pytest.mark.usefixtures("fake_components")
@pytest.mark.parametrize(("version", "before"), [("release", "release:v26.28"), ("git", "git:" + "a" * 40)])
def test_a_deployment_keeps_what_it_was_created_with(
    testbed: Testbed, runner: FakeRunner, monkeypatch: pytest.MonkeyPatch, version: str, before: str
) -> None:
    has_releases(runner, "QFieldCloud", "v26.28")
    has_head(runner, "QFieldCloud", "a" * 40)
    spec = DeploymentSpec.from_yaml(CLOUD % version)
    created = testbed.ensure(spec)
    assert created.created
    cloud = created.info.components["qfieldcloud"]
    assert (cloud.requested, cloud.source) == (version, before)
    assert created.info.components["qgis"].requested is None

    runner.responses.clear()  # a release and a commit later
    has_releases(runner, "QFieldCloud", "v26.28 v26.29")
    has_head(runner, "QFieldCloud", "b" * 40)
    again = testbed.ensure(spec)
    assert (again.created, again.info.components["qfieldcloud"].source) == (False, before)
    assert spec_hash(normalize(testbed, spec)) == created.spec_hash

    replaced = testbed.ensure(spec, replace=True)
    assert replaced.created
    assert replaced.info.components["qfieldcloud"].source == (
        "release:v26.29" if version == "release" else "git:" + "b" * 40
    )
    assert replaced.spec_hash == created.spec_hash
    monkeypatch.setattr(CliQgis, "check_host", lambda _self: ["no more disk"])
    assert testbed.ensure(spec, replace=True).created is False  # nothing new: nothing asked of the host
    with pytest.raises(UnsupportedComponentError, match="no more disk"):
        testbed.ensure(DeploymentSpec.from_yaml(CLOUD % "release:v26.3"), replace=True)
    assert testbed.registry.names() == ["demo"]


@pytest.mark.usefixtures("fake_components")
def test_a_replacement_that_cannot_be_pinned_keeps_the_deployment(testbed: Testbed, runner: FakeRunner) -> None:
    has_releases(runner, "QFieldCloud", "v26.28")
    testbed.ensure(DeploymentSpec.from_yaml(CLOUD % "release"))
    with pytest.raises(PrerequisiteMissingError, match="default branch"):  # no answer from the remote
        testbed.ensure(DeploymentSpec.from_yaml(CLOUD % "git"), replace=True)
    runner.responses.clear()  # the tags cannot be read, the default branch can: not a reason to leave the release
    runner.reply(["git", "ls-remote", "--tags"], returncode=128)
    has_head(runner, "QFieldCloud", "a" * 40)
    with pytest.raises(PrerequisiteMissingError, match="cannot read the releases"):
        testbed.ensure(DeploymentSpec.from_yaml(CLOUD % "release"), replace=True)
    assert testbed.deployment("demo").info().components["qfieldcloud"].source == "release:v26.28"


@pytest.mark.usefixtures("fake_components")
def test_the_fallback_to_the_default_branch_is_a_warning(
    testbed: Testbed,
    runner: FakeRunner,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
) -> None:
    has_head(runner, "QFieldCloud", "a" * 40)
    spec = DeploymentSpec.from_yaml(CLOUD % "release")
    assert "from its default branch" in testbed.ensure(spec).warnings[0]
    assert testbed.ensure(spec).warnings == []
    added = invoke(["--json", "deployment", "add", "other", "qfieldcloud=release"])
    assert "from its default branch" in json.loads(added.stdout)["warnings"][0]

    ensured = invoke(["--json", "deployment", "ensure", "said-once", "qfieldcloud=release"])
    assert len(json.loads(ensured.stdout)["warnings"]) == 1
    assert ensured.stderr.count("from its default branch") == 1

    def fail(_self: CliQgis) -> None:
        raise ComponentFailureError("no")

    monkeypatch.setattr(CliQgis, "start", fail)
    caplog.clear()
    with pytest.raises(ComponentFailureError) as failed:
        testbed.ensure(spec.model_copy(update={"name": "third"}))
    assert "from its default branch" in failed.value.details["warnings"][0]
    assert "from its default branch" in caplog.text
    monkeypatch.setattr(
        "sys.argv", ["qft", "--json", "deployment", "ensure", "fourth", "qfieldcloud=release", "qgis=host"]
    )
    capsys.readouterr()
    with pytest.raises(SystemExit):
        main()
    failure = json.loads(capsys.readouterr().out)
    assert failure["ok"] is False
    assert "from its default branch" in failure["warnings"][0]


@pytest.mark.usefixtures("fake_components")
def test_a_bisect_session_pins_its_fixed_components(testbed: Testbed, runner: FakeRunner, tmp_path: Path) -> None:
    has_releases(runner, "QFieldCloud", "v26.28")
    runner.reply_when(lambda a: "rev-parse" in a, stdout="c" * 40 + "\n")
    file = tmp_path / "s.yaml"
    file.write_text(
        "name: s\nbisect: {component: qfieldsync, good: v1, bad: v2, candidates: [v2]}\ntest: {manual: true}\n"
        "deployment:\n  qfieldcloud: {version: release, worker_replicas: 2}\n  qfieldsync: {remember_me: false}\n"
    )
    session = BisectSession.create(testbed, BisectScenario.from_file(file))
    fixed = BisectSession(testbed, session.name).state.scenario.deployment.as_mapping()
    assert fixed["qfieldcloud"]["version"] == {"kind": "release", "tag": "v26.28"}
    assert fixed["qfieldcloud"]["worker_replicas"] == 2
    assert fixed["qgis"]["version"] == {"kind": "host"}
    assert fixed["qfieldsync"] == {"remember_me": False}
