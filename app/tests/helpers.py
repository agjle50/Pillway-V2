"""Shared test helpers: a temporary data folder and demo-mode settings, so tests never touch real data."""

import tempfile

from config import load_settings, set_settings
from config.loader import ROOT


def use_temp_settings(demo_mode=True, **overrides):
    """Load the real config, point storage at a fresh temp folder, return the settings."""
    settings = load_settings(ROOT, env={})
    settings.storage.data_folder = tempfile.mkdtemp(prefix="pillway-test-")
    settings.ai.demo_mode = demo_mode
    settings.api_key = ""
    # The owner's own choices in settings.toml / API_KEY.txt (e.g. Cloudflare speech) must never
    # make a test talk to the internet or a real microphone: tests start from the shipped default.
    settings.call.speech_to_text_engine = "auto"
    settings.cloudflare_api_token = settings.cloudflare_account_id = ""
    # Kept-open connections bypass urllib.request.urlopen, which the tests replace to catch every
    # request: off here, so no test can reach the internet (test_kept_connections turns it on).
    settings.ai.keep_connections_open = False
    for dotted, value in overrides.items():
        section, key = dotted.split("__")
        setattr(getattr(settings, section), key, value)
    set_settings(settings)
    return settings
