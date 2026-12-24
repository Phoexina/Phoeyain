"""ASGI entry point; app factory lives separately for isolated testing."""
from .api import create_app

app = create_app()
