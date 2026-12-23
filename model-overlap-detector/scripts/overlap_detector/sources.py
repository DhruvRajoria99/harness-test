"""Do two models read their data from the same place?

Same tables, columns and measures over *different* data are not duplicates to consolidate: merging
them would change the numbers or lose data. Three kinds of source identity are compared:

* physical - the connection: SQL server/database, OneLake workspace/lakehouse path, file path, ...
* logical  - Direct Lake entities (schema + table in the lakehouse)
* objects  - the table or view picked inside a connection (``Item="sales_eu"``)

Physical sources must match exactly (a different connection is a different source). Logical and
object sets are compared *tolerantly*: a trimmed copy that reads a subset of the other model's
tables is fine; two models that each read something the other does not (``sales_eu`` vs
``sales_us``) conflict. Per-table comparison is a planned refinement.
"""

from __future__ import annotations

from overlap_detector.model import ModelCard

_SHOW = 3


def _fmt(item: tuple[str, str]) -> str:
    left, right = item
    return f"{left}/{right}" if right else left


def _list(items: set[tuple[str, str]]) -> str:
    shown = sorted(_fmt(i) for i in items)
    return ", ".join(shown[:_SHOW]) + (f" (+{len(shown) - _SHOW} more)" if len(shown) > _SHOW else "")


def _conflict(a: set, b: set, *, tolerant: bool) -> bool:
    if not a or not b:
        return False  # one side has no evidence: never a conflict
    if tolerant:
        return not (a <= b or b <= a)
    return a != b


def conflicts(a: ModelCard, b: ModelCard) -> list[str]:
    """Human-readable reasons the two models' data sources differ (empty = no conflict found)."""
    out = []
    if _conflict(a.source_physical, b.source_physical, tolerant=False):
        out.append(f"different physical source / endpoint: {_list(a.source_physical - b.source_physical)} vs {_list(b.source_physical - a.source_physical) or 'same plus others'}")
    if _conflict(a.source_logical, b.source_logical, tolerant=True):
        out.append(f"different Direct Lake table: {_list(a.source_logical - b.source_logical)} vs {_list(b.source_logical - a.source_logical)}")
    if _conflict(a.source_objects, b.source_objects, tolerant=True):
        out.append(f"different source table/view: {_list(a.source_objects - b.source_objects)} vs {_list(b.source_objects - a.source_objects)}")
    return out
