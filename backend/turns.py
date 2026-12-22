"""Conversation and negotiation orchestration shared by local mode and Step Functions workers."""

from __future__ import annotations

import json
import uuid

from biddesk_core import domain as d
from biddesk_core.policies import retrieve_policies
from backend.errors import ApiError
from backend.service import _now


class TurnEngine:
    def __init__(self, service):
        self.service = service

    # ------------------------------------------------------------------
    # Local all-in-one runner
    # ------------------------------------------------------------------

    def run_turn(self, run_id: str) -> None:
        try:
            planned = self.plan(run_id)
            if not planned.get("negotiate"):
                return
            for _ in range(8):
                self.prepare_round(run_id)
                self.invoke_buyer(run_id)
                buyer_next = self.check_buyer(run_id)
                if buyer_next.get("next") == "summarize":
                    break
                self.invoke_supplier(run_id)
                supplier_next = self.check_supplier(run_id)
                if supplier_next.get("next") == "summarize":
                    break
            else:
                raise RuntimeError("Negotiation exceeded the hard round limit")
            self.summarize(run_id)
        except Exception as exc:
            self.fail(run_id, str(exc) or type(exc).__name__)

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _ctx(self, run_id: str):
        run = self.service._get_run(run_id)
        conv = self.service._conv(run["ownerId"], run["conversationId"])
        return run, conv

    def _activity(self, run, agent: str, status: str, label: str, round_no: int | None = None) -> None:
        payload = {"agent": agent, "status": status, "label": label}
        if round_no is not None:
            payload["round"] = round_no
        self.service._event(run["conversationId"], "agent_activity", payload, run["runId"])

    @staticmethod
    def _public_quote(quote: dict) -> dict:
        keys = (
            "quoteId",
            "supplier",
            "item",
            "quantity",
            "unit",
            "freight",
            "taxPercent",
            "taxIncluded",
            "days",
            "paymentTerms",
            "warrantyMonths",
        )
        return {key: quote.get(key) for key in keys if quote.get(key) is not None}

    @staticmethod
    def _public_offer_event(round_no: int, actor: str, turn: dict, negotiation_id: str) -> dict:
        payload = {
            "negotiationId": negotiation_id,
            "round": round_no,
            "actor": actor,
            "action": turn.get("action"),
            "message": turn.get("message"),
        }
        if turn.get("offer"):
            payload["offer"] = turn["offer"]
        if turn.get("total") is not None:
            payload["total"] = turn["total"]
        return payload

    def _chat_history(self, cid: str, limit: int = 10) -> list[dict]:
        rows = self.service.store.query(self.service._conv_pk(cid), sk_prefix="EVT#", ascending=True)
        messages = []
        for row in rows:
            if row.get("type") not in ("user_message", "assistant_message"):
                continue
            payload = row.get("payload") or {}
            content = payload.get("content")
            if not content:
                continue
            messages.append({"role": payload.get("role") or ("assistant" if row["type"] == "assistant_message" else "user"), "text": str(content)[:700]})
        return messages[-limit:]

    @staticmethod
    def _last_supplier_offer(rounds: list[dict], before_round: int | None = None) -> dict | None:
        for row in reversed(rounds):
            if before_round is not None and int(row.get("round", 0)) >= before_round:
                continue
            supplier = row.get("supplier") or {}
            if supplier.get("action") == "counter" and supplier.get("offer"):
                return supplier["offer"]
        return None

    def _memory(self, run: dict) -> dict:
        return {"actorId": run["ownerId"], "sessionId": "conv-" + run["conversationId"]}

    # ------------------------------------------------------------------
    # Plan: classify a turn, save requirements, compare or open negotiation
    # ------------------------------------------------------------------

    def plan(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        cid, owner = run["conversationId"], run["ownerId"]
        if run.get("status") not in ("QUEUED", "RUNNING"):
            raise RuntimeError("Run is not startable")
        service._update_run(run_id, {"status": "RUNNING", "startedAt": _now()}, expect=None)
        conv = service._conv(owner, cid)

        if run.get("trigger") == "revision":
            return {"runId": run_id, "negotiate": True, "negotiationId": run.get("negotiationId")}
        # A retried Plan task must continue the negotiation it already opened,
        # not create a second negotiation and duplicate supplier rounds.
        if run.get("negotiationId"):
            return {"runId": run_id, "negotiate": True, "negotiationId": run["negotiationId"]}

        user_text = run.get("userText") or ""
        req = conv["requirements"]
        quotes = conv["quotes"]
        ranking = d.compare_quotes(req, quotes) if quotes else []
        quote_context = [
            {
                "supplier": row["supplier"],
                "item": row["item"],
                "availableQuantity": row["quantity"],
                "unit": row["unit"],
                "freight": row["freight"],
                "days": row["days"],
                "paymentTerms": row["paymentTerms"],
                "warrantyMonths": row.get("warrantyMonths"),
                "deliveredTotalAtRequestedQuantity": row["total"],
                "eligible": row["eligible"],
                "reasons": row["reasons"],
            }
            for row in ranking
        ]
        history = self._chat_history(cid)
        self._activity(run, "assistant", "started", "Understanding your request")
        payload = {
            "flow": "plan",
            "role": "assistant",
            "trigger": run.get("trigger") or "message",
            "userMessage": user_text,
            "requirements": {k: v for k, v in req.items() if v is not None},
            "quotes": quote_context,
            "history": history,
            "conversationId": cid,
            "memory": self._memory(run),
        }
        try:
            plan = service.agents.invoke("assistant", payload)
        except Exception as exc:
            raise RuntimeError("The assistant could not plan this turn") from exc
        if not isinstance(plan, dict) or plan.get("action") not in ("reply", "save_requirements", "analyze", "negotiate"):
            raise RuntimeError("The assistant returned an invalid plan")
        self._activity(run, "assistant", "completed", "Request understood")

        patch = plan.get("requirements") if isinstance(plan.get("requirements"), dict) else {}
        if patch:
            try:
                merged = d.merge_requirements(req, patch)
            except d.DomainError as exc:
                raise RuntimeError("The assistant proposed invalid requirements") from exc
            conv = service._patch_conv(owner, cid, {"requirements": {k: v for k, v in merged.items() if v is not None}})
            req = conv["requirements"]

        action = plan["action"]
        message = plan.get("assistantMessage")
        quotes = conv["quotes"]
        ranking = d.compare_quotes(req, quotes) if quotes else []
        missing = d.requirements_missing(req)

        if action == "negotiate":
            if missing or not quotes:
                action = "save_requirements"
            else:
                supplier_name = plan.get("supplier")
                quote = None
                if isinstance(supplier_name, str):
                    key = d.supplier_key(supplier_name)
                    for row in ranking:
                        if d.supplier_key(row["supplier"]) == key:
                            quote = row
                            break
                if quote is None or not quote.get("eligible"):
                    reply = (
                        f"I can't open a negotiation for {supplier_name or 'that supplier'} because it is not an eligible confirmed quotation. "
                        "Ask me to compare the quotes or choose an eligible supplier."
                    )
                    service.complete_run_with_message(run_id, reply, phase="quotes_ready")
                    return {"runId": run_id, "negotiate": False}
                target = req.get("target")
                if target is None:
                    best_total = int(quote["total"])
                    target = max(1, ((best_total * 95 // 100) // 10_000) * 10_000)
                    if target > req["budget"]:
                        target = req["budget"]
                elif target > req["budget"]:
                    raise RuntimeError("The negotiation target exceeds the approved budget")
                quantity_max = plan.get("quantityMax")
                if quantity_max is not None:
                    if type(quantity_max) is not int or not req["quantity"] <= quantity_max <= quote["quantity"]:
                        raise RuntimeError("The assistant proposed an invalid quantity cap")
                try:
                    neg = service.create_negotiation(run, conv, quote, req, int(target), quantity_max)
                except d.DomainError as exc:
                    raise RuntimeError("The negotiation mandate could not be created") from exc
                mandate = neg["mandate"]
                service._update_run(run_id, {"negotiationId": neg["negotiationId"]})
                service._patch_conv(owner, cid, {"phase": "negotiating"})
                intro = (
                    f"I'll negotiate with {quote['supplier']} for {req['quantity']} {req['category']}. "
                    f"The mandate is target {d.format_inr(mandate['targetTotal'])}, hard ceiling {d.format_inr(mandate['ceilingTotal'])}, "
                    f"quantity {mandate['quantityMin']}–{mandate['quantityMax']}, "
                    + (f"delivery within {mandate['maxDays']} days, " if mandate.get("maxDays") else "")
                    + f"and at most {mandate['maxRounds']} rounds. I'll pause for your approval before anything is final."
                )
                service._event(cid, "assistant_message", {"content": intro, "role": "assistant", "metadata": {"negotiationId": neg["negotiationId"], "kind": "mandate"}}, run_id)
                service._event(cid, "negotiation_started", {"negotiationId": neg["negotiationId"], "supplier": quote["supplier"], "mandate": mandate}, run_id)
                self._activity(run, "buyer", "started", "Buyer agent is preparing the opening offer", 1)
                return {"runId": run_id, "negotiate": True, "negotiationId": neg["negotiationId"]}

        if action == "analyze":
            if missing or not quotes:
                if missing:
                    reply = plan.get("assistantMessage") or (
                        "I have your requirements so far. To compare quotations I still need the " + ", ".join(missing) + "."
                    )
                else:
                    reply = plan.get("assistantMessage") or (
                        "Requirements saved. Upload quotation PDFs and I'll compare them for you."
                    )
                service.complete_run_with_message(run_id, str(reply), phase="quotes_ready" if quotes else "collecting")
                return {"runId": run_id, "negotiate": False}
            sources = retrieve_policies(
                (user_text or "compare supplier quotations") + " delivered cost eligibility budget lead time",
                embed=service.embedder,
            )
            self._activity(run, "system", "started", "Checking quotations against the requirement and policy rules")
            self._activity(run, "assistant", "started", "Drafting the comparison and recommendation")
            compose = {
                "flow": "compose_analysis",
                "role": "assistant",
                "requirements": {k: v for k, v in req.items() if v is not None},
                "ranking": ranking,
                "sources": sources,
                "history": history,
                "conversationId": cid,
                "memory": self._memory(run),
            }
            try:
                answer = service.agents.invoke("assistant", compose)
            except Exception as exc:
                raise RuntimeError("The assistant could not compose the comparison") from exc
            text = answer.get("message") if isinstance(answer, dict) else None
            if not isinstance(text, str) or not text.strip():
                raise RuntimeError("The assistant returned an empty comparison")
            self._activity(run, "assistant", "completed", "Comparison ready")
            service.complete_run_with_message(
                run_id,
                text.strip(),
                metadata={
                    "analysis": {"requirements": req, "ranking": ranking, "sources": sources},
                    "sources": sources,
                },
                phase="quotes_ready",
            )
            return {"runId": run_id, "negotiate": False}

        # reply / save_requirements
        if not isinstance(message, str) or not message.strip():
            if missing:
                message = "I can help with that. To compare quotations I still need the " + ", ".join(missing) + "."
            elif not quotes:
                message = (
                    f"Requirements saved: {req['quantity']} {req['category']} within {d.format_inr(req['budget'])}. "
                    "Upload quotation PDFs and I'll compare them."
                )
            else:
                message = "Got it. Ask me to compare the quotations or tell me if you'd like to negotiate."
        service.complete_run_with_message(
            run_id,
            message.strip(),
            phase="quotes_ready" if (quotes and d.requirements_ready(req)) else "collecting",
        )
        return {"runId": run_id, "negotiate": False}

    # ------------------------------------------------------------------
    # Negotiation round handlers
    # ------------------------------------------------------------------

    def prepare_round(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        neg = service.get_negotiation(run["negotiationId"])
        if neg.get("status") != "running":
            raise RuntimeError("Negotiation is not running")
        cid = run["conversationId"]
        neg_id = neg["negotiationId"]
        existing = service.get_rounds(neg_id)
        current_round = int(neg.get("round") or 0)
        last_num = int(existing[-1]["round"]) if existing else 0
        last_round = existing[-1] if existing else None
        already_awaiting = bool(
            last_round
            and current_round == last_num
            and last_round.get("status") == "awaiting_buyer"
            and not last_round.get("buyer")
        )
        if current_round > last_num:
            # The round counter advanced but the round item write did not complete.
            round_no = current_round
            round_exists = False
        elif already_awaiting:
            round_no = current_round
            round_exists = True
        else:
            round_no = current_round + 1
            round_exists = False
        if round_no < 1 or round_no > int(neg["mandate"]["maxRounds"]):
            raise RuntimeError("Round limit reached")
        service._update_run(run_id, {"round": round_no})
        if round_exists:
            return {"runId": run_id}
        service.update_negotiation(neg_id, {"round": round_no})
        service.save_round(
            neg_id,
            round_no,
            {"type": "round", "round": round_no, "status": "awaiting_buyer", "createdAt": _now()},
        )
        service._event(
            cid,
            "round_started",
            {"negotiationId": neg_id, "round": round_no, "maxRounds": neg["mandate"]["maxRounds"]},
            run_id,
        )
        self._activity(run, "buyer", "started", f"Buyer agent is preparing the round {round_no} offer", round_no)
        return {"runId": run_id}

    def _buyer_payload(self, run: dict, neg: dict, conv: dict, round_no: int, rounds: list[dict], validation_error: str | None) -> dict:
        history = d.public_history([row for row in rounds if int(row.get("round", 0)) < round_no])
        last_supplier = self._last_supplier_offer(rounds, before_round=round_no)
        payload = {
            "flow": "buyer_turn",
            "role": "buyer",
            "conversationId": run["conversationId"],
            "requirements": {k: v for k, v in conv["requirements"].items() if v is not None},
            "mandate": neg["mandate"],
            "quote": self._public_quote(neg["initialQuote"]),
            "history": history,
            "lastSupplierOffer": last_supplier,
            "round": round_no,
            "maxRounds": neg["mandate"]["maxRounds"],
        }
        if validation_error:
            payload["validationError"] = validation_error
        return payload

    def invoke_buyer(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        neg = service.get_negotiation(run["negotiationId"])
        conv = service._conv(run["ownerId"], run["conversationId"])
        neg_id = neg["negotiationId"]
        round_no = int(neg.get("round") or 0)
        round_item = service.get_round(neg_id, round_no)
        if not round_item:
            raise RuntimeError("Round record is missing")
        if round_item.get("buyer"):
            # The buyer reply was already validated and stored before a retry.
            return {"runId": run_id}
        rounds = service.get_rounds(neg_id)
        last_errors: list[str] = []
        verified = None
        for attempt in range(2):
            payload = self._buyer_payload(run, neg, conv, round_no, rounds, "; ".join(last_errors) if last_errors else None)
            try:
                response = service.agents.invoke("buyer", payload)
            except Exception as exc:
                raise RuntimeError("Buyer agent invocation failed") from exc
            verified, last_errors = d.check_buyer_response(
                neg["mandate"], neg["initialQuote"], response, self._last_supplier_offer(rounds, before_round=round_no), round_no
            )
            if verified is not None:
                break
        if verified is None:
            print(json.dumps({"level": "ERROR", "event": "buyer_validation_failed", "runId": run_id, "round": round_no, "errors": last_errors[:4]}))
            raise RuntimeError("Buyer agent proposed terms outside its mandate")
        round_item["buyer"] = verified
        round_item["status"] = "awaiting_supplier" if verified["action"] == "offer" else "buyer_decided"
        round_item["buyerAt"] = _now()
        service.save_round(neg_id, round_no, round_item)
        if verified["action"] == "offer":
            label = f"Buyer agent proposed {d.format_inr(verified['total'])} for {verified['offer']['quantity']} units"
        elif verified["action"] == "accept":
            label = f"Buyer agent accepted the supplier's {d.format_inr(verified['total'])} offer"
        else:
            label = "Buyer agent chose to walk away"
        self._activity(run, "buyer", "completed", label, round_no)
        return {"runId": run_id}

    def check_buyer(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        neg = service.get_negotiation(run["negotiationId"])
        neg_id = neg["negotiationId"]
        cid = run["conversationId"]
        round_no = int(neg.get("round") or 0)
        round_item = service.get_round(neg_id, round_no)
        buyer = round_item["buyer"]
        rounds = service.get_rounds(neg_id)
        action = buyer["action"]
        if action == "offer":
            service._event(cid, "offer_proposed", self._public_offer_event(round_no, "buyer", buyer, neg_id), run_id)
            return {"runId": run_id, "next": "supplier"}

        if action == "accept":
            final_offer = self._last_supplier_offer(rounds, before_round=round_no)
            if final_offer is None:
                raise RuntimeError("No supplier offer available for buyer acceptance")
            final_total = d.total_for(final_offer, final_offer["quantity"])
            outcome = {
                "status": "accepted",
                "acceptedBy": "buyer",
                "finalOffer": final_offer,
                "finalTotal": final_total,
                "round": round_no,
            }
            service.update_negotiation(neg_id, {"status": "accepted", "outcome": outcome})
            round_item["status"] = "accepted"
            round_item["outcome"] = outcome
            service.save_round(neg_id, round_no, round_item)
            accepted_turn = {"action": "accept", "message": buyer["message"], "offer": final_offer, "total": final_total}
            service._event(cid, "offer_proposed", self._public_offer_event(round_no, "buyer", accepted_turn, neg_id), run_id)
            return {"runId": run_id, "next": "summarize"}

        # walk away
        last_offer = self._last_supplier_offer(rounds, before_round=round_no)
        outcome = {
            "status": "no_deal",
            "reason": "buyer_walked_away",
            "round": round_no,
        }
        if last_offer:
            outcome["lastSupplierOffer"] = last_offer
            outcome["lastSupplierTotal"] = d.total_for(last_offer, last_offer["quantity"])
        service.update_negotiation(neg_id, {"status": "no_deal", "outcome": outcome})
        round_item["status"] = "walked_away"
        round_item["outcome"] = outcome
        service.save_round(neg_id, round_no, round_item)
        service._event(cid, "offer_proposed", self._public_offer_event(round_no, "buyer", buyer, neg_id), run_id)
        return {"runId": run_id, "next": "summarize"}

    def invoke_supplier(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        neg = service.get_negotiation(run["negotiationId"])
        neg_id = neg["negotiationId"]
        round_no = int(neg.get("round") or 0)
        round_item = service.get_round(neg_id, round_no)
        if round_item.get("supplier"):
            # The supplier reply was already validated and stored before a retry.
            return {"runId": run_id}
        buyer = round_item.get("buyer") or {}
        if buyer.get("action") != "offer" or not buyer.get("offer"):
            raise RuntimeError("There is no buyer offer to send to the supplier")
        profile = service.private.get(service._profile_pk(neg["quoteId"]), "PROFILE")
        if not profile:
            raise RuntimeError("Supplier simulation profile is unavailable")
        rounds = service.get_rounds(neg_id)
        history = d.public_history([row for row in rounds if int(row.get("round", 0)) < round_no])
        quote = self._public_quote(neg["initialQuote"])
        self._activity(run, "supplier", "started", f"Simulated supplier agent is evaluating the round {round_no} offer", round_no)
        last_errors: list[str] = []
        verified = None
        for attempt in range(2):
            payload = {
                "flow": "supplier_turn",
                "role": "supplier",
                "conversationId": run["conversationId"],
                "profile": profile,
                "quote": quote,
                "buyerOffer": buyer["offer"],
                "history": history,
                "round": round_no,
            }
            if last_errors:
                payload["validationError"] = "; ".join(last_errors)
            try:
                response = service.agents.invoke("supplier", payload)
            except Exception as exc:
                raise RuntimeError("Supplier agent invocation failed") from exc
            verified, last_errors = d.check_supplier_response(profile, neg["initialQuote"], response, buyer["offer"])
            if verified is not None:
                break
        if verified is None:
            print(json.dumps({"level": "ERROR", "event": "supplier_validation_failed", "runId": run_id, "round": round_no, "errors": last_errors[:4]}))
            raise RuntimeError("Supplier agent proposed terms outside its simulation policy")
        round_item["supplier"] = verified
        round_item["supplierAt"] = _now()
        service.save_round(neg_id, round_no, round_item)
        if verified["action"] == "accept":
            label = f"Simulated supplier accepted {d.format_inr(verified['total'])}"
        elif verified["action"] == "counter":
            label = f"Simulated supplier countered at {d.format_inr(verified['total'])}"
        else:
            label = "Simulated supplier rejected the offer"
        self._activity(run, "supplier", "completed", label, round_no)
        return {"runId": run_id}

    def check_supplier(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        neg = service.get_negotiation(run["negotiationId"])
        neg_id = neg["negotiationId"]
        cid = run["conversationId"]
        round_no = int(neg.get("round") or 0)
        round_item = service.get_round(neg_id, round_no)
        buyer = round_item["buyer"]
        supplier = round_item["supplier"]
        action = supplier["action"]
        mandate = neg["mandate"]

        if action == "counter":
            service._event(cid, "offer_proposed", self._public_offer_event(round_no, "supplier", supplier, neg_id), run_id)
            round_item["status"] = "countered"
            if round_no >= int(mandate["maxRounds"]):
                outcome = {
                    "status": "no_deal",
                    "reason": "round_limit",
                    "round": round_no,
                    "lastSupplierOffer": supplier["offer"],
                    "lastSupplierTotal": supplier["total"],
                }
                service.update_negotiation(neg_id, {"status": "no_deal", "outcome": outcome})
                round_item["outcome"] = outcome
                service.save_round(neg_id, round_no, round_item)
                return {"runId": run_id, "next": "summarize"}
            service.save_round(neg_id, round_no, round_item)
            return {"runId": run_id, "next": "continue"}

        if action == "accept":
            service._event(cid, "offer_proposed", self._public_offer_event(round_no, "supplier", supplier, neg_id), run_id)
            outcome = {
                "status": "accepted",
                "acceptedBy": "supplier",
                "finalOffer": buyer["offer"],
                "finalTotal": buyer["total"],
                "round": round_no,
            }
            service.update_negotiation(neg_id, {"status": "accepted", "outcome": outcome})
            round_item["status"] = "accepted"
            round_item["outcome"] = outcome
            service.save_round(neg_id, round_no, round_item)
            return {"runId": run_id, "next": "summarize"}

        # reject
        service._event(cid, "offer_proposed", self._public_offer_event(round_no, "supplier", supplier, neg_id), run_id)
        rounds = service.get_rounds(neg_id)
        last_offer = self._last_supplier_offer(rounds, before_round=round_no)
        outcome = {"status": "no_deal", "reason": "supplier_rejected", "round": round_no}
        if last_offer:
            outcome["lastSupplierOffer"] = last_offer
            outcome["lastSupplierTotal"] = d.total_for(last_offer, last_offer["quantity"])
        service.update_negotiation(neg_id, {"status": "no_deal", "outcome": outcome})
        round_item["status"] = "rejected"
        round_item["outcome"] = outcome
        service.save_round(neg_id, round_no, round_item)
        return {"runId": run_id, "next": "summarize"}

    # ------------------------------------------------------------------
    # Summary, draft report and approval gate
    # ------------------------------------------------------------------

    def summarize(self, run_id: str) -> dict:
        service = self.service
        run = service._get_run(run_id)
        neg = service.get_negotiation(run["negotiationId"])
        owner, cid = run["ownerId"], run["conversationId"]
        conv = service._conv(owner, cid)
        neg_id = neg["negotiationId"]
        rounds = service.get_rounds(neg_id)
        outcome = neg.get("outcome") or {"status": "no_deal", "reason": "no_outcome", "round": len(rounds)}
        quote = neg["initialQuote"]
        mandate = neg["mandate"]
        initial_total = d.total_for(quote, mandate["quantityMin"])
        sources = retrieve_policies(
            "negotiation outcome approval final offer mandate ceiling human approval simulated supplier",
            embed=service.embedder,
        )
        self._activity(run, "assistant", "started", "Preparing the revised offer, summary and draft report", len(rounds) or None)
        public_outcome = dict(outcome)
        summary_payload = {
            "flow": "summarize_negotiation",
            "role": "assistant",
            "supplier": neg["supplier"],
            "outcome": public_outcome,
            "targetTotal": mandate["targetTotal"],
            "ceilingTotal": mandate["ceilingTotal"],
            "initialTotal": initial_total,
            "roundCount": len(rounds),
            "rounds": d.public_history(rounds, limit=16),
            "requirements": {k: v for k, v in conv["requirements"].items() if v is not None},
            "conversationId": cid,
            "memory": self._memory(run),
        }
        try:
            answer = service.agents.invoke("assistant", summary_payload)
        except Exception as exc:
            raise RuntimeError("The assistant could not summarize the negotiation") from exc
        text = answer.get("message") if isinstance(answer, dict) else None
        if not isinstance(text, str) or not text.strip():
            raise RuntimeError("The assistant returned an empty negotiation summary")
        summary = text.strip()

        pdf = service._report_bytes(conv, neg, "draft", summary=summary, sources=sources)
        report_key = f"reports/{neg_id}/{run_id}-draft.pdf"
        service.blobs.put_bytes(report_key, pdf, "application/pdf")

        accepted = outcome.get("status") == "accepted" and outcome.get("finalTotal") is not None
        pending = {
            "runId": run_id,
            "negotiationId": neg_id,
            "supplier": neg["supplier"],
            "status": outcome.get("status"),
            "accepted": bool(accepted),
            "outcome": outcome,
            "mandate": mandate,
            "initialTotal": initial_total,
            "roundCount": len(rounds),
            "summary": summary,
            "draftReportAvailable": True,
        }
        if accepted:
            pending["finalOffer"] = outcome.get("finalOffer")
            pending["finalTotal"] = outcome.get("finalTotal")
            pending["saving"] = initial_total - outcome["finalTotal"]

        service._event(
            cid,
            "assistant_message",
            {"content": summary, "role": "assistant", "metadata": {"approvalRequired": True, "negotiationId": neg_id}},
            run_id,
        )
        service._event(cid, "approval_required", {"runId": run_id, "negotiationId": neg_id, "accepted": bool(accepted)}, run_id)
        self._activity(run, "assistant", "completed", "Draft report ready for buyer approval", len(rounds) or None)
        service._remember(owner, cid, run.get("userText") or "Negotiation", summary)
        raw_conv = service.store.get(service._owner_pk(owner), service._conv_sk(cid))
        remove = ["activeRunId"] if raw_conv and raw_conv.get("activeRunId") == run_id else []
        service._patch_conv(owner, cid, {"phase": "awaiting_approval", "pendingApproval": pending}, remove=remove)
        service._update_run(
            run_id,
            {
                "status": "awaiting_approval",
                "output": {
                    "summary": summary,
                    "sources": sources,
                    "draftReportKey": report_key,
                    "outcome": outcome,
                    "pendingApproval": pending,
                },
            },
        )
        service._append_terminal(
            cid,
            "run_awaiting_approval",
            run_id,
            {"runId": run_id, "negotiationId": neg_id, "accepted": bool(accepted)},
        )
        return {"runId": run_id, "negotiationId": neg_id}

    # ------------------------------------------------------------------
    # Failure handling
    # ------------------------------------------------------------------

    def fail(self, run_id: str, error: str | None = None) -> dict:
        service = self.service
        try:
            run = service._get_run(run_id)
        except ApiError:
            return {"runId": run_id}
        if run.get("status") in ("completed", "awaiting_approval", "failed", "approved", "rejected", "revision_requested"):
            return {"runId": run_id}
        cid, owner = run["conversationId"], run["ownerId"]
        print(json.dumps({"level": "ERROR", "event": "run_failed", "runId": run_id, "conversationId": cid}))
        try:
            service._update_run(
                run_id,
                {"status": "failed", "error": {"code": "RUN_FAILED", "message": "The run could not be completed."}},
            )
            neg_id = run.get("negotiationId")
            if neg_id:
                try:
                    neg = service.get_negotiation(neg_id)
                    if neg.get("status") == "running":
                        service.update_negotiation(neg_id, {"status": "failed"})
                except Exception:
                    pass
            raw_conv = service.store.get(service._owner_pk(owner), service._conv_sk(cid))
            remove = ["activeRunId"] if raw_conv and raw_conv.get("activeRunId") == run_id else []
            phase = "quotes_ready" if raw_conv and raw_conv.get("quotes") else "collecting"
            service._patch_conv(owner, cid, {"phase": phase}, remove=remove)
            friendly = (
                "I couldn't complete that step, so nothing was ordered or changed in a binding way. "
                "Please try again, or adjust the request if the quotation data needs correcting."
            )
            service._event(cid, "assistant_message", {"content": friendly, "role": "assistant", "metadata": {"error": True}}, run_id)
            service._append_terminal(cid, "run_failed", run_id, {"runId": run_id, "error": "The run could not be completed."})
        except Exception:
            print(json.dumps({"level": "ERROR", "event": "run_failure_handler_failed", "runId": run_id}))
        return {"runId": run_id}
