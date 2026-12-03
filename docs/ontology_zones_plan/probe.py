"""How the current flat format holds 1,000 object types. No model call."""
import json, random, sys, time
import operonx_ontology as onto
from operonx_ontology.context import render

random.seed(7)
DIV = ["retail", "corporate", "treasury", "risk", "operations", "shared"]
WORDS = ["Loan", "Card", "Deposit", "Account", "Limit", "Fee", "Trade", "Order", "Position", "Rating",
         "Case", "Alert", "Branch", "Ticket", "Batch", "Payment", "Party", "Document", "Collateral", "Quote"]
TAIL = ["", "Application", "Schedule", "Event", "Status", "History", "Rule", "Report", "Document", "Limit", "Fee"]
n = int(sys.argv[1])
names = []
while len(names) < n:
    d = random.choice(DIV); w = random.choice(WORDS); t = random.choice(TAIL)
    nm = f"{d.title()}{w}{t}"
    if nm not in names: names.append(nm)
out = ["ontology: bank", "description: A generated bank.", "objects:"]
for nm in names:
    out += [f"  {nm}:", f"    description: The {nm} record of the bank.", "    key: id", "    properties:",
            "      id: int", "      name: str", "      amount: decimal", "      opened_at: date",
            "      status: {enum: [open, closed, held]}", f"    bind: {{table: t_{nm.lower()}}}"]
out.append("links:")
L = int(n * 1.5); seen = set()
for i in range(L):
    a, b = random.sample(names, 2)
    out += [f"  l{i}:", f"    from: {a}", f"    to: {b}", f"    bind: {{sql: 'select 1 as \"from\", 1 as \"to\"'}}", f"    inverse: r{i}"]
text = "\n".join(out)
t = time.perf_counter(); o = onto.load(text); load = time.perf_counter() - t
qs = ["How many open retail loans have a fee above 100?", "Which corporate trade orders were held last month?", "total amount of treasury positions by status"]
t = time.perf_counter()
for q in qs: c = render(o.spec, q, 1500)
ctx = (time.perf_counter() - t) / len(qs)
t = time.perf_counter(); tools = o.tools(); tl = time.perf_counter() - t
schema = sum(len(json.dumps(x.schema)) for x in tools)
d = next(x for x in tools if x.name == "describe")
t = time.perf_counter(); listing = d.fn(); dl = time.perf_counter() - t
t = time.perf_counter(); o.spec.resolve(names[0], "l0x") if False else None
try:
    t = time.perf_counter(); o.spec.resolve(names[0], "nosuchthing")
except KeyError: pass
res = time.perf_counter() - t
full = sum(1 for b in c.split("\n\n")[1:] if not b.startswith("Other"))
print(json.dumps({"types": n, "links": L, "yaml_lines": len(out), "load_s": round(load, 2), "context_ms": round(ctx * 1e3, 1),
  "context_full_blocks": full, "tools_ms": round(tl * 1e3, 1), "tool_schema_tokens": int(schema / 3.5),
  "describe_all_tokens": int(len(listing) / 3.5), "describe_all_ms": round(dl * 1e3, 1), "resolve_miss_ms": round(res * 1e3, 2)}))
