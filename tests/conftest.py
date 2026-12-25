"""Shared fixtures. The tests never contact an external LLM: the Groq key is blanked before any
import (an empty variable also stops python-dotenv from loading one from a local .env file)."""

from __future__ import annotations

import os

os.environ["GROQ_API_KEY"] = ""

import pytest  # noqa: E402

from app.assets import ASSETS  # noqa: E402
from app.detection import AssetModel, load_or_fit  # noqa: E402


@pytest.fixture(scope="session")
def model_cache(tmp_path_factory):
    return tmp_path_factory.mktemp("models")


@pytest.fixture(scope="session")
def models(model_cache) -> dict[str, AssetModel]:
    """One trained model per machine (a few seconds each), shared by the whole session."""
    return {a.id: load_or_fit(a, model_cache) for a in ASSETS}
