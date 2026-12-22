"""Shared helpers for the BidDesk test suite."""

from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from agents.biddesk_agents.simulation import simulate  # noqa: E402
from backend.blobs import LocalBlobStore  # noqa: E402
from backend.service import BidDeskService  # noqa: E402
from backend.store import MemoryStore  # noqa: E402
from backend.turns import TurnEngine  # noqa: E402

SAMPLE_REQUEST = (
    "I want to purchase 100 laptops within ₹45 lakh, delivered within 14 days. Find me the best supplier."
)
NEGOTIATE_REQUEST = "Yes, try to bring it below ₹40 lakh."
QUOTE_DIR = ROOT / "examples" / "quotes"


def quote_bytes(slug: str) -> bytes:
    return (QUOTE_DIR / f"{slug}.pdf").read_bytes()


class RecordingAgents:
    """Deterministic simulated agents with optional per-call overrides and call recording."""

    def __init__(self, override=None):
        self.calls: list[tuple[str, dict, dict]] = []
        self.override = override

    def invoke(self, role: str, payload: dict) -> dict:
        before = copy.deepcopy(payload)
        custom = self.override(role, payload) if self.override else None
        result = custom if custom is not None else simulate({"role": role, **payload})
        self.calls.append((role, payload.get("flow"), before, copy.deepcopy(result)))
        return result

    def payloads(self, role: str | None = None, flow: str | None = None) -> list[dict]:
        result = []
        for call_role, call_flow, payload, _ in self.calls:
            if role and call_role != role:
                continue
            if flow and call_flow != flow:
                continue
            result.append(payload)
        return result


class SyncLauncher:
    """Run the all-in-one local orchestration synchronously inside the calling thread."""

    def __init__(self, engine: TurnEngine):
        self.engine = engine

    def start(self, run_id: str) -> None:
        self.engine.run_turn(run_id)


class HoldLauncher:
    """Capture the run ID without executing, so tests can drive engine states manually."""

    def __init__(self):
        self.started: list[str] = []

    def start(self, run_id: str) -> None:
        self.started.append(run_id)


def make_sync_service(tmp: Path | None = None, agents: RecordingAgents | None = None):
    tmp = tmp or Path(tempfile.mkdtemp(prefix="biddesk-test-"))
    store = MemoryStore()
    blobs = LocalBlobStore(tmp / "files")
    agents = agents or RecordingAgents()
    service = BidDeskService(store, blobs, agents, private_store=store)
    engine = TurnEngine(service)
    launcher = SyncLauncher(engine)
    service.launcher = launcher
    return service, blobs, engine, store, agents, tmp


def make_hold_service(tmp: Path | None = None, agents: RecordingAgents | None = None):
    tmp = tmp or Path(tempfile.mkdtemp(prefix="biddesk-test-"))
    store = MemoryStore()
    blobs = LocalBlobStore(tmp / "files")
    agents = agents or RecordingAgents()
    service = BidDeskService(store, blobs, agents, private_store=store)
    engine = TurnEngine(service)
    launcher = HoldLauncher()
    service.launcher = launcher
    return service, blobs, engine, store, agents, launcher, tmp


def make_thread_service(tmp: Path | None = None, delay: float = 0.02):
    tmp = tmp or Path(tempfile.mkdtemp(prefix="biddesk-thread-"))
    store = MemoryStore()
    blobs = LocalBlobStore(tmp / "files")
    service = BidDeskService(store, blobs, _DelayAgents(delay), private_store=store)
    engine = TurnEngine(service)
    from backend.local import ThreadLauncher

    service.launcher = ThreadLauncher(engine)
    return service, blobs, engine, store, service.launcher, tmp


class _DelayAgents:
    def __init__(self, delay: float):
        self.delay = delay

    def invoke(self, role: str, payload: dict) -> dict:
        if self.delay:
            time.sleep(self.delay)
        return simulate({"role": role, **payload})


def cleanup(tmp: Path) -> None:
    shutil.rmtree(tmp, ignore_errors=True)


def upload_quote(service, blobs, owner: str, cid: str, slug: str, patch: dict | None = None, auto: bool = False) -> dict:
    ticket = service.create_upload(owner, cid, f"{slug}.pdf", "application/pdf")
    uid = ticket["uploadId"]
    blobs.put_bytes(f"uploads/{cid}/{uid}.pdf", quote_bytes(slug), "application/pdf")
    extracted = service.extract_upload(owner, cid, uid)
    draft = dict(extracted["quoteDraft"])
    if patch:
        draft.update(patch)
    return service.confirm_upload(owner, cid, uid, draft, auto_analyze=auto)


def start_with_requirement(service, owner: str = "owner-1"):
    conv = service.create_conversation(owner)
    cid = conv["conversationId"]
    sent = service.post_message(owner, cid, SAMPLE_REQUEST)
    return cid, sent["runId"]


def prepare_three_quotes(service, blobs, owner: str = "owner-1", *, analyze: bool = True):
    cid, first_run = start_with_requirement(service, owner)
    confirmations = []
    slugs = ["aster", "bay", "cedar"]
    for index, slug in enumerate(slugs):
        last = index == len(slugs) - 1
        confirmations.append(upload_quote(service, blobs, owner, cid, slug, auto=(last and analyze)))
    return cid, confirmations


def wait_idle(service, owner: str, cid: str, timeout: float = 12.0) -> dict:
    deadline = time.monotonic() + timeout
    detail = None
    while time.monotonic() < deadline:
        detail = service.get_conversation_detail(owner, cid)
        conv = detail["conversation"]
        if not conv.get("activeRunId"):
            return detail
        time.sleep(0.05)
    raise AssertionError("conversation did not become idle in time")


def last_run_id(detail: dict) -> str:
    for event in reversed(detail["events"]):
        if event.get("runId") and event.get("type") == "run_completed":
            return event["runId"]
    raise AssertionError("no completed run found")


def serialized_public_state(service, owner: str, cid: str) -> str:
    detail = service.get_conversation_detail(owner, cid)
    return json.dumps(detail, ensure_ascii=False, default=str)
