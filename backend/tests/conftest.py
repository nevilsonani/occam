"""Shared fixtures and test-environment hygiene."""

from __future__ import annotations

import os

import pytest


def pytest_configure(config):
    """Strip a developer's .env before anything imports settings.

    A test suite that inherited a real DATABASE_URL could truncate a live
    database, and one that inherited an API key would stop being deterministic
    -- and would quietly start costing money.
    """
    for key in list(os.environ):
        if key.startswith("OCCAM_"):
            del os.environ[key]

    os.environ["OCCAM_ENVIRONMENT"] = "test"
    os.environ["OCCAM_SECRET_KEY"] = "test-secret-key-at-least-32-characters-long"
    os.environ["OCCAM_LOG_LEVEL"] = "WARNING"
    os.environ["OCCAM_REASONING_PROVIDER"] = "deterministic"

    from occam.core.config import reset_settings_cache

    reset_settings_cache()


@pytest.fixture
def frozen_clock():
    from occam.core.clock import FrozenClock

    return FrozenClock()
