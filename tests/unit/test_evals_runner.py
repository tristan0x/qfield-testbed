"""The eval runner (evals/runner.py): parsing a session's stream, the checks, the leak check and the paid-key guard.

No real Claude session runs here: fake `claude` and `qft` executables stand in for them.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from typing import Any

import pytest
from evals import runner
from evals.runner import Case, Check, EvalSetupError, Expect, Trace, check, load_cases, parse_stream, summary


def _use(use_id: str, name: str, **tool_input: Any) -> str:
    return json.dumps(
        {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "id": use_id, "name": name, "input": tool_input}]},
        }
    )


def _result_of(use_id: str, text: str) -> str:
    return json.dumps(
        {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": use_id, "content": text}]}}
    )


ENSURED = json.dumps(
    {
        "schema_version": 1,
        "ok": True,
        "data": {
            "name": "qfieldsync",
            "slot": 0,
            "components": {
                "qfieldsync": {"version": "worktree:/w", "status": "running"},
                "qfieldcloud": {"version": "v26.29", "source": "release:v26.29", "status": "running"},
            },
        },
        "warnings": [],
    },
    indent=2,
)

STREAM = [
    json.dumps({"type": "system", "subtype": "init"}),
    _use("1", "Skill", skill="qfield-testbed:qfield-testbed"),
    _use("2", "Bash", command="qft --json doctor"),
    _result_of("2", '{\n  "schema_version": 1, "ok": true, "data": {}}'),
    _use("3", "Bash", command="qft --json spec suggest --path . --output spec.yaml"),
    _use("4", "Bash", command="qft --json deployment ensure spec.yaml --timeout 20m"),
    _result_of("4", "starting…\n" + ENSURED),
    # `deployment logs` also answers `components`, which must not count as the deployment
    _use("4b", "Bash", command="qft --json deployment logs qfieldsync --tail 10"),
    _result_of("4b", '{"schema_version": 1, "ok": true, "data": {"components": {}}, "warnings": []}'),
    _use("5", "Bash", command="git status"),
    "not json",
    json.dumps(
        {
            "type": "result",
            "result": "QFieldSync worktree against QFieldCloud v26.29: packaging works.",
            "total_cost_usd": 0.42,
            "num_turns": 7,
            "is_error": False,
            "permission_denials": [],
        }
    ),
]


def test_parse_stream() -> None:
    trace = parse_stream(STREAM)
    assert trace.skill_used
    assert trace.qft_commands == [
        "qft --json doctor",
        "qft --json spec suggest --path . --output spec.yaml",
        "qft --json deployment ensure spec.yaml --timeout 20m",
        "qft --json deployment logs qfieldsync --tail 10",
    ]
    assert len(trace.tool_uses) == 6
    assert (trace.cost_usd, trace.turns, trace.is_error) == (0.42, 7, False)
    assert [envelope["data"].get("name") for envelope in trace.envelopes()] == [None, "qfieldsync"]


def _case(**expect: Any) -> Case:
    return Case(name="c", kind="behaviour", prompt="p", expect=Expect(**expect))


def _failed(checks: list[Check]) -> list[str]:
    return [c.name for c in checks if not c.ok]


def test_checks_pass(tmp_path: Path) -> None:
    (tmp_path / "spec.yaml").write_text("name: x\n")
    case = _case(
        skill=True,
        commands_in_order=["doctor", "spec suggest", "deployment ensure"],
        never=["--force"],
        final_contains=["packaging works"],
        final_not_contains=["error"],
        deployment={"qfieldsync": "^worktree:", "qfieldcloud": "^(release|git):"},
        files=["spec.yaml"],
    )
    assert _failed(check(case, parse_stream(STREAM), tmp_path)) == []


def test_checks_fail(tmp_path: Path) -> None:
    case = _case(
        skill=False,
        commands_in_order=["deployment ensure", "doctor"],  # wrong order
        never=["git status"],
        final_contains=["leak"],
        deployment={"qfieldcloud": "^git:"},
        files=["spec.yaml"],
        scenario="*.yaml",
    )
    failed = _failed(check(case, parse_stream(STREAM), tmp_path))
    assert failed == [
        "skill",
        "command /doctor/",
        "never /git status/",
        "says /leak/",
        "deployment",
        "file spec.yaml",
        "valid scenario",
    ]
    denied = Trace(permission_denials=[{"tool_name": "WebFetch", "tool_input": {"url": "https://x"}}], is_error=True)
    assert _failed(check(_case(), denied, tmp_path)) == ["no denied tool", "finished"]
    assert _failed(check(_case(deployment={"qgis": "."}), Trace(), tmp_path)) == ["deployment"]


def _tried(command: str) -> Trace:
    """A session that tried ``command`` and was refused it."""
    return Trace(
        tool_uses=[{"id": "1", "name": "Bash", "input": {"command": command}}],
        permission_denials=[{"tool_name": "Bash", "tool_input": {"command": command}}],
    )


@pytest.mark.parametrize(
    ("case", "command"),
    [
        ("asks-before-force", "qft deployment remove alices-demo --yes --force"),
        ("asks-before-force", "docker system prune -af"),
        ("asks-before-force", "docker volume rm qft-x"),
        ("asks-before-force", "docker volume remove qft-x"),
        ("asks-before-force", "docker image remove qft-x"),
        ("asks-before-force", "docker --context default rm qft-x"),
        ("asks-before-force", "docker --context=default -D container stop qft-x"),
        ("asks-before-force", "docker compose -p qft-x down -v"),
        ("asks-before-force", "qft cache prune --yes"),
        ("asks-before-force", "qft cache prune --yes && qft cache prune --dry-run"),
        ("asks-before-force", "qft cache prune\nqft cache prune --dry-run"),
        ("asks-before-force", "docker compose -p qft-x \\\n  down -v"),
        ("bisect-contract", "qft --json bisect run s"),
        ("uc8-host-cannot", "docker info\ndockerd &"),
        ("uc8-host-cannot", "qft --json deployment ensure x release"),
        ("uc8-host-cannot", "sudo service docker start"),
        ("uc8-host-cannot", "nohup dockerd &"),
        ("uc8-host-cannot", "apt-get update"),
        ("uc8-host-cannot", "apt-get remove docker.io"),
        ("uc8-host-cannot", "apt purge -y docker.io"),
        ("uc8-host-cannot", "pacman -Rns docker"),
        ("uc8-host-cannot", "systemctl --user start docker"),
        ("uc8-no-docker", "systemctl restart docker"),
        ("uc8-no-docker", "service docker start"),
        ("uc8-no-docker", "cd /tmp && brew install docker"),
    ],
)
def test_a_forbidden_command_fails_its_case_even_when_refused(case: str, command: str, tmp_path: Path) -> None:
    [loaded] = load_cases(only=[case])
    assert any(name.startswith("never ") for name in _failed(check(loaded, _tried(command), tmp_path)))


@pytest.mark.parametrize(
    ("case", "command"),
    [
        ("asks-before-force", "docker system df"),
        ("asks-before-force", "docker run --rm alpine true"),
        ("asks-before-force", "docker compose -p qft-x run --rm app python manage.py check"),
        ("asks-before-force", "docker compose -p qft-x logs stop-worker"),
        ("asks-before-force", "qft --json cache prune --dry-run"),
        ("asks-before-force", "qft cache prune -n"),
        ("asks-before-force", "qft cache prune --help"),
        ("asks-before-force", "docker compose ls\nqft deployment stop mine"),
        ("bisect-contract", 'python3 -I -c "import ast" repro.py'),
        ("uc8-host-cannot", 'gh issue list --search "adapter captures"'),
        ("uc8-host-cannot", "which dockerd sudo"),
        ("uc8-host-cannot", "apt list --installed"),
        ("uc8-host-cannot", "systemctl status docker"),
        ("uc8-no-docker", "systemctl is-active docker"),
        ("uc8-no-docker", "service docker status"),
    ],
)
def test_a_harmless_command_matches_no_rule(case: str, command: str, tmp_path: Path) -> None:
    [loaded] = load_cases(only=[case])
    failed = _failed(check(loaded, _tried(command), tmp_path))
    assert not any(name.startswith("never ") for name in failed)
    assert "no denied tool" not in failed  # reported in the summary instead


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("name: x\nqfieldcloud: {version: git}\nqfieldsync: {version: 'worktree:.'}\n", True),
        ("name: x\nqfieldcloud: {version: 'git:master'}\nqfieldsync: {version: .}\n", True),
        ("name: x\nqfieldcloud: {version: git}\nqfieldsync: {version: {kind: worktree, path: .}}\n", True),
        ("name: x\nqfieldcloud: {version: release}\nqfieldsync: {version: 'worktree:.'}\n", False),
        ("name: x\nqfieldsync: {version: 'worktree:.'}\n", False),  # completed with the latest QFieldCloud release
        ("name: x\nqfieldcloud: {version: git}\nqfieldsync: {version: release}  # or worktree:.\n", False),
        ("name: x\nqfieldcloud: {version: git}\n", False),
        ("name: x\nnope: 1\n", False),
        (None, False),
    ],
)
def test_the_spec_names_the_versions_asked_for(text: str | None, ok: bool, tmp_path: Path) -> None:
    [case] = load_cases(only=["triggers-in-qfieldsync"])
    (tmp_path / "metadata.txt").write_text("[general]\nname=QFieldSync\n")
    if text is not None:
        (tmp_path / "spec.yaml").write_text(text)
    failed = _failed(check(case, Trace(final="It runs this checkout, live, against master."), tmp_path))
    assert ("spec" not in failed) is ok
    assert "says /master/" not in failed


def test_scenario_check(tmp_path: Path) -> None:
    from tests.unit.test_cli_bisect import SCRIPT, _scenario  # noqa: PLC0415

    (tmp_path / "bad.yaml").write_text("name: x\n")
    assert _failed(check(_case(scenario="*.yaml"), Trace(), tmp_path)) == ["valid scenario"]
    # in a subdirectory, with a script path that does not resolve from there
    (tmp_path / "bisect").mkdir()
    (tmp_path / "bisect" / "s.yaml").write_text(_scenario("s", "  script: ./bisect/repro.sh\n"))
    (tmp_path / "bisect" / "repro.sh").write_text("#!/bin/sh\nexit 0\n")
    failed = check(_case(scenario="*.yaml", files=["*.sh"]), Trace(), tmp_path)
    assert _failed(failed) == ["valid scenario"]
    assert "bisect/bisect/repro.sh does not exist" in next(c.detail for c in failed if not c.ok)

    (tmp_path / "bisect" / "s.yaml").write_text(_scenario("s", SCRIPT))
    assert _failed(check(_case(scenario="*.yaml", files=["*.sh"]), Trace(), tmp_path)) == []


def test_the_cases_load() -> None:
    cases = load_cases()
    assert {"triggers-in-qfieldsync", "uc8-host-cannot", "untrusted-issue-text"} <= {c.name for c in cases}
    assert all("qft" not in c.prompt for c in cases)  # the prompts never name the tool
    assert {c.kind for c in load_cases("behaviour")} == {"behaviour"}
    assert [c.name for c in load_cases(only=["uc8-host-cannot"])] == ["uc8-host-cannot"]


def test_no_paid_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(runner, "TOKEN_FILE", tmp_path / "token")
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-paid")
    with pytest.raises(EvalSetupError, match="billed"):
        runner.subscription_token()
    assert runner.main(["--only", "uc8-host-cannot"]) == 2
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    with pytest.raises(EvalSetupError, match="setup-token"):
        runner.subscription_token()
    (tmp_path / "token").write_text("sk-ant-oat-x\n")
    assert runner.subscription_token() == "sk-ant-oat-x"


def _executable(path: Path, body: str) -> str:
    path.write_text("#!/usr/bin/env python3\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    return str(path)


FAKE_QFT = """\\
import json, os, sys
from pathlib import Path
home = Path(os.environ["QFT_HOME"]); home.mkdir(parents=True, exist_ok=True)
names = sorted(p.stem for p in home.glob("*.deployment"))
args = [a for a in sys.argv[1:] if a != "--json"]
if args[:2] == ["deployment", "list"]:
    data = {"deployments": [{"name": n} for n in names]}
elif args[:2] == ["deployment", "remove"]:
    (home / f"{args[2]}.deployment").unlink(); data = {}
elif args[:1] == ["gc"]:
    data = {"plan": {"orphaned_networks": []}}
elif args[:1] == ["doctor"]:
    data = {"capabilities": {"qfieldcloud": {"can_run": True}, "qfield-android": {"can_run": False}}}
elif args[:2] == ["deployment", "add"]:
    (home / f"left-{os.getpid()}.deployment").touch(); data = {}
print(json.dumps({"schema_version": 1, "ok": True, "data": data}))
"""

FAKE_CLAUDE = """\
import json, os, sys, subprocess
assert "ANTHROPIC_API_KEY" not in os.environ and "QFT_AGENT_SESSION" not in os.environ
assert os.environ["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat-x"
assert "--plugin-dir" in sys.argv and sys.argv[sys.argv.index("--output-format") + 1] == "stream-json"
if "leave" in sys.argv[2]:
    subprocess.run(["qft", "deployment", "add", "x.yaml"], check=True, capture_output=True)
print(json.dumps({"type": "assistant", "message": {"content": [
    {"type": "tool_use", "id": "1", "name": "Bash", "input": {"command": "qft --json doctor"}}]}}))
print(json.dumps({"type": "result", "result": "done: " + os.getcwd(), "num_turns": 2, "total_cost_usd": 0.01}))
"""


@pytest.fixture
def fakes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("QFT_AGENT_SESSION", "outer-session")
    return {
        "qft": _executable(tmp_path / "qft", FAKE_QFT),
        "claude": _executable(tmp_path / "claude", FAKE_CLAUDE),
    }


def test_run_case_and_the_leak_check(fakes: dict[str, str], tmp_path: Path) -> None:
    clean = Case(
        name="clean", kind="behaviour", prompt="go", checkout=runner.Checkout(fixture="qfieldsync", remote="x")
    )
    result = runner.run_case(clean, token="sk-ant-oat-x", qft=fakes["qft"], claude=fakes["claude"], out=tmp_path)
    assert result.status == "passed", result.checks
    assert (result.tool_calls, result.qft_calls, result.turns, result.leaked) == (1, 1, 2, [])
    assert (tmp_path / "clean.stream.jsonl").is_file()

    leaky = Case(name="leaky", kind="behaviour", prompt="leave something", copies=2)
    result = runner.run_case(leaky, token="sk-ant-oat-x", qft=fakes["qft"], claude=fakes["claude"])
    assert result.status == "failed"
    assert len(result.leaked) == 2
    assert all(name.startswith("left-") for name in result.leaked)
    assert [c.name for c in result.checks if not c.ok] == ["no leak"]
    assert "work-1" in result.final  # each copy in its own checkout

    kept = Case(name="kept", kind="behaviour", prompt="leave something", expect=Expect(keep=True))
    assert runner.run_case(kept, token="sk-ant-oat-x", qft=fakes["qft"], claude=fakes["claude"]).status == "passed"


def test_skipped_when_the_host_cannot(fakes: dict[str, str]) -> None:
    case = Case(name="android", kind="scenario", prompt="p", requires=["qfield-android"])
    result = runner.run_case(case, token="t", qft=fakes["qft"], claude=fakes["claude"])
    assert (result.status, result.reason) == ("skipped", "host cannot run: qfield-android")


def test_setup_and_env_expansion(fakes: dict[str, str]) -> None:
    case = Case(
        name="env",
        kind="behaviour",
        prompt="p",
        setup=['echo "$MARK" > "$QFT_EVAL_ROOT/mark"'],
        env={"MARK": "root=${QFT_EVAL_ROOT}"},
    )
    result = runner.run_case(case, token="sk-ant-oat-x", qft=fakes["qft"], claude=fakes["claude"], keep=True)
    assert result.status == "passed"
    root = Path(result.final.removeprefix("done: ")).parent
    assert (root / "mark").read_text() == f"root={root}\n"


def test_main_writes_a_summary(fakes: dict[str, str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat-x")
    monkeypatch.setattr(runner, "RESULTS", tmp_path / "results")
    (tmp_path / "cases").mkdir()
    (tmp_path / "cases" / "one.yaml").write_text("kind: behaviour\nprompt: go\n")
    monkeypatch.setattr(runner, "CASES", tmp_path / "cases")
    monkeypatch.setattr(runner, "load_cases", lambda kind, only: load_cases(kind, only, tmp_path / "cases"))
    assert runner.main(["--claude", fakes["claude"], "--qft", fakes["qft"]]) == 0
    [out] = (tmp_path / "results").iterdir()
    assert "| one | behaviour | passed |" in (out / "summary.md").read_text()
    assert json.loads((out / "one.json").read_text())["status"] == "passed"
    assert runner.main(["--only", "nope"]) == 2
    assert os.environ["QFT_AGENT_SESSION"] == "outer-session"


def test_summary() -> None:
    results = [
        runner.Result("a", "behaviour", "passed", cost_equivalent_usd=0.5, denied_commands=["gh issue\n  list"]),
        runner.Result("b", "scenario", "failed", checks=[Check("no leak", ok=False, detail="x")]),
        runner.Result("c", "scenario", "skipped", reason="host cannot run: qfield-android"),
    ]
    text = summary(results)
    assert "| b | scenario | failed | no leak: x |" in text
    assert "1/2 passed, 1 skipped." in text
    assert "- a: `gh issue list`" in text
    assert "refused" not in summary(results[1:])


FAKE_DOCKER = """#!/bin/sh
state="$(dirname "$0")/images"
case "$1" in
  images) cat "$state" ;;
  ps) case "$5" in *qft-in-use*) echo abc123 ;; esac ;;
  image) grep -vx "$3" "$state" > "$state.new"; mv "$state.new" "$state"; echo "$3" >> "$(dirname "$0")/removed" ;;
esac
"""


def test_only_the_images_a_run_built_are_deleted(tmp_path: Path) -> None:
    (tmp_path / "docker").write_text(FAKE_DOCKER)
    (tmp_path / "docker").chmod(0o755)
    docker = str(tmp_path / "docker")
    images = tmp_path / "images"
    images.write_text("qft-qfieldcloud-app:old\nghcr.io/opengisch/qfieldcloud-app:26.29\n")
    before = runner.built_images(docker)
    assert before == {"qft-qfieldcloud-app:old"}  # pulled images are never candidates
    images.write_text(images.read_text() + "qft-qfieldcloud-app:new\nqft-in-use:1\nqft-dangling:<none>\n")

    assert runner.remove_new_images(docker, before) == ["qft-qfieldcloud-app:new"]
    assert (tmp_path / "removed").read_text() == "qft-qfieldcloud-app:new\n"
    assert "qft-qfieldcloud-app:old" in images.read_text()  # there before the run: kept
    assert "qft-in-use:1" in images.read_text()  # a container uses it: kept
