"""The backend of a ``notify:<name>`` resource: telling a person or a system outside, one way.

Its block is :class:`operonx.providers.ops.notify.NotifyOp`. ``notify`` is a composite: the
resource stands on an ``http:`` resource (one ``POST``) or a ``queue:`` resource (one
``publish``), and its ``template`` makes the message from the block's ``to`` and ``data``.
"""

from __future__ import annotations

from typing import Any, ClassVar, Dict, Optional

from pydantic import model_validator

from operonx.core.utils import YamlModel

__all__ = ["NotifyConfig", "Notifier", "create_notify", "render"]


class NotifyConfig(YamlModel):
    """A way to tell someone: ``notify:ops``.

    ::

        notify:ops:
          on: http:chat              # or queue:<name>
          path: /hooks/ops           # http: where the message is posted
          template: {text: "Order {order_id}: {status}"}
          key: "order-{order_id}"    # optional: the same key is one message

    Attributes:
        on: The resource it stands on: ``http:<name>`` or ``queue:<name>``.
        template: The message: a value whose strings are filled from the block's ``data`` and
            ``to`` (``"{order_id}"``, as ``str.format``). Without one, the message is ``data``
            with ``to`` added.
        path: http: the path joined to the resource's ``base_url``.
        method: http: the method (``POST``).
        topic: queue: the topic published to (the resource's name when absent).
        key: A template of the message's key. With one, the same message twice is one (the
            ``Idempotency-Key`` header, or the queue's key) and the block may be retried.
    """

    _category: ClassVar[str] = "notify"

    on: str
    template: Any = None
    path: str = ""
    method: str = "POST"
    topic: Optional[str] = None
    key: Optional[str] = None

    @model_validator(mode="before")
    @classmethod
    def _on_is_a_key(cls, data: Any) -> Any:
        """YAML 1.1 reads a bare ``on:`` key as ``true``: it is ``on`` here."""
        if isinstance(data, dict) and True in data and "on" not in data:
            data = {("on" if k is True else k): v for k, v in data.items()}
        return data


def render(template: Any, values: Dict[str, Any]) -> Any:
    """*template* with each string filled from *values* (``str.format``); a string that is
    one place (``"{items}"``) gives the value itself, not its text."""
    if isinstance(template, str):
        if template.startswith("{") and template.endswith("}") and template[1:-1] in values:
            return values[template[1:-1]]
        return template.format_map(values)
    if isinstance(template, dict):
        return {k: render(v, values) for k, v in template.items()}
    if isinstance(template, (list, tuple)):
        return [render(v, values) for v in template]
    return template


class Notifier:
    """Sends one message on the resource it stands on, found in the hub when first used."""

    def __init__(self, config: NotifyConfig) -> None:
        head = config.on.partition(":")[0]
        if head not in ("http", "queue"):
            raise ValueError(
                f"a notify: resource stands on http:<name> or queue:<name>, not {config.on!r}"
            )
        self.config = config
        self.over = head

    async def send(self, to: Any, data: Dict[str, Any]) -> Dict[str, Any]:
        """``{"sent": True, "id": ...}``: the id the other side gave, if any."""
        from operonx.core.registry import ResourceHub

        c = self.config
        values = {**(data or {}), "to": to}
        if c.template is None:
            message = dict(values) if to is not None else dict(data or {})
        else:
            message = render(c.template, values)
        key = render(c.key, values) if c.key else None
        under = ResourceHub.instance().get(c.on)
        if self.over == "queue":
            topic = c.topic or c.on.partition(":")[2]
            return {"sent": True, "id": await under.publish(topic, message, key)}
        answer = await under.request(
            c.method,
            c.path,
            json=message,
            headers={"Idempotency-Key": str(key)} if key else None,
            parse="text",
        )
        return {"sent": True, "id": _id_of(answer.get("body"))}


def _id_of(body: Any) -> Optional[str]:
    """The ``id`` of a JSON answer, if it has one."""
    import json

    try:
        found = json.loads(body) if isinstance(body, (str, bytes)) and body else body
    except ValueError:
        return None
    if isinstance(found, dict) and found.get("id") is not None:
        return str(found["id"])
    return None


def create_notify(config: NotifyConfig) -> Notifier:
    """The backend of a ``notify:`` resource."""
    return Notifier(config)
