"""Long-term memory: a few typed items per owner, each with its source, confidence and expiry.

Not a vector store and not a transcript: an item is a short sentence worth carrying from one
conversation to the next (a preference, a goal, a fact, a constraint) that the person it is about
can list, correct and delete. A session (:mod:`operonx_agents.context.session`) is what was
said; a memory item is what is kept of it.

A memory is a store the library writes (operonx's ``docs/V2_SYSTEM_PLAN.md`` §17): the
resource says where (a ``store:`` resource, sqlite or postgres), :class:`Memory` says what (its
kinds, its id form, its refresh rule), the library opens and writes the SQL::

    MEMORY = Memory("assistant", "What the assistant remembers.", resource="store:main")

Its three operations are the kind ``memory``'s verbs: ``MEMORY.recall(...)``,
``MEMORY.keep(...)``, ``MEMORY.forget(...)``. As any store operation they take keywords; in a
``@graph`` each is a node (:class:`~operonx_agents.memory.op.MemoryOp`, kind ``memory``);
elsewhere it runs on the handle open for the resource (inside another operation on it, in its
transaction), else on one of its own. A project operation that reads the memory's rows with
other stores marks it as any store: ``@MEMORY.reads @LEDGER.reads def household(db): ...``.

``owner`` is a scope: given, an operation sees only that owner's items; ``None`` is every owner.
Adding an item an owner already has (same kind, same text up to case, accents and spacing,
still active) gives that item, refreshed, instead of a copy.

A :class:`Codec` seals the text at rest: ``encode(text, place)`` before a write and ``decode``
after a read, with the item's id in ``place`` so a sealed text moved to another row does not
open there.
"""

from __future__ import annotations

import functools
import json
import re
import sqlite3
import sys
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Protocol, Sequence, runtime_checkable

from operonx import Store

__all__ = ["KINDS", "TABLE", "Codec", "Memory", "MemoryItem", "fold"]

#: The kinds an item may have unless its memory declares others.
KINDS = ("preference", "goal", "fact", "constraint")

#: The table a memory's items are kept in.
TABLE = "operonx_agents_memory"

#: The table, made if it is not there. ``double precision`` reads as sqlite's ``real``; a
#: postgres ``real`` would cut a timestamp. A table made by an older DDL is not touched.
SCHEMA = f"""
CREATE TABLE IF NOT EXISTS {TABLE} (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    source TEXT NOT NULL,
    confidence DOUBLE PRECISION NOT NULL,
    created DOUBLE PRECISION NOT NULL,
    updated DOUBLE PRECISION NOT NULL,
    expires DOUBLE PRECISION
);
CREATE INDEX IF NOT EXISTS {TABLE}_owner ON {TABLE} (owner, updated);
"""

_COLUMNS = "id, owner, kind, text, source, confidence, created, updated, expires"


@dataclass
class MemoryItem:
    """One thing remembered about ``owner``."""

    id: str
    owner: str
    kind: str
    text: str
    source: Dict[str, Any] = field(default_factory=dict)
    confidence: float = 1.0
    created: float = 0.0
    updated: float = 0.0
    expires: Optional[float] = None

    def active(self, now: Optional[float] = None) -> bool:
        return self.expires is None or self.expires > (time.time() if now is None else now)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def fold(text: str) -> str:
    """Case, accents and spacing folded: how two texts are compared."""
    t = unicodedata.normalize("NFD", str(text).replace("đ", "d").replace("Đ", "D"))
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return re.sub(r"\s+", " ", t).strip().casefold()


@runtime_checkable
class Codec(Protocol):
    def encode(self, text: str, place: str) -> str: ...

    def decode(self, text: str, place: str) -> str: ...


def _sql(db: Any, text: str) -> str:
    """``text`` (written with ``?``) as the handle's driver takes it: sqlite's ``?``,
    psycopg's ``%s``. Any other handle is refused."""
    if isinstance(db, sqlite3.Connection):
        return text
    if type(db).__module__.split(".")[0] == "psycopg":
        return text.replace("?", "%s")
    raise TypeError(
        f"a memory stands on a sqlite or postgres store; its handle is a {type(db).__name__}"
    )


def kinds_text(kinds: Iterable[str]) -> str:
    """The kinds as a sentence says them: ``a, b or c``."""
    kinds = list(kinds)
    return kinds[0] if len(kinds) == 1 else ", ".join(kinds[:-1]) + " or " + kinds[-1]


class Memory(Store):
    """What an agent keeps between runs, as a store the library writes:
    ``MEMORY = Memory("assistant", resource="store:main")``.

    Args:
        name: The store's name.
        description: What it holds, for the picture.
        resource: The ``store:<name>`` resource it stands on (sqlite or postgres).
        kinds: The kinds an item may have; ``keep`` refuses another. Default :data:`KINDS`.
        id_length: An item's id is the first ``id_length`` hex digits of a uuid4 (8 to 32).
        refresh_expires: An item kept again is refreshed (``updated``, the larger
            ``confidence``); when true its ``expires`` becomes the new one too, else it is kept.
        codec: Seals the text at rest.
    """

    block_kind = "memory"
    __slots__ = ("kinds", "id_length", "refresh_expires", "codec", "recall", "keep", "forget")

    def __init__(
        self,
        name: str,
        description: str = "",
        *,
        resource: str,
        kinds: Sequence[str] = KINDS,
        id_length: int = 32,
        refresh_expires: bool = False,
        codec: Optional[Codec] = None,
    ) -> None:
        owner = f"Memory({name!r})"
        if resource is None:
            raise TypeError(f'{owner}: resource= is the store it stands on, "store:<name>"')
        if isinstance(kinds, str) or not kinds or not all(isinstance(k, str) and k for k in kinds):
            raise TypeError(f"{owner}: kinds= is a list of kind names, got {kinds!r}")
        if (
            isinstance(id_length, bool)
            or not isinstance(id_length, int)
            or not 8 <= id_length <= 32
        ):
            raise TypeError(f"{owner}: id_length= is 8 to 32 hex digits, got {id_length!r}")
        super().__init__(name, description, resource=resource, tables=[TABLE], schema=SCHEMA)
        self.file = sys._getframe(1).f_code.co_filename  # the project's file, not this one
        self.kinds = tuple(kinds)
        self.id_length = id_length
        self.refresh_expires = bool(refresh_expires)
        self.codec = codec
        self._operations()

    # ── the rows ──────────────────────────────────────────────────────────

    def _place(self, item_id: str) -> str:
        return f"{TABLE}/{item_id}/text"

    def _seal(self, item_id: str, text: str) -> str:
        return text if self.codec is None else self.codec.encode(text, self._place(item_id))

    def _item(self, r: Any) -> MemoryItem:
        text = r[3] if self.codec is None else self.codec.decode(r[3], self._place(r[0]))
        return MemoryItem(r[0], r[1], r[2], text, json.loads(r[4] or "{}"), r[5], r[6], r[7], r[8])

    def _rows(self, db: Any, where: List[str], args: List[Any]) -> List[MemoryItem]:
        sql = f"SELECT {_COLUMNS} FROM {TABLE}"
        if where:
            sql += " WHERE " + " AND ".join(where)
        rows = db.execute(_sql(db, sql + " ORDER BY updated DESC"), args).fetchall()
        return [self._item(r) for r in rows]

    def _checked(self, kind: Any, text: Any) -> tuple:
        kind, text = str(kind or "").strip(), " ".join(str(text or "").split())
        if not kind:
            raise ValueError("A memory item needs a kind.")
        if not text:
            raise ValueError("A memory item needs a text.")
        if kind not in self.kinds:
            raise ValueError(
                f"{self.name}: a memory item's kind is one of {', '.join(self.kinds)}; got {kind!r}"
            )
        return kind, text

    def _write(self, db: Any, i: MemoryItem, insert: bool) -> None:
        source = json.dumps(i.source, ensure_ascii=False, default=str)
        if insert:
            db.execute(
                _sql(db, f"INSERT INTO {TABLE} ({_COLUMNS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"),
                (i.id, i.owner, i.kind, self._seal(i.id, i.text), source, i.confidence,
                 i.created, i.updated, i.expires),
            )  # fmt: skip
            return
        db.execute(
            _sql(db, f"UPDATE {TABLE} SET owner = ?, kind = ?, text = ?, source = ?, "
                     "confidence = ?, updated = ?, expires = ? WHERE id = ?"),
            (i.owner, i.kind, self._seal(i.id, i.text), source, i.confidence, i.updated,
             i.expires, i.id),
        )  # fmt: skip

    # ── the operations ────────────────────────────────────────────────────

    def _operations(self) -> None:
        """The three operations, the kind ``memory``'s verbs, as this memory's own."""
        from operonx_agents.memory.op import MemoryOp

        memory = self

        def recall(
            db,
            owner: Optional[str] = None,
            query: Optional[str] = None,
            key: Optional[str] = None,
            limit: Optional[int] = 10,
        ) -> dict:
            """The active items, newest first: ``owner``'s, or every owner's with none; with
            ``key`` that one item; with ``query`` those that share words with it, the most
            shared first. ``limit=None`` gives all."""
            return {"items": [i.to_dict() for i in memory._recall(db, owner, query, key, limit)]}

        def keep(db, item: dict, owner: Optional[str] = None, key: Optional[str] = None) -> dict:
            """With no ``key``, a new item (``kind``, ``text``; ``owner``, ``source``,
            ``confidence``, ``expires``), or the same one already kept, refreshed. With ``key``,
            that item (in ``owner``'s scope) changed. Gives the item, None when ``key`` names
            none."""
            return {"item": memory._keep(db, item, owner, key)}

        def forget(db, key: str, owner: Optional[str] = None) -> dict:
            """Deletes the item of that id (in ``owner``'s scope); ``done`` says it was there."""
            return {"done": memory._forget(db, key, owner)}

        def maker(verb: str) -> Any:
            return functools.partial(MemoryOp, memory_verb=verb)

        self.recall = self._operation(recall, "reads", idempotent=False, node=maker("recall"))
        self.keep = self._operation(keep, "writes", idempotent=False, node=maker("keep"))
        self.forget = self._operation(forget, "writes", idempotent=True, node=maker("forget"))

    def _recall(
        self, db: Any, owner: Optional[str], query: Optional[str], key: Optional[str],
        limit: Optional[int],
    ) -> List[MemoryItem]:  # fmt: skip
        where, args = ["(expires IS NULL OR expires > ?)"], [time.time()]
        if owner is not None:
            where.append("owner = ?")
            args.append(owner)
        if key is not None:
            where.append("id = ?")
            args.append(str(key))
            return self._rows(db, where, args)[:1]
        have = self._rows(db, where, args)
        words = set(fold(query or "").split())
        if words:
            scored = [(len(words & set(fold(i.text).split())), i) for i in have]
            scored = [(n, i) for n, i in scored if n]
            scored.sort(key=lambda x: (-x[0], -x[1].updated))
            have = [i for _, i in scored]
        return have if limit is None else have[:limit]

    def _keep(
        self, db: Any, item: Any, owner: Optional[str], key: Optional[str]
    ) -> Optional[Dict[str, Any]]:
        if not isinstance(item, dict):
            raise TypeError(f"{self.name}.keep: item is a dict (kind, text...), got {item!r}")
        now = time.time()
        if key is None:
            kind, text = self._checked(item.get("kind"), item.get("text"))
            who = item.get("owner") or owner
            if not who:
                raise ValueError(f"{self.name}.keep: a new item needs its owner (owner= or item)")
            confidence = float(item.get("confidence", 1.0))
            expires = item.get("expires")
            for i in self._rows(db, ["owner = ?"], [who]):
                if i.kind == kind and fold(i.text) == fold(text) and i.active(now):
                    i.updated, i.confidence = now, max(i.confidence, confidence)
                    if self.refresh_expires:
                        i.expires = expires
                    self._write(db, i, insert=False)
                    return i.to_dict()
            new = MemoryItem(
                uuid.uuid4().hex[: self.id_length], who, kind, text,
                dict(item.get("source") or {}), confidence, now, now, expires,
            )  # fmt: skip
            self._write(db, new, insert=True)
            return new.to_dict()
        where, args = ["id = ?"], [str(key)]
        if owner is not None:
            where.append("owner = ?")
            args.append(owner)
        found = self._rows(db, where, args)
        if not found:
            return None
        i = found[0]
        if "kind" in item or "text" in item:
            i.kind, i.text = self._checked(item.get("kind", i.kind), item.get("text", i.text))
        if "owner" in item:
            if not item["owner"]:
                raise ValueError(f"{self.name}.keep: an item's owner cannot be empty")
            i.owner = item["owner"]
        if "source" in item:
            i.source = dict(item["source"] or {})
        if "confidence" in item:
            i.confidence = float(item["confidence"])
        if "expires" in item:
            i.expires = item["expires"]
        i.updated = now
        self._write(db, i, insert=False)
        return i.to_dict()

    def _forget(self, db: Any, key: Optional[str], owner: Optional[str]) -> bool:
        if key is None:
            return False
        sql, args = f"DELETE FROM {TABLE} WHERE id = ?", [str(key)]
        if owner is not None:
            sql += " AND owner = ?"
            args.append(owner)
        return db.execute(_sql(db, sql), args).rowcount > 0
