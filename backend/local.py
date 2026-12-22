"""Local demo server: same service logic, simulated agents, no AWS resources required."""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from biddesk_core import domain as d
from backend.blobs import LocalBlobStore, BlobMissing
from backend.errors import ApiError
from backend.routes import dispatch
from backend.service import BidDeskService
from backend.store import MemoryStore, StoreConflict
from backend.turns import TurnEngine

OWNER = "local-user"


class SimulationInvoker:
    """Runs the deterministic agents from agents/biddesk_agents/simulation.py."""

    def __init__(self, delay: float = 0.0):
        self.delay = max(0.0, float(delay))

    def invoke(self, role: str, payload: dict) -> dict:
        from agents.biddesk_agents.simulation import simulate

        if self.delay:
            time.sleep(self.delay)
        return simulate({"role": role, **payload})


class ThreadLauncher:
    def __init__(self, engine: TurnEngine):
        self.engine = engine
        self.threads: list[threading.Thread] = []

    def start(self, run_id: str) -> None:
        thread = threading.Thread(target=self.engine.run_turn, args=(run_id,), daemon=True, name="biddesk-run-" + run_id[:8])
        self.threads.append(thread)
        thread.start()


def build_local_service(data_dir: str | os.PathLike | None = None, *, delay: float = 0.35, persistent: bool = True):
    root = Path(data_dir or os.getenv("BIDDESK_DATA_DIR") or ".biddesk-data")
    store = MemoryStore(root / "store.json" if persistent else None)
    blobs = LocalBlobStore(root / "files")
    agents = SimulationInvoker(delay=delay)
    service = BidDeskService(store, blobs, agents, private_store=store)
    engine = TurnEngine(service)
    service.launcher = ThreadLauncher(engine)
    return service, blobs, engine


def create_app(service: BidDeskService, blobs, static_dir: str | os.PathLike | None = None):
    app = FastAPI(title="BidDesk local demo", docs_url=None, redoc_url=None)

    async def _body(request: Request) -> dict:
        raw = await request.body()
        if not raw:
            return {}
        try:
            value = json.loads(raw)
        except (ValueError, TypeError) as exc:
            raise ApiError(400, "Request body must be valid JSON.") from exc
        if not isinstance(value, dict):
            raise ApiError(400, "Request body must be a JSON object.")
        return value

    @app.get("/stream")
    async def stream(request: Request):
        cid = request.query_params.get("conversationId")
        if not cid:
            return JSONResponse({"error": "conversationId is required."}, status_code=400)
        try:
            after = max(0, int(request.query_params.get("after") or 0))
        except ValueError:
            return JSONResponse({"error": "after must be a whole number."}, status_code=400)
        run_id = request.query_params.get("runId")
        try:
            service._conv(OWNER, cid)
        except ApiError as exc:
            return JSONResponse({"error": exc.message}, status_code=exc.status)

        async def generator():
            loop = asyncio.get_running_loop()
            iterator = service.stream_events(OWNER, cid, after=after, run_id=run_id, max_seconds=840)
            try:
                while True:
                    chunk = await loop.run_in_executor(None, next, iterator, None)
                    if chunk is None:
                        break
                    yield chunk
                    if await request.is_disconnected():
                        break
            finally:
                close = getattr(iterator, "close", None)
                if callable(close):
                    close()

        return StreamingResponse(
            generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"},
        )

    @app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
    async def api_any(request: Request, path: str):
        full_path = request.url.path
        if full_path == "/api/config":
            if request.method != "GET":
                return JSONResponse({"error": "Method not allowed."}, status_code=405)
            return JSONResponse({"authMode": "local", "streamUrl": "/stream", "region": "local"})
        # Local stand-in for a pre-signed S3 PUT.
        if path.startswith("local-uploads/") and request.method == "PUT":
            key = path[len("local-uploads/"):]
            data = await request.body()
            if len(data) > 10 * 1024 * 1024 + 1:
                return JSONResponse({"error": "PDF files must be 10 MB or smaller."}, status_code=413)
            try:
                blobs.put_bytes(key, data, "application/pdf")
            except ValueError:
                return JSONResponse({"error": "Invalid storage key."}, status_code=400)
            return JSONResponse({"ok": True})
        if path.startswith("files/") and request.method == "GET":
            key = path[len("files/"):]
            try:
                data = blobs.get_bytes(key)
            except (BlobMissing, ValueError):
                return JSONResponse({"error": "File not found."}, status_code=404)
            name = request.query_params.get("download") or key.rsplit("/", 1)[-1]
            media = "application/pdf" if key.lower().endswith(".pdf") else "text/plain; charset=utf-8"
            headers = {"Content-Disposition": f'attachment; filename="{name}"'} if request.query_params.get("download") else {}
            return Response(content=data, media_type=media, headers=headers)
        if full_path == "/api/local-uploads":
            return JSONResponse({"error": "Upload key is required."}, status_code=400)
        try:
            body = await _body(request)
            status, payload = dispatch(service, OWNER, request.method, full_path, dict(request.query_params), body)
            return JSONResponse(payload or {}, status_code=status)
        except ApiError as exc:
            return JSONResponse({"error": exc.message}, status_code=exc.status)
        except d.DomainError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        except StoreConflict:
            return JSONResponse({"error": "The record changed concurrently. Refresh and try again."}, status_code=409)
        except Exception as exc:
            print(json.dumps({"level": "ERROR", "event": "local_api_unhandled", "path": path, "error": type(exc).__name__}))
            return JSONResponse({"error": "Unexpected server error."}, status_code=500)

    static_path = Path(static_dir or Path(__file__).resolve().parent.parent / "web" / "dist")
    if static_path.is_dir() and (static_path / "index.html").is_file():
        app.mount("/", StaticFiles(directory=str(static_path), html=True), name="web")
    else:

        @app.get("/", response_class=HTMLResponse)
        async def placeholder():
            return HTMLResponse(
                "<!doctype html><html><body style='font-family:system-ui;padding:40px;background:#f6f2e8;color:#17231f'>"
                "<h1>BidDesk backend is running</h1><p>The frontend has not been built yet. Run "
                "<code>npm --prefix web install &amp;&amp; npm --prefix web run build</code>, or use "
                "<code>npm --prefix web run dev</code> during development.</p></body></html>"
            )

    return app


def main() -> None:
    import uvicorn

    service, blobs, _engine = build_local_service(
        delay=float(os.getenv("LOCAL_AGENT_DELAY", "0.45")),
        persistent=os.getenv("BIDDESK_EPHEMERAL", "") != "1",
    )
    app = create_app(service, blobs)
    port = int(os.getenv("PORT", "8000"))
    print(f"BidDesk local demo: http://127.0.0.1:{port}")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
