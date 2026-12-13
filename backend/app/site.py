"""Single-origin web deployment. One process, isolated visitor workspaces."""
from collections import deque
from pathlib import Path
import logging
import os
import secrets
import time
from urllib.parse import urlsplit

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from .main import app
from .spatial import maps_store

logging.getLogger("httpx").setLevel(logging.WARNING)
ROOT = Path(__file__).resolve().parents[2]
BASE = Path(os.getenv("MAPSENSE_STORAGE", ROOT / "data" / "visitors"))
work = deque()
app.openapi_url = None
app.router.routes[:] = [r for r in app.routes if r.path.startswith("/api/") and r.path != "/api/ai/ping"]


@app.middleware("http")
async def isolate(request: Request, call_next):
    if request.method not in {"GET", "HEAD"}:
        origin = request.headers.get("origin")
        if origin and urlsplit(origin).netloc != request.headers.get("host"):
            return JSONResponse({"detail":"仅接受同站操作"},403)
        length = request.headers.get("content-length","0")
        if not length.isdigit() or int(length)>16*1024*1024 or "transfer-encoding" in request.headers:
            return JSONResponse({"detail":"请使用小于 16 MB 的请求"},413)
    if request.url.path == "/api/health":
        return await call_next(request)
    sid = request.session.setdefault("visitor",secrets.token_hex(24))
    if request.method=="POST" and request.url.path in {"/api/maps/parse","/api/search/import","/api/search"}:
        now = time.monotonic()
        while work and work[0][0]<now-60:
            work.popleft()
        if len(work)>=40 or sum(k==sid for _,k in work)>=8:
            return JSONResponse({"detail":"检索或解析频率过高，请稍后重试"},429)
        work.append((now,sid))
    token = maps_store.visitor_dir.set(BASE/sid)
    try:
        response=await call_next(request)
        response.headers["X-Content-Type-Options"]="nosniff"
        response.headers["X-Frame-Options"]="SAMEORIGIN"
        response.headers["Referrer-Policy"]="same-origin"
        if request.url.path.startswith("/api/") or request.url.path=="/":
            response.headers["Cache-Control"]="private, no-store"
        return response
    finally:
        maps_store.visitor_dir.reset(token)


app.add_middleware(SessionMiddleware, secret_key=os.environ.get("SESSION_SECRET") or secrets.token_hex(32),
                   session_cookie="mapsense",same_site="lax",https_only=os.getenv("RENDER")=="true")
app.mount("/",StaticFiles(directory=ROOT/"frontend"/"dist",html=True),name="web")
