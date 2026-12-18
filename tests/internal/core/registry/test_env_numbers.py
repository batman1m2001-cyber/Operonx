"""``${VAR}`` gives numbers to a resource's ``retry:`` and ``timeout:`` (round r2 of the
rebuild: the agent fed resources.yaml through ``os.environ`` and still could not set the
retry from the environment, since a substituted value is a string).

After substitution a value is read as its field's type; one that is not a number fails as
a :class:`ResourceConfigError` naming the resource and the field, of failure type ``invalid``.
"""

import pytest

from operonx.core.policy import failure_type, resource_retry
from operonx.core.registry import ResourceConfigError, ResourceHub

pytestmark = pytest.mark.unit

YAML = """\
embed:a:
  api_type: vllm
  base_url: http://h/v1/embeddings
  dimensions: 2
  timeout: ${T}
  retry:
    max_attempts: ${N}
    initial: ${I:0.25}
    jitter: ${J:false}
"""


@pytest.fixture
def hub(tmp_path):
    path = tmp_path / "resources.yaml"
    path.write_text(YAML, encoding="utf-8")
    return ResourceHub.from_yaml(str(path))


def test_numbers_from_the_environment(hub, monkeypatch):
    monkeypatch.setenv("T", "0.5")
    monkeypatch.setenv("N", "4")
    config = hub.get_config("embed:a")
    assert config.timeout == 0.5
    retry = resource_retry(config, attempts=3, initial=0.5, max_interval=8.0)
    assert (retry.max_attempts, retry.initial, retry.jitter) == (4, 0.25, False)


@pytest.mark.parametrize(
    "env, field",
    [
        ({"T": "abc", "N": "4"}, "timeout"),
        ({"T": "1", "N": "four"}, "max_attempts"),
        ({"T": "1", "N": "2.5"}, "max_attempts"),
        ({"T": "1", "N": "2", "J": "maybe"}, "jitter"),
    ],
)
def test_a_value_that_is_not_a_number_names_the_resource_and_field(hub, monkeypatch, env, field):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(ResourceConfigError) as caught:
        hub.get_config("embed:a")
    text = str(caught.value)
    assert "embed:a" in text and field in text
    assert caught.value.key == "embed:a"
    assert failure_type(caught.value) == "invalid"
    assert isinstance(caught.value, KeyError)  # what hub.get has always raised
