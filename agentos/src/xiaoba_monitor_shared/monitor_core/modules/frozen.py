"""Source import compatibility; the installer-managed review module owns the implementation."""
from .review import FrozenModule

__all__ = ["FrozenModule"]
