"""Tells browsers and phones how long they may reuse each public GET answer. Personal answers are marked private."""
from fastapi import FastAPI, Request

CACHE_RULES = [("/api/meta", "public, max-age=600"), ("/api/records", "public, max-age=600"), ("/api/rank", "public, max-age=60"), ("/api/cities", "private, max-age=30"),
                ("/api/shelters", "private, max-age=15"), ("/api/forecast7", "public, max-age=300"), ("/api/live-feed", "public, max-age=300"), ("/api/robustness", "public, max-age=600"), ("/api/live", "public, max-age=120"), ("/api/iot/devices", "public, max-age=10")]


def add_cache_headers(app: FastAPI) -> None:
    @app.middleware("http")
    async def cache_headers(request: Request, call_next):
        resp = await call_next(request)
        if request.method == "GET" and resp.status_code == 200 and "cache-control" not in resp.headers:
            for prefix, rule in CACHE_RULES:
                if request.url.path.startswith(prefix):
                    resp.headers["Cache-Control"] = rule
                    break
        return resp
