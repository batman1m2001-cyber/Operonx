"""DecisionOp — typed questions about a state, answered with probabilities (kind ``decide``).

``docs/V2_BLOCK_CONTRACTS.md``, ``decide``. Fails with ``timeout``, ``transport``, ``invalid``
(a reply that is not an answer to the questions asked), and what an HTTP status says
(``limit``, ``denied``, ``refused``...). The backend retries a 429 or a 5xx itself (the
resource's ``retry:``); the block is not retried unless asked (``retry=``).

Two verbs, one per kind of resource; the other is refused at warmup:

==============  =======================================  =================================
verb            in                                       out
==============  =======================================  =================================
``decide``      ``state``, ``questions``, ``assets``     ``answers``, ``usage``, ...
``classify``    ``input``                                ``scores``, ``score``, ``label``,
                                                         ``meta``
==============  =======================================  =================================

``classify`` runs an ``api_type: onnx`` resource (:mod:`operonx.providers.decisions.onnx`)::

    scores = DecisionOp.of(resource="decide:prefilter", verb="classify", input=turns["features"])

It fails with ``invalid`` (input names or shapes the model does not take) and ``not_found``
(the file is not there).
"""

from typing import Any, Dict, Optional

from operonx.core.configs import OpType
from operonx.core.ops import BaseOp
from operonx.core.ops.base import shorthand, split_shorthand_kwargs
from operonx.core.utils.common import Param
from operonx.providers.ops._runtime_resource import RESOURCE_PARAM, per_call, take_resource
from operonx.providers.ops._utils import resolve_hub, resource_key

#: The kind ``decide``'s verbs (``operonx.core.kinds``).
VERBS = ("decide", "classify")


class DecisionOp(BaseOp):
    """Ask a ``decide:`` resource (TypeSafe Jev) typed questions about a state.

    Every question is answered in one request, in parallel, with
    probabilities — no text is generated. The questions are the System One
    wire format, name -> question (``noul``, ``choice``, ``score``, ``box``),
    so TypeSafe's docs apply as written.

    Inputs:
        state (str | dict | list): What the questions are about. A dict is
            first-class: structured state reads better than a template.
        questions (dict): name -> question. Required; usually a static
            value at ``.of(...)``.
        assets (dict): Images the state refers to, by placeholder. Optional.

    Outputs:
        answers (dict): name -> the server's answer, with ``confidence``
            added where it sent none (a noul: ``|2p - 1|``).
        usage (dict): ``prompt_tokens``, ``completion_tokens``,
            ``total_tokens`` — the run row counts them as a model's.
        cost_usd (float | None): Reported by the route, or from the
            resource's ``cost_per_input_token``; None when neither.
        model_used (str): The versioned model that answered.

    Example::

        triage = DecisionOp.of(
            resource="jev",
            state=PARENT["message"],
            questions={
                "refund": {"type": "noul", "instructions": "The customer asks for a refund."},
                "tone": {"type": "choice", "instructions": "The customer's tone.",
                         "criteria": {"calm": None, "angry": None, "confused": None}},
            },
        )
        # triage["answers"] -> {"refund": {"type": "noul", "noul": 0.91, "confidence": 0.82},
        #                       "tone": {"type": "choice", "choice": "angry", ...}}

    Turn an answer into a branch in an ``@op`` (``verdict(answer, at=0.7)``
    in :mod:`operonx.providers.decisions` applies TypeSafe's thresholds).
    """

    show_keys_default = ("answers",)

    __slots__ = ["resource", "backend", "verb", "_initialized", "_dynamic", "_bound"]

    type: OpType = "decision"
    kind_default = "decide"

    @classmethod
    def static_ports(cls, verb: Optional[str] = None) -> Optional[Dict[str, Dict[str, Param]]]:
        """The ports of *verb* (``resource`` too when it is an input); None with no verb
        (they are the verb's)."""
        if verb is None:
            return None
        if verb == "classify":
            return {
                "in": {
                    "input": Param(
                        type=(dict, list),
                        required=True,
                        description="name -> array, or one array for a one-input model",
                    ),
                },
                "out": {
                    "scores": Param(
                        type=dict, required=True, description="output name -> its values"
                    ),
                    "score": Param(
                        type=float,
                        default=None,
                        description="The first output when it holds one value",
                    ),
                    "label": Param(
                        type=bool, default=None, description="score >= the resource's threshold"
                    ),
                    "meta": Param(
                        type=dict, default=None, description="The model's own numbers (meta:)"
                    ),
                },
            }
        return {
            "in": {
                "state": Param(
                    type=(str, dict, list), required=True, description="What is asked about"
                ),
                "questions": Param(
                    type=dict, required=True, description="name -> question (System One's form)"
                ),
                "assets": Param(
                    type=dict, default=None, description="Images the state names, by placeholder"
                ),
            },
            "out": {
                "answers": Param(
                    type=dict, required=True, description="name -> answer, with its confidence"
                ),
                "usage": Param(type=dict, default={}, description="Tokens in and out"),
                "cost_usd": Param(type=float, default=None, description="Its cost, if known"),
                "model_used": Param(type=str, default=None, description="The model that answered"),
            },
        }

    def __init__(
        self,
        resource: Optional[str] = None,
        verb: str = "decide",
        inputs: Dict[str, Any] = None,
        outputs: Dict[str, Any] = None,
        **kwargs: Any,
    ):
        """Initialize DecisionOp.

        Args:
            resource: ``"decide:<name>"``, or a graph input that names one per run.
            verb: ``decide`` (System One questions) or ``classify`` (an ``onnx`` resource).
            inputs: Input variable mappings.
            outputs: Output variable mappings.
            **kwargs: Additional keyword arguments for BaseOp (``retry=``, ``timeout=``...).
        """
        if verb not in VERBS:
            raise ValueError(f"DecisionOp: verb is one of {', '.join(VERBS)}, got {verb!r}")
        # A classifier runs on this machine's CPU (in a worker thread); a decision is a request.
        kwargs.setdefault("bound", "cpu" if verb == "classify" else "io")
        super().__init__(**kwargs)

        resource, inputs, self._dynamic = take_resource(resource, inputs)
        self._bound = {}
        self.resource = resource
        self.verb = verb

        ports = self.static_ports(verb)
        input_schema, output_schema = ports["in"], ports["out"]
        if self._dynamic:
            input_schema = {**input_schema, "resource": RESOURCE_PARAM}
        self.inputs = self._merge_params(input_schema, inputs)
        self.outputs = self._merge_params(output_schema, outputs)

        self.backend = None
        self._initialized = False
        method = f"_{verb}"
        self._set_core(per_call(self, method) if self._dynamic else getattr(self, method))

    def warmup(self) -> None:
        """Resolve the backend on engine startup (a wrong key, or a resource of the other
        verb, fails here)."""
        if self._dynamic:
            return
        self._ensure_initialized()

    def _ensure_initialized(self):
        if self._initialized:
            return
        backend = resolve_hub().get(resource_key(self.resource, "decide"))
        answers = getattr(backend, "verb", "decide")
        if answers != self.verb:
            raise ValueError(
                f"DecisionOp(resource={self.resource!r}, verb={self.verb!r}): the resource "
                f"answers verb={answers!r}"
                + (" (an onnx classifier)" if answers == "classify" else " (System One questions)")
            )
        self.backend = backend
        if not getattr(self.backend, "name", None):
            self.backend.name = self.resource  # for its error messages
        self._initialized = True

    async def _classify(self, input: Any) -> Dict[str, Any]:
        self._ensure_initialized()
        return await self.backend.classify(input)

    async def _decide(
        self, state: Any, questions: Dict[str, Any], assets: Optional[Dict[str, Any]] = None
    ) -> Dict[str, Any]:
        self._ensure_initialized()
        # A DecisionError (a status, a wrong shape) and a transport error are
        # raised as they are: the second stays transient to an op's retry=.
        decision = await self.backend.decide(state, questions, assets)
        return {
            "answers": decision.answers,
            "usage": decision.usage,
            "cost_usd": decision.cost_usd,
            "model_used": decision.model or self.resource,
        }

    @shorthand
    def of(cls, resource=None, verb: str = "decide", **kwargs) -> "DecisionOp":
        """Create a DecisionOp with flat kwargs.

        Example::

            DecisionOp.of(resource="jev", state=PARENT["msg"], questions={...})
            DecisionOp.of(resource="decide:prefilter", verb="classify", input=features)
        """
        input_mappings, init_kwargs = split_shorthand_kwargs(kwargs)
        return cls(resource=resource, verb=verb, inputs=input_mappings or None, **init_kwargs)

    def serialize(self) -> dict:
        """Serialize, with the resolved backend's config (its key left out)."""
        if not self._dynamic:
            self._ensure_initialized()
        base = super().serialize()
        base["resource"] = self.resource
        if self.backend is not None and hasattr(self.backend, "config"):
            base["resource_config"] = self.backend.config.model_dump(
                mode="json", exclude={"api_key"}
            )
        return base

    @property
    def specific_metadata(self) -> Dict[str, Any]:
        return {"model": self.resource, "verb": self.verb}
