from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Iterator, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest
from typer.testing import CliRunner, Result

from qfield_testbed import deployment as deployment_module
from qfield_testbed.cli import app, main
from qfield_testbed.components import REGISTRY, Component, register
from qfield_testbed.config import GlobalConfig
from qfield_testbed.deployment import Deployment, Testbed
from qfield_testbed.errors import (
    ComponentFailureError,
    DeploymentBusyError,
    HealthTimeoutError,
    MaterializationUnavailableError,
    RefusedError,
    ResourceExhaustedError,
    TestbedError,
    TimeoutExceededError,
    UnknownDeploymentError,
)
from qfield_testbed.revisions import Revision
from qfield_testbed.runtimes.shell import FakeRunner, SubprocessRunner
from qfield_testbed.spec import DeploymentSpec
from qfield_testbed.state import Status

# --- shared helpers (imported by the other test_cli_* modules) ----------------------------------------------


class CliQgis(Component):
    """A `qgis` stand-in: records its lifecycle, writes a launcher and can show logs."""

    name = "qgis"
    calls: ClassVar[list[str]] = []

    def resolve(self) -> Revision:
        return Revision(source=self.spec.version, label="host-4.2.3")  # type: ignore[union-attr]

    def materialize(self, revision: Revision) -> Path:
        return self.ctx.paths.cache / revision.key

    def render(self, revision: Revision, materialized: Path) -> None:
        launcher = self.ctx.directory / "bin" / "qgis"
        launcher.parent.mkdir(parents=True, exist_ok=True)
        launcher.write_text("#!/bin/sh\n")

    def start(self) -> None:
        self.calls.append("start qgis")

    def stop(self) -> None:
        self.calls.append("stop qgis")

    def remove(self) -> None:
        self.calls.append("remove qgis")

    def describe(self) -> dict[str, Any]:
        return {"profile": "testbed", "missing": None}

    def logs(self, *, follow: bool = False, capture: bool = False, **options: Any) -> str | None:
        self.calls.append(f"logs qgis follow={follow} {options}")
        return "qgis says hi\n" if capture else None


class CliCloud(CliQgis):
    """A `qfieldcloud` stand-in whose revision follows its version ref; revisions starting with `dead` cannot be built."""

    name = "qfieldcloud"

    def resolve(self) -> Revision:
        version = self.spec.version  # type: ignore[union-attr]
        ref = str(getattr(version, "ref", None) or getattr(version, "tag", None) or version)
        return Revision(source=version, label=ref[:12], sha=ref)

    def materialize(self, revision: Revision) -> Path:
        if revision.label.startswith("dead"):
            raise MaterializationUnavailableError(f"cannot build {revision.label}")
        return super().materialize(revision)

    def render(self, revision: Revision, materialized: Path) -> None:
        pass

    def start(self) -> None:
        self.calls.append("start qfieldcloud")

    def stop(self) -> None:
        self.calls.append("stop qfieldcloud")

    def remove(self) -> None:
        self.calls.append("remove qfieldcloud")

    def describe(self) -> dict[str, Any]:
        revision = self.state.revision
        return {"url": "http://127.0.0.1:1/", "version": revision.label if revision else None}


@pytest.fixture
def fake_components() -> Iterator[None]:
    saved = dict(REGISTRY)
    REGISTRY.clear()
    register(CliQgis)
    register(CliCloud)
    CliQgis.calls = []
    yield
    REGISTRY.clear()
    REGISTRY.update(saved)


def isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> Testbed:
    """Point the CLI's `Testbed()` at a temporary home/cache/config and at ``runner``; return an equivalent testbed."""
    config_file = tmp_path / "config.yaml"
    config_file.write_text("port_base: 30000\nmax_slots: 5\n")
    monkeypatch.setenv("QFT_CONFIG", str(config_file))
    monkeypatch.setenv("QFT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("QFT_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setattr(deployment_module, "SubprocessRunner", lambda: runner)
    return Testbed(GlobalConfig.load(), runner)


def invoke(args: Sequence[str], stdin: str | None = None) -> Result:
    return CliRunner().invoke(app, list(args), input=stdin)


# --- tests ----------------------------------------------------------------------------------------------------

SPEC = "name: demo\nqgis: {version: host}\n"
SPEC_WITH_CLOUD = "name: demo\nqfieldcloud: {version: release:v26.28}\nqgis: {version: host}\n"


@pytest.fixture
def testbed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, runner: FakeRunner) -> Testbed:
    return isolate(tmp_path, monkeypatch, runner)


@pytest.fixture
def spec_file(tmp_path: Path) -> Path:
    file = tmp_path / "spec.yaml"
    file.write_text(SPEC)
    return file


@pytest.fixture
def added(testbed: Testbed, spec_file: Path) -> Testbed:
    assert invoke(["deployment", "add", "-f", str(spec_file)]).exit_code == 0
    return testbed


@pytest.mark.usefixtures("fake_components")
def test_add_registers_and_suggests_start(testbed: Testbed, spec_file: Path) -> None:
    result = invoke(["deployment", "add", "-f", str(spec_file)])
    assert result.exit_code == 0, result.output
    assert "deployment demo registered on slot 0 (ports 30000–30099)" in result.output
    assert "Next: qft deployment start demo" in result.output
    assert testbed.deployment("demo").state.status is Status.CREATED


@pytest.mark.usefixtures("fake_components")
def test_add_from_stdin_with_overrides_and_start(testbed: Testbed) -> None:
    result = invoke(
        ["deployment", "add", "other", "qfieldcloud=release:v26.30", "-f", "-", "--start"],
        stdin=SPEC_WITH_CLOUD,
    )
    assert result.exit_code == 0, result.output
    assert "deployment other is running" in result.output
    assert "test account: testbed / " in result.output
    assert "version: v26.30" in result.output
    assert "missing" not in result.output  # None facts are hidden
    deployment = testbed.deployment("other")
    assert deployment.state.status is Status.RUNNING
    assert CliQgis.calls == ["start qfieldcloud", "start qgis"]


@pytest.mark.usefixtures("fake_components", "testbed")
@pytest.mark.parametrize("bad", ["novalue", "=value"])
def test_add_rejects_malformed_words(spec_file: Path, bad: str) -> None:
    result = invoke(["deployment", "add", "demo", bad, "-f", str(spec_file)])
    assert result.exit_code == 1
    assert isinstance(result.exception, TestbedError)
    assert f"'{bad}' is not a word of a spec" in str(result.exception)


@pytest.mark.usefixtures("fake_components", "testbed")
def test_list_without_deployments() -> None:
    result = invoke(["deployment", "list"])
    assert result.exit_code == 0
    assert "No deployment yet" in result.output


@pytest.mark.usefixtures("fake_components", "added")
def test_list_shows_slot_ports_and_status() -> None:
    result = invoke(["deployment", "list"])
    assert result.exit_code == 0
    assert "NAME" in result.output
    line = next(line for line in result.output.splitlines() if line.startswith("demo"))
    assert "30000–30099" in line
    assert "created" in line
    assert "qgis created" in line


@pytest.mark.usefixtures("fake_components", "added")
def test_show_text_and_json(testbed: Testbed) -> None:
    text = invoke(["deployment", "show", "demo"])
    assert text.exit_code == 0
    assert "demo  created  slot 0  network qft-demo" in text.output
    assert f"directory: {testbed.paths.deployment_dir('demo')}" in text.output
    assert "qgis  created" in text.output
    for flags in (["deployment", "show", "demo", "--json"], ["--json", "deployment", "show", "demo"]):
        as_json = invoke(flags)
        assert as_json.exit_code == 0
        envelope = json.loads(as_json.stdout)
        assert (envelope["schema_version"], envelope["ok"], envelope["warnings"]) == (1, True, [])
        info = envelope["data"]
        assert info["name"] == "demo"
    assert info["components"]["qgis"]["version"] == "host"
    assert info["components"]["qgis"]["source"] == "host"


@pytest.mark.usefixtures("fake_components", "testbed")
def test_show_unknown_deployment() -> None:
    result = invoke(["deployment", "show", "nope"])
    assert result.exit_code == 1
    assert isinstance(result.exception, UnknownDeploymentError)


@pytest.mark.usefixtures("fake_components", "added")
def test_start_stop_restart(testbed: Testbed) -> None:
    started = invoke(["deployment", "start", "demo"])
    assert started.exit_code == 0, started.output
    assert "deployment demo is running" in started.output
    assert "profile: testbed" in started.output
    assert testbed.deployment("demo").state.status is Status.RUNNING

    stopped = invoke(["deployment", "stop", "demo", "--component", "qgis"])
    assert stopped.exit_code == 0
    assert "deployment demo stopped" in stopped.output
    assert testbed.deployment("demo").state.component("qgis").status is Status.STOPPED

    restarted = invoke(["deployment", "restart", "demo"])
    assert restarted.exit_code == 0
    assert "deployment demo restarted" in restarted.output
    assert CliQgis.calls == ["start qgis", "stop qgis", "stop qgis", "start qgis"]
    assert testbed.deployment("demo").state.status is Status.RUNNING


@pytest.mark.usefixtures("terminal")
@pytest.mark.usefixtures("fake_components", "added")
def test_remove_asks_for_confirmation(testbed: Testbed) -> None:
    declined = invoke(["deployment", "remove", "demo"], stdin="n\n")
    assert declined.exit_code == 1
    assert "Remove deployment 'demo' and all its data?" in declined.output
    assert "Aborted" in declined.output
    assert [d.name for d in testbed.deployments()] == ["demo"]

    accepted = invoke(["deployment", "remove", "demo"], stdin="y\n")
    assert accepted.exit_code == 0
    assert "deployment demo removed" in accepted.output
    assert testbed.deployments() == []
    assert not testbed.paths.deployment_dir("demo").exists()


@pytest.mark.usefixtures("fake_components", "terminal")
def test_remove_several(testbed: Testbed, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("a", "b", "c", "d"):
        testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", name)))
    unknown = invoke(["deployment", "remove", "a", "nope", "--yes"])
    assert isinstance(unknown.exception, UnknownDeploymentError)
    assert testbed.registry.names() == ["a", "b", "c", "d"]  # checked before the first is removed
    asked = invoke(["deployment", "remove", "a", "b", "a"], stdin="y\n")
    assert "Remove deployments 'a', 'b' and all their data?" in asked.output
    assert testbed.registry.names() == ["c", "d"]

    remove = Deployment.remove

    def fail_on_d(self: Deployment) -> None:
        if self.name == "d":
            raise ComponentFailureError("busy")
        remove(self)

    monkeypatch.setattr(Deployment, "remove", fail_on_d)
    failed = invoke(["deployment", "remove", "c", "d", "--yes"]).exception
    assert isinstance(failed, ComponentFailureError)
    assert failed.details["removed"] == ["c"]
    monkeypatch.setattr(Deployment, "remove", lambda self: remove(self, lock_timeout=0))
    testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "c")))
    with testbed.deployment("d").locked():  # another command starts it
        busy = invoke(["deployment", "remove", "c", "d", "--yes"]).exception
    assert isinstance(busy, DeploymentBusyError)
    assert busy.details["removed"] == ["c"]
    monkeypatch.setattr(Deployment, "remove", remove)
    testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "e")))
    result = invoke(["--json", "deployment", "remove", "d", "e", "--yes"])
    assert json.loads(result.stdout)["data"] == {
        "deployments": [{"name": "d", "removed": True}, {"name": "e", "removed": True}]
    }


@pytest.mark.usefixtures("fake_components")
def test_remove_warns_about_bisect_session(testbed: Testbed) -> None:
    testbed.add(DeploymentSpec.from_yaml(SPEC), session="hunt")
    result = invoke(["deployment", "remove", "demo"], stdin="n\n")
    assert result.exit_code == 1
    assert "belongs to bisect session 'hunt'" in result.stderr
    confirmed = invoke(["deployment", "remove", "demo", "--yes"])
    assert confirmed.exit_code == 0
    assert "bisect session" not in confirmed.stderr
    assert testbed.deployments() == []


@pytest.mark.usefixtures("fake_components")
def test_logs_follows_components_that_have_logs(testbed: Testbed) -> None:
    REGISTRY["qfieldcloud"] = type("NoLogsCloud", (CliCloud,), {"logs": Component.logs})
    testbed.add(DeploymentSpec.from_yaml(SPEC_WITH_CLOUD))
    result = invoke(["deployment", "logs", "demo", "-f"])
    assert result.exit_code == 0
    assert CliQgis.calls == ["logs qgis follow=True {'tail': 200, 'since': None, 'service': None}"]
    only = invoke(["deployment", "logs", "demo", "--component", "qgis", "--tail", "5", "--since", "10m"])
    assert only.exit_code == 0
    assert CliQgis.calls[-1] == "logs qgis follow=False {'tail': 5, 'since': '10m', 'service': None}"
    captured = invoke(["--json", "deployment", "logs", "demo"])
    assert json.loads(captured.stdout)["data"] == {"components": {"qgis": "qgis says hi\n"}}
    refused = invoke(["--json", "deployment", "logs", "demo", "--follow"])
    assert "--follow streams forever" in str(refused.exception)


@pytest.fixture
def subprocess_calls(monkeypatch: pytest.MonkeyPatch) -> list[tuple[list[str], dict[str, str] | None]]:
    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run(
        cmd: list[str], *, env: dict[str, str] | None = None, check: bool, **_: Any
    ) -> subprocess.CompletedProcess[str]:
        assert check is False
        calls.append((cmd, env))
        return subprocess.CompletedProcess(cmd, 3)

    monkeypatch.setattr(subprocess, "run", fake_run)
    return calls


@pytest.mark.usefixtures("fake_components", "added")
def test_launch(testbed: Testbed, subprocess_calls: list[tuple[list[str], dict[str, str] | None]]) -> None:
    before_start = invoke(["deployment", "launch", "demo", "qgis"])
    assert before_start.exit_code == 1
    assert "no launcher 'qgis' in deployment 'demo' (start it first)" in str(before_start.exception)

    assert invoke(["deployment", "start", "demo"]).exit_code == 0
    unknown = invoke(["deployment", "launch", "demo", "android"])
    assert "no launcher 'android' in deployment 'demo'; available: qgis" in str(unknown.exception)

    launched = invoke(["deployment", "launch", "demo", "qgis"])
    assert launched.exit_code == 0
    launcher = testbed.paths.deployment_dir("demo") / "bin" / "qgis"
    assert f"launching {launcher}" in launched.output
    assert "(Qt platform: session" in " ".join(launched.output.split())
    assert subprocess_calls == [([str(launcher)], None)]


@pytest.mark.usefixtures("fake_components", "added")
def test_run_passes_the_environment_and_exit_code() -> None:
    # the environment is merged over the current one: PATH is still there
    script = 'test "$QFT_DEPLOYMENT" = demo && test -n "$PATH" && exit 3'
    result = invoke(["deployment", "run", "demo", "--", "sh", "-c", script])
    assert result.exit_code == 3


@pytest.mark.usefixtures("fake_components")
def test_run_finds_the_launchers_first(testbed: Testbed, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    host = tmp_path / "usr-bin"
    host.mkdir()
    (host / "qgis").write_text("#!/bin/sh\nexit 1\n")
    (host / "qgis").chmod(0o755)
    monkeypatch.setenv("PATH", f"{host}:/usr/bin:/bin")
    directory = testbed.add(DeploymentSpec.from_yaml(SPEC)).directory
    launcher = directory / "bin" / "qgis"
    launcher.parent.mkdir()
    launcher.write_text('#!/bin/sh\necho "launched $1"\n')
    launcher.chmod(0o755)
    result = invoke(["--json", "deployment", "run", "demo", "--", "qgis", "--code"])
    assert json.loads(result.stdout)["data"]["stdout_tail"] == "launched --code\n"
    # a `qft` run there still finds the QGIS of the host, not the launcher
    monkeypatch.setenv("QFT_DEPLOYMENT_DIR", str(directory))
    monkeypatch.setenv("PATH", f"{directory / 'bin'}:{host}")
    assert SubprocessRunner().which("qgis") == str(host / "qgis")


@pytest.mark.usefixtures("fake_components", "added")
def test_run_in_json_mode_captures_the_output() -> None:
    script = "echo one; echo two; echo oops >&2; exit 4"
    result = invoke(["--json", "deployment", "run", "demo", "--tail-lines", "1", "--", "sh", "-c", script])
    assert result.exit_code == 0  # qft ran the command; its own failure is data
    data = json.loads(result.stdout)["data"]
    assert (data["exit_code"], data["timed_out"]) == (4, False)
    assert (data["stdout_tail"], data["stderr_tail"]) == ("two\n", "oops\n")


@pytest.mark.usefixtures("fake_components", "added")
def test_run_timeout_kills_the_whole_process_group(tmp_path: Path) -> None:
    marker = tmp_path / "survived"
    script = f"(sleep 3; touch {marker}) & echo started; sleep 30"
    result = invoke(["--json", "deployment", "run", "demo", "--timeout", "1s", "--", "sh", "-c", script])
    assert isinstance(result.exception, TimeoutExceededError)
    assert result.exception.details["timed_out"] is True
    assert result.exception.details["stdout_tail"] == "started\n"
    time.sleep(3.5)
    assert not marker.exists(), "the background child outlived the timeout"


@pytest.mark.usefixtures("fake_components", "added")
def test_run_without_command(subprocess_calls: list[tuple[list[str], dict[str, str] | None]]) -> None:
    result = invoke(["deployment", "run", "demo", "--"])
    assert result.exit_code == 1
    assert "usage: qft deployment run NAME [--timeout 10m] -- CMD" in str(result.exception)
    assert subprocess_calls == []


@pytest.mark.usefixtures("fake_components")
def test_env_is_shell_quoted(testbed: Testbed) -> None:
    deployment = testbed.add(DeploymentSpec.from_yaml(SPEC_WITH_CLOUD))
    assert deployment.state.credentials is not None
    deployment.state.credentials.password = "it's"
    deployment.save()
    result = invoke(["deployment", "env", "demo"])
    assert result.exit_code == 0
    lines = result.output.splitlines()
    assert lines == sorted(lines)
    assert "export QFT_DEPLOYMENT='demo'" in lines
    assert "export QFT_QFIELDCLOUD_PASSWORD='it'\\''s'" in lines
    evaluated = subprocess.run(
        ["sh", "-c", result.output + 'printf %s "$QFT_QFIELDCLOUD_PASSWORD"'],
        capture_output=True,
        text=True,
        check=True,
    )
    assert evaluated.stdout == "it's"


@pytest.mark.usefixtures("fake_components", "added")
def test_remove_without_a_terminal_names_the_way_out(testbed: Testbed) -> None:
    refused = invoke(["deployment", "remove", "demo"], stdin="")
    assert isinstance(refused.exception, RefusedError)
    assert str(refused.exception) == "refusing to remove 'demo' without confirmation: stdin is not a terminal"
    assert refused.exception.hint == "pass --yes"
    assert [d.name for d in testbed.deployments()] == ["demo"]
    assert invoke(["deployment", "remove", "demo", "--yes"]).exit_code == 0
    assert testbed.deployments() == []


@pytest.mark.usefixtures("fake_components", "added", "terminal")
def test_non_interactive_mode_refuses_even_with_a_terminal(testbed: Testbed, monkeypatch: pytest.MonkeyPatch) -> None:
    for args in (["--non-interactive", "deployment", "remove", "demo"], ["--json", "deployment", "remove", "demo"]):
        refused = invoke(args, stdin="y\n")
        assert isinstance(refused.exception, RefusedError), args
        assert "running non-interactively" in str(refused.exception)
    monkeypatch.setenv("QFT_NONINTERACTIVE", "true")
    assert isinstance(invoke(["deployment", "remove", "demo"], stdin="y\n").exception, RefusedError)
    assert [d.name for d in testbed.deployments()] == ["demo"]


@pytest.mark.usefixtures("fake_components", "added")
def test_force_no_longer_skips_the_confirmation(testbed: Testbed) -> None:
    result = invoke(["deployment", "remove", "demo", "--force"])
    assert isinstance(result.exception, RefusedError)
    assert result.exception.hint == "pass --yes"
    assert [d.name for d in testbed.deployments()] == ["demo"]


@pytest.mark.usefixtures("fake_components", "added")
def test_installed_qft_exits_with_the_command_code(monkeypatch: pytest.MonkeyPatch) -> None:
    """Through `main()`, the console script, not CliRunner: click returns the code instead of raising it."""
    monkeypatch.setattr(sys, "argv", ["qft", "deployment", "run", "demo", "--", "sh", "-c", "exit 3"])
    with pytest.raises(SystemExit) as exited:
        main()
    assert exited.value.code == 3


@pytest.mark.usefixtures("fake_components", "added")
def test_env_formats() -> None:
    dotenv = invoke(["deployment", "env", "demo", "--format", "dotenv"])
    assert dotenv.exit_code == 0
    assert 'QFT_DEPLOYMENT="demo"' in dotenv.stdout.splitlines()
    as_json = invoke(["deployment", "env", "demo", "--format", "json"])
    assert json.loads(as_json.stdout)["data"]["variables"]["QFT_DEPLOYMENT"] == "demo"
    unknown = invoke(["deployment", "env", "demo", "--format", "yaml"])
    assert "unknown format 'yaml'" in str(unknown.exception)


@pytest.mark.usefixtures("fake_components", "added")
def test_start_and_restart_take_a_timeout(testbed: Testbed) -> None:
    assert invoke(["deployment", "start", "demo", "--timeout", "10m"]).exit_code == 0
    assert invoke(["deployment", "restart", "demo", "--timeout", "90s"]).exit_code == 0
    assert testbed.deployment("demo").state.status is Status.RUNNING
    bogus = invoke(["deployment", "start", "demo", "--timeout", "soon"])
    assert "invalid duration 'soon'" in str(bogus.exception)


@pytest.mark.usefixtures("fake_components", "added")
def test_failed_start_answers_with_details_in_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def unhealthy(self: Component, timeout: float = 180) -> None:
        raise HealthTimeoutError("http://127.0.0.1:1/ not healthy after 1s", details={"probe": "http://127.0.0.1:1/"})

    monkeypatch.setattr(CliQgis, "health", unhealthy)
    monkeypatch.setattr(sys, "argv", ["qft", "--json", "deployment", "start", "demo", "--timeout", "10m"])
    with pytest.raises(SystemExit) as exited:
        main()
    assert exited.value.code == 6
    error = json.loads(capsys.readouterr().out)["error"]
    assert error["code"] == "TIMEOUT"
    assert error["message"] == "qgis: http://127.0.0.1:1/ not healthy after 1s"
    assert {key: error["details"][key] for key in ("component", "step", "probe")} == {
        "component": "qgis",
        "step": "health",
        "probe": "http://127.0.0.1:1/",
    }


@pytest.mark.usefixtures("fake_components", "added")
@pytest.mark.parametrize(
    ("args", "touches"),
    [
        (["deployment", "show", "demo"], True),
        (["deployment", "env", "demo"], True),
        (["deployment", "logs", "demo"], True),
        (["deployment", "start", "demo"], True),
        (["deployment", "list"], False),
        (["deployment", "stop", "demo"], False),
    ],
)
def test_using_a_deployment_restarts_its_ttl(
    testbed: Testbed, monkeypatch: pytest.MonkeyPatch, args: list[str], touches: bool
) -> None:
    later = datetime(2030, 1, 1, tzinfo=UTC)
    monkeypatch.setattr("qfield_testbed.state._now", lambda: later)
    assert invoke(args).exit_code == 0
    assert (testbed.registry.load().deployments["demo"].last_used_at == later) is touches


@pytest.mark.usefixtures("fake_components")
def test_agent_deployments_get_the_configured_ttl(testbed: Testbed) -> None:
    agent = testbed.add(DeploymentSpec.from_yaml(SPEC), agent_session="s1")
    human = testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "mine")))
    assert agent.summary().ttl_s == 24 * 3600
    assert (agent.summary().owner, human.summary().owner) == ("agent", "human")
    assert human.summary().expires_at is None
    assert (
        testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "short")), agent_session="s1", ttl=60).summary().ttl_s
        == 60
    )


@pytest.mark.usefixtures("fake_components")
def test_agent_session_owns_what_it_adds(testbed: Testbed, spec_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert invoke(["--agent-session", "s1", "deployment", "add", "-f", str(spec_file), "--ttl", "8h"]).exit_code == 0
    monkeypatch.setenv("QFT_AGENT_SESSION", "s2")
    assert invoke(["deployment", "add", "other", "-f", str(spec_file)]).exit_code == 0
    entries = testbed.registry.load().deployments
    assert (entries["demo"].agent_session, entries["demo"].ttl_s) == ("s1", 8 * 3600)
    assert (entries["other"].agent_session, entries["other"].ttl_s) == ("s2", 24 * 3600)
    listed = json.loads(invoke(["--json", "deployment", "list", "--agent-session", "s1"]).stdout)["data"]
    assert [d["name"] for d in listed["deployments"]] == ["demo"]
    monkeypatch.delenv("QFT_AGENT_SESSION")
    human = json.loads(invoke(["--json", "deployment", "list", "--owner", "human"]).stdout)["data"]
    assert human["deployments"] == []
    assert "unknown owner" in str(invoke(["deployment", "list", "--owner", "robot"]).exception)
    text = invoke(["deployment", "list"]).output
    assert "agent s1" in text


@pytest.mark.usefixtures("fake_components", "added")
def test_keep_extends_or_clears_the_ttl(testbed: Testbed) -> None:
    assert "kept until" in invoke(["deployment", "keep", "demo", "--ttl", "2d"]).output
    assert testbed.registry.load().deployments["demo"].ttl_s == 2 * 86400
    assert "with no expiry" in invoke(["deployment", "keep", "demo", "--ttl", "none"]).output
    assert testbed.registry.load().deployments["demo"].expires_at is None


@pytest.mark.usefixtures("fake_components")
def test_agent_sessions_only_touch_their_own_deployments(testbed: Testbed) -> None:
    testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "mine")))  # a person's
    testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "a-one")), agent_session="a")
    testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "b-one")), agent_session="b")
    as_a = ["--agent-session", "a", "deployment"]
    for target in ("mine", "b-one"):
        for verb in (
            ["stop", target],
            ["restart", target],
            ["remove", target, "--yes"],
            ["keep", target, "--ttl", "1d"],
        ):
            refused = invoke([*as_a, *verb])
            assert isinstance(refused.exception, RefusedError), (target, verb)
            assert refused.exception.details["owner"] in {"human", "agent"}
    assert sorted(d.name for d in testbed.deployments()) == ["a-one", "b-one", "mine"]
    assert invoke([*as_a, "stop", "a-one"]).exit_code == 0
    assert invoke([*as_a, "remove", "b-one", "--yes", "--force"]).exit_code == 0
    assert invoke(["deployment", "remove", "a-one", "--yes"]).exit_code == 0  # a person may remove anything
    assert [d.name for d in testbed.deployments()] == ["mine"]


@pytest.mark.usefixtures("fake_components")
def test_agent_deployments_are_capped(testbed: Testbed) -> None:
    testbed.config.max_agent_deployments = 2
    for name in ("a1", "a2"):
        testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", name)), agent_session="a")
    with pytest.raises(ResourceExhaustedError, match="max_agent_deployments"):
        testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "a3")), agent_session="b")
    testbed.add(DeploymentSpec.from_yaml(SPEC.replace("demo", "mine")))  # people are not capped
