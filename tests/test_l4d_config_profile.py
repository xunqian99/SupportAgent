"""Configured model identity must reach the current-product retrieval path."""

from techresearch.api import create_app
from techresearch.config import Settings


def test_support_search_uses_configured_embedding_model_instead_of_fixed_default(tmp_path):
    config = Settings(_env_file=None, data_dir=str(tmp_path / "raw"),
                      embedding_model="explicit-custom-embedding")

    def forbidden_sessions():
        raise AssertionError("profile setup must not query the database")

    app = create_app(config, forbidden_sessions)
    assert app.state.support_retrieval.profile == {
        "model": config.embedding_model, "dimensions": config.embedding_dimensions,
        "profile_version": "bailian-v1",
    }
