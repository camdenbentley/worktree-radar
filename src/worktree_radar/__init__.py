"""Offline conflict detection for parallel Git branches and worktrees."""
__version__ = "0.2.0"

from .analysis import scan

__all__ = ["scan", "__version__"]
