"""Callbacks the wiring code (app/main.py) fills in at start-up. Routers call them instead of importing each other (no circular imports)."""
from typing import Callable, Dict

hooks: Dict[str, Callable] = {}
