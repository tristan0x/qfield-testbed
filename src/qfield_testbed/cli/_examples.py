"""The *Examples* at the end of a command's `--help`."""

from __future__ import annotations


def examples(*lines: tuple[str, str]) -> str:
    """The epilog showing each ``(comment, command line)``."""
    shown = ["[bold]Examples[/]"]
    for comment, command in lines:
        shown += [f"[dim]# {comment}[/]", command]
    return "\n".join(shown)
