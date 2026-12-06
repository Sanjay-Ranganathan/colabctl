#!/usr/bin/env python3
"""Shared local paths and browser discovery for colabctl.

Override the runtime directory with COLABCTL_RUNTIME_DIR (defaults to
``<tmp>/colabctl``) and the browser binary with COLABCTL_BROWSER.
"""
import os
import shutil
import tempfile
from pathlib import Path

RUNTIME_DIR = Path(
    os.environ.get("COLABCTL_RUNTIME_DIR")
    or (Path(tempfile.gettempdir()) / "colabctl")
)
RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
try:
    os.chmod(RUNTIME_DIR, 0o700)
except OSError:
    pass

COLAB_SOCK = str(RUNTIME_DIR / "colab.sock")
BROWSER_SOCK = str(RUNTIME_DIR / "colab-browser.sock")

# Well-known absolute locations (custom Brave builds, distro packages, macOS),
# then bare names resolved on PATH.
_BROWSERS = (
    "brave-browser",
    "brave",
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "microsoft-edge",
    "microsoft-edge-stable",
)
_KNOWN = (
    # Brave Origin / custom Brave builds
    "/opt/brave-origin-bin/brave",
    "/usr/bin/brave-browser",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
)


def find_browser():
    """Return a Chromium-family binary, honoring COLABCTL_BROWSER."""
    explicit = os.environ.get("COLABCTL_BROWSER")
    if explicit:
        return explicit
    # Known absolute locations first so a matched, logged-in profile keeps its
    # browser; otherwise fall back to anything on PATH.
    for path in _KNOWN:
        if Path(path).exists():
            return path
    for name in _BROWSERS:
        found = shutil.which(name)
        if found:
            return found
    raise RuntimeError(
        "no Chromium-based browser found; install one "
        "(Brave/Chrome/Chromium) or set COLABCTL_BROWSER"
    )
