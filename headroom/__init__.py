"""Headroom - a lightweight storage quota monitor for Ultra.cc seedboxes."""

import os
import subprocess

__version__ = "1.2.4"

# Bump when leftover filtering or the directory scan changes. The cached scan
# is keyed on this value and the git commit, so a deploy rescans even when
# the displayed app version stays the same.
SCAN_VERSION = 5

_GIT_COMMIT = None


def scan_cache_version() -> str:
    """Cache key for the directory scan and leftover report."""
    commit = _git_commit()
    base = "%s+%s" % (__version__, SCAN_VERSION)
    return "%s:%s" % (base, commit) if commit else base


def _git_commit() -> str:
    global _GIT_COMMIT
    if _GIT_COMMIT is not None:
        return _GIT_COMMIT
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=root, stderr=subprocess.DEVNULL,
            timeout=2)
        _GIT_COMMIT = out.decode("ascii", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        _GIT_COMMIT = ""
    return _GIT_COMMIT
