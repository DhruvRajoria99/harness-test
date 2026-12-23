"""DAX tokenizer, canonicalisation and feature extraction.

Why not the original's regex bag-of-features?  We tokenise the expression, rename VAR variables
positionally, join ``Table[Column]`` qualifiers into single tokens and keep newlines so a ``//``
comment can never swallow the rest of a measure (the original joined lines with spaces first, which
turns a mid-expression ``//`` comment into "everything after this is a comment").

Two renderings of the same token stream feed the comparison:
* **content**  - what the measure says (functions, table[column] refs, literals, operators)
* **shape**    - the same with every name/number/string abstracted, so a renamed-table clone still
                 matches structurally
"""

from __future__ import annotations

import hashlib
import re
import zlib
from dataclasses import dataclass
from functools import lru_cache

AGGREGATORS = frozenset(
    "sum average min max count counta countrows distinctcount sumx averagex minx maxx countx "
    "product productx median geomean".split()
)
_KEYWORDS = frozenset("var return in not true false asc desc order by define evaluate".split())

_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
   |(?P<lc>//[^\n]*|--[^\n]*)
   |(?P<bc>/\*.*?\*/)
   |(?P<str>"(?:[^"]|"")*")
   |(?P<tbl>'(?:[^']|'')+')
   |(?P<ref>\[(?:[^\]]|\]\])+\])
   |(?P<num>\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
   |(?P<id>[^\W\d][\w.]*)
   |(?P<op><>|<=|>=|==|&&|\|\||[-+*/^&=<>(),;{}:.])
   |(?P<other>.)
    """,
    re.VERBOSE | re.DOTALL,
)
Token = tuple[str, str]  # (kind, value): f=function k=keyword v=variable t=table r=ref s=string n=number o=op


def _unref(text: str) -> str:
    return text[1:-1].replace("]]", "]")


def _untbl(text: str) -> str:
    return text[1:-1].replace("''", "'")


def tokenize(dax: str) -> list[Token]:
    """Tokenise DAX into canonical, lower-cased semantic tokens."""
    raw: list[Token] = [
        (m.lastgroup or "other", m.group()) for m in _TOKEN_RE.finditer(dax) if m.lastgroup not in ("ws", "lc", "bc")
    ]
    var_map: dict[str, str] = {}
    for idx in range(len(raw) - 1):
        if raw[idx][0] == "id" and raw[idx][1].lower() == "var" and raw[idx + 1][0] == "id":
            var_map.setdefault(raw[idx + 1][1].lower(), f"v{len(var_map) + 1}")

    out: list[Token] = []
    i, n = 0, len(raw)
    while i < n:
        kind, text = raw[i]
        nxt = raw[i + 1] if i + 1 < n else None
        if kind in ("id", "tbl") and nxt is not None and nxt[0] == "ref":
            qual = _untbl(text) if kind == "tbl" else var_map.get(text.lower(), text)
            out.append(("r", f"{qual}[{_unref(nxt[1])}]".lower()))
            i += 2
            continue
        if kind == "id":
            low = text.lower()
            if nxt is not None and nxt[0] == "op" and nxt[1] == "(":
                out.append(("f", low))
            elif low in _KEYWORDS:
                out.append(("k", low))
            elif low in var_map:
                out.append(("v", var_map[low]))
            else:
                out.append(("t", low))
        elif kind == "tbl":
            out.append(("t", _untbl(text).lower()))
        elif kind == "ref":
            out.append(("r", f"[{_unref(text)}]".lower()))
        elif kind == "str":
            out.append(("s", text[1:-1].replace('""', '"').lower()))
        elif kind == "num":
            out.append(("n", text))
        else:
            out.append(("o", text))
        i += 1
    return out


def _shingle_hashes(items: list[str], size: int = 3) -> frozenset[int]:
    if not items:
        return frozenset()
    if len(items) < size:
        return frozenset({zlib.crc32("\x1f".join(items).encode())})
    return frozenset(
        zlib.crc32("\x1f".join(items[i : i + size]).encode()) for i in range(len(items) - size + 1)
    )


@dataclass(frozen=True)
class DaxFeatures:  # pylint: disable=too-many-instance-attributes
    """Everything the comparison needs to know about one expression (computed once, cached)."""

    canonical: str
    digest: str
    shape_digest: str
    n_tokens: int
    shingles: frozenset[int]
    shape: frozenset[int]
    refs: frozenset[str]
    funcs: frozenset[str]
    aggs: frozenset[str]


_ABSTRACT = {"r": "R", "t": "T", "s": "S", "n": "N", "v": "V"}


@lru_cache(maxsize=None)
def extract(dax: str) -> DaxFeatures:
    """Extract features. Cached by text, so identical DAX across cloned models is processed once."""
    tokens = tokenize(dax)
    content = [f"{k}:{v}" for k, v in tokens]
    shape = [_ABSTRACT.get(k, f"{k}:{v}") for k, v in tokens]
    canonical = " ".join(content)
    funcs = frozenset(v for k, v in tokens if k == "f")
    return DaxFeatures(
        canonical=canonical,
        digest=hashlib.sha1(canonical.encode()).hexdigest()[:16],
        shape_digest=hashlib.sha1(" ".join(shape).encode()).hexdigest()[:16],
        n_tokens=len(tokens),
        shingles=_shingle_hashes(content),
        shape=_shingle_hashes(shape),
        refs=frozenset(v for k, v in tokens if k == "r"),
        funcs=funcs,
        aggs=funcs & AGGREGATORS,
    )
