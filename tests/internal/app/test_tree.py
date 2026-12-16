"""`@operon`: the tree is built when the project is loaded, and refuses with
the file and line (``V2_SYSTEM_PLAN.md`` §2.2)."""

from __future__ import annotations

import re
import sys
import textwrap
import uuid

import pytest

from operonx.app import Application, JobOp, ManifestError, ServiceOp, http, operon
from operonx.core import GraphOp

pytestmark = pytest.mark.unit

FLOWS = """
from operonx.app import Eval, JobOp, ServiceOp, asgi, http, operon, schedule
from operonx.core import END, START, ExecOp, GraphOp, graph, op


@op(bound="sync")
def double(x: int = 0) -> dict:
    return {"y": x * 2}


@graph
def flow(x: int = 0):
    d = double(x=x)
    START >> d >> END


@graph
def scaled(x: int = 0, k: int = 1):
    d = double(x=x)
    START >> d >> END


async def admin(scope, receive, send):
    pass
"""


@pytest.fixture
def load(tmp_path, monkeypatch):
    """Write ``body`` under the flows as a module, point operonx.toml at its
    ``root``, and load the project the way the CLI does."""
    made = []

    def _load(body: str, root: str = "root"):
        name = f"tree_{uuid.uuid4().hex[:8]}"
        made.append(name)
        path = tmp_path / f"{name}.py"
        path.write_text(textwrap.dedent(FLOWS) + textwrap.dedent(body), encoding="utf-8")
        (tmp_path / "operonx.toml").write_text(
            f'[project]\nname = "demo"\napp = "{name}:{root}"\n', encoding="utf-8"
        )
        return Application.find(tmp_path), path

    monkeypatch.chdir(tmp_path)
    yield _load
    for name in made:
        sys.modules.pop(name, None)


# ── built when loaded ─────────────────────────────────────────────────────


def test_decorating_records_and_the_load_builds_it_once(load):
    app, path = load(
        """
        BUILT = []

        @operon
        def root():
            BUILT.append(1)
            JobOp("a", graph=flow, items=[{"x": 1}])
        """
    )
    module = sys.modules[path.stem]
    assert module.BUILT == [1]
    assert [j.name for j in app.jobs] == ["a"]
    again = Application.find(path.parent)
    assert module.BUILT == [1] and again is app
    assert isinstance(app.job("a"), JobOp)


def test_calling_an_operon_outside_a_build_says_how_it_is_built():
    @operon
    def proj():
        pass

    with pytest.raises(TypeError, match=r"\[project\] app"):
        proj()


def test_entries_register_where_they_are_made_and_the_call_gives_the_entry(load):
    app, _ = load(
        """
        SERIES = ["gold", "oil"]

        @operon("prices", description="one job per series")
        def root():
            pre = JobOp("preflight", graph=flow, items=[{"x": 1}])
            for s in SERIES:                       # built in a loop
                JobOp(f"price_{s}", graph=scaled, inputs={"k": 3}, items=[{"x": 2}])
            if False:                              # under a plain if
                JobOp("never", graph=flow)
            JobOp("main", steps=[pre, "price_gold"])
            JobOp("other", steps=[pre, "prices/price_oil"])
            ServiceOp("api", http("POST", "/run", port=8301), graph=flow)
        """
    )
    assert app.name == "prices"
    assert app.manifest.project["description"] == "one job per series"
    assert [j.name for j in app.jobs] == [
        "preflight",
        "price_gold",
        "price_oil",
        "main",
        "other",
    ]
    main, other = app.job("main"), app.job("other")
    assert [s.name for s in main.steps] == ["preflight", "price_gold"]
    assert main.steps[0] is other.steps[0] is app.job("preflight")
    assert [s.name for s in app.services] == ["api"]


def test_a_zone_is_an_operon_called_inside_and_an_address_names_its_entries(load):
    app, _ = load(
        """
        @operon
        def evals():
            JobOp("qc_eval", graph=flow, items=[{"x": 1}])

        @operon(description="the reports")
        def reports():
            JobOp("weekly", steps=["evals/qc_eval"])

        @operon("proj")
        def root():
            evals()
            reports()
            JobOp("main", steps=["reports/weekly", "qc_eval"])
        """
    )
    tree = app.tree
    assert [z.path for z in tree.root.zones] == ["proj/evals", "proj/reports"]
    assert [e.path for e in tree.entries] == [
        "proj/evals/qc_eval",
        "proj/reports/weekly",
        "proj/main",
    ]
    assert app.job("evals/qc_eval") is app.job("qc_eval") is app.job("proj/evals/qc_eval")
    assert [s.name for s in app.job("main").steps] == ["weekly", "qc_eval"]
    with pytest.raises(ManifestError, match="names no entry"):
        app.job("reports/qc_eval")


def test_an_entry_made_outside_any_operon_runs_directly():
    job = JobOp("alone", graph="flows:flow")  # nothing is built: no project
    assert job.name == "alone"
    with pytest.raises(ValueError, match="looked up when the @operon is built"):
        JobOp("steps", steps=["zone/alone"])


def test_uses_is_kept_and_an_address_in_it_is_looked_up(load):
    app, _ = load(
        """
        def change(ledger, row):
            pass

        @operon
        def books():
            JobOp("close_books", graph=flow, items=[{"x": 1}])

        @operon
        def root():
            books()
            ServiceOp("web", asgi("/", port=8302), app=admin, uses=[change, "books/close_books"])
        """
    )
    uses = app.service("web").options["uses"]
    assert uses[0].__name__ == "change" and uses[1] is app.job("close_books")
    with pytest.raises(ManifestError, match="uses= is a list"):
        ServiceOp("web", http("POST", "/x"), graph=lambda: None, uses="books")


def test_the_project_says_what_its_middleware_uses(load):
    """``@operon(uses=[...])``: what the middleware and the hooks reach outside any graph, an
    address looked up as a service's (V2_SYSTEM_PLAN.md §13.2 G)."""
    app, _ = load(
        """
        def ready():
            pass

        @operon
        def books():
            JobOp("close_books", graph=flow, items=[{"x": 1}])

        @operon(uses=[ready, "books/close_books"])
        def root():
            books()
        """
    )
    assert app.tree.uses[0].__name__ == "ready" and app.tree.uses[1] is app.job("close_books")
    with pytest.raises(ManifestError, match="uses= is a list"):
        operon(uses="books")


def test_a_service_op_has_no_session_hooks():
    with pytest.raises(ManifestError, match="session= is gone"):
        ServiceOp("s", http("POST", "/s"), graph=lambda: None, session="per_request")
    with pytest.raises(ManifestError, match="on_close= is gone"):
        ServiceOp("s", http("POST", "/s"), graph=lambda: None, on_close=print)


def test_the_project_options_are_one_list_and_the_tree_is_on_the_application(load):
    from operonx.app.declare import _OPTIONS

    with pytest.raises(TypeError, match="not an option of the project"):
        operon(on_start=[print])
    with pytest.raises(TypeError, match="comes from operonx.toml"):
        Application("x")
    app, _ = load(
        """
        @operon("proj", description="One project.")
        def root():
            JobOp("a", graph=flow, items=[{"x": 1}])
        """,
        root="root",
    )
    assert type(app) is Application and app.tree.root.path == "proj"
    assert app.manifest.project["description"] == "One project."
    assert set(_OPTIONS) == {
        "on_startup", "middleware", "root", "src", "resources", "description", "trace", "uses",
    }  # fmt: skip


def test_a_clock_is_a_job_not_a_service():
    from operonx.app import schedule

    with pytest.raises(ManifestError, match="a clock is on a JobOp"):
        ServiceOp("sweep", schedule(every="1h"), graph=lambda: None)


def test_a_zone_takes_only_its_name_and_description(load):
    with pytest.raises(ManifestError, match="sets on_startup"):
        load(
            """
            def warm():
                pass

            @operon(on_startup=[warm])
            def zone():
                JobOp("a", graph=flow)

            @operon
            def root():
                zone()
            """
        )


def test_an_exec_op_given_to_a_job_is_not_a_loose_graph(load):
    app, _ = load(
        """
        @operon
        def root():
            JobOp("k3", graph=ExecOp(scaled, params={"x": None, "k": 3}), items=[{"x": 2}])
        """
    )
    run = app.run_sync("k3")
    assert run.status == "ok"
    assert [r["y"] for r in run.results.values()] == [4]


# ── refused, with the file and line ───────────────────────────────────────


def _where(message: str):
    found = re.search(r"(\S+\.py):(\d+): ", message)
    assert found, message
    return found.group(1), int(found.group(2))


def _assert_refused(load, body: str, marker: str, match: str) -> str:
    with pytest.raises(ManifestError) as info:
        load(body)
    message = str(info.value)
    assert re.search(match, message), message
    file, line = _where(message)
    text = open(file, encoding="utf-8").read().splitlines()[line - 1]
    assert marker in text, (marker, text, message)
    return message


def test_refused_rshift_between_entries(load):
    _assert_refused(
        load,
        """
        @operon
        def root():
            a = JobOp("a", graph=flow)
            b = JobOp("b", graph=flow)
            a >> b  # the wire
        """,
        "# the wire",
        r"`>>` is for a @graph",
    )


def test_refused_start_and_end_in_an_operon(load):
    _assert_refused(
        load,
        """
        @operon
        def root():
            a = JobOp("a", graph=flow)
            START >> a  # the start
        """,
        "# the start",
        r"outside any graph",
    )
    _assert_refused(
        load,
        """
        @operon
        def root():
            a = JobOp("a", graph=flow)
            a >> END  # the end
        """,
        "# the end",
        r"`>>` is for a @graph",
    )


def test_refused_start_and_end_named_as_written():
    """The message names START and END as the code writes them, not by
    their op names (``__START__``)."""
    from operonx.core.ops.base import _no_graph_for

    for edge, shown in (("__START__ >> a", "`START >> a`"), ("a >> __END__", "`a >> END`")):
        with pytest.raises(TypeError) as info:
            _no_graph_for(edge)
        assert shown in str(info.value)
        assert "__START__" not in str(info.value) and "__END__" not in str(info.value)


def test_refused_a_block_called_directly(load):
    _assert_refused(
        load,
        """
        @operon
        def root():
            JobOp("a", graph=flow)
            double(x=1)  # a block
        """,
        "# a block",
        r"a block \('double'\) is called directly in an @operon; give it to an entry",
    )


def test_refused_a_graph_called_directly(load):
    _assert_refused(
        load,
        """
        @operon
        def root():
            flow()  # a graph
            JobOp("a", graph=flow)
        """,
        "# a graph",
        r"a @graph \('flow'\) is called directly",
    )


def test_a_built_graph_given_to_an_entry_is_not_refused(load):
    app, _ = load(
        """
        @operon
        def root():
            JobOp("a", graph=flow(x=None), items=[{"x": 5}])
        """
    )
    assert app.run_sync("a").status == "ok"


def test_refused_an_entry_made_inside_a_graph(load):
    _assert_refused(
        load,
        """
        @graph
        def makes_a_job(x: int = 0):
            JobOp("inner", graph=flow)  # in a graph
            d = double(x=x)
            START >> d >> END

        @operon
        def root():
            JobOp("a", graph=ExecOp(makes_a_job, params={"x": None}))
        """,
        "# in a graph",
        r"made inside the graph",
    )
    with GraphOp(name="g"):
        with pytest.raises(ManifestError, match="inside the graph 'g'"):
            JobOp("x", graph="flows:flow")
        with pytest.raises(ManifestError, match="inside the graph 'g'"):
            ServiceOp("y", http("POST", "/y"), graph=lambda: None)


def test_refused_two_entries_with_one_name_in_any_zone(load):
    message = _assert_refused(
        load,
        """
        @operon
        def zone():
            JobOp("score", graph=flow)  # the second

        @operon
        def root():
            ServiceOp("score", http("POST", "/s", port=8303), graph=flow)  # the first
            zone()
        """,
        "# the second",
        r"two entries are named 'score'",
    )
    other = re.search(r"the other: (\S+\.py):(\d+)", message)
    text = open(other.group(1), encoding="utf-8").read().splitlines()[int(other.group(2)) - 1]
    assert "# the first" in text


def test_refused_an_entry_with_no_graph_steps_or_app(load):
    _assert_refused(
        load,
        """
        @operon
        def root():
            JobOp("empty")  # no graph
        """,
        "# no graph",
        r"needs a graph \(or steps",
    )
    _assert_refused(
        load,
        """
        @operon
        def root():
            ServiceOp("svc", http("POST", "/s", port=8304))  # no graph
        """,
        "# no graph",
        r"needs graph=",
    )


def test_refused_an_address_that_names_no_entry(load):
    _assert_refused(
        load,
        """
        @operon
        def root():
            JobOp("a", graph=flow)
            JobOp("main", steps=["evals/a"])  # wrong address
        """,
        "# wrong address",
        r"the step 'evals/a' names no entry of the project \(have: root/a, root/main\)",
    )


def test_outside_an_operon_rshift_between_entries_says_what_it_is():
    a = JobOp("a", graph="flows:flow")
    with pytest.raises(TypeError, match=r"`>>` is for a @graph"):
        a >> JobOp("b", graph="flows:flow")  # noqa: B015
    with pytest.raises(TypeError, match=r"`>>` is for a @graph"):
        ServiceOp("s", http("POST", "/s"), graph=lambda: None) >> a  # noqa: B015
