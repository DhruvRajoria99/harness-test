"""Pick models by name, id, ``workspace/name`` or a ``*`` / ``?`` pattern (all case-insensitive).

Only ``*`` (any text) and ``?`` (one character) are wildcards. Square brackets, parentheses and so on are
literal, so a model called ``Sales [v2] (copy)`` is matched by exactly that text.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from typing import TypeVar

T = TypeVar("T")


def _regex(selector: str) -> re.Pattern[str]:
    body = "".join(".*" if ch == "*" else "." if ch == "?" else re.escape(ch) for ch in selector)
    return re.compile(body, re.IGNORECASE | re.DOTALL)


def matches(selector: str, name: str, workspace: str = "", ident: str | None = None) -> bool:
    """True if ``selector`` names this model (by id, name, or ``workspace/name``)."""
    sel = selector.strip()
    if not sel:
        return False
    if ident and sel.lower() == ident.lower():
        return True
    rx = _regex(sel)
    return bool(rx.fullmatch(name) or (workspace and rx.fullmatch(f"{workspace}/{name}")))


def select(
    items: Iterable[T], selectors: list[str], describe: Callable[[T], tuple[str, str, str | None]]
) -> tuple[list[T], list[str]]:
    """Return ``(chosen items, selectors that matched nothing)``. ``describe`` gives (name, workspace, id)."""
    chosen: list[T] = []
    hit: set[str] = set()
    for item in items:
        name, workspace, ident = describe(item)
        found = [s for s in selectors if matches(s, name, workspace, ident)]
        if found:
            chosen.append(item)
            hit.update(found)
    return chosen, [s for s in selectors if s not in hit]
