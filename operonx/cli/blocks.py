"""``operonx blocks``: the kinds of block, from the registry (``operonx.core.kinds``).

    operonx blocks            one line per kind
    operonx blocks --json     every kind with its verbs, resource categories and
                              classes, each class with its ports, as JSON

A class's ports are its ``static_ports()``: the ports every instance has, as
``{"in": [...], "out": [...]}``. A class whose ports are its verb's (``BlobOp``, ...)
has them by verb: ``{"<verb>": {"in": [...], "out": [...]}, ...}``. A class whose ports
are set per instance (``FuncOp``, ``GraphOp``, a store's operation ...), or that cannot
be imported here (its package is not installed), has ``"ports": null``.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any, Dict, List, Optional, Sequence

__all__ = ["main", "blocks", "class_ports", "ports_of"]

#: The version of the JSON's shape.
BLOCKS_VERSION = 1


def _type_name(t: Any) -> str:
    if isinstance(t, tuple):
        return " | ".join(_type_name(x) for x in t)
    if t is Any or t is None:
        return "any"
    return getattr(t, "__name__", None) or str(t)


def _port_list(params: Dict[str, Any]) -> List[Dict[str, Any]]:
    return [
        {
            "name": name,
            "type": _type_name(p.type),
            "required": bool(p.required),
            "description": p.description or "",
        }
        for name, p in params.items()
    ]


def class_ports(cls: Optional[type], verbs: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    """A class's ports: ``{"in": ..., "out": ...}``, or one such for each of *verbs*
    when they are its verb's (the one verb's own when the kind gives it one); ``None`` when
    they are set per instance."""
    static = getattr(cls, "static_ports", None)
    if static is None:
        return None
    ports = static()
    if ports is not None:
        return ports
    by_verb = {verb: static(verb) for verb in verbs}
    if by_verb and all(p is not None for p in by_verb.values()):
        return by_verb if len(by_verb) > 1 else next(iter(by_verb.values()))  # one verb: its ports
    return None


def _json(ports: Dict[str, Dict[str, Any]]) -> Dict[str, List[Dict[str, Any]]]:
    return {"in": _port_list(ports["in"]), "out": _port_list(ports["out"])}


def ports_of(cls: Optional[type], verbs: Sequence[str] = ()) -> Optional[Dict[str, Any]]:
    """A class's ports (:func:`class_ports`) as JSON."""
    ports = class_ports(cls, verbs)
    if ports is None:
        return None
    if "in" in ports:
        return _json(ports)
    return {verb: _json(p) for verb, p in ports.items()}


def blocks() -> Dict[str, Any]:
    """The registry as the JSON ``operonx blocks --json`` prints."""
    from operonx.core.kinds import KINDS, REMOVED_OP_TYPES, resolve_class

    kinds = []
    for kind in KINDS:
        classes = [
            {
                "name": c.name,
                "verbs": list(kind.class_verbs(c)),
                "ports": ports_of(resolve_class(c.name), kind.class_verbs(c)),
            }
            for c in kind.classes
            if not c.hidden  # a part the library adds to another block
        ]
        kinds.append(
            {
                "name": kind.name,
                "tier": kind.tier,
                "verbs": list(kind.verbs),
                "description": kind.description,
                "resource_category": kind.resource_category,
                "category_1x": list(kind.category_1x),
                "built_on": list(kind.built_on),
                "status": kind.status,
                "classes": classes,
            }
        )
    return {"version": BLOCKS_VERSION, "kinds": kinds, "removed": list(REMOVED_OP_TYPES)}


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="operonx blocks",
        description="The kinds of block: verbs, resource categories, classes and their ports.",
    )
    parser.add_argument("--json", action="store_true", help="the whole registry as JSON")
    args = parser.parse_args(argv)

    data = blocks()
    if args.json:
        sys.stdout.write(json.dumps(data, indent=2) + "\n")
        return 0
    for kind in data["kinds"]:
        verbs = ", ".join(kind["verbs"]) or "-"
        print(f"{kind['name']:<10} {kind['tier']:<10} {kind['status']:<8} {verbs}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
