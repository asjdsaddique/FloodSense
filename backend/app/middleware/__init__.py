"""Everything that wraps every request, registered in one place."""
from fastapi import FastAPI
from starlette.middleware.gzip import GZipMiddleware

from app.middleware.cache_headers import add_cache_headers
from app.middleware.cors import add_cors
from app.middleware.security_headers import add_security_headers


def register_middleware(app: FastAPI) -> None:
    add_cors(app)
    app.add_middleware(GZipMiddleware, minimum_size=800)     # smaller answers on slow phones
    add_security_headers(app)
    add_cache_headers(app)
