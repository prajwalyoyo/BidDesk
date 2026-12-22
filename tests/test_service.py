import io
import json
import unittest
from pathlib import Path

from tests.helpers import (
    NEGOTIATE_REQUEST,
    SAMPLE_REQUEST,
    RecordingAgents,
    cleanup,
    make_hold_service,
    make_sync_service,
    make_thread_service,
    prepare_three_quotes,
    quote_bytes,
    start_with_requirement,
    upload_quote,
    wait_idle,
)
from backend.errors import ApiError
from backend.pdfs import PdfError, extract_pdf_text
from backend.service import format_sse

PRIVATE_KEYS = ("maxDiscountPct", "freightFloor", "floorTotalAtBase", "floorUnitBase", "privatePolicy", "profile")


def no_text_pdf() -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    return bytes(pdf.output())


def lots_of_pages_pdf(pages: int = 11) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    for index in range(pages):
        pdf.add_page()
        pdf.set_font("Helvetica", size=10)
        pdf.cell(0, 8, f"Supplier: Sample {index}. Item: Laptop. Quantity 100 units. Unit price 41000.")
    return bytes(pdf.output())


def pdf_text(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    return "\n".join((page.extract_text() or "") for page in reader.pages)


class ProcurementFlow(unittest.TestCase):
    def setUp(self):
        self.service, self.blobs, self.engine, self.store, self.agents, self.tmp = make_sync_service()
        self.owner = "owner-1"

    def tearDown(self):
        cleanup(self.tmp)

    def test_full_flow_approval_report_and_private_data_isolation(self):
        cid, confirmations = prepare_three_quotes(self.service, self.blobs, self.owner)
        self.assertIsNone(confirmations[0]["activeRunId"])
        self.assertIsNone(confirmations[1]["activeRunId"])
        self.assertIsNotNone(confirmations[2]["activeRunId"])

        detail = self.service.get_conversation_detail(self.owner, cid)
        conv = detail["conversation"]
        self.assertEqual(conv["phase"], "quotes_ready")
        self.assertNotIn("activeRunId", conv)
        self.assertEqual(len(conv["quotes"]), 3)
        confirmed_events = [e for e in detail["events"] if e["type"] == "quote_confirmed"]
        self.assertEqual(len(confirmed_events), 3)
        assistant_events = [e for e in detail["events"] if e["type"] == "assistant_message"]
        self.assertEqual(len(assistant_events), 2)
        comparison = assistant_events[-1]["payload"]
        self.assertIn("Bay Technologies", comparison["content"])
        self.assertIn("Aster Systems", comparison["content"])
        self.assertIn("Cedar Devices", comparison["content"])
        analysis = comparison["metadata"]["analysis"]
        self.assertEqual(analysis["ranking"][0]["supplier"], "Bay Technologies")
        self.assertEqual(analysis["ranking"][0]["total"], 4_220_000)
        self.assertEqual(analysis["ranking"][1]["reasons"], ["late"])
        self.assertEqual(analysis["ranking"][2]["reasons"], ["over budget"])
        self.assertGreaterEqual(len(analysis["sources"]), 1)

        sent = self.service.post_message(self.owner, cid, NEGOTIATE_REQUEST)
        negotiation_run = sent["runId"]
        detail = self.service.get_conversation_detail(self.owner, cid)
        conv = detail["conversation"]
        self.assertEqual(conv["phase"], "awaiting_approval")
        self.assertNotIn("activeRunId", conv)
        pending = conv["pendingApproval"]
        self.assertTrue(pending["accepted"])
        self.assertEqual(pending["supplier"], "Bay Technologies")
        self.assertEqual(pending["finalOffer"]["quantity"], 110)
        self.assertEqual(pending["finalTotal"], 3_999_920)
        self.assertEqual(pending["saving"], 220_080)
        self.assertEqual(pending["roundCount"], 2)
        self.assertLessEqual(pending["finalTotal"], pending["mandate"]["targetTotal"])
        self.assertLessEqual(pending["finalTotal"], pending["mandate"]["ceilingTotal"])
        self.assertGreaterEqual(pending["finalTotal"], 0)

        offers = [
            e["payload"]
            for e in detail["events"]
            if e.get("runId") == negotiation_run and e["type"] == "offer_proposed"
        ]
        self.assertEqual([(p["actor"], p["action"]) for p in offers], [
            ("buyer", "offer"),
            ("supplier", "counter"),
            ("buyer", "offer"),
            ("supplier", "accept"),
        ])
        self.assertEqual([p.get("total") for p in offers], [3_999_900, 4_109_000, 3_999_920, 3_999_920])
        self.assertTrue(any(e["type"] == "round_started" and e["payload"]["round"] == 2 for e in detail["events"]))
        buyer_calls = self.agents.payloads("buyer")
        supplier_calls = self.agents.payloads("supplier")
        self.assertEqual(len(buyer_calls), 2)
        self.assertEqual(len(supplier_calls), 2)

        # The Buyer and Assistant must never receive the private supplier policy.
        for payload in buyer_calls + self.agents.payloads("assistant"):
            text = json.dumps(payload)
            for key in PRIVATE_KEYS:
                self.assertNotIn(f'"{key}"', text)
        for payload in supplier_calls:
            self.assertIn("profile", payload)
            self.assertEqual(payload["profile"]["maxDiscountPct"], 4)
            self.assertNotIn("mandate", payload)

        public_state = json.dumps(detail, ensure_ascii=False, default=str)
        for key in ("maxDiscountPct", "floorTotalAtBase", "floorUnitBase", "freightFloor", "privatePolicy"):
            self.assertNotIn(key, public_state)

        draft_url = self.service.report_url(self.owner, negotiation_run, "draft")
        self.assertTrue(draft_url["filename"].startswith("BidDesk-draft-"))
        run = self.service._get_run(negotiation_run)
        draft_text = pdf_text(self.blobs.get_bytes(run["output"]["draftReportKey"]))
        self.assertIn("Bay Technologies", draft_text)
        self.assertIn("DRAFT FOR BUYER APPROVAL", draft_text)
        self.assertIn("INR 39,99,920", draft_text.replace("\n", " "))
        self.assertNotIn("floorTotalAtBase", draft_text)
        with self.assertRaises(ApiError) as missing:
            self.service.report_url(self.owner, negotiation_run, "final")
        self.assertEqual(missing.exception.status, 404)

        result = self.service.decide_run(self.owner, negotiation_run, {"decision": "approve", "comment": "Approved for training demo."})
        self.assertEqual(result["decision"], "approve")
        self.assertEqual(result["conversation"]["phase"], "approved")
        self.assertNotIn("pendingApproval", result["conversation"])
        run = self.service._get_run(negotiation_run)
        self.assertEqual(run["status"], "approved")
        final_url = self.service.report_url(self.owner, negotiation_run, "final")
        self.assertTrue(final_url["filename"].startswith("BidDesk-final-"))
        final_text = pdf_text(self.blobs.get_bytes(run["output"]["finalReportKey"]))
        self.assertIn("APPROVAL RECORD", final_text)
        self.assertIn("Approved", final_text)
        self.assertIn("Approved for training demo.", final_text)
        self.assertIn("Bay Technologies", final_text)
        self.assertNotIn("floorTotalAtBase", final_text)

        with self.assertRaises(ApiError) as second:
            self.service.decide_run(self.owner, negotiation_run, {"decision": "reject"})
        self.assertEqual(second.exception.status, 409)
        final_events = self.service.get_conversation_detail(self.owner, cid)["events"]
        recorded = [e for e in final_events if e["type"] == "approval_recorded"]
        self.assertEqual(len(recorded), 1)
        last_message = [e for e in final_events if e["type"] == "assistant_message"][-1]["payload"]
        self.assertEqual(last_message["metadata"]["report"], {"kind": "final", "runId": negotiation_run})

    def test_simulation_profile_is_used_and_hidden_buyer_never_sees_it(self):
        cid, confirmations = prepare_three_quotes(self.service, self.blobs, self.owner)
        bay_quote_id = confirmations[1]["quote"]["quoteId"]
        preview = self.service.get_simulation_profile(self.owner, cid, bay_quote_id)
        self.assertEqual(preview["profile"]["maxDiscountPct"], 4)
        self.assertEqual(preview["profile"]["floorTotalAtBase"], 4_056_000)
        self.assertEqual(preview["profile"]["maxRounds"], 4)

        saved = self.service.save_simulation_profile(
            self.owner, cid, bay_quote_id, {"maxDiscountPct": 0, "maxRounds": 2, "maxQty": 105, "allowedPaymentTerms": ["Net 30"]}
        )
        self.assertEqual(saved["profile"]["maxDiscountPct"], 0)
        self.assertEqual(saved["profile"]["floorTotalAtBase"], 4_220_000)
        with self.assertRaises(ApiError) as bad_qty:
            self.service.save_simulation_profile(self.owner, cid, bay_quote_id, {"maxQty": 200})
        self.assertEqual(bad_qty.exception.status, 400)
        with self.assertRaises(ApiError):
            self.service.save_simulation_profile(self.owner, cid, bay_quote_id, {"maxDiscountPct": 40})

        self.agents.calls.clear()
        sent = self.service.post_message(self.owner, cid, NEGOTIATE_REQUEST)
        detail = self.service.get_conversation_detail(self.owner, cid)
        pending = detail["conversation"]["pendingApproval"]
        self.assertTrue(pending["accepted"])
        self.assertEqual(pending["mandate"]["maxRounds"], 2)
        self.assertEqual(pending["roundCount"], 2)
        self.assertEqual(pending["finalTotal"], 4_220_000)
        self.assertEqual(pending["saving"], 0)
        self.assertEqual(pending["finalOffer"]["quantity"], 100)
        self.assertEqual(len(self.agents.payloads("buyer")), 2)
        for payload in self.agents.payloads("buyer") + self.agents.payloads("assistant"):
            text = json.dumps(payload)
            for key in ("maxDiscountPct", "freightFloor", "privatePolicy", '"profile"'):
                self.assertNotIn(key, text)
        for payload in self.agents.payloads("supplier"):
            self.assertEqual(payload["profile"]["maxDiscountPct"], 0)
        public = json.dumps(detail, ensure_ascii=False, default=str)
        self.assertNotIn("maxDiscountPct", public)
        self.assertNotIn("floorTotalAtBase", public)
        self.assertTrue(sent["runId"])

    def test_request_changes_reopens_negotiation_with_revised_mandate_then_reject(self):
        cid, _ = prepare_three_quotes(self.service, self.blobs, self.owner)
        first = self.service.post_message(self.owner, cid, NEGOTIATE_REQUEST)
        first_run = first["runId"]

        with self.assertRaises(ApiError) as too_high:
            self.service.decide_run(self.owner, first_run, {"decision": "revise", "targetTotal": 5_000_000, "quantityMax": 105})
        self.assertEqual(too_high.exception.status, 400)
        self.assertEqual(self.service.get_conversation_detail(self.owner, cid)["conversation"]["phase"], "awaiting_approval")

        revised = self.service.decide_run(
            self.owner,
            first_run,
            {"decision": "revise", "comment": "Hold the maximum at 105 units.", "targetTotal": 4_050_000, "quantityMax": 105},
        )
        self.assertEqual(revised["decision"], "revise")
        self.assertTrue(revised["activeRunId"])
        self.assertEqual(self.service._get_run(first_run)["status"], "revision_requested")
        detail = self.service.get_conversation_detail(self.owner, cid)
        conv = detail["conversation"]
        self.assertEqual(conv["phase"], "awaiting_approval")
        pending = conv["pendingApproval"]
        self.assertNotEqual(pending["runId"], first_run)
        self.assertEqual(pending["mandate"]["targetTotal"], 4_050_000)
        self.assertEqual(pending["mandate"]["quantityMax"], 105)
        self.assertTrue(pending["accepted"])
        self.assertEqual(pending["finalOffer"]["quantity"], 105)
        self.assertLessEqual(pending["finalTotal"], 4_050_000)
        self.assertEqual(pending["roundCount"], 2)
        self.assertEqual(self.agents.payloads("buyer")[-1]["mandate"]["quantityMax"], 105)

        with self.assertRaises(ApiError) as old_decided:
            self.service.decide_run(self.owner, first_run, {"decision": "approve"})
        self.assertEqual(old_decided.exception.status, 409)

        second_run = pending["runId"]
        rejected = self.service.decide_run(self.owner, second_run, {"decision": "reject", "comment": "Still above the stretch goal."})
        self.assertEqual(rejected["decision"], "reject")
        final_conv = self.service.get_conversation_detail(self.owner, cid)["conversation"]
        self.assertEqual(final_conv["phase"], "rejected")
        self.assertNotIn("pendingApproval", final_conv)
        run = self.service._get_run(second_run)
        final_text = pdf_text(self.blobs.get_bytes(run["output"]["finalReportKey"]))
        self.assertIn("Rejected", final_text)
        self.assertIn("Still above the stretch goal.", final_text)
        with self.assertRaises(ApiError) as no_approve:
            self.service.decide_run(self.owner, second_run, {"decision": "approve"})
        self.assertEqual(no_approve.exception.status, 409)

    def test_no_deal_disables_approval_but_allows_rejection(self):
        def override(role, payload):
            if role == "buyer" and payload.get("flow") == "buyer_turn" and payload.get("round", 1) >= 2 and payload.get("lastSupplierOffer"):
                return {"action": "walk_away", "message": "We cannot bridge this gap inside the target."}
            return None

        service, blobs, engine, store, agents, tmp = make_sync_service(agents=RecordingAgents(override))
        try:
            cid, _ = prepare_three_quotes(service, blobs, self.owner)
            sent = service.post_message(self.owner, cid, NEGOTIATE_REQUEST)
            detail = service.get_conversation_detail(self.owner, cid)
            pending = detail["conversation"]["pendingApproval"]
            self.assertFalse(pending["accepted"])
            self.assertEqual(pending["status"], "no_deal")
            self.assertEqual(pending["roundCount"], 2)
            self.assertNotIn("finalTotal", pending)
            summary = [e for e in detail["events"] if e["type"] == "assistant_message"][-1]["payload"]["content"]
            self.assertIn("without an agreement", summary)
            self.assertIn("request revised terms", summary.lower())

            with self.assertRaises(ApiError) as blocked:
                service.decide_run(self.owner, sent["runId"], {"decision": "approve"})
            self.assertEqual(blocked.exception.status, 409)
            self.assertIn("no accepted offer", blocked.exception.message.lower())
            self.assertIn("pendingApproval", service.get_conversation_detail(self.owner, cid)["conversation"])

            result = service.decide_run(self.owner, sent["runId"], {"decision": "reject"})
            self.assertEqual(result["conversation"]["phase"], "rejected")
            run = service._get_run(sent["runId"])
            self.assertIn("No agreement", pdf_text(blobs.get_bytes(run["output"]["finalReportKey"])))
        finally:
            cleanup(tmp)


class UploadsAndValidation(unittest.TestCase):
    def setUp(self):
        self.service, self.blobs, self.engine, self.store, self.agents, self.tmp = make_sync_service()
        self.owner = "owner-1"
        # Save a requirement so confirming a quote can automatically compare.
        self.cid, _ = start_with_requirement(self.service, self.owner)

    def tearDown(self):
        cleanup(self.tmp)

    def test_pdf_validation_messages(self):
        ticket = self.service.create_upload(self.owner, self.cid, "quote.pdf", "application/pdf")
        uid = ticket["uploadId"]
        key = f"uploads/{self.cid}/{uid}.pdf"
        self.blobs.put_bytes(key, b"not a pdf")
        with self.assertRaises(ApiError) as err:
            self.service.extract_upload(self.owner, self.cid, uid)
        self.assertEqual(err.exception.status, 400)
        self.assertIn("Only PDF", err.exception.message)

        self.blobs.put_bytes(key, no_text_pdf())
        with self.assertRaises(ApiError) as err:
            self.service.extract_upload(self.owner, self.cid, uid)
        self.assertIn("no selectable text", err.exception.message)
        self.assertIn("Scanned", err.exception.message)

        self.blobs.put_bytes(key, lots_of_pages_pdf(11))
        with self.assertRaises(ApiError) as err:
            self.service.extract_upload(self.owner, self.cid, uid)
        self.assertIn("more than 10 pages", err.exception.message)

        with self.assertRaises(ApiError) as err:
            self.service.create_upload(self.owner, self.cid, "quote.docx", "application/pdf")
        self.assertEqual(err.exception.status, 400)
        with self.assertRaises(ApiError) as err:
            self.service.create_upload(self.owner, self.cid, "quote.pdf", "text/plain")
        self.assertEqual(err.exception.status, 400)

        missing = self.service.create_upload(self.owner, self.cid, "missing.pdf", "application/pdf")
        with self.assertRaises(ApiError) as err:
            self.service.extract_upload(self.owner, self.cid, missing["uploadId"])
        self.assertIn("Upload the PDF", err.exception.message)

    def test_extract_redacts_and_confirm_checks_duplicates(self):
        ticket = self.service.create_upload(self.owner, self.cid, "bay.pdf", "application/pdf")
        uid = ticket["uploadId"]
        self.assertTrue(ticket["uploadUrl"].startswith("/api/local-uploads/"))
        self.assertEqual(ticket["method"], "PUT")
        key = f"uploads/{self.cid}/{uid}.pdf"
        self.blobs.put_bytes(key, quote_bytes("bay"), "application/pdf")
        extracted = self.service.extract_upload(self.owner, self.cid, uid)
        self.assertEqual(extracted["quoteDraft"]["supplier"], "Bay Technologies")
        upload = self.service._get_upload(self.owner, self.cid, uid)
        stored_text = self.blobs.get_bytes(upload["textKey"]).decode("utf-8")
        self.assertNotIn("demo@example.org", stored_text)
        self.assertNotIn("9876543210", stored_text)
        self.assertIn("[EMAIL]", stored_text)
        self.assertIn("[PHONE]", stored_text)
        self.assertNotIn("example.org", stored_text)

        bad = dict(extracted["quoteDraft"], unit=0)
        with self.assertRaises(ApiError) as err:
            self.service.confirm_upload(self.owner, self.cid, uid, bad)
        self.assertEqual(err.exception.status, 400)

        first = self.service.confirm_upload(self.owner, self.cid, uid, extracted["quoteDraft"], auto_analyze=False)
        self.assertIsNone(first["activeRunId"])
        self.assertEqual(len(first["conversation"]["quotes"]), 1)

        with self.assertRaises(ApiError) as already:
            self.service.confirm_upload(self.owner, self.cid, uid, extracted["quoteDraft"])
        self.assertEqual(already.exception.status, 409)

        again = self.service.create_upload(self.owner, self.cid, "bay-2.pdf", "application/pdf")
        self.blobs.put_bytes(f"uploads/{self.cid}/{again['uploadId']}.pdf", quote_bytes("bay"), "application/pdf")
        draft2 = self.service.extract_upload(self.owner, self.cid, again["uploadId"])["quoteDraft"]
        with self.assertRaises(ApiError) as duplicate:
            self.service.confirm_upload(self.owner, self.cid, again["uploadId"], draft2)
        self.assertEqual(duplicate.exception.status, 409)
        self.assertIn("already exists", duplicate.exception.message)

    def test_editing_extracted_fields_is_respected(self):
        cid = self.service.create_conversation(self.owner)["conversationId"]
        confirmed = upload_quote(
            self.service,
            self.blobs,
            self.owner,
            cid,
            "cedar",
            patch={"supplier": "Cedar Devices India", "unit": 40_000, "days": 9, "taxIncluded": False, "taxPercent": 18},
            auto=False,
        )
        quote = confirmed["quote"]
        self.assertEqual(quote["supplier"], "Cedar Devices India")
        self.assertEqual(quote["unit"], 40_000)
        self.assertFalse(quote["taxIncluded"])
        self.assertEqual(quote["taxPercent"], 18)
        self.assertIsNone(confirmed["activeRunId"])


class TenancyAndReliability(unittest.TestCase):
    def setUp(self):
        self.service, self.blobs, self.engine, self.store, self.agents, self.tmp = make_sync_service()
        self.owner = "owner-a"
        self.other = "owner-b"

    def tearDown(self):
        cleanup(self.tmp)

    def test_cross_user_access_is_rejected(self):
        cid, _ = prepare_three_quotes(self.service, self.blobs, self.owner)
        sent = self.service.post_message(self.owner, cid, NEGOTIATE_REQUEST)
        run_id = sent["runId"]

        for action in [
            lambda: self.service.get_conversation_detail(self.other, cid),
            lambda: self.service.post_message(self.other, cid, "Show me the quotes."),
            lambda: self.service.get_simulation_profile(self.other, cid, self.service.get_conversation_detail(self.owner, cid)["conversation"]["quotes"][0]["quoteId"]),
            lambda: self.service.get_run_for_owner(self.other, run_id),
            lambda: self.service.report_url(self.other, run_id, "draft"),
            lambda: self.service.decide_run(self.other, run_id, {"decision": "approve"}),
        ]:
            with self.assertRaises(ApiError) as err:
                action()
            self.assertEqual(err.exception.status, 404)
        self.assertEqual(self.service.get_conversation_detail(self.owner, cid)["conversation"]["phase"], "awaiting_approval")
        self.assertEqual(self.service.list_conversations(self.other), [])

    def test_idempotent_message_while_run_is_active(self):
        service, blobs, engine, store, agents, launcher, tmp = make_hold_service()
        try:
            cid = service.create_conversation(self.owner)["conversationId"]
            first = service.post_message(self.owner, cid, SAMPLE_REQUEST, "key-1")
            self.assertEqual(first["runId"], launcher.started[0])
            before = service.get_conversation_detail(self.owner, cid)["events"]
            repeated = service.post_message(self.owner, cid, SAMPLE_REQUEST, "key-1")
            self.assertEqual(repeated["runId"], first["runId"])
            after = service.get_conversation_detail(self.owner, cid)["events"]
            self.assertEqual(len(before), len(after))
            with self.assertRaises(ApiError) as busy:
                service.post_message(self.owner, cid, "Another message", "key-2")
            self.assertEqual(busy.exception.status, 409)
            engine.run_turn(first["runId"])
            self.assertEqual(service.get_conversation_detail(self.owner, cid)["conversation"]["phase"], "collecting")
            second = service.post_message(self.owner, cid, "Thanks", "key-3")
            self.assertNotEqual(second["runId"], first["runId"])
        finally:
            cleanup(tmp)

    def test_plan_failure_releases_conversation_and_explains(self):
        def fail_plan(role, payload):
            if role == "assistant" and payload.get("flow") == "plan":
                raise RuntimeError("model unavailable")
            return None

        service, blobs, engine, store, agents, tmp = make_sync_service(agents=RecordingAgents(fail_plan))
        try:
            cid = service.create_conversation(self.owner)["conversationId"]
            sent = service.post_message(self.owner, cid, SAMPLE_REQUEST)
            detail = service.get_conversation_detail(self.owner, cid)
            conv = detail["conversation"]
            self.assertNotIn("activeRunId", conv)
            self.assertEqual(conv["phase"], "collecting")
            self.assertEqual(service._get_run(sent["runId"])["status"], "failed")
            types = [e["type"] for e in detail["events"]]
            self.assertIn("run_failed", types)
            last = [e for e in detail["events"] if e["type"] == "assistant_message"][-1]["payload"]
            self.assertTrue(last["metadata"]["error"])
            self.assertIn("couldn't complete", last["content"])
            # A subsequent turn is accepted after the failed run.
            sent2 = service.post_message(self.owner, cid, "Hello")
            self.assertNotEqual(sent2["runId"], sent["runId"])
        finally:
            cleanup(tmp)

    def test_event_sequence_and_sse_format(self):
        events = [
            self.service._event("conv-x", "user_message", {"content": "hi", "role": "user"}, "run-1"),
            self.service._event("conv-x", "run_completed", {"runId": "run-1"}, "run-1"),
        ]
        self.assertEqual([e["seq"] for e in events], [1, 2])
        chunk = format_sse(events[0])
        self.assertTrue(chunk.startswith("id: 1\nevent: user_message\ndata: {"))
        self.assertTrue(chunk.endswith("\n\n"))
        again = self.service._event("conv-x", "agent_activity", {"agent": "buyer", "status": "started", "label": "Working"}, "run-1")
        self.assertEqual(again["seq"], 3)
        later = self.service._event("conv-x", "run_completed", {"runId": "run-1"}, "run-1")
        self.assertEqual(later["seq"], 4)
        tail = self.service.store.query("CONV#conv-x", sk_prefix="EVT#", sk_gt="EVT#0000000003")
        self.assertEqual([event["seq"] for event in tail], [4])

    def test_threaded_run_streams_live_events_until_terminal(self):
        service, blobs, engine, store, launcher, tmp = make_thread_service(delay=0.01)
        try:
            cid = service.create_conversation(self.owner)["conversationId"]
            sent = service.post_message(self.owner, cid, SAMPLE_REQUEST)
            chunks = list(service.stream_events(self.owner, cid, after=0, run_id=sent["runId"], max_seconds=10))
            parsed = []
            for chunk in chunks:
                self.assertIn("data: ", chunk)
                for line in chunk.splitlines():
                    if line.startswith("data: "):
                        parsed.append(json.loads(line[6:]))
            types = [event["type"] for event in parsed]
            self.assertEqual(types[0], "user_message")
            self.assertIn("agent_activity", types)
            self.assertIn("assistant_message", types)
            self.assertEqual(types[-1], "run_completed")
            self.assertTrue(all(parsed[i]["seq"] < parsed[i + 1]["seq"] for i in range(len(parsed) - 1)))
            final_detail = wait_idle(service, self.owner, cid)
            self.assertEqual(len(final_detail["conversation"]["quotes"]), 0)
            self.assertNotIn("activeRunId", final_detail["conversation"])
        finally:
            cleanup(tmp)


if __name__ == "__main__":
    unittest.main()
