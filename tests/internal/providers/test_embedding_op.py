"""Tests for EmbeddingOp functionality."""

from unittest.mock import AsyncMock, Mock, patch

import pytest


class TestEmbeddingOp:
    """Tests for EmbeddingOp."""

    def test_import(self):
        """Test EmbeddingOp can be imported."""
        from operonx.providers.ops import EmbeddingOp

        assert EmbeddingOp is not None

    def test_node_type(self):
        """Test EmbeddingOp has correct type."""
        from operonx.providers.ops import EmbeddingOp

        with patch("operonx.providers.ops._utils.ResourceHub") as mock_hub:
            mock_instance = Mock()
            mock_instance.embedding.return_value = Mock(run=AsyncMock())
            mock_hub.instance.return_value = mock_instance

            node = EmbeddingOp(name="test_embed", resource="bge-m3")

            assert node.type == "embedding"
            assert node.resource == "bge-m3"

    def test_input_schema(self):
        """Test EmbeddingOp has texts input."""
        from operonx.providers.ops import EmbeddingOp

        with patch("operonx.providers.ops._utils.ResourceHub") as mock_hub:
            mock_instance = Mock()
            mock_instance.embedding.return_value = Mock(run=AsyncMock())
            mock_hub.instance.return_value = mock_instance

            node = EmbeddingOp(name="input_test", resource="bge-m3")

            assert "texts" in node.inputs

    def test_output_schema(self):
        """Test EmbeddingOp has embeddings output."""
        from operonx.providers.ops import EmbeddingOp

        with patch("operonx.providers.ops._utils.ResourceHub") as mock_hub:
            mock_instance = Mock()
            mock_instance.embedding.return_value = Mock(run=AsyncMock())
            mock_hub.instance.return_value = mock_instance

            node = EmbeddingOp(name="output_test", resource="bge-m3")

            assert "embeddings" in node.outputs

    def test_metadata(self):
        """Test specific_metadata returns model info."""
        from operonx.providers.ops import EmbeddingOp

        with patch("operonx.providers.ops._utils.ResourceHub") as mock_hub:
            mock_instance = Mock()
            mock_instance.embedding.return_value = Mock(run=AsyncMock())
            mock_hub.instance.return_value = mock_instance

            node = EmbeddingOp(name="metadata_test", resource="bge-m3")

            metadata = node.specific_metadata
            assert metadata["model"] == "bge-m3"


class TestEmbeddingOpIntegration:
    """Integration tests for EmbeddingOp with real ResourceHub."""

    @pytest.mark.asyncio
    async def test_embedding_node_with_hub(self, hub):
        """Test EmbeddingOp works with ResourceHub."""
        from operonx.core.states import MemoryState, StateSchema
        from operonx.providers.ops import EmbeddingOp

        # Check if bge-m3 is available
        if not hub.has("embed:bge-m3"):
            pytest.skip("embed:bge-m3 not configured in resources.yaml")

        node = EmbeddingOp(name="embed", resource="bge-m3")

        schema = StateSchema(op=node)
        state = MemoryState(schema, inputs={"texts": ["Hello world", "How are you?"]})

        result = {}

        async for _, result in node.run(state):
            pass
        assert "embeddings" in result
        embeddings = result["embeddings"]
        assert len(embeddings) == 2
        assert len(embeddings[0]) > 0  # Has dimensions
        print(f"Embedding dimensions: {len(embeddings[0])}")


if __name__ == "__main__":
    pytest.main([__file__, "-v"])


class _Backend:
    """Embeds a text as its length, and keeps what it was given."""

    def __init__(self):
        self.given = []

    async def run(self, texts):
        self.given.append(texts)
        return {"embeddings": [[float(len(t))] for t in texts]}


@pytest.mark.unit
async def test_one_text_gives_one_embedding_beside_the_list_form():
    """`text=` takes one text and gives one `embedding` (V2_SYSTEM_PLAN.md §13.2 F); `texts=`
    is as it was. The backend is given a list of one either way."""
    from operonx import END, PARENT, START, ExecOp
    from operonx.core.ops import GraphOp
    from operonx.providers.ops import EmbeddingOp

    backend = _Backend()
    with GraphOp(name="g") as g:
        one = EmbeddingOp.of(resource="embed:x", text=PARENT["query"])
        many = EmbeddingOp.of(resource="embed:x", texts=[PARENT["query"], "ab"])
        one["embedding"] >> PARENT["vector"]
        many["embeddings"] >> PARENT["vectors"]
        START >> one >> many >> END
    for node in (one, many):
        node.backend, node._initialized = backend, True
    out = await ExecOp(g, params={"query": None}).invoke({"query": "abc"})
    assert out["vector"] == [3.0] and out["vectors"] == [[3.0], [2.0]]
    assert backend.given == [["abc"], ["abc", "ab"]]
    assert list(one.inputs) == ["texts", "text"] and list(one.outputs) == [
        "embeddings",
        "embedding",
        "usage",
        "cost_usd",
        "by_model",
    ]
    with pytest.raises(ValueError, match="not both"):
        EmbeddingOp.of(resource="embed:x", text="a", texts=["b"])
