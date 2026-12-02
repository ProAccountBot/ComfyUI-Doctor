"""Backend package for ComfyUI Doctor."""

from __future__ import annotations

from typing import Any, Callable

__all__ = ["register_routes"]


def register_routes(*args: Any, **kwargs: Any) -> Callable[..., Any] | None:
    from .routes import register_routes as _register_routes

    return _register_routes(*args, **kwargs)
