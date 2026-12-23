"""In-memory B2B retail system library.

Public entry point::

    import b2b_retail
    system = b2b_retail.create_system()
    response = system.handle({"op": "...", ...})
"""

from .system import System

__all__ = ["System", "create_system"]


def create_system():
    """Return a fresh, isolated system instance."""
    return System()
