"""Stable ASGI entry point."""

from mercury.api.app import app, create_app

__all__ = ["app", "create_app"]
