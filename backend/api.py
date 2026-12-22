"""API Gateway REST Lambda handler (ZIP deployment, Cognito authorizer)."""

from __future__ import annotations

import base64
import json
import os

from biddesk_core import domain as d
from backend.errors import ApiError
from backend.routes import dispatch
from backend.store import StoreConflict

_service = None


def _get_service():
    global _service
    if _service is None:
        from backend.aws import service_from_env

        _service = service_from_env()
    return _service


def set_service_for_tests(service):
    global _service
    _service = service


def _response(status: int, payload: dict | None = None) -> dict:
    return {
        "statusCode": status,
        "headers": {
            "Content-Type": "application/json; charset=utf-8",
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
        },
        "body": json.dumps(payload or {}, ensure_ascii=False),
    }


def handler(event, context):
    """Lambda entrypoint."""
    service = _get_service()
    request_id = getattr(context, "aws_request_id", "local")
    method = (event.get("httpMethod") or "GET").upper()
    path = event.get("path") or ""
    if path == "/api/config" and method == "GET":
        return _response(200, {"authMode": os.getenv("AUTH_MODE", "cognito"), "streamUrl": "/stream"})
    try:
        claims = (((event.get("requestContext") or {}).get("authorizer") or {}).get("claims") or {})
        owner = claims.get("sub")
        if not owner:
            return _response(401, {"error": "Authentication is required."})
        raw_body = event.get("body")
        if event.get("isBase64Encoded") and raw_body:
            raw_body = base64.b64decode(raw_body).decode("utf-8")
        body = {}
        if raw_body:
            try:
                body = json.loads(raw_body)
            except (ValueError, TypeError):
                return _response(400, {"error": "Request body must be valid JSON."})
            if not isinstance(body, dict):
                return _response(400, {"error": "Request body must be a JSON object."})
        headers = {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}
        if "idempotencyKey" not in body and headers.get("idempotency-key"):
            body["idempotencyKey"] = headers["idempotency-key"]
        status, payload = dispatch(service, owner, method, path, event.get("queryStringParameters") or {}, body)
        return _response(status, payload)
    except ApiError as exc:
        return _response(exc.status, {"error": exc.message})
    except d.DomainError as exc:
        return _response(400, {"error": str(exc)})
    except StoreConflict:
        return _response(409, {"error": "The record changed concurrently. Refresh and try again."})
    except Exception as exc:
        print(json.dumps({"level": "ERROR", "event": "api_unhandled", "requestId": request_id, "path": path, "error": type(exc).__name__}))
        return _response(500, {"error": "Unexpected server error."})
