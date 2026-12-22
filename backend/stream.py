"""SSE relay Lambda for CloudFront -> Lambda Function URL response streaming.

The relay validates the caller's Cognito access token, verifies conversation
ownership, then tails the DynamoDB event log with the service layer. API Gateway
is deliberately not in this path because it cannot hold a streaming Lambda
response open for a multi-round negotiation.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time

from backend.errors import ApiError

SSE_HEADERS = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
    "X-Content-Type-Options": "nosniff",
    "Connection": "keep-alive",
}
JSON_HEADERS = {"Content-Type": "application/json; charset=utf-8", "Cache-Control": "no-store"}

_service = None
_owner_cache: dict[str, tuple[str, float]] = {}

try:  # Present only in the Lambda Python runtime.
    from awslambda import HttpResponseStream, streamifyResponse
except Exception:  # pragma: no cover - exercised by local tests/import checks
    HttpResponseStream = None
    streamifyResponse = None


def _get_service():
    global _service
    if _service is None:
        from backend.aws import service_from_env

        _service = service_from_env()
    return _service


def set_service_for_tests(service):
    global _service
    _service = service


def _b64url_decode(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def decode_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("not a JWT")
    return json.loads(_b64url_decode(parts[1]).decode("utf-8"))


def owner_from_access_token(token: str) -> str:
    """Validate a Cognito access token with GetUser and return its stable sub claim.

    Cognito performs signature, expiry and revocation checks in GetUser, so the
    relay does not need the user-pool client id or a JWT verification library.
    """
    if not isinstance(token, str) or len(token) < 20:
        raise ValueError("missing access token")
    digest = hashlib.sha256(token.encode("utf-8")).hexdigest()
    cached = _owner_cache.get(digest)
    if cached and cached[1] > time.monotonic():
        return cached[0]
    import boto3

    client = boto3.client("cognito-idp", region_name=os.getenv("AWS_REGION") or os.getenv("AWS_DEFAULT_REGION") or "us-east-1")
    client.get_user(AccessToken=token)
    claims = decode_jwt_payload(token)
    if claims.get("token_use") != "access":
        raise ValueError("an access token is required for streaming")
    sub = claims.get("sub")
    if not isinstance(sub, str) or not sub:
        raise ValueError("token has no subject")
    if len(_owner_cache) > 50:
        _owner_cache.clear()
    _owner_cache[digest] = (sub, time.monotonic() + 45)
    return sub


def _headers(event: dict) -> dict:
    return {str(k).lower(): v for k, v in (event.get("headers") or {}).items()}


def _stream_impl(event, context, response_stream):
    def write_json(status: int, payload: dict):
        target = response_stream
        if HttpResponseStream is not None:
            target = getattr(HttpResponseStream, "from")(response_stream, status_code=status, headers=JSON_HEADERS)
        target.write(json.dumps(payload).encode("utf-8"))

    method = (((event.get("requestContext") or {}).get("http") or {}).get("method") or "GET").upper()
    if method == "OPTIONS":
        if HttpResponseStream is not None:
            target = getattr(HttpResponseStream, "from")(response_stream, status_code=204, headers={"Cache-Control": "no-store"})
            target.write(b"")
        return
    if method != "GET":
        write_json(405, {"error": "Method not allowed."})
        return
    auth = _headers(event).get("authorization") or ""
    if not auth.lower().startswith("bearer "):
        write_json(401, {"error": "Authentication is required."})
        return
    try:
        owner = owner_from_access_token(auth.split(" ", 1)[1].strip())
    except Exception:
        write_json(401, {"error": "Your session has expired or is invalid."})
        return
    query = event.get("queryStringParameters") or {}
    cid = query.get("conversationId")
    if not isinstance(cid, str) or not cid or len(cid) > 100:
        write_json(400, {"error": "conversationId is required."})
        return
    try:
        after = max(0, int(query.get("after") or 0))
    except (TypeError, ValueError):
        write_json(400, {"error": "after must be a whole number."})
        return
    run_id = query.get("runId")
    if run_id is not None and (not isinstance(run_id, str) or len(run_id) > 100):
        write_json(400, {"error": "runId is invalid."})
        return
    service = _get_service()
    try:
        service._conv(owner, cid)
    except ApiError as exc:
        write_json(exc.status, {"error": exc.message})
        return
    target = response_stream
    if HttpResponseStream is not None:
        target = getattr(HttpResponseStream, "from")(response_stream, status_code=200, headers=SSE_HEADERS)
    for chunk in service.stream_events(owner, cid, after=after, run_id=run_id, max_seconds=840):
        target.write(chunk.encode("utf-8"))
        flush = getattr(target, "flush", None)
        if callable(flush):
            flush()


if streamifyResponse is not None:  # pragma: no cover - real Lambda runtime
    handler = streamifyResponse(_stream_impl)
else:

    def handler(event, context):  # pragma: no cover
        raise RuntimeError("Response streaming is available only in the AWS Lambda runtime")
