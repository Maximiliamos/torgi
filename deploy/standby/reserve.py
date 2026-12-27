"""Small, read-only surface around the release API. No scrapers or task submission."""
import os
import re
import sqlite3
import time
from fastapi.responses import JSONResponse
from bankrotai.api import app

if os.environ.get("API_READ_ONLY") != "true" or os.environ.get("APP_ENV") != "production":
    raise RuntimeError("Expected read-only production mode")
with sqlite3.connect("file:/db/active.db?mode=ro", uri=True) as db:
    created = db.execute("select created from standby_metadata").fetchone()[0]
    if not db.execute("select count(*) from app_users where is_active").fetchone()[0]:
        raise RuntimeError("Missing accounts")
    if not db.execute("select 1 from processed_lots limit 1").fetchone():
        raise RuntimeError("Missing lots")
db.close()

READ = re.compile(
    r"/health(?:/ready|/live)?|/api/(?:time|auth/me|regions|capabilities|stats|lots(?:/[0-9]+(?:/procedure)?)?"
    r"|map/(?:datasets/current|sources|lots(?:/[0-9]+)?|(?:tiles|yandex-tiles|filtered-tiles)/[a-zA-Z0-9_.-]+/[0-9]+/[0-9]+/[0-9]+))"
)


@app.middleware("http")
async def standby(request, call_next):
    path = request.url.path
    if not -60 <= time.time()-created <= 86400:
        return JSONResponse({"detail": "Standby snapshot expired"}, status_code=503)
    if (request.method in ("GET", "HEAD") and READ.fullmatch(path)) or (
            request.method == "POST" and path in ("/api/auth/login", "/api/auth/logout")):
        response = await call_next(request)
    else:
        response = JSONResponse({"detail": "Резервный режим. Доступен только просмотр лотов и карты."}, status_code=503)
    response.headers["X-BankrotAI-Mode"] = "standby"
    response.headers["X-Snapshot-UTC"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(created))
    response.headers["Cache-Control"] = "private, no-store"
    return response
