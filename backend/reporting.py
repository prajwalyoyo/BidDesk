"""Build the structured input for a PDF report from stored records."""

from __future__ import annotations

from datetime import datetime, timezone

from biddesk_core import domain as d


def report_data(
    conversation: dict,
    negotiation: dict,
    rounds: list[dict],
    *,
    kind: str,
    summary: str = "",
    sources: list[dict] | None = None,
    decision: dict | None = None,
) -> dict:
    # The negotiation item stores the original quote snapshot under initialQuote.
    quote = negotiation.get("initialQuote") or {}
    initial_total = d.total_for(quote, negotiation["mandate"]["quantityMin"]) if quote else None
    ranking = d.compare_quotes(conversation.get("requirements"), conversation.get("quotes") or [])
    for row in ranking:
        if row.get("quoteId") == negotiation.get("quoteId"):
            row["isNegotiated"] = True
    return {
        "kind": kind,
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "conversationId": conversation.get("conversationId"),
        "runId": negotiation.get("runId"),
        "negotiationId": negotiation.get("negotiationId"),
        "requirements": conversation.get("requirements") or {},
        "supplier": negotiation.get("supplier"),
        "ranking": ranking,
        "initialQuote": quote,
        "initialTotal": initial_total,
        "mandate": negotiation.get("mandate") or {},
        "outcome": negotiation.get("outcome") or {},
        "rounds": rounds,
        "summaryMessage": summary,
        "sources": sources or [],
        "decision": decision or {},
    }
