"""``operonx gen``: the project from one spec, ``gen.yaml``, as a running dummy filled node by node.

The spec is the map between the requirements and the project: each resource, store,
operation, graph step, job and command names the kind the library already has for it and
points (``req:``) at the requirement items it answers. From it ``operonx gen`` writes
ordinary operonx code (nothing reads the spec at run time):

* the files it owns, each under a hash header and rewritten whole (:mod:`.emit`,
  :mod:`.write`);
* a typed stub for each function the project writes, appended once to a file the project
  owns, so every command runs end to end on dummies at once;
* a work packet per stub (:mod:`.packets`): the requirement lines, the signature, the
  neighbours, the rules and the test, so a stub is filled from the packet alone.

The vocabulary is one table (:mod:`.schema`): the validator, ``--explain`` and the packets
read it. The requirements are cut by :mod:`.outline`. No model is called here: a person or
an agent writes the spec; the library checks it and does the rest.
"""

from operonx.gen.spec import SpecError, load

__all__ = ["SPEC", "SpecError", "load"]

#: The spec's file name, at the project's root.
SPEC = "gen.yaml"
