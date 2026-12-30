from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Annotated

import typer
from rich.table import Table

from qfield_testbed import service
from qfield_testbed.caller import CALLER
from qfield_testbed.cli import _complete
from qfield_testbed.cli._console import (
    OUTPUT,
    confirm,
    console,
    emit,
    ok,
    set_json_output,
    styled_status,
    warn,
)
from qfield_testbed.cli._examples import examples
from qfield_testbed.components.qgis import qt_platform
from qfield_testbed.deployment import DeploymentInfo, DeploymentSummary, Testbed, parse_ttl
from qfield_testbed.durations import parse_duration
from qfield_testbed.envfmt import FORMATS, render
from qfield_testbed.errors import NotFoundError, TestbedError, UsageError
from qfield_testbed.request import PreparedSpec, SpecRequest, prepare_spec, reusable
from qfield_testbed.words import is_word, parse_words

app = typer.Typer(no_args_is_help=True)

NameArg = Annotated[
    str, typer.Argument(help="Deployment name", show_default=False, autocompletion=_complete.deployment_names)
]
ComponentOpt = Annotated[
    str | None, typer.Option("--component", "-c", help="Act on a single component", autocompletion=_complete.components)
]
TimeoutOpt = Annotated[
    str | None,
    typer.Option(
        "--timeout",
        help="Fail (exit 6) unless every component is ready within e.g. 10m, 90s",
        autocompletion=_complete.timeouts,
    ),
]


ForceOpt = Annotated[
    bool, typer.Option("--force", "-f", help="Act on a deployment another session owns (agent sessions only)")
]
TtlOpt = Annotated[
    str | None,
    typer.Option(
        "--ttl",
        help="Removable by `qft gc` this long after its last use, e.g. 8h, 3d, or none",
        autocompletion=_complete.ttls,
    ),
]


def _seconds(duration: str | None) -> float | None:
    return parse_duration(duration).total_seconds() if duration else None


OptionalNameArg = Annotated[
    str | None,
    typer.Argument(
        metavar="[NAME]",
        help="Deployment name; optional with --file, which may give it",
        autocompletion=_complete.new_or_existing_names,
        show_default=False,
    ),
]
WordsArg = Annotated[
    list[str] | None,
    typer.Argument(
        metavar="[WORD]...",
        help="`component=version` (qfieldsync=., qfieldcloud=git:master), `component.option=value` "
        "(qfieldcloud.tls=true), or `release` / `git`: the source of every other component",
        autocompletion=_complete.words,
        show_default=False,
    ),
]
FileOpt = Annotated[
    Path | None, typer.Option("--file", "-f", help="Deployment spec (YAML) to start from; `-` reads stdin")
]
NoDetectOpt = Annotated[
    bool, typer.Option("--no-detect", help="Do not deploy the checkout in the current directory live")
]


def _request(name: str | None, words: list[str] | None, file: Path | None, *, no_detect: bool) -> SpecRequest:
    """What the command line asks for; the first positional argument is a word when it cannot be a name."""
    texts = list(words or [])
    if name is not None and is_word(name):
        texts.insert(0, name)
        name = None
    parsed = parse_words(texts)
    if file is None:
        return SpecRequest(name=name, words=parsed, detect=not no_detect)
    if str(file) == "-":
        return SpecRequest(name=name, words=parsed, spec_yaml=typer.get_text_stream("stdin").read())
    return SpecRequest.of_file(file, name=name, words=parsed)


def _prepare(testbed: Testbed, request: SpecRequest) -> PreparedSpec:
    prepared = prepare_spec(testbed, request)
    for message in prepared.warnings:  # before the start: one of them says that it will be long
        warn(message)
    return prepared


@app.command(
    epilog=examples(
        ("register now, start later", "qft deployment add fix qfieldsync=. && qft deployment start fix"),
        ("from a spec file, started", "qft deployment add -f spec.yaml --start"),
    )
)
def add(
    name: OptionalNameArg = None,
    words: WordsArg = None,
    *,
    file: FileOpt = None,
    start: Annotated[bool, typer.Option("--start", help="Start the deployment right away")] = False,
    timeout: TimeoutOpt = None,
    ttl: TtlOpt = None,
    no_detect: NoDetectOpt = False,
) -> None:
    """Register a deployment and allocate its slot (ports, network, directory); `--start` also starts it."""
    if name == "auto":
        raise UsageError("`auto` names a deployment after its spec only with `ensure`", hint="give a name")
    testbed = Testbed()
    spec = _prepare(testbed, _request(name, words, file, no_detect=no_detect)).spec
    deployment = testbed.add(
        spec, agent_session=CALLER.agent_session, ttl=parse_ttl(ttl) if ttl is not None else "default"
    )
    for message in deployment.warnings:
        warn(message)
    ok(
        f"deployment [bold]{spec.name}[/] registered on slot {deployment.state.slot} "
        f"(ports {deployment.ports.base}–{deployment.ports.base + 99})"
    )
    if start:
        deployment.start(timeout=_seconds(timeout))
        ok(f"deployment [bold]{spec.name}[/] is running")
        info = deployment.info()
        emit(info, human=lambda: _print_show(info))
    else:
        emit(deployment.info(), human=lambda: console.print(f"Next: [bold]qft deployment start {spec.name}[/]"))


@app.command(
    epilog=examples(
        ("this QFieldSync checkout live, the rest from the latest releases", "qft deployment ensure fix qfieldsync=."),
        ("the default branch of QFieldSync, to compare", "qft deployment ensure ref qfieldsync=git --no-detect"),
        ("a tag, a branch or a commit", "qft deployment ensure old qfieldsync=git:v4.22.3"),
        ("every component from its latest release", "qft deployment ensure rel release"),
        ("with options", "qft deployment ensure big qfieldsync=. qfieldcloud.tls=true qfieldcloud.worker_replicas=2"),
        (
            "a spec file, one value changed; the name comes from the file",
            "qft deployment ensure -f spec.yaml qfieldcloud.worker_replicas=2",
        ),
        ("named after its spec: one deployment per spec", "qft deployment ensure auto qfieldsync=."),
        ("reuse an existing deployment as it is", "qft deployment ensure fix"),
    )
)
def ensure(
    name: OptionalNameArg = None,
    words: WordsArg = None,
    *,
    file: FileOpt = None,
    replace: Annotated[
        bool,
        typer.Option(
            "--replace",
            help="Recreate the deployment of that name if its spec, or what `release` or `git` means, changed",
        ),
    ] = False,
    timeout: TimeoutOpt = service.ENSURE_TIMEOUT,
    ttl: TtlOpt = None,
    no_detect: NoDetectOpt = False,
    force: Annotated[
        bool, typer.Option("--force", help="Replace a deployment another session owns (agent sessions only)")
    ] = False,
) -> None:
    """Make sure a deployment exists and is ready: reuse it if it does, create and start it if not.

    `auto` as the name derives it from the spec: one deployment per spec. A name alone reuses that deployment as it is.
    """
    request = _request(name, words, file, no_detect=no_detect)
    testbed = Testbed()
    said: list[str] = []

    def say(message: str) -> None:
        said.append(message)
        warn(message)

    existing = None if replace else reusable(testbed, request)
    if existing is not None:
        data, warnings = service.deployment_ensure(existing, timeout=timeout, on_warning=say, testbed=testbed)
    else:
        prepared = _prepare(testbed, request)
        data, warnings = service.deployment_ensure(
            prepared.spec,
            auto_name=prepared.auto_name,
            replace=replace,
            force=force,
            timeout=timeout,
            ttl=ttl,
            on_warning=say,
            testbed=testbed,
        )
    for message in warnings:
        if message not in said:
            warn(message)
    verb = "created" if data.created else "started" if data.started else "reused"
    ok(f"deployment [bold]{data.name}[/] {verb}" + (f" (spec {data.spec_hash})" if data.spec_hash else ""))
    emit(data, human=lambda: _print_show(data))


@app.command(
    "list",
    epilog=examples(
        ("every deployment", "qft deployment list"), ("those of agents only", "qft deployment list --owner agent")
    ),
)
def list_(
    agent_session: Annotated[
        str | None, typer.Option("--agent-session", help="Only the deployments of this agent session")
    ] = None,
    owner: Annotated[str | None, typer.Option("--owner", help="Only those owned by: human, agent or bisect")] = None,
) -> None:
    """List deployments with their slot, status, components, owner and expiry."""
    data = service.deployment_list(agent_session=agent_session, owner=owner)
    emit(data, human=lambda: _print_list(data.deployments))


def _print_list(summaries: list[DeploymentSummary]) -> None:
    if not summaries:
        console.print("No deployment yet. Try: [bold]qft deployment ensure demo release[/]")
        return
    table = Table(box=None, header_style="bold", pad_edge=False)
    table.add_column("NAME")
    table.add_column("SLOT", justify="right")
    table.add_column("PORTS")
    table.add_column("STATUS")
    table.add_column("COMPONENTS")
    table.add_column("OWNER")
    table.add_column("EXPIRES")
    for summary in summaries:
        components = "  ".join(f"{name} {styled_status(status)}" for name, status in summary.components.items())
        session = summary.session or summary.agent_session
        table.add_row(
            summary.name,
            str(summary.slot),
            f"{summary.port_base}–{summary.port_last}",
            styled_status(summary.status),
            components,
            f"{summary.owner} {session}" if session else summary.owner,
            summary.expires_at.astimezone().strftime("%Y-%m-%d %H:%M") if summary.expires_at else "",
        )
    console.print(table)


def _print_show(info: DeploymentInfo) -> None:
    console.print(f"[bold]{info.name}[/]  {styled_status(info.status)}  slot {info.slot}  network {info.network}")
    console.print(f"  directory: {info.directory}")
    if account := info.test_account:
        console.print(f"  test account: {account.username} / {account.password}")
    for name, component in info.components.items():
        console.print(f"\n[bold]{name}[/]  {styled_status(component.status)}")
        for key, value in component.model_dump(exclude={"status"}).items():
            if value is not None:
                console.print(f"  {key}: {value}")


@app.command(
    epilog=examples(
        ("URLs, test account and versions", "qft deployment show fix"),
        ("as data, for a script", "qft --json deployment show fix"),
    )
)
def show(name: NameArg, json_: Annotated[bool, typer.Option("--json", help="Same as `qft --json`")] = False) -> None:
    """Show URLs, ports, credentials, revisions and status of a deployment."""
    if json_:
        set_json_output(True)
    info = service.deployment_show(name)
    emit(info, human=lambda: _print_show(info))


@app.command(
    epilog=examples(
        ("start, or fail after ten minutes", "qft deployment start fix --timeout 10m"),
        ("one component only", "qft deployment start fix --component qfieldcloud"),
    )
)
def start(name: NameArg, component: ComponentOpt = None, timeout: TimeoutOpt = None) -> None:
    """Materialize and start the components, then wire them together."""
    info = service.deployment_start(name, component=component, timeout=timeout)
    ok(f"deployment [bold]{name}[/] is running")
    emit(info, human=lambda: _print_show(info))


@app.command(epilog=examples(("free the memory, keep the data", "qft deployment stop fix")))
def stop(name: NameArg, component: ComponentOpt = None, force: ForceOpt = False) -> None:
    """Stop the components; data and containers are kept for the next start."""
    info = service.deployment_stop(name, component=component, force=force)
    ok(f"deployment [bold]{name}[/] stopped")
    emit(info, human=lambda: None)


@app.command(
    epilog=examples(
        ("take a change of the QFieldCloud checkout into account", "qft deployment restart fix --component qfieldcloud")
    )
)
def restart(name: NameArg, component: ComponentOpt = None, timeout: TimeoutOpt = None, force: ForceOpt = False) -> None:
    """Stop then start."""
    info = service.deployment_restart(name, component=component, timeout=timeout, force=force)
    ok(f"deployment [bold]{name}[/] restarted")
    emit(info, human=lambda: None)


@app.command(
    epilog=examples(
        ("three more days", "qft deployment keep fix --ttl 3d"), ("for good", "qft deployment keep fix --ttl none")
    )
)
def keep(
    name: NameArg,
    ttl: Annotated[
        str,
        typer.Option(
            "--ttl", help="New TTL from now, e.g. 8h, 3d, or none to keep it for good", autocompletion=_complete.ttls
        ),
    ],
    force: ForceOpt = False,
) -> None:
    """Keep a deployment longer: set its TTL, counted from now (`none`: no expiry)."""
    summary = service.deployment_keep(name, ttl, force=force)
    expires = f"until {summary.expires_at.astimezone():%Y-%m-%d %H:%M}" if summary.expires_at else "with no expiry"
    ok(f"deployment [bold]{name}[/] kept {expires}")
    emit(summary, human=lambda: None)


@app.command(
    epilog=examples(
        ("one deployment", "qft deployment remove fix"),
        ("several, without a question", "qft deployment remove fix ref --yes"),
    )
)
def remove(
    names: Annotated[
        list[str],
        typer.Argument(
            metavar="NAME...", help="Deployment names", show_default=False, autocompletion=_complete.deployment_names
        ),
    ],
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Do not ask for confirmation")] = False,
    force: ForceOpt = False,
) -> None:
    """Tear down containers, volumes and files of deployments and free their slots (the cache is kept)."""
    names = list(dict.fromkeys(names))
    for name in names:  # all of them, before the first is gone
        session = service.removal_check(name, force=force)
        if session and not yes:
            warn(f"deployment '{name}' belongs to bisect session '{session}'")
    quoted = ", ".join(f"'{name}'" for name in names)
    question = f"Remove deployment{'s' if len(names) > 1 else ''} {quoted} and all {'their' if len(names) > 1 else 'its'} data?"
    if not yes and not confirm(question, action=f"remove {quoted}"):
        raise typer.Abort
    removed: list[service.Removed] = []
    for name in names:
        try:
            removed.append(service.deployment_remove(name, force=force))
        except TestbedError as exc:
            exc.details.setdefault("removed", [done.name for done in removed])
            raise
        ok(f"deployment [bold]{name}[/] removed")
    emit(removed[0] if len(names) == 1 else service.RemovedList(deployments=removed), human=lambda: None)


@app.command(
    epilog=examples(
        ("the last lines of every component", "qft deployment logs fix"),
        ("follow the QFieldCloud worker", "qft deployment logs fix --service worker_wrapper --follow"),
    )
)
def logs(
    name: NameArg,
    *,
    component: ComponentOpt = None,
    service_name: Annotated[
        str | None, typer.Option("--service", help="One compose service, e.g. app or worker_wrapper")
    ] = None,
    tail: Annotated[int | None, typer.Option("--tail", "-n", help="Last N lines per component (default 200)")] = 200,
    since: Annotated[
        str | None, typer.Option("--since", help="Only lines newer than this, e.g. 10m or an ISO date")
    ] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f", help="Keep streaming (not with --json)")] = False,
) -> None:
    """Show container logs of the deployment."""
    logs_ = service.deployment_logs(
        name, component=component, service=service_name, tail=tail, since=since, capture=OUTPUT.json, follow=follow
    )
    emit(logs_, human=lambda: None)


@app.command(
    epilog=examples(
        ("QGIS, with the profile of the deployment", "qft deployment launch fix qgis"),
        ("the screen of the Android emulator", "qft deployment launch fix android"),
    )
)
def launch(
    name: NameArg,
    target: Annotated[
        str,
        typer.Argument(
            help="qgis | android | ios | qfield-desktop", show_default=False, autocompletion=_complete.launch_targets
        ),
    ],
) -> None:
    """Open an interactive client of the deployment (QGIS with its profile, the emulator UI, …)."""
    deployment = Testbed().deployment(name)
    launcher = deployment.launcher(target)
    if launcher is None:
        available = (
            sorted(p.name for p in (deployment.directory / "bin").glob("*"))
            if (deployment.directory / "bin").is_dir()
            else []
        )
        raise NotFoundError(
            f"no launcher '{target}' in deployment '{name}'"
            + (f"; available: {', '.join(available)}" if available else " (start it first)")
        )
    qgis = deployment.spec.qgis if target == "qgis" else None
    suffix = f" (Qt platform: {qt_platform(qgis, os.environ)})" if qgis is not None else ""
    console.print(f"launching {launcher}{suffix}")
    # in JSON mode stdout is for the envelope: what the client prints goes to stderr
    completed = subprocess.run([str(launcher)], check=False, stdout=sys.stderr if OUTPUT.json else None)
    emit({"launcher": str(launcher), "exit_code": completed.returncode}, human=lambda: None)


@app.command(
    context_settings={"allow_extra_args": True, "ignore_unknown_options": True},
    epilog=examples(
        ("a check script in the QGIS of the deployment", "qft deployment run fix -- qgis --code ./check.py"),
        (
            "a test suite against its QFieldCloud, for ten minutes at most",
            "qft deployment run fix --timeout 10m -- pytest tests",
        ),
    ),
)
def run(
    ctx: typer.Context,
    name: NameArg,
    timeout: Annotated[
        str | None,
        typer.Option(
            "--timeout",
            help="Kill the command (and its children) after e.g. 90s, 10m",
            autocompletion=_complete.timeouts,
        ),
    ] = None,
    tail_lines: Annotated[int, typer.Option("--tail-lines", help="Output lines kept in the JSON result")] = 200,
) -> None:
    """Run a command with the deployment's QFT_* environment (URLs, credentials, launchers)."""
    cmd = list(ctx.args)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    result = service.deployment_run(name, cmd, timeout=timeout, tail_lines=tail_lines, capture=OUTPUT.json)
    emit(result, human=lambda: None)
    if not OUTPUT.json:
        # the command's own exit code, as if it had been run directly
        raise typer.Exit(result.exit_code or 0)


@app.command(
    epilog=examples(
        ("in the current shell", 'eval "$(qft deployment env fix)"'),
        ("in a file", "qft deployment env fix --format dotenv > .env"),
    )
)
def env(
    name: NameArg,
    fmt: Annotated[
        str, typer.Option("--format", "-F", help="shell (`export K='v'`, for eval), dotenv (`K=\"v\"`) or json")
    ] = "shell",
) -> None:
    """Print the QFT_* environment of a deployment, ready for `eval "$(qft deployment env NAME)"`."""
    if fmt not in FORMATS:
        raise UsageError(f"unknown format '{fmt}'", hint="one of: " + ", ".join(FORMATS))
    if fmt == "json":
        set_json_output(True)
    environment = service.deployment_env(name)
    # plain stdout, not rich: the output is meant for `eval` or a file
    emit(environment, human=lambda: _write(render(environment.variables, fmt)))


def _write(text: str) -> None:
    sys.stdout.write(text)
