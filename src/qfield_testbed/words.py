"""The words of `qft deployment ensure NAME WORD…`: a spec written on the command line.

A word is `component=version` (`qfieldsync=.`), `component.option=value` (`qfieldcloud.tls=true`) or the default
source, `release` or `git`, of every component that no other word sets.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from qfield_testbed.errors import UsageError
from qfield_testbed.spec import COMPONENT_NAMES, anchor_paths, parse_value, set_dotted

DefaultSource = Literal["release", "git"]
DEFAULT_SOURCES: tuple[DefaultSource, ...] = ("release", "git")
FORM_HINT = (
    "write `component=version` (qfieldsync=.), `component.option=value` (qfieldcloud.tls=true), `release` or `git`"
)


@dataclass
class Words:
    components: dict[str, str] = field(default_factory=dict)  # component → its version source
    values: dict[str, Any] = field(default_factory=dict)  # dotted spec key → value
    default_source: DefaultSource | None = None

    def __bool__(self) -> bool:
        return bool(self.components or self.values or self.default_source)

    def mapping(self, base: Path) -> dict[str, Any]:
        """The part of a spec these words write, their relative paths resolved against ``base``."""
        data: dict[str, Any] = {name: {"version": version} for name, version in self.components.items()}
        for dotted, value in self.values.items():
            set_dotted(data, dotted, value)
        return anchor_paths(data, base)


def is_word(text: str) -> bool:
    """Whether a positional argument is a word rather than a deployment name."""
    return "=" in text or text in DEFAULT_SOURCES


def parse_words(texts: Iterable[str]) -> Words:
    components: dict[str, str] = {}
    values: dict[str, Any] = {}
    sources: list[str] = []
    for text in texts:
        key, sep, value = text.partition("=")
        if not sep and text in DEFAULT_SOURCES:
            sources.append(text)
        elif not sep or not key:
            raise UsageError(f"'{text}' is not a word of a spec", hint=FORM_HINT, docs="spec")
        elif key in COMPONENT_NAMES:
            components[key] = value
        else:
            values[key] = value if key.endswith(".version") else parse_value(key, value)
    if len(set(sources)) > 1:
        raise UsageError(
            "`release` and `git` are both given as the default source",
            hint="keep one, and set the others one by one: `release qfieldsync=git`",
        )
    return make_words(components, values, sources[0] if sources else None)


def make_words(
    components: Mapping[str, str] | None = None,
    values: Mapping[str, Any] | None = None,
    default_source: str | None = None,
) -> Words:
    """Words from their parts, checked: `qfieldsync.version` is the same as `qfieldsync`."""
    words = Words(dict(components or {}))
    for key, value in (values or {}).items():
        component, _, option = key.partition(".")
        if option == "version":
            words.components[component] = str(value)
        elif option or component == "description":
            words.values[key] = value
        else:
            hint = "the name is the first argument" if key == "name" else f"one of: {', '.join(COMPONENT_NAMES)}"
            raise UsageError(f"unknown component '{key}'", hint=hint)
    for component in (*words.components, *(key.partition(".")[0] for key in words.values if "." in key)):
        if component not in COMPONENT_NAMES:
            raise UsageError(f"unknown component '{component}'", hint=f"one of: {', '.join(COMPONENT_NAMES)}")
    for component, version in words.components.items():
        if not version:
            raise UsageError(f"no version given for {component}", hint=f"e.g. `{component}=release`", docs="spec")
    words.default_source = next((source for source in DEFAULT_SOURCES if source == default_source), None)
    if default_source is not None and words.default_source is None:
        raise UsageError(f"unknown default source '{default_source}'", hint="one of: " + ", ".join(DEFAULT_SOURCES))
    return words
