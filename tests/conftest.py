"""Pytest fixtures and path setup for the property model engine tests."""
import os
import sys

import pytest

# Make app.py importable regardless of where pytest is invoked from.
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import app  # noqa: E402


@pytest.fixture
def default_inputs():
    return dict(app.DEFAULTS)


@pytest.fixture
def model_result():
    return app.PropertyModel({}).run()


@pytest.fixture
def client():
    app.app.config["TESTING"] = True
    app._last_sim.clear()   # per-IP simulation throttle must not leak between tests
    with app.app.test_client() as c:
        yield c
