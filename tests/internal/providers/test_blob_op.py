"""The ``blob`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``blob``): ``BlobOp`` on the local backend
in a temporary folder, its ports by verb, each ``failed`` type it gives and its policies."""

from __future__ import annotations

import textwrap

import pytest

from operonx import END, PARENT, START, ExecOp, Retry, graph, op
from operonx.cli.blocks import blocks
from operonx.core.registry import ResourceHub
from operonx.providers.blob import BlobConfig, BlobType, create_blob
from operonx.providers.ops.blob import BlobOp

pytestmark = pytest.mark.unit

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 24


@pytest.fixture
def hub(tmp_path):
    yaml = textwrap.dedent(f"""
        blob:t5b:
          api_type: local
          root: {(tmp_path / "blobs").as_posix()}
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield tmp_path / "blobs"
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract: ports by verb, kind, policies ────────────────────────


def test_its_ports_by_verb():
    ports = {
        v: (list(n.inputs), list(n.outputs), n.kind, n.type, n.verb)
        for v, n in ((v, BlobOp(resource="blob:t5b", verb=v)) for v in ("put", "get", "list", "drop"))
    }  # fmt: skip
    assert ports == {
        "put": (["key", "data", "path", "content_type"], ["ref"], "blob", "blob", "put"),
        "get": (["key"], ["data"], "blob", "blob", "get"),
        "list": (["prefix"], ["refs"], "blob", "blob", "list"),
        "drop": (["key"], ["done"], "blob", "blob", "drop"),
    }
    put = BlobOp(resource="blob:t5b", verb="put")
    assert put.inputs["key"].required and not put.inputs["data"].required
    assert all(p.description for p in [*put.inputs.values(), *put.outputs.values()])
    with pytest.raises(ValueError, match="verb"):
        BlobOp(resource="blob:t5b", verb="copy")


def test_no_default_retry_and_a_write_is_never_memoised():
    assert BlobOp(resource="r")._policy is None
    assert (
        BlobOp(resource="r", verb="put", retry=Retry(max_attempts=2))._policy.retry.max_attempts
        == 2
    )
    assert BlobOp(resource="r", verb="list", cache=True).cache is True
    for verb in ("put", "drop"):
        with pytest.raises(ValueError, match="never memoised"):
            BlobOp(resource="r", verb=verb, cache=True)


# ─── the local backend, in a temporary folder ───────────────────────────


async def test_put_get_list_drop_in_a_graph(hub, tmp_path):
    source = tmp_path / "scan.pdf"
    source.write_bytes(b"%PDF-1.4 a statement")

    @graph
    def g(raw: bytes, scan: str):
        photo = BlobOp.of(resource="blob:t5b", verb="put", key="2026/11/photo", data=raw)
        doc = BlobOp.of(resource="blob:t5b", verb="put", key="2026/11/scan.pdf", path=scan)
        note = BlobOp.of(resource="blob:t5b", verb="put", key="2026/12/note", data=b"hi",
                         content_type="text/plain")  # fmt: skip
        back = BlobOp.of(resource="blob:t5b", verb="get", key="2026/11/photo")
        nov = BlobOp.of(resource="blob:t5b", verb="list", prefix="2026/11/")
        gone = BlobOp.of(resource="blob:t5b", verb="drop", key="2026/12/note")
        again = BlobOp.of(resource="blob:t5b", verb="drop", key="2026/12/note")
        photo["ref"] >> PARENT["photo"]
        note["ref"] >> PARENT["note"]
        back["data"] >> PARENT["back"]
        nov["refs"] >> PARENT["nov"]
        gone["done"] >> PARENT["gone"]
        again["done"] >> PARENT["again"]
        START >> photo >> doc >> note >> back >> nov >> gone >> again >> END

    out = await _run(g, raw=PNG, scan=str(source))
    assert out["photo"] == {"key": "2026/11/photo", "size": len(PNG), "type": "image/png"}
    assert out["note"] == {"key": "2026/12/note", "size": 2, "type": "text/plain"}
    assert out["back"] == PNG
    assert out["nov"] == [
        {"key": "2026/11/photo", "size": len(PNG), "type": "image/png"},
        {"key": "2026/11/scan.pdf", "size": 20, "type": "application/pdf"},
    ]
    assert (out["gone"], out["again"]) == (True, False)
    assert (hub / "2026" / "11" / "scan.pdf").read_bytes() == b"%PDF-1.4 a statement"
    assert sorted(p.name for p in hub.rglob("*") if p.is_file()) == ["photo", "scan.pdf"]


def test_the_config_and_s3_not_built_yet(tmp_path):
    assert BlobConfig().api_type is BlobType.LOCAL
    with pytest.raises(ValueError, match="root"):
        create_blob(BlobConfig())
    with pytest.raises(NotImplementedError):
        create_blob(BlobConfig(api_type="s3"))


# ─── failing ────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "verb,key,expected",
    [
        ("get", "not/there", "not_found"),
        ("get", "../outside", "denied"),
        ("put", "/etc/x", "denied"),
        ("get", "a/../../b", "denied"),
    ],
)
async def test_each_failure_type_on_the_error_edge(hub, verb, key, expected):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g():
        if verb == "put":
            b = BlobOp.of(resource="blob:t5b", verb=verb, key=key, data=b"x")
        else:
            b = BlobOp.of(resource="blob:t5b", verb=verb, key=key)
        b.on_error(handler())
        START >> b >> END

    await _run(g)
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "blob", "b")]


@pytest.mark.parametrize(
    "error,expected",
    [(OSError("the share is gone"), "transport"), (TimeoutError("slow"), "timeout")],
)
async def test_a_backend_that_does_not_answer(hub, monkeypatch, error, expected):
    from operonx.providers.blob.local import LocalBlob

    def broken(self, key):
        raise error

    monkeypatch.setattr(LocalBlob, "_get", broken)
    out = await _run(_get_one, errors="record")
    assert [e["failed"] for e in out["$errors"].values()] == [expected]


@graph
def _get_one():
    b = BlobOp.of(resource="blob:t5b", verb="get", key="k")
    START >> b >> END


async def test_a_file_error_in_a_transform_stays_internal(hub):
    @op
    def opens():
        open("t5b-no-such-file")  # noqa: SIM115

    @graph
    def g():
        o = opens()
        START >> o >> END

    out = await _run(g, errors="record")
    assert [e["failed"] for e in out["$errors"].values()] == ["internal"]


# ─── operonx blocks --json, and the IR ─────────────────────────────────


def test_the_blob_kind_is_built_and_lists_its_class():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "blob"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("blob", ["put", "get", "list", "drop"])
    assert [c["name"] for c in kind["classes"]] == ["operonx.providers.ops.blob.BlobOp"]
    ports = kind["classes"][0]["ports"]  # by verb
    assert list(ports) == kind["verbs"]
    assert [p["name"] for p in ports["get"]["in"]] == ["key"]
    assert [p["name"] for p in ports["get"]["out"]] == ["data"]


IR_FLOW = """
from operonx import END, START, graph
from operonx.providers.ops.blob import BlobOp

@graph
def keep_photo(raw):
    kept = BlobOp.of(resource="blob:t5b", verb="put", key="photo", data=raw)
    START >> kept >> END
"""


def test_the_ir_node_has_its_resource_and_verb(tmp_path):
    from operonx.ir.extract import extract_project
    from operonx.ir.manifest import Manifest

    (tmp_path / "t5b_ir_blob_flow.py").write_text(IR_FLOW, encoding="utf-8")
    (tmp_path / "operonx.toml").write_text(
        '[project]\nname="d"\n[[graph]]\nname="keep_photo"\nentry="t5b_ir_blob_flow:keep_photo"\n',
        encoding="utf-8",
    )
    ir = extract_project(Manifest.load(tmp_path))
    (node,) = [n for g in ir["graphs"] for n in g["nodes"] if n["name"] == "kept"]
    assert (node["block_kind"], node["op_type"], node["resource"], node["verb"]) == (
        "blob", "blob", "blob:t5b", "put",
    )  # fmt: skip
