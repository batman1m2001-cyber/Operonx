"""The backends of an ``ocr:<name>`` resource: an image or a page to text.

Its block is :class:`operonx.providers.ops.ocr.OcrOp`. Built: ``fake`` (scripted, no
network). ``http`` is the backend of ``docs/V2_BLOCK_CONTRACTS.md`` (``ocr``), named and not
built yet: the contract does not say which API it speaks.
"""

from enum import Enum
from typing import Any, ClassVar, Dict, List, Optional

from operonx.core.utils import YamlModel

__all__ = ["FakeOcr", "OcrConfig", "OcrType", "create_ocr"]


class OcrType(Enum):
    """The backends an ``ocr:`` resource can name."""

    HTTP = "http"
    FAKE = "fake"


class OcrConfig(YamlModel):
    """Reads an image or a page: ``ocr:receipts``.

    ::

        ocr:receipts:
          api_type: fake
          script: [{text: "TOTAL 120.000", blocks: [{text: "TOTAL 120.000", box: [0, 0, 90, 12]}]}]

    Attributes:
        api_type: Which backend to build.
        language: The language when the block gives none.
        script: fake: what each call gives, in order, the last repeating: a mapping with
            ``text`` and ``blocks``, or ``{error: timeout | transport | invalid}``.
    """

    _category: ClassVar[str] = "ocr"

    api_type: OcrType = OcrType.HTTP
    language: Optional[str] = None
    script: Optional[List[Any]] = None


class FakeOcr:
    """Scripted answers: ``script`` entries in order, the last repeating. ``calls`` keeps what
    each call was given."""

    def __init__(self, config: OcrConfig) -> None:
        self.config = config
        self.script: List[Any] = list(config.script or [{}])
        self.calls: List[Dict[str, Any]] = []
        self._next = 0

    async def read(self, image: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        from operonx.core.exceptions import ParserError

        self.calls.append({"image": image, "language": language or self.config.language})
        entry = self.script[min(self._next, len(self.script) - 1)]
        self._next += 1
        error = entry.get("error")
        if error == "timeout":
            raise TimeoutError("fake ocr: scripted timeout")
        if error == "transport":
            raise ConnectionError("fake ocr: scripted transport failure")
        if error == "invalid" or not isinstance(image, (bytes, bytearray)) or not image:
            raise ParserError("fake ocr: not an image it can read", repr(image)[:80], "image")
        return {"text": entry.get("text", ""), "blocks": entry.get("blocks", [])}


def create_ocr(config: OcrConfig) -> Any:
    """The backend an ``ocr:`` resource names.

    Raises:
        NotImplementedError: For ``http``, named and not built yet.
    """
    if config.api_type == OcrType.FAKE:
        return FakeOcr(config)
    raise NotImplementedError(
        f"OCR backend '{config.api_type.value}' is not built yet. Available today: "
        f"{OcrType.FAKE.value}."
    )
