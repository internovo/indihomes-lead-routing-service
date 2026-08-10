import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# The test suite must NEVER read the developer's real .env file. Settings
# values that only matter for local/production operation (WATI_TEMPLATE_NAME,
# COSMOS_CONNECTION_STRING, real secrets, etc.) must not silently change what
# a test asserts, and a test must never accidentally pick up a REAL Cosmos/WATI
# credential and attempt a live network call just because it happened to run
# from a directory that has a populated .env sitting in it (this actually
# happened in practice - see git history / conversation this was caught in:
# a real COSMOS_CONNECTION_STRING in .env made test_cosmos_not_configured_
# returns_500 attempt to reach the real indihomes Cosmos account).
#
# Disabling env_file here (before any test imports app.config / calls
# get_settings() for the first time) means Settings() only ever sees real OS
# environment variables plus field defaults - exactly the deterministic,
# hermetic behavior a test suite needs. Every test that cares about a
# specific value already explicitly sets it via monkeypatch.setenv(...).
import app.config as _config_module  # noqa: E402
_config_module.Settings.model_config["env_file"] = None
