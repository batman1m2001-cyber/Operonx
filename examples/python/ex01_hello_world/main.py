"""01 Hello World — three tiny Operonx graphs, no API keys.

Run from this directory:

    uv sync
    uv run python main.py
"""

from __future__ import annotations

import asyncio

from operonx.core import END, START, Operon, graph, op


@op
def greet(who: str):
    return {"greeting": f"Xin chào, {who}!"}


@op
def greet_en(who: str):
    return {"greeting": f"Hello, {who}!"}


@op
def upper(text: str):
    return {"result": text.upper()}


@op
def step_a():
    return {"a_result": "Kết quả A"}


@op
def step_b():
    return {"b_result": "Kết quả B"}


@op
def merge(a: str, b: str):
    return {"combined": f"{a} + {b}"}


@graph
def hello_world(who):
    """Single op."""
    g = greet(who=who)
    START >> g >> END


@graph
def two_steps(who):
    """Two ops in series — greet_en → upper."""
    g = greet_en(who=who)
    u = upper(text=g["greeting"])
    START >> g >> u >> END


@graph
def fan_out_in():
    """Fan-out then fan-in — step_a + step_b → merge."""
    a = step_a()
    b = step_b()
    m = merge(a=a["a_result"], b=b["b_result"])
    START >> a >> m >> END
    START >> b >> m


async def main() -> None:
    runs = [
        ("hello", hello_world(who="Operon")),
        ("chain", two_steps(who="Operon User")),
        ("parallel", fan_out_in()),
    ]
    for label, g in runs:
        result = await Operon(g).run(inputs={})
        print(f"[{label}] {result}")


if __name__ == "__main__":
    asyncio.run(main())

# ── the served main flow ───────────────────────────────────────────────
# Every operonx project is ONE main graph, served: `ingress` is the door
# where the client's payload enters, `egress` the door where the answer
# leaves, and the teaching flows above are composed in between as nested
# graphs — open them on the studio canvas to see inside. `operonx serve`
# boots APP, at the end of this file (operonx.toml points at it).
from operonx.app.serve import egress, ingress


@op
def unpack(item=None) -> dict:
    """Payload → the fields the flows below consume."""
    item = item if isinstance(item, dict) else {}
    return {"who": item.get("who", "Operon")}


@op
def bye(who: str):
    return {"farewell": f"Tạm biệt, {who}!"}


@graph
def farewell(who):
    """A second branch — runs side by side with `hello`."""
    b = bye(who=who)
    START >> b >> END


@op
def compose(greeting: str, farewell: str, shouted: str, combined: str) -> dict:
    """The last word: fold the flows' results into one reply."""
    return {
        "reply": {
            "greeting": greeting,
            "farewell": farewell,
            "shouted": shouted,
            "combined": combined,
            "summary": f"{greeting} {shouted} ({combined}) {farewell}",
        }
    }


@graph
def main_flow():
    request = ingress()
    fields = unpack(item=request["item"])
    hello = hello_world(who=fields["who"])
    goodbye = farewell(who=fields["who"])
    chain = two_steps(who=fields["who"])
    both = fan_out_in()
    final = compose(
        greeting=hello["greeting"],
        farewell=goodbye["farewell"],
        shouted=chain["result"],
        combined=both["combined"],
    )
    out = egress(item=final["reply"])
    # `hello` and `goodbye` both fan out from `fields` and fan back in at `final`.
    START >> request >> fields >> hello >> chain >> both >> final >> out >> END
    fields >> goodbye >> final


# ── the application ───────────────────────────────────────────────────
# What puts work into this project: `operonx serve` boots it, and
# operonx.toml points at it with `[project] app = "main:APP"`.
from operonx.app import Application, Service, http  # noqa: E402

APP = Application(
    "ex01-hello-world",
    services=[
        Service(
            "run",
            http("POST", "/run"),
            graph=main_flow,
            description="The one main flow: payload in at ingress, answer out at egress.",
        ),
    ],
)
