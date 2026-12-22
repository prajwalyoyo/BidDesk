"""Step Functions worker Lambda handlers.

Each state delegates to the same TurnEngine methods the local all-in-one runner
uses. The state machine owns retries, branching and the bounded round loop.
"""

from __future__ import annotations

import json
import os

_service = None
_engine = None


def _get_engine():
    global _service, _engine
    if _engine is None:
        from backend.aws import service_from_env
        from backend.turns import TurnEngine

        _service = service_from_env()
        _engine = TurnEngine(_service)
    return _engine


def set_engine_for_tests(engine):
    global _engine
    _engine = engine


def _run_id(event) -> str:
    if not isinstance(event, dict) or not isinstance(event.get("runId"), str):
        raise ValueError("runId is required")
    return event["runId"]


def plan(event, context):
    return _get_engine().plan(_run_id(event))


def prepare_round(event, context):
    return _get_engine().prepare_round(_run_id(event))


def invoke_buyer(event, context):
    return _get_engine().invoke_buyer(_run_id(event))


def check_buyer(event, context):
    return _get_engine().check_buyer(_run_id(event))


def invoke_supplier(event, context):
    return _get_engine().invoke_supplier(_run_id(event))


def check_supplier(event, context):
    return _get_engine().check_supplier(_run_id(event))


def summarize(event, context):
    return _get_engine().summarize(_run_id(event))


def fail_run(event, context):
    rid = _run_id(event)
    print(json.dumps({"level": "ERROR", "event": "workflow_task_failed", "runId": rid}))
    return _get_engine().fail(rid)
