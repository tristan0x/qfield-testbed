"""`qft deployment ensure NAME WORD…`: deployments made without a spec file."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from qfield_testbed.deployment import Testbed
from qfield_testbed.errors import AlreadyExistsError, DeploymentExistsError, SpecError, UsageError
from qfield_testbed.request import SpecRequest, prepare_spec
from qfield_testbed.runtimes.shell import FakeRunner
from qfield_testbed.state import Status
from qfield_testbed.words import Words, parse_words
from tests.unit.test_cli_deployment import CliQgis, fake_components, invoke, isolate  # noqa: F401
from tests.unit.test_symbolic import has_head, has_releases

pytestmark = pytest.mark.usefixtures("fake_components")


@pytest.fixture
def testbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> Testbed:
    testbed = isolate(tmp_path, monkeypatch, runner)
    has_releases(runner, "QFieldCloud", "v26.28 v26.29")
    has_head(runner, "QFieldCloud", "a" * 40)
    here = tmp_path / "here"
    here.mkdir()
    monkeypatch.chdir(here)
    return testbed


@pytest.fixture
def plugin_checkout(testbed: Testbed, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The current directory is a plugin checkout, the one project whose components are all faked here."""
    del testbed
    root = tmp_path / "my-plugin"
    root.mkdir()
    (root / "metadata.txt").write_text("[general]\nname=Mine\n")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    monkeypatch.chdir(root)
    return root


def _ensure(*args: str) -> dict[str, Any]:
    result = invoke(["--json", "deployment", "ensure", *args])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)["data"]
    assert isinstance(data, dict)
    return data


def test_a_name_and_words(testbed: Testbed) -> None:
    data = _ensure("rel", "qfieldcloud=release", "qgis=host", "qfieldcloud.worker_replicas=2")
    assert (data["name"], data["created"], data["status"]) == ("rel", True, "running")
    assert data["components"]["qfieldcloud"]["source"] == "release:v26.29"
    assert data["components"]["qfieldcloud"]["requested"] == "release"
    assert testbed.deployment("rel").spec.qfieldcloud.worker_replicas == 2  # type: ignore[union-attr]
    assert _ensure("rel", "qgis=host", "qfieldcloud=release", "qfieldcloud.worker_replicas=2")["created"] is False
    refused = invoke(["deployment", "ensure", "rel", "qfieldcloud=git"])
    assert isinstance(refused.exception, AlreadyExistsError)
    assert "auto" in (refused.exception.hint or "")
    assert _ensure("rel", "qfieldcloud=git", "--replace")["components"]["qfieldcloud"]["requested"] == "git"


def test_a_name_alone_reuses_the_deployment_as_it_is(testbed: Testbed) -> None:
    created = _ensure("fix", "qfieldcloud=git")
    testbed.deployment("fix").stop()
    again = _ensure("fix")
    assert (again["created"], again["started"], again["spec_hash"]) == (False, True, created["spec_hash"])
    assert _ensure("fix")["started"] is False
    assert invoke(["deployment", "add", "plain", "qgis=host"]).exit_code == 0
    assert testbed.deployment("plain").state.status is Status.CREATED
    assert _ensure("plain")["spec_hash"] is None  # created by `add`: it has no recorded identity
    assert "deployment plain reused" in invoke(["deployment", "ensure", "plain"]).output


def test_nothing_to_deploy(testbed: Testbed) -> None:
    del testbed
    _ensure("old", "qgis=host")
    refused = invoke(["deployment", "ensure", "fix"]).exception
    assert isinstance(refused, UsageError)
    assert "ensure fix qfieldsync=git" in (refused.hint or "")
    assert "old" in (refused.hint or "")
    # --replace needs to know what to deploy instead
    replaced = invoke(["deployment", "ensure", "old", "--replace"]).exception
    assert isinstance(replaced, UsageError)
    added = invoke(["deployment", "add", "old"]).exception
    for error in (replaced, added):
        assert "'old' exists" in str(error)
        assert "`qft deployment ensure old` reuses it" in (getattr(error, "hint", None) or "")


@pytest.mark.usefixtures("testbed")
def test_a_default_source_with_another_qgis() -> None:
    prepared = prepare_spec(Testbed(), SpecRequest(name="rel", words=parse_words(["release", "qgis=docker:ltr"])))
    versions = {name: str(component.version) for name, component in prepared.spec.components().items()}
    assert versions == {"qfieldcloud": "release", "qgis": "docker:ltr", "qfieldsync": "release"}
    file = SpecRequest(words=parse_words(["release"]), spec_yaml="name: a\nqgis: {version: host}\n")
    assert "applies to nothing" in prepare_spec(Testbed(), file).warnings[0]
    empty = prepare_spec(Testbed(), SpecRequest(words=parse_words(["release"]), spec_yaml="name: a\n"))
    assert set(empty.spec.components()) == {"qfieldcloud", "qgis", "qfieldsync"}


@pytest.mark.usefixtures("testbed")
def test_directories_that_cannot_be_read(monkeypatch: pytest.MonkeyPatch, plugin_checkout: Path) -> None:
    """Before Python 3.14, `is_file` raises in a directory of another user, such as a database volume."""
    is_file = Path.is_file

    def refuse(self: Path, **options: bool) -> bool:
        if self.parent.name == "a-volume":
            raise PermissionError(self)
        return is_file(self, **options)

    monkeypatch.setattr(Path, "is_file", refuse)
    (plugin_checkout / "a-volume").mkdir()
    (plugin_checkout / "metadata.txt").rename(plugin_checkout / "a-volume" / "metadata.txt")
    assert _ensure("one", "qgis=host")["created"]
    (plugin_checkout / ".git").rename(plugin_checkout / "git")
    monkeypatch.setattr(Path, "iterdir", refuse)  # outside a checkout nothing is even listed
    assert prepare_spec(Testbed(), SpecRequest(name="two", words=parse_words(["qgis=host"]))).spec.qgis


@pytest.mark.parametrize(
    ("args", "message", "hint"),
    [
        (["qfieldcloud=git"], "needs a name", "`-f`"),
        (["spec.yaml"], "'spec.yaml' is not a deployment name", "-f spec.yaml"),
        (["-"], "'-' is not a deployment name", "-f -"),
    ],
)
@pytest.mark.usefixtures("testbed")
def test_names(args: list[str], message: str, hint: str) -> None:
    refused = invoke(["deployment", "ensure", *args]).exception
    assert isinstance(refused, UsageError)
    assert message in str(refused)
    assert hint in (refused.hint or "")


def test_a_file_with_words(testbed: Testbed, tmp_path: Path) -> None:
    file = tmp_path / "spec.yaml"
    file.write_text("name: from-file\nqfieldcloud: {version: git:x}\n")
    assert _ensure("-f", str(file), "qfieldcloud.worker_replicas=2")["name"] == "from-file"
    assert _ensure("named", "-f", str(file))["name"] == "named"
    assert testbed.deployment("from-file").spec.qfieldcloud.worker_replicas == 2  # type: ignore[union-attr]
    again = invoke(["deployment", "add", "named", "-f", str(file)])
    assert isinstance(again.exception, DeploymentExistsError)
    file.write_text("name: git\nqgis: {version: host}\n")
    assert isinstance(invoke(["deployment", "ensure", "-f", str(file)]).exception, SpecError)


@pytest.mark.usefixtures("testbed")
def test_auto_names(tmp_path: Path) -> None:
    first = _ensure("auto", "qgis=host", "qfieldcloud=git")
    assert first["name"] == f"qfieldcloud-{first['spec_hash'][:6]}"
    assert _ensure("auto", "qfieldcloud=git", "qgis=host")["name"] == first["name"]  # whatever the order
    file = tmp_path / "spec.yaml"
    file.write_text("name: demo\nqgis: {version: host}\n")
    assert _ensure("auto", "-f", str(file))["name"].startswith("demo-")
    assert "only with `ensure`" in str(invoke(["deployment", "add", "auto", "qgis=host"]).exception)


def test_the_checkout_of_the_current_directory(testbed: Testbed, plugin_checkout: Path, tmp_path: Path) -> None:
    created = _ensure("auto", "qgis=host")
    assert created["name"].startswith("my-plugin-")
    [plugin] = testbed.deployment(created["name"]).spec.qgis.plugins  # type: ignore[union-attr]
    assert plugin.path == plugin_checkout
    _ensure("bare", "qgis=host", "--no-detect")
    assert testbed.deployment("bare").spec.qgis.plugins == []  # type: ignore[union-attr]
    file = tmp_path / "spec.yaml"
    file.write_text("name: file\nqgis: {version: host}\n")
    _ensure("-f", str(file))  # a spec file stands on its own
    assert testbed.deployment("file").spec.qgis.plugins == []  # type: ignore[union-attr]


def test_a_folder_that_is_not_a_checkout_is_not_deployed(testbed: Testbed) -> None:
    Path("plugin").mkdir()
    Path("plugin/metadata.txt").write_text("[general]\nname=Mine\n")
    _ensure("x", "qgis=host")
    assert testbed.deployment("x").spec.qgis.plugins == []  # type: ignore[union-attr]


def test_building_qfield_warns_before_it_starts(testbed: Testbed, runner: FakeRunner) -> None:
    runner.reply_when(lambda a: "--abbrev-ref" in a, stdout="my-branch\n")
    request = SpecRequest(name="app", words=Words({"qfield-android": "."}))
    prepared = prepare_spec(testbed, request)
    assert any("qfield-android=artifact:my-branch" in warning for warning in prepared.warnings)
    artifact = SpecRequest(name="app", words=Words({"qfield-android": "git"}))
    assert prepare_spec(testbed, artifact).warnings == []


def test_ensure_has_a_default_timeout(testbed: Testbed, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float | None] = []
    ensure = testbed.ensure

    def record(self: Testbed, spec: Any, **options: Any) -> Any:
        del self
        seen.append(options["timeout"])
        return ensure(spec, **options)

    monkeypatch.setattr(Testbed, "ensure", record)
    _ensure("t", "qgis=host")
    assert seen == [20 * 60]
    assert "start qgis" in CliQgis.calls
