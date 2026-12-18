"""``api_type: onnx`` — a classifier in an ONNX file, run here (verb ``classify``).

    decide:prefilter:
      api_type: onnx
      model_path: models/prefilter.onnx   # from resources.yaml's folder
      meta: models/prefilter.json         # numbers handed out as `meta`
      outputs: [main, doc]                # which outputs to run; default all
      activation: none                    # or sigmoid
      threshold: null                     # when set: label = score >= threshold
      threads: 1

The session is made when the resource is built (a block's warmup): a file that is not there
fails then. It runs on the CPU with ``threads`` intra-op threads, in a worker thread. Each
input is cast to the dtype the model declares; a batch whose first dimension is 0 gives empty
lists without running the model.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional

from operonx.core.exceptions import DecisionError, ParserError
from operonx.providers.decisions.base import BaseDecider

#: ONNX tensor element types -> numpy dtype names.
_DTYPES = {
    "tensor(float)": "float32",
    "tensor(double)": "float64",
    "tensor(float16)": "float16",
    "tensor(int64)": "int64",
    "tensor(int32)": "int32",
    "tensor(int16)": "int16",
    "tensor(int8)": "int8",
    "tensor(uint8)": "uint8",
    "tensor(bool)": "bool",
}


class OnnxClassifier(BaseDecider):
    """A ``decide:`` resource that classifies: named arrays in, named scores out."""

    verb = "classify"

    def __init__(self, config: Any, name: str = "") -> None:
        super().__init__(config, name)
        import onnxruntime as ort

        path = Path(config.model_path)
        if not path.is_file():
            raise FileNotFoundError(f"{name or 'decide'}: no ONNX file at {path}")
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        opts.intra_op_num_threads = config.threads
        self.session = ort.InferenceSession(str(path), opts, providers=["CPUExecutionProvider"])
        self.inputs = {i.name: _DTYPES.get(i.type) for i in self.session.get_inputs()}
        known = [o.name for o in self.session.get_outputs()]
        wanted = list(config.outputs or known)
        unknown = [o for o in wanted if o not in known]
        if unknown:
            raise ValueError(
                f"{name or 'decide'}: outputs {unknown} are not the model's ({', '.join(known)})"
            )
        self.outputs: List[str] = wanted
        self.meta: Optional[Dict[str, Any]] = None
        if config.meta:
            meta = Path(config.meta)
            if not meta.is_file():
                raise FileNotFoundError(f"{name or 'decide'}: no meta file at {meta}")
            self.meta = json.loads(meta.read_text(encoding="utf-8"))

    async def decide(self, state: Any, questions: Any, assets: Any = None) -> Any:
        raise DecisionError(
            f"{self.name}: an onnx resource classifies: use verb='classify'", resource=self.name
        )

    async def classify(self, input: Any) -> Dict[str, Any]:
        """``scores`` (output name -> list), ``score``, ``label`` and ``meta``."""
        feeds = self._feeds(input)
        if any(getattr(a, "ndim", 0) and a.shape[0] == 0 for a in feeds.values()):
            raw: Dict[str, Any] = {o: [] for o in self.outputs}
        else:
            raw = await asyncio.to_thread(self._run, feeds)
        scores = {o: v if isinstance(v, list) else v.tolist() for o, v in raw.items()}
        first = raw[self.outputs[0]] if self.outputs else []
        score = (
            float(first.reshape(-1)[0])
            if not isinstance(first, list) and getattr(first, "size", 0) == 1
            else None
        )
        threshold = self.config.threshold
        label = None if threshold is None or score is None else score >= threshold
        return {"scores": scores, "score": score, "label": label, "meta": self.meta}

    def _feeds(self, input: Any) -> Dict[str, Any]:
        """The input as the model's named arrays, each in the dtype it declares."""
        import numpy as np

        if not isinstance(input, Mapping):
            if len(self.inputs) != 1:
                self._invalid(
                    f"the model takes {len(self.inputs)} inputs "
                    f"({', '.join(self.inputs)}): give input as a dict of them"
                )
            input = {next(iter(self.inputs)): input}
        if set(input) != set(self.inputs):
            self._invalid(
                f"input names {sorted(input)} are not the model's ({', '.join(self.inputs)})"
            )
        feeds = {}
        for key, value in input.items():
            try:
                feeds[key] = np.asarray(value, dtype=self.inputs[key])
            except (TypeError, ValueError) as e:
                self._invalid(f"input {key!r} is not an array the model takes: {e}")
        return feeds

    def _run(self, feeds: Dict[str, Any]) -> Dict[str, Any]:
        import numpy as np

        try:
            values = self.session.run(self.outputs, feeds)
        except Exception as e:  # noqa: BLE001 — onnxruntime's own errors: the input's fault
            if type(e).__module__.startswith("onnxruntime"):
                self._invalid(f"the model does not take this input: {e}")
            raise
        out = {}
        for name, value in zip(self.outputs, values):
            value = np.asarray(value)
            if self.config.activation == "sigmoid":
                # in float64, as a Python-float sigmoid is: a float32 one is off by ~1e-7
                value = 1.0 / (1.0 + np.exp(-value.astype(np.float64)))
            out[name] = value
        return out

    def _invalid(self, why: str) -> None:
        raise DecisionError(f"{self.name}: {why}", resource=self.name) from ParserError(
            why, "", "onnx"
        )
