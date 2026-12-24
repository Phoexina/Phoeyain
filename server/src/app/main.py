"""ASGI entry point; app factory lives separately for isolated testing."""
from app.web.api import create_app

app = create_app()
