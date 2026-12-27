"""SpeechOp — audio to text, text to audio, and finding speech in audio (kind ``speech``).

``docs/V2_BLOCK_CONTRACTS.md``, ``speech``. The resource (``speech:<name>``) says which backend
and model; the block says which verb::

    heard = SpeechOp.of(resource="speech:stt", verb="stt", audio=turn["utterance"])
    said = SpeechOp.of(resource="speech:voice", verb="tts", text=reply["content"])

Ports, by verb:

=========  ==================================  ==================================
verb       in                                  out
=========  ==================================  ==================================
``stt``    ``audio``, ``language``             ``text``, ``segments``, ``embedding``
``tts``    ``text``, ``voice``                 ``audio``
``vad``    ``frame`` (and the board)           ``utterance``, ``start``, ``end``
=========  ==================================  ==================================

Audio is 16-bit PCM bytes, mono, at the resource's ``sample_rate``. ``embedding`` is given
when the backend gives one (the call bot's noise classifier reads it), else ``None``.

``vad`` keeps state between frames. It lives on a ``board``, passed by reference: the block
takes ``board=CallBoard``, one of whose fields is a :class:`~operonx.providers.speech.VadState`
(``vad: VadState``). A ``vad`` block gives one item when an
utterance ends, and nothing for the frames before. On a live stream it is hot
(``transient=True``, ``V2_BLOCK_CONTRACTS.md`` §1.8): one block per packet, nothing between.

Fails with ``timeout``, ``transport``, ``invalid`` (audio the backend does not take), and what
an HTTP status says (``denied``, ``limit``...). No retry unless asked (``retry=``).
"""

from __future__ import annotations

import dataclasses
from typing import Any, AsyncIterator, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub, resource_key

__all__ = ["SpeechOp"]

#: The kind ``speech``'s verbs (``operonx.core.kinds``).
VERBS = ("stt", "tts", "vad")


class SpeechOp(BaseOp):
    """One ``stt``, ``tts`` or ``vad`` on a ``speech:`` resource.

    Its ports are its verb's: ``static_ports(verb)``; ``operonx blocks --json`` lists them by
    verb.
    """

    __slots__ = ["resource", "backend", "verb", "_initialized", "_dynamic", "_bound"]

    type: OpType = "speech"
    kind_default = "speech"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb*, ``{"in": ..., "out": ...}``; None with no verb (they are
        the verb's)."""
        if verb is None:
            return None
        if verb == "stt":
            return {
                "in": {
                    "audio": Param(type=bytes, required=True, description="16-bit PCM, mono"),
                    "language": Param(
                        type=str, default=None, description="The language; the resource's if absent"
                    ),
                },
                "out": {
                    "text": Param(type=str, required=True, description="What was said"),
                    "segments": Param(
                        type=list, default=None, description="The text in timed pieces, if given"
                    ),
                    "embedding": Param(
                        default=None, description="The recogniser's embedding, when it gives one"
                    ),
                },
            }
        if verb == "tts":
            return {
                "in": {
                    "text": Param(type=str, required=True, description="What to say"),
                    "voice": Param(
                        type=str, default=None, description="The voice; the resource's if absent"
                    ),
                },
                "out": {"audio": Param(type=bytes, required=True, description="16-bit PCM, mono")},
            }
        return {
            "in": {
                "frame": Param(type=bytes, required=True, description="A piece of the stream, PCM"),
                "board": Param(
                    required=True, description="The board whose VadState keeps the stream's state"
                ),
            },
            "out": {
                "utterance": Param(type=bytes, required=True, description="The speech heard, PCM"),
                "start": Param(
                    type=int, required=True, description="Its start, ms into the stream"
                ),
                "end": Param(type=int, required=True, description="Its end, ms into the stream"),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        verb: str = "stt",
        board: Any = None,
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize SpeechOp.

        Args:
            resource: ``"speech:<name>"`` (a bare name is looked up as ``speech:<name>``), or a
                graph input that names one per run.
            verb: ``stt``, ``tts`` or ``vad``.
            board: vad only: the ``@board`` class whose ``VadState`` field keeps the stream.
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``transient=``...).
        """
        if verb not in VERBS:
            raise ValueError(f"SpeechOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        if verb == "vad":
            from operonx.boards import is_board

            if not is_board(board):
                raise TypeError(
                    "SpeechOp vad keeps its stream's state on a board: board=CallBoard, a "
                    "@board class with a VadState field"
                )
            inputs = {**(inputs or {}), "board": board}
        elif board is not None:
            if "board" not in self.static_ports(verb)["in"]:  # a subclass may take one
                raise TypeError(f"SpeechOp {verb}: board= is for vad, which keeps state")
            inputs = {**(inputs or {}), "board": board}
        if verb != "stt" and kwargs.get("cache"):
            raise ValueError(f"SpeechOp {verb}: cache= is for stt")
        kwargs.setdefault("bound", "io")
        super().__init__(**kwargs)

        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource
        self.verb = verb

        ports = self.static_ports(verb)
        input_schema = ports["in"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(ports["out"], outputs)

        self.backend = None
        self._initialized = False
        method = f"_{verb}"
        self._set_core(per_call(self, method) if self._dynamic else getattr(self, method))

    def warmup(self) -> None:
        """Eagerly resolve the backend on engine startup."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self) -> None:
        if self._initialized:
            return
        self.backend = resolve_hub().get(resource_key(self.resource, "speech"))
        self._initialized = True

    async def _stt(self, audio: bytes, language: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_initialized()
        heard = await self.backend.stt(audio, language)
        return {
            "text": heard.get("text", ""),
            "segments": heard.get("segments"),
            "embedding": heard.get("embedding"),
        }

    async def _tts(self, text: str, voice: Optional[str] = None) -> Dict[str, Any]:
        self._ensure_initialized()
        return {"audio": await self.backend.tts(text, voice)}

    async def _vad(self, frame: bytes, board: Any = None) -> AsyncIterator[Dict[str, Any]]:
        self._ensure_initialized()
        ended = self.backend.vad(frame, _vad_state(board, self.name))
        if ended is not None:
            yield ended

    @shorthand
    def of(cls, resource=None, verb: str = "stt", board=None, **kwargs) -> "SpeechOp":
        """Create a SpeechOp with flat kwargs.

        Example::

            heard = SpeechOp.of(resource="speech:stt", verb="stt", audio=turn["utterance"])
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(
            resource=resource,
            verb=verb,
            board=board,
            inputs=input_mappings or None,
            **init_kwargs,
        )

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        """The verb this block carries out, on which resource."""
        return {"resource": self.resource, "verb": self.verb}


def _vad_state(live: Any, block: str) -> Any:
    """The ``VadState`` field of the board (there is one)."""
    from operonx.providers.speech.backends import VadState

    held = [getattr(live, f.name) for f in dataclasses.fields(live)]
    found = [v for v in held if isinstance(v, VadState)]
    if len(found) != 1:
        raise TypeError(
            f"SpeechOp {block}: its board needs one VadState field "
            f"(vad: VadState), it has {len(found)}"
        )
    return found[0]
