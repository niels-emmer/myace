"""Unit tests for app.core.body_limit.MaxBodySizeMiddleware, independent
of the demo route it happens to be wired to in production — these exercise
the middleware directly against a minimal ASGI app so its behavior (cap
enforcement, replay-to-downstream-app, scoping to matched routes only) is
verified without depending on app/api/demo.py's specific request shape.

The last two tests exercise the *real* app (via the ``async_client``
fixture) to prove that the production wiring in app/main.py caps every
route, including the previously-uncapped unauthenticated
``POST /api/v1/auth/register``.
"""

from collections.abc import AsyncGenerator

import pytest
from httpx import ASGITransport, AsyncClient
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import PlainTextResponse
from starlette.routing import Route

from app.core.body_limit import MaxBodySizeMiddleware
from app.main import DEFAULT_REQUEST_BODY_MAX_BYTES


async def _echo_body_length(request: Request) -> PlainTextResponse:
    body = await request.body()
    return PlainTextResponse(str(len(body)))


def _build_app(
    limits: dict[tuple[str, str], int],
    default_max_bytes: int | None = None,
    paths: tuple[str, ...] = ("/limited",),
) -> Starlette:
    app = Starlette(
        routes=[Route(p, _echo_body_length, methods=["POST"]) for p in paths]
    )
    app.add_middleware(
        MaxBodySizeMiddleware, limits=limits, default_max_bytes=default_max_bytes
    )
    return app


@pytest.mark.asyncio
async def test_body_under_cap_passes_through_unchanged() -> None:
    app = _build_app({("POST", "/limited"): 100})
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/limited", content=b"x" * 50)
    assert res.status_code == 200
    assert res.text == "50"


@pytest.mark.asyncio
async def test_body_over_cap_rejected_with_413() -> None:
    app = _build_app({("POST", "/limited"): 100})
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/limited", content=b"x" * 500)
    assert res.status_code == 413
    assert "detail" in res.json()


@pytest.mark.asyncio
async def test_body_exactly_at_cap_passes() -> None:
    app = _build_app({("POST", "/limited"): 100})
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/limited", content=b"x" * 100)
    assert res.status_code == 200
    assert res.text == "100"


@pytest.mark.asyncio
async def test_no_limit_and_no_default_never_size_checks() -> None:
    """With neither a per-route entry nor a default (both None), a route
    passes straight through with no cap applied at all — confirms the
    middleware is opt-in when constructed without a default."""
    app = Starlette(routes=[Route("/unlimited", _echo_body_length, methods=["POST"])])
    app.add_middleware(MaxBodySizeMiddleware, limits={("POST", "/limited"): 10})
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/unlimited", content=b"x" * 10_000)
    assert res.status_code == 200
    assert res.text == "10000"


@pytest.mark.asyncio
async def test_default_cap_applies_to_route_with_no_explicit_entry() -> None:
    """A route absent from `limits` is still capped by `default_max_bytes`
    — this is the fix for the previously-uncapped routes (M-3)."""
    app = _build_app({}, default_max_bytes=100, paths=("/anything",))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/anything", content=b"x" * 500)
    assert res.status_code == 413


@pytest.mark.asyncio
async def test_explicit_tighter_entry_overrides_default() -> None:
    app = _build_app(
        {("POST", "/tight"): 10}, default_max_bytes=1000, paths=("/tight",)
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/tight", content=b"x" * 50)
    assert res.status_code == 413


@pytest.mark.asyncio
async def test_explicit_larger_entry_overrides_default() -> None:
    app = _build_app(
        {("POST", "/large"): 10_000}, default_max_bytes=100, paths=("/large",)
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/large", content=b"x" * 5_000)
    assert res.status_code == 200
    assert res.text == "5000"


async def _oversized_chunks() -> AsyncGenerator[bytes, None]:
    for _ in range(10):
        yield b"x" * 50


@pytest.mark.asyncio
async def test_chunked_body_over_cap_rejected_without_content_length() -> None:
    """Chunked transfer (no Content-Length) still trips the incremental
    byte counter — the middleware must never rely on Content-Length alone.

    Passing an async iterator to httpx makes it send the body with
    ``Transfer-Encoding: chunked`` and no ``Content-Length`` header."""
    app = _build_app({}, default_max_bytes=100, paths=("/chunked",))
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        res = await client.post("/chunked", content=_oversized_chunks())
    assert res.status_code == 413


@pytest.mark.asyncio
async def test_register_rejects_oversized_body_with_413(
    async_client: AsyncClient,
) -> None:
    """The production wiring caps even a route with no explicit entry —
    specifically the unauthenticated `POST /api/v1/auth/register`, which
    had no cap at all before M-3. The 413 must come from the transport
    middleware, before FastAPI buffers or Pydantic validates anything."""
    res = await async_client.post(
        "/api/v1/auth/register",
        content=b"x" * (DEFAULT_REQUEST_BODY_MAX_BYTES + 1),
        headers={"content-type": "application/json"},
    )
    assert res.status_code == 413
    assert "detail" in res.json()


@pytest.mark.asyncio
async def test_register_small_body_reaches_route_under_default_cap(
    async_client: AsyncClient,
) -> None:
    """A normal-sized register request is not rejected by the default cap —
    it reaches the route and is handled normally."""
    res = await async_client.post(
        "/api/v1/auth/register",
        json={"email": "capcheck@example.com", "password": "aaaaaaaa", "display_name": "cap"},
    )
    assert res.status_code != 413
