"""The ontology as operonx-agents tools (extra ``[operonx]``)::

    from operonx_ontology.operonx import ontology_tools

    agent = Agent(name="analyst", model=Model("assistant"),
                  instructions=onto.context(question), tools=[ontology_tools(onto)])

The tools are :meth:`Ontology.tools <operonx_ontology.Ontology.tools>`:
``describe`` and ``query`` (read-only), then one per action, which runs
only when its rules pass and, for ``approval: always``, after a person
approves it (the runner's approval interruption). All carry the ontology's own JSON
schemas: the object types an enum, select / where / order_by lists of
strings, which small models fill reliably. A query the ontology refuses
reaches the model as the error, which names what exists.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Dict, Optional

from operonx_ontology.errors import MissingExtraError

if TYPE_CHECKING:
    from operonx_ontology.ontology import Ontology

__all__ = ["llm_fn", "ontology_tools"]


def ontology_tools(onto: "Ontology", prefix: str = "") -> Any:
    """An operonx-agents ``Toolset`` of the ontology's tools.

    Args:
        onto: The ontology.
        prefix: Put before each tool's name (``"acme_"`` → ``acme_query``),
            when an agent has two ontologies.

    Raises:
        MissingExtraError: operonx-agents is not installed.
    """
    try:
        from operonx_agents import Toolset, tool
    except ImportError as exc:
        raise MissingExtraError("Agent tools (operonx_ontology.operonx)", "operonx", exc) from exc
    return Toolset(
        [
            tool(
                d.fn,
                name=prefix + d.name,
                description=d.description,
                schema=d.schema,
                readonly=d.readonly,
                approval=d.approval,
            )
            for d in onto.tools()
        ]
    )


def llm_fn(resource: str = "llm:assistant", **params: Any) -> Any:
    """An async ``prompt → text`` callable over an operonx ``llm:`` resource,
    for :meth:`Ontology.extract <operonx_ontology.Ontology.extract>`::

        o.extract(paths, llm_fn("llm:inhouse"), into="extracted.db")

    ``params`` go to ``generate`` (default ``temperature=0``). Called with
    ``schema=`` (``extract(..., schema=True)``), it asks the server to enforce
    that JSON schema (``response_format: json_schema``).
    """
    try:
        from operonx.core.registry.resource_hub import ResourceHub
    except ImportError as exc:
        raise MissingExtraError("llm_fn (operonx_ontology.operonx)", "operonx", exc) from exc
    params.setdefault("temperature", 0.0)

    async def call(prompt: str, schema: Optional[Dict[str, Any]] = None) -> str:
        llm = ResourceHub.instance().get(resource)
        kw = dict(params)
        if schema is not None:
            kw["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "extraction", "schema": schema, "strict": True},
            }
        out = await llm.generate(messages=[{"role": "user", "content": prompt}], **kw)
        return out.choices[0].message.content or ""

    return call
