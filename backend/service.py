"""Application service shared by Lambda handlers, Step Functions workers and the local demo."""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timezone

from biddesk_core import domain as d
from backend.blobs import BlobMissing
from backend.errors import ApiError
from backend.pdfs import PdfError, extract_pdf_text
from backend.reporting import report_data
from backend.reports import generate_pdf
from backend.store import MemoryStore, StoreConflict, event_key

TERMINAL_EVENTS = {"run_completed", "run_awaiting_approval", "run_failed"}
DEFAULT_TITLE = "New procurement"
OWNER_PREFIX = "OWNER#"
CONV_PREFIX = "CONV#"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _compact(value):
    """Remove None-valued keys recursively so DynamoDB never sees NULL values."""
    if isinstance(value, dict):
        return {key: _compact(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [_compact(item) for item in value]
    return value


def _clean_user_text(text, maximum: int = 4000) -> str:
    if not isinstance(text, str):
        raise ApiError(400, "Message must be text.")
    cleaned = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text).strip()
    if not cleaned:
        raise ApiError(400, "Message cannot be empty.")
    if len(cleaned) > maximum:
        raise ApiError(400, f"Message must be at most {maximum} characters.")
    return d.redact_pii(cleaned)


def format_sse(event: dict) -> str:
    data = json.dumps(event, ensure_ascii=False, separators=(",", ":"))
    return f"id: {event['seq']}\nevent: {event['type']}\ndata: {data}\n\n"


class BidDeskService:
    def __init__(
        self,
        store,
        blobs,
        agents,
        launcher=None,
        private_store=None,
        embedder=None,
        memory_writer=None,
    ):
        self.store = store
        self.private = private_store or store
        self.blobs = blobs
        self.agents = agents
        self.launcher = launcher
        self.embedder = embedder
        self.memory_writer = memory_writer

    # ------------------------------------------------------------------
    # Keys and low-level helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _owner_pk(owner: str) -> str:
        return OWNER_PREFIX + owner

    @staticmethod
    def _conv_sk(cid: str) -> str:
        return CONV_PREFIX + cid

    @staticmethod
    def _conv_pk(cid: str) -> str:
        return CONV_PREFIX + cid

    @staticmethod
    def _run_pk(run_id: str) -> str:
        return "RUN#" + run_id

    @staticmethod
    def _neg_pk(neg_id: str) -> str:
        return "NEG#" + neg_id

    @staticmethod
    def _upload_sk(upload_id: str) -> str:
        return "UPLOAD#" + upload_id

    @staticmethod
    def _round_sk(number: int) -> str:
        return f"ROUND#{int(number):04d}"

    @staticmethod
    def _profile_sk() -> str:
        return "PROFILE"

    @staticmethod
    def _profile_pk(quote_id: str) -> str:
        return "SUP#" + quote_id

    def _conv(self, owner: str, cid: str) -> dict:
        item = self.store.get(self._owner_pk(owner), self._conv_sk(cid))
        if not item:
            raise ApiError(404, "Conversation not found.")
        return self._decorate_conv(item)

    @staticmethod
    def _decorate_conv(item: dict) -> dict:
        out = dict(item)
        req = d.empty_requirements()
        req.update({k: v for k, v in (out.get("requirements") or {}).items() if k in d.REQUIREMENT_KEYS})
        out["requirements"] = req
        out["quotes"] = list(out.get("quotes") or [])
        out.pop("pk", None)
        out.pop("sk", None)
        out.pop("type", None)
        return out

    def _patch_conv(self, owner: str, cid: str, changes: dict | None = None, remove=()) -> dict:
        for _ in range(6):
            raw = self.store.get(self._owner_pk(owner), self._conv_sk(cid))
            if not raw:
                raise ApiError(404, "Conversation not found.")
            version = int(raw.get("version", 0))
            updates = {**(changes or {}), "version": version + 1, "updatedAt": _now()}
            try:
                updated = self.store.update(
                    self._owner_pk(owner),
                    self._conv_sk(cid),
                    _compact(updates),
                    remove=list(remove),
                    expect={"version": version},
                )
            except StoreConflict:
                continue
            return self._decorate_conv(updated)
        raise ApiError(409, "The conversation changed concurrently. Try again.")

    def _event(self, cid: str, event_type: str, payload: dict | None = None, run_id: str | None = None) -> dict:
        item = {"type": event_type, "payload": _compact(payload or {}), "createdAt": _now()}
        if run_id:
            item["runId"] = run_id
        return self.store.append_event(cid, item)

    def _get_run(self, run_id: str) -> dict:
        item = self.store.get(self._run_pk(run_id), "META")
        if not item:
            raise ApiError(404, "Run not found.")
        return item

    def get_run_for_owner(self, owner: str, run_id: str) -> dict:
        run = self._get_run(run_id)
        if run.get("ownerId") != owner:
            raise ApiError(404, "Run not found.")
        return {k: v for k, v in run.items() if k not in ("pk", "sk", "type")}

    def _update_run(self, run_id: str, updates: dict, remove=(), expect: dict | None = None) -> dict:
        updated = self.store.update(
            self._run_pk(run_id),
            "META",
            _compact({**updates, "updatedAt": _now()}),
            remove=list(remove),
            expect=expect,
        )
        if updated is None:
            raise ApiError(404, "Run not found.")
        return updated

    def _append_terminal(self, cid: str, event_type: str, run_id: str, payload: dict | None = None) -> dict:
        return self._event(cid, event_type, payload or {}, run_id)

    def _remember(self, owner: str, cid: str, user_text: str, assistant_text: str) -> None:
        if not self.memory_writer:
            return
        try:
            self.memory_writer(actor=owner, session="conv-" + cid, user_text=user_text or "", assistant_text=assistant_text)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Conversations
    # ------------------------------------------------------------------

    def create_conversation(self, owner: str, title: str | None = None) -> dict:
        now = _now()
        cid = str(uuid.uuid4())
        if title is None:
            title = DEFAULT_TITLE
        else:
            title = d.clean_text(title, "title", 1, 80)
        item = {
            "pk": self._owner_pk(owner),
            "sk": self._conv_sk(cid),
            "type": "conversation",
            "conversationId": cid,
            "ownerId": owner,
            "title": title,
            "createdAt": now,
            "updatedAt": now,
            "version": 1,
            "requirements": {},
            "quotes": [],
            "phase": "collecting",
            "messageCount": 0,
        }
        self.store.put(item)
        return self._decorate_conv(item)

    def list_conversations(self, owner: str) -> list[dict]:
        rows = self.store.query(self._owner_pk(owner), sk_prefix="CONV#", ascending=False)
        out = [self._decorate_conv(row) for row in rows if row.get("type") == "conversation"]
        out.sort(key=lambda item: item.get("updatedAt") or "", reverse=True)
        return [
            {
                "conversationId": item["conversationId"],
                "title": item.get("title") or DEFAULT_TITLE,
                "phase": item.get("phase") or "collecting",
                "updatedAt": item.get("updatedAt"),
                "createdAt": item.get("createdAt"),
                "activeRunId": item.get("activeRunId"),
                "pendingApproval": bool(item.get("pendingApproval")),
                "quoteCount": len(item.get("quotes") or []),
            }
            for item in out
        ]

    def get_conversation_detail(self, owner: str, cid: str, after: int = 0) -> dict:
        conv = self._conv(owner, cid)
        events = self.store.query(
            self._conv_pk(cid), sk_prefix="EVT#", sk_gt=event_key(max(0, int(after))), ascending=True
        )
        return {"conversation": conv, "events": events}

    def delete_conversation(self, owner: str, cid: str) -> None:
        conv = self._conv(owner, cid)
        if conv.get("activeRunId"):
            raise ApiError(409, "Wait for the active run to finish before deleting this conversation.")
        events = self.store.query(self._conv_pk(cid), sk_prefix="EVT#", ascending=True)
        self.store.delete(self._owner_pk(owner), self._conv_sk(cid))
        for event in events:
            self.store.delete(event["pk"], event["sk"])

    def _idle(self, conv: dict) -> None:
        if conv.get("activeRunId"):
            raise ApiError(409, "The agents are still working on this conversation. Wait for the current response.")
        if conv.get("pendingApproval"):
            raise ApiError(409, "Approve, reject, or request changes to the pending offer before sending another message.")

    def _launch(self, run_id: str) -> None:
        if not self.launcher:
            raise ApiError(503, "No workflow launcher is configured.")
        self.launcher.start(run_id)

    def _fail_run_without_engine(self, run_id: str, reason: str) -> None:
        try:
            run = self._get_run(run_id)
            cid, owner = run["conversationId"], run["ownerId"]
            self._update_run(run_id, {"status": "failed", "error": {"code": reason, "message": "The workflow could not be started."}})
            conv = self.store.get(self._owner_pk(owner), self._conv_sk(cid))
            remove = ["activeRunId"] if conv and conv.get("activeRunId") == run_id else []
            self._patch_conv(owner, cid, {"phase": "quotes_ready" if conv and conv.get("quotes") else "collecting"}, remove=remove)
            self._append_terminal(cid, "run_failed", run_id, {"runId": run_id, "error": "The agent workflow could not be started."})
        except Exception:
            pass

    def _start_launch(self, run_id: str) -> None:
        try:
            self._launch(run_id)
        except ApiError as exc:
            self._fail_run_without_engine(run_id, "WORKFLOW_START_FAILED")
            if exc.status == 503:
                raise
            raise ApiError(503, "The agent workflow could not be started. Please try again.") from exc
        except Exception as exc:
            self._fail_run_without_engine(run_id, "WORKFLOW_START_FAILED")
            raise ApiError(503, "The agent workflow could not be started. Please try again.") from exc

    def post_message(self, owner: str, cid: str, text: str, idempotency_key: str | None = None) -> dict:
        conv = self._conv(owner, cid)
        if idempotency_key:
            if not isinstance(idempotency_key, str) or not 1 <= len(idempotency_key) <= 100:
                raise ApiError(400, "Invalid idempotency key.")
            if conv.get("lastMessageKey") == idempotency_key and conv.get("lastRunId"):
                return {
                    "runId": conv["lastRunId"],
                    "activeRunId": conv.get("activeRunId"),
                    "conversation": conv,
                }
        self._idle(conv)
        cleaned = _clean_user_text(text)
        run_id = str(uuid.uuid4())
        now = _now()
        title = conv.get("title") or DEFAULT_TITLE
        message_count = int(conv.get("messageCount") or 0)
        if message_count == 0 or title == DEFAULT_TITLE:
            title = cleaned[:60] + ("…" if len(cleaned) > 60 else "")
        # Create the run first so the workflow can load it immediately after launch.
        self.store.put(
            _compact(
                {
                    "pk": self._run_pk(run_id),
                    "sk": "META",
                    "type": "run",
                    "runId": run_id,
                    "ownerId": owner,
                    "conversationId": cid,
                    "kind": "message",
                    "trigger": "message",
                    "status": "QUEUED",
                    "userText": cleaned,
                    "createdAt": now,
                    "updatedAt": now,
                    "output": {},
                }
            )
        )
        changes = {
            "activeRunId": run_id,
            "lastRunId": run_id,
            "messageCount": message_count + 1,
            "title": title,
            "phase": conv_phase_for(conv),
        }
        if idempotency_key:
            changes["lastMessageKey"] = idempotency_key
        conv = self._patch_conv(owner, cid, changes)
        self._event(cid, "user_message", {"content": cleaned, "role": "user"}, run_id)
        self._event(cid, "run_started", {"runId": run_id, "kind": "message"}, run_id)
        self._start_launch(run_id)
        return {"runId": run_id, "activeRunId": run_id, "conversation": self._conv(owner, cid)}

    def _start_internal_run(self, owner: str, cid: str, trigger: str, kind: str = "message", negotiation_id: str | None = None, user_text: str | None = None) -> dict:
        run_id = str(uuid.uuid4())
        current = self._conv(owner, cid)
        now = _now()
        item = {
            "pk": self._run_pk(run_id),
            "sk": "META",
            "type": "run",
            "runId": run_id,
            "ownerId": owner,
            "conversationId": cid,
            "kind": kind,
            "trigger": trigger,
            "status": "QUEUED",
            "createdAt": now,
            "updatedAt": now,
            "output": {},
        }
        if negotiation_id:
            item["negotiationId"] = negotiation_id
        if user_text:
            item["userText"] = user_text
        self.store.put(_compact(item))
        phase = "negotiating" if kind == "negotiation" else conv_phase_for(current)
        self._patch_conv(owner, cid, {"activeRunId": run_id, "lastRunId": run_id, "phase": phase})
        self._append_terminal(cid, "run_started", run_id, {"runId": run_id, "kind": kind})
        self._start_launch(run_id)
        return {"runId": run_id, "conversation": self._conv(owner, cid)}

    def complete_run_with_message(
        self,
        run_id: str,
        text: str,
        *,
        metadata: dict | None = None,
        phase: str | None = None,
        memory_user_text: str | None = None,
    ) -> dict:
        run = self._get_run(run_id)
        cid, owner = run["conversationId"], run["ownerId"]
        payload = {"content": text, "role": "assistant"}
        if metadata:
            payload["metadata"] = metadata
        self._event(cid, "assistant_message", payload, run_id)
        self._remember(owner, cid, memory_user_text or run.get("userText") or run.get("trigger") or "", text)
        conv_raw = self.store.get(self._owner_pk(owner), self._conv_sk(cid))
        remove = ["activeRunId"] if conv_raw and conv_raw.get("activeRunId") == run_id else []
        if phase is None:
            phase = "quotes_ready" if conv_raw and conv_raw.get("quotes") else "collecting"
        conv = self._patch_conv(owner, cid, {"phase": phase}, remove=remove)
        output = {"summary": text}
        if metadata:
            output.update({k: v for k, v in metadata.items() if k in ("analysis", "sources")})
        self._update_run(run_id, {"status": "completed", "output": output})
        self._append_terminal(cid, "run_completed", run_id, {"runId": run_id, "kind": run.get("kind", "message")})
        return self._get_run(run_id)

    # ------------------------------------------------------------------
    # Event streaming
    # ------------------------------------------------------------------

    def stream_events(self, owner: str, cid: str, after: int = 0, run_id: str | None = None, max_seconds: int = 840):
        """Yield formatted SSE chunks for conversation events after a sequence cursor."""
        try:
            self._conv(owner, cid)
        except ApiError:
            yield 'event: stream_error\ndata: {"error":"Conversation not found"}\n\n'
            return
        cursor = max(0, int(after or 0))
        started = time.monotonic()
        last_beat = started
        while time.monotonic() - started < max_seconds:
            rows = self.store.query(
                self._conv_pk(cid), sk_prefix="EVT#", sk_gt=event_key(cursor), ascending=True, consistent=True
            )
            for event in rows:
                seq = int(event.get("seq") or 0)
                if seq <= cursor:
                    continue
                cursor = seq
                yield format_sse(event)
                if event.get("type") in TERMINAL_EVENTS and (not run_id or event.get("runId") == run_id):
                    return
            now = time.monotonic()
            if now - last_beat >= 10:
                yield ": keep-alive\n\n"
                last_beat = now
            if not rows:
                time.sleep(0.35)

    # ------------------------------------------------------------------
    # Uploads, extraction and confirmed quotes
    # ------------------------------------------------------------------

    def _get_upload(self, owner: str, cid: str, upload_id: str) -> dict:
        item = self.store.get(self._owner_pk(owner), self._upload_sk(upload_id))
        if not item or item.get("conversationId") != cid:
            raise ApiError(404, "Upload not found.")
        return item

    def create_upload(self, owner: str, cid: str, filename: str, content_type: str | None = None) -> dict:
        conv = self._conv(owner, cid)
        self._idle(conv)
        name = d.clean_text(filename, "filename", 1, 160)
        if not name.lower().endswith(".pdf"):
            raise ApiError(400, "Only PDF quotation files are accepted.")
        if content_type and "pdf" not in content_type.lower():
            raise ApiError(400, "Only PDF quotation files are accepted.")
        upload_id = str(uuid.uuid4())
        key = f"uploads/{cid}/{upload_id}.pdf"
        now = _now()
        item = {
            "pk": self._owner_pk(owner),
            "sk": self._upload_sk(upload_id),
            "type": "upload",
            "uploadId": upload_id,
            "conversationId": cid,
            "ownerId": owner,
            "filename": name,
            "key": key,
            "status": "created",
            "createdAt": now,
            "updatedAt": now,
            "version": 1,
        }
        self.store.put(item)
        signed = self.blobs.presigned_put(key, "application/pdf", 300)
        return {
            "uploadId": upload_id,
            "uploadUrl": signed["url"],
            "method": signed["method"],
            "headers": signed["headers"],
            "expiresIn": signed["expiresIn"],
        }

    def extract_upload(self, owner: str, cid: str, upload_id: str) -> dict:
        conv = self._conv(owner, cid)
        self._idle(conv)
        upload = self._get_upload(owner, cid, upload_id)
        if upload.get("status") == "confirmed":
            raise ApiError(409, "This quotation has already been confirmed.")
        try:
            data = self.blobs.get_bytes(upload["key"])
        except BlobMissing as exc:
            raise ApiError(400, "Upload the PDF file before extracting it.") from exc
        try:
            text, pages = extract_pdf_text(data)
        except PdfError as exc:
            raise ApiError(400, str(exc)) from exc
        redacted = d.redact_pii(text)
        text_key = f"texts/{cid}/{upload_id}.txt"
        self.blobs.put_bytes(text_key, redacted.encode("utf-8"), "text/plain; charset=utf-8")
        try:
            result = self.agents.invoke(
                "assistant",
                {
                    "flow": "extract_quote",
                    "role": "assistant",
                    "text": redacted[:18000],
                    "filename": upload["filename"],
                    "conversationId": cid,
                },
            )
        except Exception as exc:
            raise ApiError(502, "The quotation could not be extracted by the agent. You can try again.") from exc
        raw_quote = result.get("quote") if isinstance(result, dict) else None
        if not isinstance(raw_quote, dict):
            raise ApiError(502, "The extraction agent returned an unexpected result. Please try again.")
        try:
            draft = d.clean_quote_draft(raw_quote, strict=False)
        except d.DomainError as exc:
            raise ApiError(502, "The extracted quotation could not be read. Please try again.") from exc
        updated = self.store.update(
            self._owner_pk(owner),
            self._upload_sk(upload_id),
            {
                "status": "extracted",
                "textKey": text_key,
                "pages": pages,
                "quoteDraft": draft,
                "updatedAt": _now(),
                "version": int(upload.get("version", 1)) + 1,
            },
            expect={"version": int(upload.get("version", 1))},
        )
        return {"uploadId": upload_id, "status": "extracted", "pages": pages, "quoteDraft": draft}

    def confirm_upload(self, owner: str, cid: str, upload_id: str, quote_input: dict, auto_analyze: bool = True) -> dict:
        conv = self._conv(owner, cid)
        self._idle(conv)
        upload = self._get_upload(owner, cid, upload_id)
        if upload.get("status") == "confirmed":
            raise ApiError(409, "This quotation has already been confirmed.")
        quote_id = str(uuid.uuid4())
        try:
            quote = d.validate_quote(quote_input, quote_id=quote_id, source_upload_id=upload_id)
        except d.DomainError as exc:
            raise ApiError(400, str(exc)) from exc
        if any(d.supplier_key(existing["supplier"]) == d.supplier_key(quote["supplier"]) for existing in conv["quotes"]):
            raise ApiError(409, f"A confirmed quotation from {quote['supplier']} already exists in this conversation.")
        new_quotes = list(conv["quotes"]) + [quote]
        current = self._patch_conv(owner, cid, {"quotes": new_quotes, "phase": "quotes_ready" if conv.get("requirements") else "collecting"})
        self.store.update(
            self._owner_pk(owner),
            self._upload_sk(upload_id),
            {"status": "confirmed", "quoteId": quote_id, "updatedAt": _now(), "version": int(upload.get("version", 1)) + 1},
            expect={"version": int(upload.get("version", 1))},
        )
        self._event(cid, "quote_confirmed", {"quote": quote}, None)
        active_run = None
        if auto_analyze and d.requirements_ready(current.get("requirements")) and not current.get("activeRunId"):
            started = self._start_internal_run(owner, cid, "quotes_confirmed")
            active_run = started["runId"]
            current = self._conv(owner, cid)
        return {"quote": quote, "conversation": current, "activeRunId": active_run}

    # ------------------------------------------------------------------
    # Supplier simulation profile (private to the buyer/operator and supplier agent)
    # ------------------------------------------------------------------

    def _quote(self, conv: dict, quote_id: str) -> dict:
        for quote in conv.get("quotes") or []:
            if quote.get("quoteId") == quote_id:
                return quote
        raise ApiError(404, "Quotation not found.")

    def _base_qty(self, conv: dict, quote: dict) -> int:
        qty = conv.get("requirements", {}).get("quantity")
        if qty and 1 <= qty <= quote["quantity"]:
            return qty
        return quote["quantity"]

    def _profile_default_or_saved(self, conv: dict, quote: dict) -> dict:
        base_qty = self._base_qty(conv, quote)
        saved = self.private.get(self._profile_pk(quote["quoteId"]), self._profile_sk())
        if saved and saved.get("baseQty") == base_qty and saved.get("quotedUnit") == quote["unit"]:
            return saved
        overrides = {}
        if saved:
            overrides = d.profile_overrides(saved)
        try:
            profile = d.make_supplier_profile(quote, base_qty, overrides)
        except d.DomainError:
            profile = d.make_supplier_profile(quote, base_qty, None)
        return profile

    def get_simulation_profile(self, owner: str, cid: str, quote_id: str) -> dict:
        conv = self._conv(owner, cid)
        quote = self._quote(conv, quote_id)
        return {"quoteId": quote_id, "supplier": quote["supplier"], "profile": self._profile_default_or_saved(conv, quote)}

    def save_simulation_profile(self, owner: str, cid: str, quote_id: str, patch: dict) -> dict:
        conv = self._conv(owner, cid)
        self._idle(conv)
        quote = self._quote(conv, quote_id)
        if conv.get("phase") == "negotiating":
            raise ApiError(409, "Simulation settings cannot be changed while a negotiation is running.")
        profile = self._profile_default_or_saved(conv, quote)
        try:
            updated = d.update_supplier_profile(profile, patch)
        except d.DomainError as exc:
            raise ApiError(400, str(exc)) from exc
        stored = {
            "pk": self._profile_pk(quote_id),
            "sk": self._profile_sk(),
            "type": "supplier_profile",
            **{k: v for k, v in updated.items() if k != "pk" and k != "sk"},
            "updatedAt": _now(),
            "updatedBy": owner,
        }
        self.private.put(stored)
        return {"quoteId": quote_id, "supplier": quote["supplier"], "profile": updated}

    def ensure_profile(self, conv: dict, quote: dict) -> dict:
        """Return the profile used for a negotiation, persisting defaults if needed."""
        profile = self._profile_default_or_saved(conv, quote)
        profile["quoteId"] = quote["quoteId"]
        profile["supplier"] = quote["supplier"]
        stored = self.private.get(self._profile_pk(quote["quoteId"]), self._profile_sk())
        if (
            not stored
            or stored.get("baseQty") != profile.get("baseQty")
            or stored.get("quotedUnit") != quote["unit"]
            or stored.get("quotedAvailability") != quote["quantity"]
        ):
            self.private.put(
                {
                    "pk": self._profile_pk(quote["quoteId"]),
                    "sk": self._profile_sk(),
                    "type": "supplier_profile",
                    **{k: v for k, v in profile.items() if k not in ("pk", "sk")},
                    "updatedAt": _now(),
                }
            )
        return profile

    # ------------------------------------------------------------------
    # Negotiation records
    # ------------------------------------------------------------------

    def get_negotiation(self, neg_id: str) -> dict:
        item = self.store.get(self._neg_pk(neg_id), "META")
        if not item:
            raise ApiError(404, "Negotiation not found.")
        return item

    def get_rounds(self, neg_id: str) -> list[dict]:
        return self.store.query(self._neg_pk(neg_id), sk_prefix="ROUND#", ascending=True)

    def get_round(self, neg_id: str, number: int) -> dict | None:
        return self.store.get(self._neg_pk(neg_id), self._round_sk(number))

    def save_round(self, neg_id: str, number: int, item: dict) -> dict:
        stored = {"pk": self._neg_pk(neg_id), "sk": self._round_sk(number), **item, "updatedAt": _now()}
        return self.store.put(stored)

    def create_negotiation(self, run: dict, conv: dict, quote: dict, req: dict, target_total: int, quantity_max: int | None, revision_of: str | None = None) -> dict:
        owner, cid, run_id = run["ownerId"], run["conversationId"], run["runId"]
        profile = self.ensure_profile(conv, quote)
        qmax = quantity_max if quantity_max is not None else min(quote["quantity"], int(req["quantity"] * 1.1 + 0.999999))
        qmax = max(req["quantity"], min(qmax, quote["quantity"]))
        if target_total > req["budget"]:
            raise d.DomainError("target cannot exceed the approved budget ceiling")
        mandate = d.make_mandate(req, quote, int(target_total), int(qmax), profile)
        neg_id = str(uuid.uuid4())
        now = _now()
        item = {
            "pk": self._neg_pk(neg_id),
            "sk": "META",
            "type": "negotiation",
            "negotiationId": neg_id,
            "ownerId": owner,
            "conversationId": cid,
            "runId": run_id,
            "supplier": quote["supplier"],
            "quoteId": quote["quoteId"],
            "initialQuote": quote,
            "mandate": mandate,
            "status": "running",
            "round": 0,
            "createdAt": now,
            "updatedAt": now,
        }
        if revision_of:
            item["revisionOf"] = revision_of
        self.store.put(_compact(item))
        return item

    def update_negotiation(self, neg_id: str, updates: dict, remove=(), expect: dict | None = None) -> dict:
        updated = self.store.update(
            self._neg_pk(neg_id), "META", _compact({**updates, "updatedAt": _now()}), remove=list(remove), expect=expect
        )
        if updated is None:
            raise ApiError(404, "Negotiation not found.")
        return updated

    # ------------------------------------------------------------------
    # Reports and approval decisions
    # ------------------------------------------------------------------

    def _report_bytes(self, conv: dict, neg: dict, kind: str, *, summary: str = "", sources: list[dict] | None = None, decision: dict | None = None) -> bytes:
        rounds = self.get_rounds(neg["negotiationId"])
        data = report_data(conv, neg, rounds, kind=kind, summary=summary, sources=sources, decision=decision)
        return generate_pdf(data)

    def report_url(self, owner: str, run_id: str, kind: str) -> dict:
        if kind not in ("draft", "final"):
            raise ApiError(400, "Report kind must be draft or final.")
        run = self._get_run(run_id)
        if run.get("ownerId") != owner:
            raise ApiError(404, "Run not found.")
        output = run.get("output") or {}
        key = output.get("draftReportKey" if kind == "draft" else "finalReportKey")
        if not key:
            raise ApiError(404, "That report is not available yet.")
        filename = f"BidDesk-{kind}-{run_id[:8]}.pdf"
        return {"url": self.blobs.presigned_get(key, filename), "filename": filename}

    def decide_run(self, owner: str, run_id: str, body: dict) -> dict:
        if not isinstance(body, dict):
            raise ApiError(400, "Decision body must be an object.")
        decision = body.get("decision")
        if decision not in ("approve", "reject", "revise"):
            raise ApiError(400, "Decision must be approve, reject or revise.")
        comment = body.get("comment") or ""
        if not isinstance(comment, str) or len(comment) > 500:
            raise ApiError(400, "Comment must be at most 500 characters.")
        comment = d.redact_pii(comment.strip())
        run = self._get_run(run_id)
        if run.get("ownerId") != owner or not run.get("negotiationId"):
            raise ApiError(404, "Approval request not found.")
        if run.get("status") != "awaiting_approval":
            raise ApiError(409, "This approval request has already been decided or is not awaiting approval.")
        neg_id = run.get("negotiationId") or body.get("negotiationId")
        neg = self.get_negotiation(neg_id)
        conv = self._conv(owner, neg["conversationId"])
        now = _now()
        outcome = neg.get("outcome") or {}

        if decision == "revise":
            return self._revise(owner, run_id, run, neg, conv, body, comment)

        if decision == "approve" and (outcome.get("status") != "accepted" or outcome.get("finalTotal") is None):
            raise ApiError(409, "There is no accepted offer to approve. Request revised terms or reject.")

        decided = {"decision": decision, "comment": comment, "decidedAt": now, "decidedBy": owner}
        pdf = self._report_bytes(
            conv,
            neg,
            "final",
            summary=(run.get("output") or {}).get("summary", ""),
            sources=(run.get("output") or {}).get("sources") or [],
            decision=decided,
        )
        report_key = f"reports/{neg_id}/{run_id}-final.pdf"
        new_run_status = "approved" if decision == "approve" else "rejected"
        try:
            updated_run = self._update_run(
                run_id,
                {
                    "status": new_run_status,
                    "output": {
                        **(run.get("output") or {}),
                        "decision": decided,
                        "finalReportKey": report_key,
                    },
                },
                expect={"status": "awaiting_approval"},
            )
        except StoreConflict as exc:
            raise ApiError(409, "This approval request has already been decided.") from exc
        self.blobs.put_bytes(report_key, pdf, "application/pdf")
        new_neg_status = "approved" if decision == "approve" else "rejected"
        self.update_negotiation(neg_id, {"status": new_neg_status, "decision": decided})
        self._patch_conv(
            owner,
            neg["conversationId"],
            {"phase": new_neg_status},
            remove=["pendingApproval"],
        )
        self._event(
            neg["conversationId"],
            "approval_recorded",
            {"runId": run_id, "negotiationId": neg_id, "decision": decision, "comment": comment, "decidedAt": now},
            run_id,
        )
        if decision == "approve":
            final_total = outcome.get("finalTotal")
            content = (
                f"Approved. The simulated offer of {d.format_inr(final_total)} from {neg['supplier']} is recorded as your decision. "
                "The final approval report is ready to download. No purchase order has been placed."
            )
        else:
            content = (
                "Rejected. Your decision has been recorded and the final report is ready to download. "
                "Nothing has been ordered or sent to a supplier."
            )
        self._event(
            neg["conversationId"],
            "assistant_message",
            {"content": content, "role": "assistant", "metadata": {"report": {"kind": "final", "runId": run_id}, "decision": decision}},
            run_id,
        )
        return {"decision": decision, "runId": run_id, "report": {"kind": "final", "runId": run_id}, "conversation": self._conv(owner, neg["conversationId"])}

    def _revise(self, owner, run_id, run, neg, conv, body, comment) -> dict:
        neg_id = neg["negotiationId"]
        old_mandate = neg.get("mandate") or {}
        req = conv.get("requirements") or {}
        quote = neg.get("initialQuote") or self._quote(conv, neg["quoteId"])
        target = body.get("targetTotal", old_mandate.get("targetTotal"))
        qty_max = body.get("quantityMax", old_mandate.get("quantityMax"))
        try:
            target = int(target)
            qty_max = int(qty_max)
        except (TypeError, ValueError) as exc:
            raise ApiError(400, "targetTotal and quantityMax must be whole numbers.") from exc
        if not 1 <= target <= old_mandate.get("ceilingTotal", req.get("budget", 0)):
            raise ApiError(400, "New target must be positive and no higher than the approved ceiling.")
        if not int(req.get("quantity", 1)) <= qty_max <= quote["quantity"]:
            raise ApiError(400, f"quantityMax must be between {req.get('quantity', 1)} and {quote['quantity']}.")
        # Regenerate/keep the supplier profile for the revised negotiation.
        profile = self.ensure_profile(conv, quote)
        mandate = d.make_mandate(req, quote, target, qty_max, profile)
        now = _now()
        decision = {"decision": "revise", "comment": comment, "decidedAt": now, "decidedBy": owner}
        try:
            self._update_run(
                run_id,
                {
                    "status": "revision_requested",
                    "output": {**(run.get("output") or {}), "decision": decision, "supersededBy": None},
                },
                expect={"status": "awaiting_approval"},
            )
        except StoreConflict as exc:
            raise ApiError(409, "This approval request has already been decided.") from exc
        self.update_negotiation(neg_id, {"status": "superseded", "decision": decision})
        new_neg_id = str(uuid.uuid4())
        new_run_id = str(uuid.uuid4())
        self.store.put(
            _compact(
                {
                    "pk": self._neg_pk(new_neg_id),
                    "sk": "META",
                    "type": "negotiation",
                    "negotiationId": new_neg_id,
                    "ownerId": owner,
                    "conversationId": conv["conversationId"],
                    "runId": new_run_id,
                    "supplier": quote["supplier"],
                    "quoteId": quote["quoteId"],
                    "initialQuote": quote,
                    "mandate": mandate,
                    "status": "running",
                    "round": 0,
                    "revisionOf": neg_id,
                    "revisionReason": comment,
                    "createdAt": now,
                    "updatedAt": now,
                }
            )
        )
        self.store.put(
            _compact(
                {
                    "pk": self._run_pk(new_run_id),
                    "sk": "META",
                    "type": "run",
                    "runId": new_run_id,
                    "ownerId": owner,
                    "conversationId": conv["conversationId"],
                    "kind": "negotiation",
                    "trigger": "revision",
                    "status": "QUEUED",
                    "negotiationId": new_neg_id,
                    "createdAt": now,
                    "updatedAt": now,
                    "output": {},
                }
            )
        )
        self._event(
            conv["conversationId"],
            "approval_recorded",
            {"runId": run_id, "negotiationId": neg_id, "decision": "revise", "comment": comment, "decidedAt": now},
            run_id,
        )
        self._event(
            conv["conversationId"],
            "user_message",
            {"content": ("Requested revised terms" + (": " + comment if comment else "")), "role": "user"},
            new_run_id,
        )
        intro = (
            f"Understood. I've reopened negotiation with {quote['supplier']} under a revised mandate: "
            f"target {d.format_inr(target)}, ceiling {d.format_inr(mandate['ceilingTotal'])}, "
            f"quantity {mandate['quantityMin']}–{mandate['quantityMax']}, up to {mandate['maxRounds']} rounds."
        )
        self._event(conv["conversationId"], "assistant_message", {"content": intro, "role": "assistant"}, new_run_id)
        self._patch_conv(
            owner,
            conv["conversationId"],
            {"activeRunId": new_run_id, "lastRunId": new_run_id, "phase": "negotiating"},
            remove=["pendingApproval"],
        )
        self._append_terminal(conv["conversationId"], "run_started", new_run_id, {"runId": new_run_id, "kind": "negotiation"})
        try:
            self._start_launch(new_run_id)
        except ApiError:
            # _start_launch already marked the new run failed and released the conversation.
            raise
        return {
            "decision": "revise",
            "runId": run_id,
            "activeRunId": new_run_id,
            "conversation": self._conv(owner, conv["conversationId"]),
        }


def conv_phase_for(conv: dict) -> str:
    return "quotes_ready" if conv.get("quotes") else "collecting"
