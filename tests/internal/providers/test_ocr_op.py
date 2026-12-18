"""The ``ocr`` block (``docs/V2_BLOCK_CONTRACTS.md``, ``ocr``): ``OcrOp``, its ports, each
``failed`` type it gives and its default policies, on the ``fake`` backend.

The ``http`` backend of the contract is named and not built: the contract does not say which
API it speaks. None of the three projects reads text from an image with OCR (mr-finance hands
its photos to a vision ``llm``), so the use is a plain one: the screenshot of a bank transfer
read, and its amount and reference picked out by a ``transform``.
"""

from __future__ import annotations

import re
import textwrap

import pytest

from operonx import END, PARENT, START, ExecOp, graph, op, transform
from operonx.cli.blocks import blocks, ports_of
from operonx.core.ops import GraphOp
from operonx.core.registry import ResourceHub
from operonx.providers.ocr import FakeOcr, OcrConfig, OcrType, create_ocr
from operonx.providers.ops.ocr import OcrOp

pytestmark = pytest.mark.unit

SCREENSHOT = b"\x89PNG\r\n\x1a\n...a transfer screenshot..."


@pytest.fixture
def hub(tmp_path):
    yaml = textwrap.dedent("""
        ocr:t5c_receipts:
          api_type: fake
          language: vi
          script:
            - text: "Chuyen tien thanh cong\\nSo tien 1.250.000 VND\\nNoi dung HD-2291"
              blocks:
                - {text: "Chuyen tien thanh cong", box: [12, 40, 300, 62]}
                - {text: "So tien 1.250.000 VND", box: [12, 90, 260, 112]}
                - {text: "Noi dung HD-2291", box: [12, 130, 220, 152]}
        ocr:t5c_slow:
          api_type: fake
          script: [{error: timeout}]
        ocr:t5c_down:
          api_type: fake
          script: [{error: transport}]
    """)
    (tmp_path / "resources.yaml").write_text(yaml, encoding="utf-8")
    before = ResourceHub._instance
    ResourceHub.set_instance(ResourceHub.from_yaml(str(tmp_path / "resources.yaml")))
    try:
        yield
    finally:
        ResourceHub._instance = before
        ResourceHub.revision += 1


async def _run(g, errors="raise", **inputs):
    return await ExecOp(g, params={k: None for k in inputs}, errors=errors).invoke(inputs)


# ─── the contract ───────────────────────────────────────────────────────


def test_its_ports_and_policies():
    with GraphOp(name="g"):
        read = OcrOp.of(resource="t5c_receipts", image=b"x")
        kept = OcrOp.of(resource="ocr:t5c_receipts", image=b"x", cache=True)
    assert (read.kind, read.type, read.verb, read.resource) == (
        "ocr", "ocr", "read", "t5c_receipts",
    )  # fmt: skip
    assert (list(read.inputs), list(read.outputs)) == (["image", "language"], ["text", "blocks"])
    assert read.inputs["image"].required and not read.inputs["language"].required
    assert all(p.description for p in [*read.inputs.values(), *read.outputs.values()])
    assert read.bound == "io"
    assert read._policy is None and not read._retry_off  # no retry of its own
    assert kept.cache is True  # a read may be memoised


def test_the_config_and_the_backend_not_built_yet():
    assert OcrConfig().api_type is OcrType.HTTP
    assert isinstance(create_ocr(OcrConfig(api_type="fake")), FakeOcr)
    with pytest.raises(NotImplementedError, match="http"):
        create_ocr(OcrConfig())


def test_the_ocr_kind_is_built_and_lists_its_ports():
    (kind,) = [k for k in blocks()["kinds"] if k["name"] == "ocr"]
    assert kind["status"] == "built"
    assert (kind["resource_category"], kind["verbs"]) == ("ocr", ["read"])
    (cls,) = kind["classes"]
    assert cls["name"] == "operonx.providers.ops.ocr.OcrOp"
    assert cls["ports"] == ports_of(OcrOp)
    assert [p["name"] for p in cls["ports"]["out"]] == ["text", "blocks"]


CASES = [("t5c_slow", b"x", "timeout"), ("t5c_down", b"x", "transport"),
         ("t5c_receipts", b"", "invalid")]  # fmt: skip


@pytest.mark.parametrize("resource,image,expected", CASES, ids=[c[2] for c in CASES])
async def test_each_failure_type_on_the_error_edge(hub, resource, image, expected):
    seen = []

    @op
    def handler(failed: dict = None):
        seen.append(failed)
        return {"ok": True}

    @graph
    def g(image: bytes):
        read = OcrOp.of(resource=resource, image=image)
        read.on_error(handler())
        START >> read >> END

    await _run(g, image=image)
    assert [(f["type"], f["kind"], f["block"]) for f in seen] == [(expected, "ocr", "read")]


# ─── the use: a transfer screenshot read, its amount picked out ─────────


@transform
def transfer_of(text: str) -> dict:
    """The amount (in VND) and the reference of a bank transfer's screenshot."""
    amount = re.search(r"So tien ([\d.]+) VND", text)
    ref = re.search(r"Noi dung (\S+)", text)
    return {
        "amount": int(amount.group(1).replace(".", "")) if amount else None,
        "reference": ref.group(1) if ref else None,
    }


@graph
def read_transfer(screenshot: bytes):
    read = OcrOp.of(resource="ocr:t5c_receipts", image=screenshot)
    found = transfer_of(text=read["text"])
    found["amount"] >> PARENT["amount"]
    found["reference"] >> PARENT["reference"]
    read["blocks"] >> PARENT["blocks"]
    START >> read >> found >> END


async def test_a_transfer_screenshot_is_read_and_its_amount_picked_out(hub):
    out = await _run(read_transfer, screenshot=SCREENSHOT)
    assert (out["amount"], out["reference"]) == (1_250_000, "HD-2291")
    assert [b["box"] for b in out["blocks"]][1] == [12, 90, 260, 112]
    (call,) = ResourceHub.instance().get("ocr:t5c_receipts").calls
    assert (call["image"], call["language"]) == (SCREENSHOT, "vi")  # the resource's language
