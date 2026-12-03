# operonx-ontology

A business ontology agents can read, query and act through: typed objects,
the links between them and rule-checked actions, bound to the data you
already have (SQL, SQLite, Python functions).

Use it when an agent works on structured business data and **changes it
under rules** (orders, refunds, claims, approvals), or answers questions that
need the domain explained. On a small model the agent broke 0 of 15
forbidden requests through the ontology's actions, against 15 of 15 with the
same rules in the prompt, and answered 20 of 44 database questions, against 6
with hand-written notes. For facts in documents, use operonx-kb.

```yaml
ontology: insurance
objects:
  Policy:
    key: policy_id
    properties: {policy_id: str, holder: str, premium: decimal, status: {enum: [active, lapsed]}}
    bind: {sql: "select * from policy"}
  Claim:
    key: claim_id
    properties: {claim_id: str, policy_id: str, amount: decimal, status: str}
    bind: {sql: "select * from claim"}
links:
  claim_on: {from: Claim, to: Policy, via: policy_id, inverse: claims}
actions:
  approve_claim:
    on: Claim
    rules: ["amount <= 50000", "claim_on.status == 'active'"]
    run: insurance_actions:approve
```

```python
import operonx_ontology as onto

o = onto.load("insurance.yaml", sources={"default": "insurance.db"})
```

A file that is not a valid ontology raises `OntologyError` listing every
problem with its line, and a suggestion where one is close:

```
1 problem in insurance.yaml:
  insurance.yaml: line 5, column 5 (objects.Policy.propertes): unknown field 'propertes'; did you mean 'properties'?
```

Then an agent, or your own code, works through it:

```python
o.query(
    {"object": "Claim", "select": ["claim_on.holder", "sum(amount)"], "where": ["status = 'open'"]}
)
o.check(action="approve_claim", key="C-7")  # every rule the call breaks, with what the claim holds
o.act("approve_claim", "C-7")  # checks, runs your function, re-reads
o.context(
    "which open claims are on lapsed policies?"
)  # a short system-prompt text, to a token budget
o.tools()  # describe, query, and one tool per action
```

Past a few dozen types, write a directory instead of one file: one folder per
zone (`retail/lending/`), loaded with `onto.load("bank/")`. An agent is given
one zone, `o.zone("retail.lending")`, and `check(zone=...)` checks one zone. The
generated 1,000-type bank loads in about 2 s.

The guide (`operonx guide` copies it into a project, every snippet tested) is
in `operonx_ontology/guide/`. The core needs only Pydantic and PyYAML; `pip install operonx-ontology[operonx]`
adds the ontology as operonx-agents tools. Design and status:
[docs/ONTOLOGY_PLAN.md](https://github.com/batman1m2001-cyber/Operon/blob/main/docs/ONTOLOGY_PLAN.md).
