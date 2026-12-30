"""What the shell proposes on Tab: values with a word of explanation, which fish and zsh display.

A proposal must come at once: everything is read from the disk (state of the deployments, cached Git mirrors),
nothing from the network or from Docker. When something goes wrong, nothing is proposed.
"""

from __future__ import annotations

import os
import re
import types
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Literal, Union, get_args, get_origin

import typer
from pydantic import BaseModel

from qfield_testbed.config import GlobalConfig
from qfield_testbed.deployment import Deployment, Testbed
from qfield_testbed.docs import topics as docs_topics
from qfield_testbed.revisions.git import repo_slug
from qfield_testbed.revisions.symbolic import RELEASE_TAGS, SEMVER_TAG, component_url
from qfield_testbed.spec import COMPONENT_NAMES, DeploymentSpec
from qfield_testbed.suggest.detect import detect

Proposals = Iterator[tuple[str, str]]
Completer = Callable[[typer.Context, str], list[tuple[str, str]]]

MAX_REFS = 15
"""Releases and branches proposed at most, newest first."""

COMPONENT_HELP = {
    "qfieldcloud": "the QFieldCloud server",
    "qgis": "the QGIS desktop",
    "qfieldsync": "the QFieldSync plugin",
    "qfield-android": "QField in the Android emulator",
    "qfield-ios": "QField in the iOS simulator of a Mac",
    "qfield-desktop": "QField on this desktop",
}


def _completer(propose: Callable[[typer.Context, str], Proposals]) -> Completer:
    """``propose`` narrowed to what starts with the text typed so far; silent when it fails.

    Not `functools.wraps`: Typer passes the arguments by the names that the signature shows.
    """

    def complete(ctx: typer.Context, incomplete: str) -> list[tuple[str, str]]:
        try:
            return [(value, text) for value, text in propose(ctx, incomplete) if value.startswith(incomplete)]
        except Exception:  # noqa: BLE001 - a traceback in the middle of a command line helps nobody
            return []

    return complete


# --- deployments -----------------------------------------------------------------------------------------------


@_completer
def deployment_names(_ctx: typer.Context, _incomplete: str) -> Proposals:
    for deployment in Testbed().deployments():
        summary = deployment.summary()
        facts = [str(summary.status), ", ".join(summary.components)]
        if summary.expires_at:
            facts.append(f"expires {summary.expires_at.astimezone():%Y-%m-%d %H:%M}")
        yield summary.name, " · ".join(facts)


@_completer
def new_or_existing_names(ctx: typer.Context, incomplete: str) -> Proposals:
    """The first argument of `ensure`: a deployment to reuse, or `auto`; a word when a spec file gives the name."""
    if ctx.params.get("file") is not None:
        yield from words(ctx, incomplete)
    yield from deployment_names(ctx, incomplete)
    yield "auto", "a name derived from the spec: one deployment per spec"


def _named(ctx: typer.Context) -> Deployment:
    """The deployment named on the command line; an option still without its value leaves the name in `args`."""
    return Testbed().deployment(str(ctx.params.get("name") or ctx.args[0]))


@_completer
def components(ctx: typer.Context, _incomplete: str) -> Proposals:
    deployment = _named(ctx)
    for name in deployment.spec.components():
        yield name, str(deployment.state.component(name).status)


@_completer
def launch_targets(ctx: typer.Context, _incomplete: str) -> Proposals:
    texts = {"qgis": "QGIS with the profile of the deployment", "android": "the screen of the Android emulator"}
    for launcher in sorted((_named(ctx).directory / "bin").iterdir()):
        yield launcher.name, texts.get(launcher.name, "")


# --- options ---------------------------------------------------------------------------------------------------


@_completer
def timeouts(_ctx: typer.Context, _incomplete: str) -> Proposals:
    yield "90s", "a restart"
    yield "20m", "images to pull or build"
    yield "2h", "QField to compile"


@_completer
def ttls(_ctx: typer.Context, _incomplete: str) -> Proposals:
    yield "8h", "a working day after the last use"
    yield "3d", "three days after the last use"
    yield "none", "never expires"


@_completer
def topics(_ctx: typer.Context, _incomplete: str) -> Proposals:
    for topic in docs_topics():
        yield topic.topic, topic.title


# --- words -----------------------------------------------------------------------------------------------------


def _in_bash() -> bool:
    return os.environ.get("_QFT_COMPLETE") == "complete_bash"


def _adds_a_space() -> bool:
    """Whether the shell ends a single proposal with a space, even after `=` (fish does not)."""
    return _in_bash() or os.environ.get("_QFT_COMPLETE") == "complete_zsh"


def _cut_by_bash(incomplete: str) -> str:
    """What bash cut from the front of the word being typed: it splits words at `=` and `:` (COMP_WORDBREAKS)."""
    if not _in_bash():
        return ""
    current = int(os.environ["COMP_CWORD"])
    typed = os.environ["COMP_WORDS"].split()[: current + 1]
    if len(typed) <= current:  # the current word is empty, and `split` dropped it: a new word
        return ""
    start = len(typed) - 1
    while start > 0 and (typed[start] in _BREAKS or typed[start - 1] in _BREAKS):
        start -= 1
    return "".join(typed[start:]).removesuffix(incomplete)


_BREAKS = ("=", ":")


@_completer
def words(_ctx: typer.Context, incomplete: str) -> Proposals:
    """In two steps: what to set, up to its `=`, then the values it takes."""
    cut = _cut_by_bash(incomplete)
    proposals = [(value, text) for value, text in _words(cut + incomplete) if value.startswith(cut + incomplete)]
    if _adds_a_space() and len(proposals) == 1 and proposals[0][0].endswith(_BREAKS):
        # a value comes next, not a space: with more than one proposal, the shell stops at what they share
        only = proposals[0][0]
        values = [(value, text) for value, text in _words(only) if value.startswith(only) and value != only]
        proposals += values or [(f"{only}VALUE", "")]
    for value, text in proposals:
        yield value.removeprefix(cut), text


def _words(incomplete: str) -> Proposals:
    key, sep, value = incomplete.partition("=")
    component, _, option = key.partition(".")
    if sep:
        values = _versions(component, value) if option in {"", "version"} else _values(component, option)
        for proposed, text in values:
            yield f"{key}={proposed}", text
    elif component in COMPONENT_NAMES and "." in key:
        for name, text in _options(component):
            yield f"{component}.{name}=", text
    else:
        for name in COMPONENT_NAMES:
            yield f"{name}=", f"version of {COMPONENT_HELP[name]}"
        yield "release", "every other component from its latest release"
        yield "git", "every other component from its default branch"


def _model(annotation: Any) -> type[BaseModel] | None:
    """The model of a field, `X | None` included."""
    options = get_args(annotation) if get_origin(annotation) in {Union, types.UnionType} else (annotation,)
    return next((o for o in options if isinstance(o, type) and issubclass(o, BaseModel)), None)


def _component_model(component: str) -> type[BaseModel]:
    model = _model(DeploymentSpec.model_fields[component.replace("-", "_")].annotation)
    assert model is not None  # noqa: S101 - every component of a spec is a model
    return model


def _options(component: str) -> Proposals:
    """The options of a component, `test_account.username` included; lists and mappings are for spec files."""

    def walk(model: type[BaseModel], prefix: str) -> Proposals:
        for name, info in model.model_fields.items():
            if nested := _model(info.annotation) if name != "version" else None:
                yield from walk(nested, f"{prefix}{name}.")
            elif get_origin(info.annotation) not in {list, dict}:
                default = "" if info.is_required() or info.default is None else f" (default: {info.default})"
                yield f"{prefix}{name}", f"{info.description or name.replace('_', ' ')}{default}"

    yield from walk(_component_model(component), "")


def _values(component: str, option: str) -> Proposals:
    model = _component_model(component)
    *parents, leaf = option.split(".")
    for parent in parents:
        nested = _model(model.model_fields[parent].annotation)
        if nested is None:
            return
        model = nested
    annotation = model.model_fields[leaf].annotation
    if annotation is bool:
        yield "true", ""
        yield "false", ""
    elif get_origin(annotation) is Literal:
        for value in get_args(annotation):
            yield str(value), ""


def _versions(component: str, value: str) -> Proposals:
    """The version sources ``component`` takes, with what the symbolic ones mean as far as the cache knows."""
    if value.startswith(("./", "../", "/", "~")):
        yield from _directories(value)
        return
    config = GlobalConfig.load()
    if component == "qgis":
        yield "host", "the QGIS installed here"
        yield "docker:ltr", "the long-term release, from Docker"
        images = config.cache_dir / "qgis-images"
        for image in sorted(images.iterdir()) if images.is_dir() else []:
            if image.name != "ltr":
                yield f"docker:{image.name}", "already used"
        return
    if component == "qfield-ios":
        yield "build:", "a simulator build on the Mac"
        return
    tags, branches, default = _refs(config, component)
    yield "release", f"latest release: {tags[0]}" if tags else "latest release"
    if component != "qfield-desktop":
        artifact = ", built by its CI" if component == "qfield-android" else ""
        yield "git", (f"default branch: {default}" if default else "default branch") + artifact
        yield ".", _here(component)
    for tag in tags[:MAX_REFS]:
        yield f"release:{tag}", "release"
    if component == "qfield-android":
        yield "artifact:", "the CI build of a branch or a commit"
    elif component != "qfield-desktop":
        for branch in branches[:MAX_REFS]:
            yield f"git:{branch}", "branch"


def _here(component: str) -> str:
    detected = detect(Testbed().runner, Path.cwd()).project
    if component == "qfield-android":
        return "builds this directory (long)"
    return f"this directory: {detected} checkout detected" if detected == component else "this directory"


def _directories(value: str) -> Proposals:
    typed, slash, _ = value.rpartition("/")
    parent = Path(f"{typed}{slash}" or value).expanduser()
    for child in sorted(parent.iterdir()):
        if child.is_dir() and not child.name.startswith("."):
            yield f"{typed}{slash}{child.name}", "checkout" if (child / ".git").exists() else ""


def _refs(config: GlobalConfig, component: str) -> tuple[list[str], list[str], str | None]:
    """Releases (newest first), branches (last changed first) and default branch of the cached mirror, if any."""
    testbed = Testbed(config)
    mirror = testbed.paths.git_mirrors / f"{repo_slug(component_url(config.repositories, component))}.git"
    if not mirror.is_dir():
        return [], [], None

    def names(namespace: str, sort: str) -> list[str]:
        command = ["git", "-C", str(mirror), "for-each-ref", f"--sort={sort}", "--format=%(refname)", namespace]
        return [line.removeprefix(f"{namespace}/") for line in testbed.runner.run(command).stdout.splitlines()]

    pattern = RELEASE_TAGS.get(component, SEMVER_TAG)
    tags = [tag for tag in names("refs/tags", "-version:refname") if re.fullmatch(pattern, tag)]
    head = (mirror / "HEAD").read_text().strip()
    return tags, names("refs/heads", "-committerdate"), head.removeprefix("ref: refs/heads/")
