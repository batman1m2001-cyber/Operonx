# Build an ontology from documents

For a coding assistant asked to write (or extend) an ontology file from
what a business already has: its documents (a policy, a data dictionary, a
process description) and usually a database. The documents give the names,
the meanings and the rules; the data gives the columns and proves the file.
The ontology never reads the documents itself: you do, once, and what you
learn becomes the file.

## The steps

1. **Read every document, whole.** Collect the business terms (each will be
   an object type or a property), the sentences that connect two of them
   ("an order belongs to a customer": a link) and the rules ("only a
   pending order can be cancelled": an action's rule). Keep where each one
   is written.
2. **`draft` when there is a database.** It writes one object type per
   table and marks every guess with a comment. The draft is the list of
   columns, not the file. Extend an existing file; never start over.
3. **Model what the documents talk about, not the tables.** This step
   decides how well an agent answers.
   - An object type is a thing the documents name. A table they never
     name (a role table, an amounts table, a lookup) is plumbing: fold it
     into the object it serves with an `sql` binding and give it no type
     of its own. A table nobody mentions stays out.
   - A measure the documents define (a total, a ratio, days between two
     dates) is a property computed in that `sql`, with the definition as
     its `description`. An agent cannot use a definition left in prose.
   - Name a link by what it is to the type it starts from (`holder`,
     `policy`), never the draft's `orders_customers`.
   - Keep it small. An agent reads the file inside a token budget: a
     file of every table is long, and its small model picks the wrong
     type.
4. **Write objects, then links, then rules**, in that order, so each step
   has names to refer to.
   - Name things as the documents do (`Customer`, not `Customers` or
     `tbl_cust`); keep the column in the binding.
   - Give every object type and action a `description` in the documents'
     words: `context()` hands it to the agent.
   - Close a set of values as `enum` only when a document or the data
     says it is closed.
   - A rule comes from a document, with its `message`. Never invent one.
5. **Run `check` after every edit and fix what it lists.** First the file
   (`load` raises every problem with its line), then the file against the
   data (`check()`).
6. **End with what you could not decide**: each guess still in the file,
   each term the documents use that the data does not hold, each rule that
   is unclear. A short list the owner can answer line by line.

## A large business: one zone at a time

When the documents name more than a few dozen things, write a directory of
zones (chapter 01) and build it one zone at a time.

1. **Lay out the zones before any type.** Use the business's own division:
   its departments, or its product lines (`retail/lending`). Put a type
   every zone uses (`Customer`, `Branch`) in a `shared` zone, once. Give
   each zone a `zone.yaml` with its `description` and its `owner`, the team
   whose documents it comes from.
2. **Do steps 1 to 6 for one zone**, from that zone's documents only. A
   link to a type of another zone is written here, in its `from` type's
   zone. If the type it points at is not written yet, note it in step 6
   rather than inventing the type.
3. **Check that zone alone** after every edit, then the whole directory
   once the zone is done:

   ```bash norun
   python -m operonx_ontology check bank/ bank.db --zone retail.lending
   python -m operonx_ontology check bank/ bank.db
   ```
4. **Hand the owner one zone's open questions at a time**, addressed to
   that zone's `owner`.

A second `Customer` in another zone is a load error naming both files.
Do not rename one to get past it: the two documents disagree about one
thing, so ask the owners which one the business means.

## The same steps on a small shop

The database, and two lines of the shop's policy: *"A customer may cancel an
order only while it is pending."* and *"A customer's spend is the total of
their orders."*

```python
import sqlite3

with sqlite3.connect("shop.db") as c:
    c.execute("create table customers (id integer primary key, name text, tier text)")
    c.execute("create table orders (id integer primary key, customers_id int, status text, total real)")
    c.executemany("insert into customers values (?,?,?)", [(1, "Ann", "gold"), (2, "Bo", "basic")])
    c.executemany(
        "insert into orders values (?,?,?,?)",
        [(7, 1, "pending", 40.0), (8, 1, "delivered", 100.0), (9, 2, "shipped", 25.0)],
    )
```

Step 2, the draft. Read its comments: each `guessed` is a question for the
documents or the owner, and so is each column under "Not linked" at the top
(a `*_id` that names no table: which one does it point at?).

```python
import operonx_ontology as onto

text = onto.draft("shop.db", name="shop")
assert "orders_customers:  # guessed from the column's name" in text
print(text)
```

Steps 3 and 4, the file after the documents: the documents' names and
descriptions, the measure the policy defines (`spent`, computed in the
binding), the link it confirms, and its one rule as an action.

```yaml file=shop.yaml
ontology: shop
objects:
  Customer:
    key: id
    description: A person who buys from the shop.
    properties:
      id: int
      name: str
      tier: {enum: [basic, gold]}
      spent: {type: float, description: The total of the customer's orders (policy §3).}
    bind:
      sql: >-
        select c.id, c.name, c.tier,
               (select sum(o.total) from orders o where o.customers_id = c.id) as spent
        from customers c
  Order:
    key: id
    description: One purchase by one customer.
    properties:
      id: int
      customers_id: int
      status: {enum: [pending, shipped, delivered, cancelled]}  # policy §2 lists the four
      total: decimal
    bind: {table: orders}
links:
  customer: {from: Order, to: Customer, via: customers_id, inverse: orders}
actions:
  cancel_order:
    on: Order
    description: Cancel an order that has not shipped (policy §2).
    params: {reason: str}
    rules:
      - {rule: "status == 'pending'", message: only a pending order can be cancelled}
    run: shop_actions:cancel
```

```python file=shop_actions.py
def cancel(onto, key, reason):
    return f"order {key} cancelled: {reason}"
```

Step 5, the check: the file loads, the data holds to it, the measure
answers, and the rule refuses what the policy forbids.

```python
import operonx_ontology as onto

o = onto.load("shop.yaml", sources={"default": "shop.db"})
assert o.check() == []
assert o.query({"object": "Customer", "select": ["name", "spent"]}).rows == [("Ann", 140.0), ("Bo", 25.0)]
(p,) = o.check(action="cancel_order", key=9, params={"reason": "late"})
assert p.message == "only a pending order can be cancelled (status is 'shipped')"
o.sources.close()
```

```bash norun
python -m operonx_ontology check shop.yaml shop.db     # exit 1 when it finds a problem
```

Step 6, what this file leaves open, as you would write it to the owner:

- `Customer.tier`: the data holds `basic` and `gold`; no document says the
  set is closed.
- `cancelled` is in the policy but no order holds it yet.
- The policy does not say who may cancel: `cancel_order` has no `approval`.

## In a studio

In operonx studio the assistant does these steps from the Ontology tab's
"Build from documents". It checks with its `ontology_check` tool (the
served file, as the tab reads it) and shows the result with
`open_ontology`; the map redraws as the file changes.
