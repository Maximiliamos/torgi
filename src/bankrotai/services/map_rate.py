from fastapi import Request


def _map_rate_bucket(path: str, purpose: str | None) -> str:
    if path.startswith(("/api/map/tiles/", "/api/map/yandex-tiles/", "/api/map/filtered-tiles/")):
        return ":tiles"
    if path.startswith("/api/map/lots/") and path.rsplit("/", 1)[-1].isdigit():
        return ":grouping" if purpose == "grouping" else ":detail"
    return ""


def rate_limit_identity(request: Request, actor) -> str:
    # Cloudflare replaces CF-Connecting-IP with a shared Worker address on
    # cross-zone subrequests.  A verified session identity is therefore the
    # only stable, non-spoofable rate-limit key for authenticated traffic.
    client_ip = request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "unknown")
    rate_limit_key = f"user:{actor.id}" if actor is not None else f"ip:{client_ip}"
    if actor is not None and request.method == "GET":
        rate_limit_key += _map_rate_bucket(request.url.path, request.query_params.get("purpose"))
    return rate_limit_key
