"""`beside:` on a resource (V2_SYSTEM_PLAN.md 15.3, W2): a relative file field is read from the
folder of another resource's file, and follows it when that resource is registered again."""

from __future__ import annotations

import textwrap

import pytest

from operonx import END, START, ExecOp, graph
from operonx.core.registry import ResourceHub
from operonx.providers.blob import BlobConfig
from operonx.providers.ops.blob import BlobOp
from operonx.providers.stores.config import StoreConfig

pytestmark = pytest.mark.unit


def _hub(tmp_path, body):
    (tmp_path / "resources.yaml").write_text(textwrap.dedent(body), encoding="utf-8")
    return ResourceHub.from_yaml(str(tmp_path / "resources.yaml"))


@pytest.fixture
def hub(tmp_path):
    h = _hub(
        tmp_path,
        """
        store:main: {api_type: sqlite, path: state/state.db}
        blob:proofs: {api_type: local, beside: store:main, root: proofs}
        blob:abs: {api_type: local, beside: store:main, root: %s}
        """
        % (tmp_path / "elsewhere").as_posix(),
    )
    before = ResourceHub._instance
    ResourceHub.set_instance(h)
    yield h
    ResourceHub._instance = before
    ResourceHub.revision += 1


def test_a_relative_root_is_read_from_the_folder_of_the_others_file(hub, tmp_path):
    root = hub._load_config("blob:proofs").root
    assert root == str(tmp_path / "state" / "proofs")


def test_an_absolute_root_is_kept(hub, tmp_path):
    assert hub._load_config("blob:abs").root == (tmp_path / "elsewhere").as_posix()


def test_the_other_resource_is_not_opened(hub):
    hub._load_config("blob:proofs")
    assert hub._cache["store:main"].instance is None


def test_registering_the_target_again_moves_the_blob_and_a_warmed_op_follows(hub, tmp_path):
    @graph
    def keep(data):
        put = BlobOp.of(resource="blob:proofs", verb="put", key="a.txt", data=data)
        START >> put >> END

    engine = ExecOp(keep, params={"data": None})
    import asyncio

    asyncio.run(engine.run(inputs={"data": b"one"}))
    assert (tmp_path / "state" / "proofs" / "a.txt").read_bytes() == b"one"
    moved = tmp_path / "s2"
    hub.register(
        StoreConfig(api_type="sqlite", path=str(moved / "state.db")), "store:main", persist=False
    )
    asyncio.run(engine.run(inputs={"data": b"two"}))
    assert (moved / "proofs" / "a.txt").read_bytes() == b"two"
    assert (tmp_path / "state" / "proofs" / "a.txt").read_bytes() == b"one"


def test_a_resource_registered_by_hand_is_never_dropped(hub, tmp_path):
    hub.register(
        BlobConfig(api_type="local", root=str(tmp_path / "mine")), "blob:proofs", persist=False
    )
    hub.register(
        StoreConfig(api_type="sqlite", path=str(tmp_path / "x" / "state.db")),
        "store:main",
        persist=False,
    )
    assert hub._load_config("blob:proofs").root == str(tmp_path / "mine")


def test_remove_of_the_target_drops_what_sits_beside_it(hub):
    hub._load_config("blob:proofs")
    hub._cache["store:main"] = hub._cache["store:main"]
    assert "blob:proofs" in hub._cache
    hub.remove("store:main")
    assert "blob:proofs" not in hub._cache


@pytest.mark.parametrize(
    "body, match",
    [
        ("blob:b: {api_type: local, beside: store:nope, root: r}", "not declared"),
        ("blob:b: {api_type: local, beside: blob:b, root: r}", "names itself"),
        (
            "store:a: {api_type: sqlite, path: a.db}\n"
            "blob:c: {api_type: local, beside: store:a, root: c}\n"
            "blob:b: {api_type: local, beside: blob:c, root: r}",
            "itself beside",
        ),
        (
            "store:p: {api_type: postgres, dsn: 'postgresql://x'}\n"
            "blob:b: {api_type: local, beside: store:p, root: r}",
            "no file field set",
        ),
        (
            "store:a: {api_type: sqlite, path: a.db}\nllm:m: {api_type: fake, beside: store:a}",
            "no file field",
        ),
    ],
)
def test_each_refusal_names_the_key_and_why(tmp_path, body, match):
    h = _hub(tmp_path, body + "\n")
    key = "llm:m" if "llm:m" in body else "blob:b"
    with pytest.raises(KeyError, match=match) as err:
        h._load_config(key)
    assert key in str(err.value) and "beside" in str(err.value)
