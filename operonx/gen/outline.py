"""The requirements document cut into items, so the spec points into it instead of copying it.

``operonx gen --outline BRD.md`` prints one line per item: its id, its lines, its size in
tokens and its title. A ``req:`` of the spec names items by id; the generator resolves each,
puts the exact text in the node's work packet, and reports the items no node points to.

How a document is cut, deterministically (no model reads it):

* A Markdown heading (``#`` to ``######``, outside a code fence) starts an item. Its id is
  the heading's number when it starts with one (``### 4.2 `ingest``` is ``4.2``), else a
  slug of its first words (``## Words used here`` is ``words-used-here``). An item is its
  own text up to the next heading; pointing at it takes its sub-items too. The document's
  own title (its one ``#`` heading, first, with no number) is item ``0``.
* A document with no heading (plain text, a ticket, an e-mail) is cut at blank lines into
  blocks of about 40 lines, each an item ``L<first>-<last>``.
* An item whose own text is over PIECE_TOKENS is also cut into pieces, so a node can point
  at the part it answers: each paragraph, each item of a list, each row of a table is
  ``<id>.p<n>`` (``5.8.p3``). A piece's text comes with its section's heading.
* Any document also answers a line range, ``L120-140``, and another file's items are
  ``other.md:4.2``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

__all__ = ["Item", "Outline", "outline", "tokens"]

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_NUMBER = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+")
_FENCE = re.compile(r"^\s*(```|~~~)")
_RANGE = re.compile(r"^L(\d+)(?:-(\d+))?$")
BLOCK_LINES = 40
PIECE_TOKENS = 200  # an item's own text over this is cut into pieces too
_LIST = re.compile(r"^(\s*)([-*+]|\d+[.)])\s+")
_ROW = re.compile(r"^\s*\|")
_RULE_ROW = re.compile(r"^\s*\|[\s:|-]+\|?\s*$")


def tokens(text: str) -> int:
    """The size of *text* in tokens, approximated as its characters / 4 (``operonx know``'s)."""
    return len(text) // 4


def _slug(text: str) -> str:
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words[:5]) or "section"


@dataclass
class Item:
    """One cut of the document: lines ``first``..``last`` (1-based, inclusive) are its own
    text, ``first``..``end`` with its sub-items."""

    id: str
    title: str
    level: int
    first: int
    last: int
    end: int
    parent: Optional[str] = None
    own_tokens: int = 0
    all_tokens: int = 0
    children: List[str] = field(default_factory=list)
    piece: bool = False  # a paragraph, list item or table row of a long item


@dataclass
class Outline:
    """A document's items, in order."""

    path: Path
    lines: List[str]
    items: List[Item]
    by_id: Dict[str, Item]

    @property
    def name(self) -> str:
        return self.path.name

    def text(self, first: int, last: int) -> str:
        """Lines *first*..*last*, trailing rules and blank lines dropped."""
        chunk = self.lines[first - 1 : last]
        while chunk and chunk[-1].strip() in ("", "---", "***"):
            chunk.pop()
        return "\n".join(chunk)

    def span(self, pointer: str) -> Tuple[int, int]:
        """The lines a pointer names in this document; KeyError when it names none."""
        m = _RANGE.match(pointer)
        if m:
            first = int(m.group(1))
            last = int(m.group(2) or first)
            if not (1 <= first <= last <= len(self.lines)):
                raise KeyError(f"{pointer} is outside {self.name}'s {len(self.lines)} lines")
            return first, last
        item = self.by_id.get(pointer)
        if item is None:
            raise KeyError(self.suggest(pointer))
        return item.first, item.end

    def suggest(self, pointer: str) -> str:
        import difflib

        near = difflib.get_close_matches(pointer, list(self.by_id), n=3, cutoff=0.5)
        head = pointer.split(".")[0]
        near += [i for i in self.by_id if i.split(".")[0] == head and i not in near][:4]
        hint = f": did you mean {', '.join(near[:4])}?" if near else ""
        return f"{self.name} has no item {pointer!r}{hint} (`operonx gen --outline {self.name}`)"

    def excerpt(self, pointer: str) -> str:
        first, last = self.span(pointer)
        item = self.by_id.get(pointer)
        if item is not None and item.piece:  # its section's heading, then the piece
            head = self.by_id[item.parent].first if item.parent else 0
            if head and self.lines[head - 1].lstrip().startswith("#"):
                return self.lines[head - 1] + "\n(...)\n" + self.text(first, last)
        return self.text(first, last)

    def covered_by(self, pointer: str) -> Set[str]:
        """The ids a pointer covers: the item and its sub-items, or every item whose own text
        lies in a line range."""
        first, last = self.span(pointer)
        if pointer in self.by_id:
            out = set()
            stack = [pointer]
            while stack:
                i = stack.pop()
                out.add(i)
                stack += self.by_id[i].children
            return out
        return {i.id for i in self.items if i.first >= first and i.last <= last}

    def content_lines(self, item: Item) -> Set[int]:
        """The line numbers of an item's own text (not its heading, blanks or rules)."""
        first = (
            item.first + 1 if self.lines[item.first - 1].lstrip().startswith("#") else item.first
        )
        return {
            n
            for n in range(first, item.last + 1)
            if self.lines[n - 1].strip() not in ("", "---", "***")
        }

    def wanting(self) -> List[Item]:
        """The items with text of their own (a heading alone wants nothing; a piece is
        counted in its item, line by line)."""
        return [i for i in self.items if i.own_tokens > 0 and not i.piece]

    def render(self) -> str:
        total = tokens("\n".join(self.lines))
        whole = [i for i in self.items if not i.piece]
        out = [
            f"{self.name}: {len(self.lines)} lines, ~{total} tokens, {len(whole)} items. "
            f"Point at them with `req: [id]` (a line range: L10-20); a long item's pieces "
            f"(paragraph, list item, table row) are `<id>.p<n>`, listed under it with lines and size."
        ]
        width = max((len(i.id) for i in whole), default=2) + 2
        for i in whole:
            pad = "  " * max(0, i.level - 1)
            size = f"{i.all_tokens:>6}" if i.children else f"{i.own_tokens:>6}"
            where = f"L{i.first}-{i.end}"
            out.append(f"{i.id:<{width}} {where:<11}{size}  {pad}{i.title}")
            parts = [self.by_id[c] for c in i.children if self.by_id[c].piece]
            if parts:
                cells = [f"{p.id.rsplit('.', 1)[1]} L{p.first}" + (f"-{p.last}" if p.last > p.first else "")
                         + f" {p.own_tokens}" for p in parts]  # fmt: skip
                out.append(f"{'':<{width}} {'':<11}{'':>6}  {pad}  " + ", ".join(cells))
        return "\n".join(out)


def _content(lines: Sequence[str]) -> str:
    return "\n".join(x for x in lines if x.strip() not in ("", "---", "***"))


def _headed(lines: List[str]) -> List[Tuple[int, int, str]]:
    """``(line, level, title)`` of each heading outside a code fence."""
    out = []
    fenced = False
    for n, line in enumerate(lines, 1):
        if _FENCE.match(line):
            fenced = not fenced
            continue
        if fenced:
            continue
        m = _HEADING.match(line)
        if m:
            out.append((n, len(m.group(1)), m.group(2).strip()))
    return out


def _blocks(lines: List[str]) -> List[Item]:
    """No heading: blocks of about BLOCK_LINES lines, cut at a blank line."""
    items: List[Item] = []
    start = 1
    n = 1
    while start <= len(lines):
        end = min(len(lines), start + BLOCK_LINES - 1)
        if end < len(lines):
            cut = next(
                (k for k in range(end, start + BLOCK_LINES // 2, -1) if not lines[k - 1].strip()),
                end,
            )
            end = cut
        while start <= end and not lines[start - 1].strip():
            start += 1
        if start <= end:
            iid = f"L{start}-{end}"
            title = lines[start - 1].strip()[:60]
            items.append(Item(iid, title, 1, start, end, end))
        start = end + 1
        n += 1
    return items


def outline(path: Path) -> Outline:
    """Cut the document at *path* into items."""
    path = Path(path)
    lines = path.read_text(encoding="utf-8").splitlines()
    heads = _headed(lines)
    if not heads:
        items = _blocks(lines)
    else:
        items = []
        seen: Dict[str, int] = {}
        stack: List[Item] = []
        for k, (n, level, title) in enumerate(heads):
            m = _NUMBER.match(title)
            iid = m.group(1) if m else _slug(title)
            if k == 0 and level == 1 and not m and all(h[1] > 1 for h in heads[1:]):
                iid = "0"  # the document's own title: its preface is item 0
            if iid in seen:
                seen[iid] += 1
                iid = f"{iid}-{seen[iid]}"
            else:
                seen[iid] = 1
            last = (heads[k + 1][0] - 1) if k + 1 < len(heads) else len(lines)
            item = Item(iid, title, level, n, last, last)
            while stack and stack[-1].level >= level:
                stack.pop()
            if stack:
                item.parent = stack[-1].id
                stack[-1].children.append(iid)
            stack.append(item)
            items.append(item)
        if heads[0][0] > 1 and _content(lines[: heads[0][0] - 1]):
            items.insert(
                0,
                Item(
                    "L1-" + str(heads[0][0] - 1),
                    "(before the first heading)",
                    1,
                    1,
                    heads[0][0] - 1,
                    heads[0][0] - 1,
                ),
            )
    by_id = {i.id: i for i in items}
    for i in items:  # an item's end takes in its sub-items
        end = i.last
        stack = list(i.children)
        while stack:
            c = by_id[stack.pop()]
            end = max(end, c.last)
            stack += c.children
        i.end = end
        own = lines[i.first : i.last] if heads else lines[i.first - 1 : i.last]
        i.own_tokens = tokens(_content(own))
        i.all_tokens = tokens(_content(lines[i.first - 1 : i.end]))
    if heads:
        cut: List[Item] = []
        for i in items:
            cut.append(i)
            if i.own_tokens > PIECE_TOKENS:
                parts = _pieces(lines, i)
                if len(parts) > 1:
                    cut += parts
                    i.children += [p.id for p in parts]
        items = cut
        by_id = {i.id: i for i in items}
    return Outline(path, lines, items, by_id)


def _pieces(lines: List[str], item: Item) -> List[Item]:
    """The paragraphs, list items and table rows of *item*'s own text, as items."""
    spans: List[Tuple[int, int]] = []
    fenced = False
    start: Optional[int] = None
    indent: Optional[int] = None
    for n in range(item.first + 1, item.last + 1):
        line = lines[n - 1]
        if fenced:  # a code block stays in its piece
            fenced = not _FENCE.match(line)
            continue
        if not line.strip() or line.strip() in ("---", "***"):
            if start is not None:
                spans.append((start, n - 1))
                start = None
            continue
        if _FENCE.match(line):
            fenced = True
        elif _RULE_ROW.match(line):
            continue  # a table's rule belongs to its header row
        elif start is not None and _starts_piece(line, indent):
            spans.append((start, n - 1))
            start = None
        if start is None:
            start = n
            m = _LIST.match(line)
            indent = len(m.group(1)) if m else (-1 if _ROW.match(line) else None)
    if start is not None:
        spans.append((start, item.last))
    out = []
    for k, (a, b) in enumerate(spans, 1):
        while b > a and not lines[b - 1].strip():
            b -= 1
        text = _content(lines[a - 1 : b])
        if not text:
            continue
        title = " ".join(text.split())[:50]
        p = Item(f"{item.id}.p{k}", title, item.level + 1, a, b, b, parent=item.id, piece=True)
        p.own_tokens = p.all_tokens = tokens(text)
        out.append(p)
    return out


def _starts_piece(line: str, indent: Optional[int]) -> bool:
    """Does *line* start a new list item or table row (at the first item's indent)?"""
    if indent == -1:
        return bool(_ROW.match(line)) and not _RULE_ROW.match(line)
    m = _LIST.match(line)
    return bool(m) and (indent is None or len(m.group(1)) <= indent)


def split_pointer(pointer: str, default: str) -> Tuple[str, str]:
    """``other.md:4.2`` -> (``other.md``, ``4.2``); a bare id is *default*'s."""
    if ":" in pointer:
        file, _, rest = pointer.rpartition(":")
        if file and not file.startswith("L"):
            return file, rest
    return default, pointer


def flatten(reqs: Iterable[str]) -> List[str]:
    """A ``req:`` value as a list: a list, or one text of ids split at spaces and commas."""
    out: List[str] = []
    for r in reqs:
        out += [x for x in re.split(r"[\s,]+", str(r)) if x]
    return out
