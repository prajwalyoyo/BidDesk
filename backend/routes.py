"""Transport-neutral API routing shared by the Lambda handler and local server."""

from __future__ import annotations

import re
from urllib.parse import unquote

from backend.errors import ApiError

ROUTES = [
    ("conversations", re.compile(r"^/api/conversations/?$")),
    ("conversation", re.compile(r"^/api/conversations/([^/]+)/?$")),
    ("messages", re.compile(r"^/api/conversations/([^/]+)/messages/?$")),
    ("uploads", re.compile(r"^/api/conversations/([^/]+)/uploads/?$")),
    ("extract", re.compile(r"^/api/conversations/([^/]+)/uploads/([^/]+)/extract/?$")),
    ("confirm", re.compile(r"^/api/conversations/([^/]+)/uploads/([^/]+)/confirm/?$")),
    ("simulation", re.compile(r"^/api/conversations/([^/]+)/quotes/([^/]+)/simulation/?$")),
    ("run", re.compile(r"^/api/runs/([^/]+)/?$")),
    ("decision", re.compile(r"^/api/runs/([^/]+)/decision/?$")),
    ("report", re.compile(r"^/api/runs/([^/]+)/report/?$")),
]


def dispatch(service, owner: str, method: str, path: str, query: dict | None, body) -> tuple[int, dict]:
    """Dispatch one authenticated API request. Raises ApiError on expected failures."""
    query = query or {}
    match_name, match = None, None
    for name, pattern in ROUTES:
        found = pattern.match(path)
        if found:
            match_name, match = name, found
            break
    if not match:
        raise ApiError(404, "Endpoint not found.")
    groups = [unquote(group) for group in match.groups()]
    method = method.upper()
    body = body if isinstance(body, dict) else {}

    if match_name == "conversations":
        if method == "GET":
            return 200, {"conversations": service.list_conversations(owner)}
        if method == "POST":
            return 201, {"conversation": service.create_conversation(owner, body.get("title"))}
        raise ApiError(405, "Method not allowed.")

    if match_name == "conversation":
        cid = groups[0]
        if method == "GET":
            try:
                after = int(query.get("after") or 0)
            except (TypeError, ValueError):
                after = 0
            return 200, service.get_conversation_detail(owner, cid, after=max(0, after))
        if method == "DELETE":
            service.delete_conversation(owner, cid)
            return 200, {"deleted": True}
        raise ApiError(405, "Method not allowed.")

    if match_name == "messages":
        if method != "POST":
            raise ApiError(405, "Method not allowed.")
        data = body
        text = data.get("text")
        if not isinstance(text, str):
            raise ApiError(400, "Message text is required.")
        return 202, service.post_message(owner, groups[0], text, data.get("idempotencyKey"))

    if match_name == "uploads":
        if method != "POST":
            raise ApiError(405, "Method not allowed.")
        filename = body.get("filename")
        if not isinstance(filename, str):
            raise ApiError(400, "A PDF filename is required.")
        content_type = body.get("contentType")
        return 201, service.create_upload(owner, groups[0], filename, content_type if isinstance(content_type, str) else None)

    if match_name == "extract":
        if method != "POST":
            raise ApiError(405, "Method not allowed.")
        return 200, service.extract_upload(owner, groups[0], groups[1])

    if match_name == "confirm":
        if method != "POST":
            raise ApiError(405, "Method not allowed.")
        auto = body.get("autoAnalyze", True)
        if not isinstance(auto, bool):
            raise ApiError(400, "autoAnalyze must be true or false.")
        if isinstance(body.get("quote"), dict):
            quote = body["quote"]
        else:
            quote = {key: value for key, value in body.items() if key != "autoAnalyze"}
        return 201, service.confirm_upload(owner, groups[0], groups[1], quote, auto_analyze=auto)

    if match_name == "simulation":
        cid, quote_id = groups
        if method == "GET":
            return 200, service.get_simulation_profile(owner, cid, quote_id)
        if method == "PUT":
            patch = body.get("profile") if isinstance(body.get("profile"), dict) else body
            return 200, service.save_simulation_profile(owner, cid, quote_id, patch)
        raise ApiError(405, "Method not allowed.")

    if match_name == "run":
        if method != "GET":
            raise ApiError(405, "Method not allowed.")
        return 200, {"run": service.get_run_for_owner(owner, groups[0])}

    if match_name == "decision":
        if method != "POST":
            raise ApiError(405, "Method not allowed.")
        return 200, service.decide_run(owner, groups[0], body)

    if match_name == "report":
        if method != "GET":
            raise ApiError(405, "Method not allowed.")
        return 200, service.report_url(owner, groups[0], str(query.get("kind") or "draft"))

    raise ApiError(404, "Endpoint not found.")
