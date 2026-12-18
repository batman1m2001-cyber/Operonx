"""What a model needs to work in an operonx 2 project, short enough for a small one.

``docs/V2_BLOCKS_PLAN.md`` §3. Three parts, shipped as Markdown beside this module:

* **the map** (``map.md``): every kind in one line, the three rules, the tree, how a
  block fails and how to look things up (``operonx know``).
* **a card** per kind (``cards/<kind>.md``): what it is, use it when, do not use it
  when, ports, config, one example, pitfalls, neighbours.
* **a recipe** per job a developer does (``recipes/<name>.md``): numbered steps, each
  marked ``easy`` or ``hard``.

What the kind registry (:mod:`operonx.core.kinds`) knows is never typed in these files:
the kind lines of the map, and each card's tier, verbs, resource, built-on and ports, are
written from it when the text is shown (:func:`card`, :func:`render_map`). A card marks
where they go with ``<!-- facts -->`` and names its neighbours with
``<!-- neighbours: a, b -->``. ``operonx know`` prints them. A page may also be found by
other words, a class or a function it teaches (``<!-- also: Retry, timeout -->``, never
shown); a block class finds its kind's card on its own (:func:`also`).

Any other public name (``operonx know Retry``, ``Store.writes``) and any resource category
(``operonx know resource embed:vllm``) is answered from the code itself, read when it is
asked (:mod:`operonx.know.reference`), so it cannot go stale. A card of the same name wins;
the code adds to it only the parameters the card does not name.

Before all of these, **the sheet** (:mod:`operonx.know.sheet`, ``operonx know --sheet``): one
page, in every project's AGENTS.md, that is enough for ordinary work: the blocks, decorators
and resources in one typed line each, read from the code, the rules that cause mistakes and
one small program.
"""

from __future__ import annotations

import difflib
import re
from pathlib import Path
from typing import Dict, List, Optional, Tuple

__all__ = [
    "GROUPS",
    "card",
    "card_path",
    "facts",
    "also",
    "kind_line",
    "lookup",
    "names",
    "recipe",
    "recipe_path",
    "recipes",
    "render_map",
    "tokens",
]

HERE = Path(__file__).resolve().parent
CARDS = HERE / "cards"
RECIPES = HERE / "recipes"
MAP = HERE / "map.md"

#: The plan's headings for the reader (``V2_BLOCKS_PLAN.md`` §1); not part of the model.
GROUPS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ("Doors", ("trigger", "reply", "notify")),
    ("Models", ("llm", "embed", "rerank", "decide", "speech", "ocr", "agent")),
    ("Retrieval", ("search", "fetch")),
    ("Data", ("store", "cache", "blob", "queue", "memory", "session")),
    ("Outside", ("http", "tool")),
    ("Control", ("branch", "map", "graph", "human")),
    ("Guard", ("check", "guardrail", "auth")),
    ("Pure", ("transform",)),
)

FACTS = "<!-- facts -->"
NEIGHBOURS = re.compile(r"<!--\s*neighbours:\s*([\w,\s]+?)\s*-->")
#: Other words a page is found by (a class or function name, a word of the job): never shown.
ALSO = re.compile(r"\n?<!--\s*also:\s*([^>]*?)\s*-->")
KINDS_MARK = "<!-- kinds -->"


def tokens(text: str) -> int:
    """The size of *text* in tokens, approximated as its characters / 4."""
    return len(text) // 4


# -- what the registry says -------------------------------------------------------------


def _kinds() -> Dict[str, object]:
    from operonx.core.kinds import KINDS

    return {k.name: k for k in KINDS}


def kind_line(name: str) -> str:
    """One line for the kind *name*, from the registry."""
    k = _kinds()[name]
    verbs = ", ".join(k.verbs) or "-"
    where = f"`{k.resource_category}:`" if k.resource_category else "no resource"
    planned = ", planned" if k.status == "planned" else ""
    return f"- `{k.name}` ({k.tier}{planned}; {verbs}; {where}): {k.description}"


def _port_names(params: Dict[str, object], mark: bool) -> str:
    return ", ".join(
        n + ("*" if mark and getattr(p, "required", False) else "") for n, p in params.items()
    )


def _ports_text(ports: Dict[str, Dict[str, object]]) -> str:
    """``in a*, b | out c``: the inputs (* = required) and the outputs."""
    ins = _port_names(ports["in"], True) or "-"
    return f"in {ins} | out {_port_names(ports['out'], False) or '-'}"


def _beside(ports: Dict[str, Dict], shown: Dict[str, Dict[str, Dict]]) -> Optional[str]:
    """```X`'s put, get + in a, b``: when another class of the kind, shown verb by verb, has
    these ports for each verb but the same added inputs (``runs:<job>``'s files are a blob's)."""
    for name, other in shown.items():
        if not set(ports) <= set(other):
            continue
        added = set()
        for verb, p in ports.items():
            base = other[verb]
            if list(p["out"]) != list(base["out"]) or not set(base["in"]) <= set(p["in"]):
                break
            added.add(tuple(n for n in p["in"] if n not in base["in"]))
        else:
            if len(added) == 1 and next(iter(added)):
                extra = ", ".join(next(iter(added)))
                return f"`{name.rpartition('.')[2]}`'s {', '.join(ports)} + in {extra}"
    return None


def _class_lines(kind: object) -> List[str]:
    from operonx.cli.blocks import class_ports
    from operonx.core.kinds import resolve_class

    lines: List[str] = []
    missing: List[str] = []  # shown only when no class of the kind is installed
    per_block: List[str] = []
    by_verb: Dict[str, Dict[str, Dict]] = {}  # the classes shown verb by verb
    for kc in kind.classes:
        if kc.hidden or kc.name.rpartition(".")[2] == "FuncOp":
            continue  # hidden parts of a block, and the decorator-made ones
        try:
            cls = resolve_class(kc.name)
        except Exception:  # pragma: no cover — a package that fails to import
            cls = None
        if cls is None:
            how = ': `uv add "operonx[providers]"`' if kc.name.startswith("operonx.") else ""
            missing.append(f"- `{kc.name}` (not installed{how})")
            continue
        ports = class_ports(cls, kind.class_verbs(kc))
        if ports is None:
            per_block.append(f"`{kc.name}`")
        elif "in" in ports:
            lines.append(f"- `{kc.name}`: {_ports_text(ports)}")
        elif _beside(ports, by_verb):
            lines.append(f"- `{kc.name}`: {_beside(ports, by_verb)}")
        else:
            by_verb[kc.name] = ports
            lines.append(f"- `{kc.name}`, by verb:")
            lines += [f"  - {v}: {_ports_text(p)}" for v, p in ports.items()]
    if per_block and not lines:  # shown only when no class of the kind has fixed ports
        lines.append(f"- {', '.join(per_block)}: ports set per block (see the example)")
    return lines or missing


def facts(name: str) -> str:
    """The generated part of a card: tier, verbs, resource, built-on and ports."""
    k = _kinds()[name]
    built = ", ".join(f"`{b}`" for b in k.built_on) or "-"
    where = f"`{k.resource_category}:<name>`" if k.resource_category else "none"
    line = f"{k.tier}; verbs: {', '.join(k.verbs) or '-'}; resource: {where}"
    if k.status == "planned":
        line = f"{k.tier}, PLANNED (no block yet); verbs: {', '.join(k.verbs) or '-'}"
        line += f"; resource: {where}"
    if k.built_on:
        line += f"; built on: {built}"
    head = ["## Ports (* = required)", line]
    classes = _class_lines(k)
    if not classes:
        classes = ["- no block class yet: see the example for what to use today"]
    return "\n".join(head + classes)


# -- the files --------------------------------------------------------------------------


def _kinds_named(names_: List[str]) -> None:
    unknown = [n for n in names_ if n not in _kinds()]
    if unknown:
        raise KeyError(f"not kinds: {', '.join(unknown)}")


def card_path(name: str) -> Path:
    return CARDS / f"{name}.md"


def recipe_path(name: str) -> Path:
    return RECIPES / f"{_slug(name)}.md"


def _slug(name: str) -> str:
    return "-".join(re.findall(r"[a-z0-9.@]+", name.lower())).replace("@", "")


def recipes() -> List[str]:
    """Every recipe's name (its title), in file order."""
    return [_title(p) for p in sorted(RECIPES.glob("*.md"))]


def _title(path: Path) -> str:
    first = path.read_text(encoding="utf-8").splitlines()[0]
    return first.lstrip("# ").strip()


def _neighbours(text: str) -> str:
    found = NEIGHBOURS.search(text)
    if not found:
        return text
    names_ = [n.strip() for n in found.group(1).split(",") if n.strip()]
    _kinds_named(names_)
    block = "## Neighbours\n" + ", ".join(f"`{n}`" for n in names_)
    return text[: found.start()] + block + text[found.end() :]


def card(name: str) -> str:
    """The card of the kind *name*, with its generated parts written in."""
    text = card_path(name).read_text(encoding="utf-8")
    text = text.replace(FACTS, facts(name))
    return ALSO.sub("", _neighbours(text)).rstrip() + "\n"


def recipe(name: str) -> str:
    return ALSO.sub("", recipe_path(name).read_text(encoding="utf-8")).rstrip() + "\n"


def also() -> Dict[str, str]:
    """Each word a page is also found by (lower case) -> the kind or the recipe."""
    found: Dict[str, str] = {}
    pages = [(k, card_path(k)) for _, ks in GROUPS for k in ks]
    pages += [(_title(p), p) for p in sorted(RECIPES.glob("*.md"))]
    for name, path in pages:
        for m in ALSO.finditer(path.read_text(encoding="utf-8")):
            for word in m.group(1).split(","):
                if word.strip():
                    found.setdefault(word.strip().lower(), name)
    for kind in _kinds().values():  # a block class finds its kind's card: `EmbeddingOp`
        for kc in kind.classes:
            short = kc.name.rpartition(".")[2]
            if short != "FuncOp":
                found.setdefault(short.lower(), kind.name)
    return found


def render_map() -> str:
    """The map, with one line per kind under the plan's headings."""
    lines = []
    for group, kinds in GROUPS:
        lines.append(f"{group}:")
        lines += [kind_line(k) for k in kinds]
    text = MAP.read_text(encoding="utf-8")
    return text.replace(KINDS_MARK, "\n".join(lines)).rstrip() + "\n"


# -- looking up -------------------------------------------------------------------------


def names() -> Dict[str, List[str]]:
    """What there is to look up: the kinds and the recipes."""
    return {"kinds": [k for _, ks in GROUPS for k in ks], "recipes": recipes()}


def _with_code(kind: str, found: Optional[Tuple[str, str, object]]) -> str:
    """The card of *kind*, and the parameters of the public name *found* it does not name."""
    text = card(kind)
    if found is None:
        return text
    from operonx.know.reference import _ascii, lacking

    name, _, obj = found
    extra = lacking(text, obj, skip=WIRING)
    if not extra:
        return text
    head = f"\n## Parameters of `{name}` the card does not name\n"
    return text + head + _ascii("\n".join(extra)) + "\n"


def _block_class(kind: str) -> Optional[Tuple[str, str, object]]:
    """``(name, module, class)`` of the kind's first installed block class (``LLMOp`` for
    ``llm``), so its card shows the options it does not name; None for a decorator kind."""
    from operonx.core.kinds import resolve_class

    for kc in _kinds()[kind].classes:
        module, _, short = kc.name.rpartition(".")
        if kc.hidden or short == "FuncOp":
            continue
        try:
            cls = resolve_class(kc.name)
        except Exception:  # pragma: no cover — a package that fails to import
            cls = None
        if cls is not None:
            return short, module, cls
    return None


#: A block's port mappings, which every block takes: its card's ports say them.
WIRING = ("inputs", "outputs")


def _answer(found: Tuple[str, str, object]) -> str:
    """A public name: its kind's card when it has one, else the reference from the code."""
    from operonx.know.reference import reference

    name, module, obj = found
    page = also().get(name.lower())
    if page in _kinds():
        return _with_code(page, found)
    return reference(name, obj, module, taught_in=page)


def _by_words(query: str) -> List[Tuple[str, int]]:
    """The pages whose ``also`` words hold the query's words (``usage tokens embedding``),
    the most words first."""
    asked = {w for w in query.split() if len(w) > 2}
    score: Dict[str, int] = {}
    for word, page in also().items():
        held = len(asked & set(word.split()))
        if held:
            score[page] = score.get(page, 0) + held
    return sorted(score.items(), key=lambda item: -item[1])


def lookup(words: str) -> Tuple[bool, str]:
    """``(found, text)`` for a kind, a recipe, a public name, a resource or words: a card,
    a recipe, the reference from the code, the recipes whose title holds every word, the
    page whose ``also`` words hold the most of them, or what is nearest."""
    from operonx.know.reference import find, resource

    given = " ".join(words.split())
    query = given.lower()
    if not query:
        return True, render_map()
    if query.startswith("resource ") or query == "resource":
        try:
            return True, resource(given[len("resource") :].strip())
        except KeyError as e:
            return False, f"{e.args[0]}\n"
    if query in _kinds():
        named = find(given) if given == query else None
        return True, _with_code(query, named or _block_class(query))
    if recipe_path(query).is_file():
        return True, recipe(query)
    exact = find(given) if " " not in given else None
    if exact is not None and exact[0].split(".")[0] == given.split(".")[0]:
        return True, _answer(exact)
    other = also().get(query)
    if other is not None:
        return True, card(other) if other in _kinds() else recipe(other)
    if exact is not None:  # the name in another case: `retry` was no page, `Retry` is
        return True, _answer(exact)
    every = names()
    hits = [r for r in every["recipes"] if set(query.split()) <= set(r.lower().split())]
    if len(hits) == 1:
        return True, recipe(hits[0])
    if hits:
        return True, "Recipes that match:\n" + "\n".join(f"  operonx know {h}" for h in hits) + "\n"
    best = _by_words(query)
    if len(best) == 1 or (len(best) > 1 and best[0][1] > best[1][1] and best[0][1] >= 2):
        page = best[0][0]
        return True, card(page) if page in _kinds() else recipe(page)
    near = [page for page, _ in best[:3]]
    near += difflib.get_close_matches(query, every["kinds"] + every["recipes"], n=3, cutoff=0.5)
    words_hit = [
        r for r in every["recipes"] if any(w in r.lower() for w in query.split() if len(w) > 3)
    ]
    near = list(dict.fromkeys(near))
    near += [r for r in words_hit if r not in near][: 5 - len(near)]
    if not near:
        return False, f"Nothing called {words!r}. `operonx know --list` shows what there is.\n"
    lines = "\n".join(f"  operonx know {n}" for n in near)
    return False, f"Nothing called {words!r}. Nearest:\n{lines}\n"
