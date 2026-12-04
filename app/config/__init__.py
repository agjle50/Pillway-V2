"""Settings package. Use `from config import get_settings` everywhere.

Only code inside this folder reads settings.toml, API_KEY.txt or .env.
"""

from .loader import Settings, get_settings, load_settings, set_settings
from .validation import ConfigError

__all__ = ["ConfigError", "Settings", "get_settings", "load_settings", "set_settings"]
