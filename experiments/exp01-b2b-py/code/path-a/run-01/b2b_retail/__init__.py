"""B2B retail system package. Public entry point: :func:`create_system`."""

from __future__ import annotations

from .facade import SystemFacade, create_system

__all__ = ["create_system", "SystemFacade"]
