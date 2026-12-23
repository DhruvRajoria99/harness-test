"""Shared data model: what we know about one semantic model."""

from __future__ import annotations

import re
from dataclasses import dataclass, field


def norm_key(text: str) -> str:
    """Case-fold and drop every non-alphanumeric character.

    ``CustomerID``, ``customer_id`` and ``Customer ID`` all become ``customerid`` so cosmetic
    naming differences between copies do not hide an overlap. Unicode letters are kept (the
    original tool's ASCII-oriented normalisation collapsed non-Latin names together).
    """
    return re.sub(r"[\W_]+", "", text.casefold())


@dataclass(frozen=True)
class Measure:
    """A DAX measure. ``dax`` keeps its newlines so ``//`` line comments stay bounded."""

    name: str
    dax: str
    table: str = ""
    description: str = ""


@dataclass(frozen=True)
class Column:
    """A column; ``expression`` is set for calculated columns."""

    table: str
    name: str
    data_type: str | None = None
    hidden: bool = False
    expression: str | None = None

    @property
    def key(self) -> str:
        """Normalised ``table[column]`` identity used for comparison."""
        return f"{norm_key(self.table)}[{norm_key(self.name)}]"


@dataclass(frozen=True)
class Relationship:
    """A relationship between two normalised ``table[column]`` endpoints (TMDL defaults applied)."""

    from_col: str
    to_col: str
    active: bool = True
    from_card: str = "many"
    to_card: str = "one"
    cross_filter: str = "onedirection"
    from_label: str = field(default="", compare=False)  # "Table[Column]" with the original casing, for display
    to_label: str = field(default="", compare=False)

    @property
    def key(self) -> frozenset[str]:
        """Structural identity (which columns are joined), independent of how the join behaves."""
        return frozenset((self.from_col, self.to_col))

    @property
    def flow(self) -> str:
        """``both`` | ``auto`` | ``one`` (filters travel one way)."""
        return {"bothdirections": "both", "automatic": "auto"}.get(self.cross_filter, "one")

    @property
    def behavior(self) -> tuple:
        """Canonical, orientation-free description of how the join filters: ``(source, target, flow, active)``
        where each side is ``(column, cardinality)``.

        TMDL's one-direction filter always travels from the ``to`` side to the ``from`` side (Microsoft:
        "rows selected in the 'To' end ... filter ... the 'From' end"), so two
        models that state the *same* join with from/to swapped are only equal if the filter still
        travels the same way. Bidirectional joins are symmetric, so their sides are just sorted.
        """
        from_side, to_side = (self.from_col, self.from_card), (self.to_col, self.to_card)
        if self.flow == "both":
            first, second = sorted((from_side, to_side))
            return (first, second, "both", self.active)
        return (to_side, from_side, self.flow, self.active)


@dataclass
class Role:
    """A row-level-security role: the filter expression it applies to each table."""

    name: str
    permission: str = ""  # modelPermission, e.g. "read"
    filters: dict[str, str] = field(default_factory=dict)  # table -> DAX filter expression


@dataclass(eq=False)
class ModelCard:  # pylint: disable=too-many-instance-attributes
    """Normalised, comparable view of one semantic model."""

    name: str
    workspace: str
    model_id: str | None = None
    workspace_id: str | None = None
    tables: list[str] = field(default_factory=list)
    columns: list[Column] = field(default_factory=list)
    measures: list[Measure] = field(default_factory=list)
    relationships: list[Relationship] = field(default_factory=list)
    source_logical: set[tuple[str, str]] = field(default_factory=set)
    source_physical: set[tuple[str, str]] = field(default_factory=set)
    source_objects: set[tuple[str, str]] = field(default_factory=set)  # (schema, table/view) picked from the source
    partition_modes: set[str] = field(default_factory=set)
    derived_from: set[str] = field(default_factory=set)
    has_rls: bool = False
    roles: list[Role] = field(default_factory=list)  # parsed RLS roles (has_rls can be True with no roles itemised)
    has_calc_groups: bool = False
    system_generated: bool = False
    owner: str | None = None  # Power BI `configuredBy` (the person who owns / last configured the model), usually an email
    created: str | None = None  # ISO creation timestamp from the Power BI dataset record
    web_url: str | None = None  # link to the model in the Power BI service

    @property
    def uid(self) -> str:
        """Stable identity: the Fabric item id when known, else ``workspace/name``."""
        return self.model_id or self.label

    @property
    def label(self) -> str:
        """Human-readable ``workspace/name``."""
        return f"{self.workspace}/{self.name}"
