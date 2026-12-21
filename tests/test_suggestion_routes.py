from collections.abc import Iterator

from fastapi import FastAPI
from fastapi.testclient import TestClient
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from api.deps import db_conn
from api.limiter import limiter
from api.routers import me


def _conn() -> Iterator[object]:
    yield object()


def _app() -> FastAPI:
    app = FastAPI()
    app.state.limiter = limiter
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
    app.include_router(me.router)
    app.dependency_overrides[db_conn] = _conn
    return app


def test_suggestion_routes_require_sign_in() -> None:
    client = TestClient(_app())
    for path in ("/me/suggested-xi", "/me/suggested-transfers"):
        assert client.post(path).status_code == 401, path


