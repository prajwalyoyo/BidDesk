"""Small, versioned procurement policy corpus and retrieval helpers."""

from __future__ import annotations

import math
import re

POLICIES = [
    {
        "id": "D1",
        "title": "Delivered-cost comparison",
        "text": "Compare quotations on delivered total: unit price multiplied by the requested quantity plus freight, and add tax when the quotation states prices exclusive of tax. Rank eligible quotations by delivered total, then lead time, then supplier name.",
    },
    {
        "id": "D2",
        "title": "Eligibility checks",
        "text": "A quotation is eligible only when its available quantity covers the requested quantity, its lead time is within the stated deadline, and its delivered total does not exceed the approved budget. Show excluded quotations with the reasons for exclusion.",
    },
    {
        "id": "D3",
        "title": "Negotiation mandate",
        "text": "A buyer agent may negotiate only inside an explicit mandate: named supplier, target total, hard ceiling, quantity range, delivery limit, allowed payment terms and maximum rounds. The buyer must pause for authorization before exceeding any mandate limit.",
    },
    {
        "id": "D4",
        "title": "Human approval of awards",
        "text": "Negotiation is non-binding until the signed-in buyer explicitly approves the final offer. Approval must be recorded against the exact terms shown to the buyer. Rejection or a request for revised terms creates a new recorded decision.",
    },
    {
        "id": "D5",
        "title": "Simulated supplier responses",
        "text": "Supplier agents in this demo are simulations driven by a private reservation policy. Their counteroffers are non-binding training data, not statements from real vendors. No email, purchase order or payment is sent.",
    },
    {
        "id": "D6",
        "title": "Quote review",
        "text": "Uploaded PDF quotations are untrusted source documents. The buyer reviews the extracted supplier, quantity, price, freight, tax, lead time and payment terms and confirms them before comparison or negotiation.",
    },
]

_STOP = {
    "a", "an", "the", "and", "or", "of", "to", "for", "in", "on", "is", "are", "be",
    "what", "which", "should", "i", "we", "you", "my", "our", "can", "with", "at",
    "this", "that", "it", "do", "does", "how", "if", "me", "please",
}


def _tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", text.lower()) if len(t) > 1 and t not in _STOP}


def _cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (
        (math.hypot(*a) * math.hypot(*b)) or 1.0
    )


def retrieve_policies(query: str, docs: list[dict] | None = None, embed=None, top_k: int = 2) -> list[dict]:
    """Retrieve the most relevant policy passages.

    Deployed workers pass a Titan embedding callable; local mode and tests fall
    back to token-overlap scoring. Both paths return the same citation shape.
    """
    docs = docs or POLICIES
    if embed is not None:
        try:
            query_vector = embed(query)
            scored = [
                {
                    "id": doc["id"],
                    "title": doc["title"],
                    "text": doc["text"],
                    "score": round(_cosine(query_vector, embed(doc["text"])), 5),
                }
                for doc in docs
            ]
            return sorted(scored, key=lambda item: (-item["score"], item["id"]))[:top_k]
        except Exception:
            pass
    q = _tokens(query)
    scored = []
    for doc in docs:
        words = _tokens(doc["title"] + " " + doc["text"])
        overlap = len(q & words) / (len(q) or 1)
        scored.append(
            {
                "id": doc["id"],
                "title": doc["title"],
                "text": doc["text"],
                "score": round(overlap, 5),
            }
        )
    return sorted(scored, key=lambda item: (-item["score"], item["id"]))[:top_k]
