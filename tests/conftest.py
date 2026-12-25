"""Pytest bootstrap: make the plugin package and sibling AstrBot importable."""

import os
import sys
import tempfile
from pathlib import Path

PLUGIN_ROOT = Path(__file__).resolve().parents[1]

os.environ.setdefault("ASTRBOT_ROOT", tempfile.mkdtemp(prefix="astrbot-keenable-test-"))

if str(PLUGIN_ROOT.parent) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT.parent))

_SIBLING_ASTRBOT = PLUGIN_ROOT.parent / "AstrBot"
if _SIBLING_ASTRBOT.is_dir() and str(_SIBLING_ASTRBOT) not in sys.path:
    sys.path.insert(0, str(_SIBLING_ASTRBOT))
