"""Deterministic stand-ins for the three Bedrock agents.

They are used by the Docker-free local demo and by tests so the full product
flow (conversation, PDF review, bounded negotiation, approval, reports) can run
without AWS credentials. The deployed system calls agents/biddesk_agents/runtime.py.
"""

from __future__ import annotations

import re

from biddesk_core import domain as d

MONEY_RE = re.compile(
    r"(?:(?:₹|rs\.?|inr)\s*)?(?P<num>\d[\d,]*(?:\.\d+)?)\s*"
    r"(?P<unit>crores?|cror?e?s?|lakhs?|lacs?|lakh|k)\b"
    r"|(?:₹|rs\.?|inr)\s*(?P<num2>\d[\d,]*(?:\.\d+)?)\s*(?P<unit2>crores?|cror?e?s?|lakhs?|lacs?|lakh|k)?",
    re.IGNORECASE,
)

BENCHMARK_UNIT_AT_VOLUME = 41_500
BENCHMARK_UNIT_BASE = 42_500


# ---------------------------------------------------------------------------
# Small parsing helpers for the local natural-language stand-in
# ---------------------------------------------------------------------------


def _amount(match: re.Match) -> int:
    num = match.group("num") or match.group("num2")
    unit = (match.group("unit") or match.group("unit2") or "").lower()
    value = float(num.replace(",", ""))
    if unit.startswith("crore") or unit.startswith("cror"):
        value *= d.CRORE
    elif unit.startswith("lakh") or unit.startswith("lac"):
        value *= d.LAKH
    elif unit == "k":
        value *= 1_000
    return int(round(value))


def _money_in(message: str) -> list[tuple[int, int, int, str]]:
    return [(_amount(m), m.start(), m.end(), m.group(0)) for m in MONEY_RE.finditer(message)]


def _money_after(message: str, pattern: str) -> int | None:
    keyword = re.search(pattern, message, re.IGNORECASE)
    if not keyword:
        return None
    tail = message[keyword.end():]
    match = MONEY_RE.search(tail[:60])
    if not match or match.start() > 22:
        return None
    return _amount(match)


def _parse_int(text: str) -> int:
    return int(text.replace(",", ""))


def benchmark_text(quantity: int) -> str:
    unit = BENCHMARK_UNIT_AT_VOLUME if quantity >= 100 else BENCHMARK_UNIT_BASE
    return (
        f"Market reference: {d.format_inr(unit * quantity)} for {quantity} units "
        f"({d.format_inr(unit)} per unit). Synthetic training benchmark; non-binding."
    )


# ---------------------------------------------------------------------------
# Assistant: plan / compose / summarize / extract
# ---------------------------------------------------------------------------


def _resolve_supplier(message: str, quotes: list[dict]) -> dict | None:
    low = message.lower()
    for quote in quotes:
        name = quote["supplier"].lower()
        if name in low or name.split()[0] in re.findall(r"[a-z0-9]+", low):
            return quote
    for quote in quotes:
        if quote.get("eligible"):
            return quote
    return quotes[0] if quotes else None


def _plan(payload: dict) -> dict:
    message = str(payload.get("userMessage") or "")
    trigger = payload.get("trigger") or "message"
    req = dict(payload.get("requirements") or d.empty_requirements())
    quotes = payload.get("quotes") or []
    low = message.lower()
    patch: dict = {}

    # Quantity and a simple category phrase, e.g. "100 laptops within ...".
    qty_match = re.search(
        r"\b(\d[\d,]*)\s+([A-Za-z][A-Za-z /-]{1,38}?)\s+"
        r"(?=within|under|below|for|at|delivered|with|and\b|,|\.|$)",
        message,
        re.IGNORECASE,
    )
    if qty_match and not re.search(r"\b(?:round|rounds|days?|negotiat\w*)\b", qty_match.group(2), re.I):
        quantity = _parse_int(qty_match.group(1))
        if 1 <= quantity <= 1_000_000:
            patch["quantity"] = quantity
        category = re.sub(r"\s+", " ", qty_match.group(2)).strip(" -/,").strip()
        if 2 <= len(category) <= 60 and category.lower() not in ("more", "extra", "additional"):
            patch["category"] = category

    # Max days, e.g. "in 14 days" or "lead time of 14 days".
    days_match = re.search(
        r"(?:deliver(?:y|ed)?\s+(?:within|in)|lead time(?:\s+of|\s+within)?|deadline(?:\s+of)?|within)\s*"
        r"(\d{1,4})\s*days?\b",
        message,
        re.IGNORECASE,
    )
    if days_match:
        days = _parse_int(days_match.group(1))
        if 1 <= days <= 3650:
            patch["maxDays"] = days

    # Negotiation intent.
    supplier = _resolve_supplier(message, quotes)
    affirmative = re.match(r"^\s*(yes|yeah|yep|sure|ok(?:ay)?|go ahead|please do|do it)\b", low)
    negotiation_words = re.search(
        r"\b(negotiat\w*|bargain\w*|bring (?:it |the price )?(?:down|below|under)|"
        r"try to (?:bring|get)|ask (?:them|him|her|the supplier)|counter(?:offer)?|"
        r"push (?:them|for)|lower (?:the |it |the price)?|get (?:it|the price) (?:down|below|under))\b",
        low,
    )
    wants_negotiation = bool((affirmative or negotiation_words) and supplier and quotes)

    # Budget: only when the user is stating their limits, not when they are
    # naming a negotiation target such as "bring it below 40 lakh".
    budget = _money_after(
        message,
        r"\b(?:within|under|budget(?:\s+(?:of|is))?|up to|maximum(?:\s+of)?|max(?:\s+of)?|no more than|not more than)\b",
    )
    if budget is None and re.search(r"\b(?:budget|spend|afford)\b", low):
        monies = _money_in(message)
        budget = monies[0][0] if monies else None
    if budget and not (wants_negotiation and re.search(r"\b(below|under|target|bring|get)\b", low) and req.get("budget")):
        if 1 <= budget <= d.MAX_MONEY:
            patch["budget"] = budget
            if req.get("target") and req["target"] > budget:
                req["target"] = None

    target = None
    if wants_negotiation:
        target = _money_after(
            message,
            r"\b(?:below|under|to|target(?:\s+of|\s+is)?|at|counter(?:\s+at|\s+with)?|for)\b",
        )
        if target is None:
            monies = _money_in(message)
            if monies and monies[0][0] != req.get("budget"):
                target = monies[0][0]
        if target is not None:
            if not 1 <= target <= d.MAX_MONEY:
                target = None
            else:
                patch["target"] = target

        qty_cap = re.search(r"\b(?:max(?:imum)?|up to|at most)\s+(\d[\d,]*)\s*(?:units?|laptops?|pieces?|pcs|items?)\b", low)
        if qty_cap:
            cap = _parse_int(qty_cap.group(1))
            if 1 <= cap <= 1_000_000:
                patch["_quantityMax"] = cap

    try:
        merged = d.merge_requirements(req, {k: v for k, v in patch.items() if not k.startswith("_")})
    except d.DomainError as exc:
        return {"action": "reply", "assistantMessage": f"I couldn't apply that requirement: {exc}."}

    # Revision runs already have a negotiation and skip the planning agent.
    if trigger == "revision":
        return {"action": "reply", "requirements": {}, "assistantMessage": ""}

    if trigger == "quotes_confirmed":
        if d.requirements_ready(merged) and quotes:
            return {"action": "analyze", "requirements": {}, "message": None}
        missing = d.requirements_missing(merged)
        if missing:
            return {
                "action": "save_requirements",
                "requirements": {},
                "assistantMessage": "I've saved that quotation. Before comparing, tell me the "
                + " and ".join(missing)
                + ".",
            }
        return {"action": "save_requirements", "requirements": patch, "assistantMessage": "Quotation saved. Upload at least one more PDF and I'll compare them."}

    if wants_negotiation and trigger == "message":
        if not d.requirements_ready(merged):
            missing = d.requirements_missing(merged)
            return {
                "action": "save_requirements",
                "requirements": patch,
                "assistantMessage": "I can negotiate once the requirement is complete. I still need: " + ", ".join(missing) + ".",
            }
        return {
            "action": "negotiate",
            "requirements": {k: v for k, v in patch.items() if not k.startswith("_")},
            "supplier": supplier["supplier"],
            "quantityMax": patch.get("_quantityMax"),
            "assistantMessage": "",
        }

    analyze_words = re.search(
        r"\b(find|best|compare|comparison|shortlist|which supplier|who can|recommend|analy[sz]e|"
        r"review (?:the )?quotes?|quote comparison|suppliers?)\b",
        low,
    )
    greeting = re.fullmatch(r"\s*(hi|hello|hey|thanks|thank you|help)\s*[!.?]*\s*", low)
    if greeting and not patch:
        return {
            "action": "reply",
            "requirements": {},
            "assistantMessage": "Tell me what you need to buy, the quantity and your total budget. For example: 'I want to purchase 100 laptops within ₹45 lakh.' You can then attach quotation PDFs for comparison and negotiation.",
        }

    # Apply any explicit requirement changes.
    if patch:
        proposal = {"action": "save_requirements", "requirements": {k: v for k, v in patch.items() if not k.startswith("_")}}

        if d.requirements_ready(merged) and quotes and (analyze_words or not greeting):
            proposal = {"action": "analyze", "requirements": proposal["requirements"], "supplier": supplier["supplier"] if supplier else None}

        if d.requirements_ready(merged) and not quotes:
            proposal["assistantMessage"] = (
                f"Requirements saved: {merged['quantity']} {merged['category']} with a delivered budget of "
                f"{d.format_inr(merged['budget'])}"
                + (f" and delivery within {merged['maxDays']} days" if merged.get("maxDays") else "")
                + ". Upload quotation PDFs and I'll compare them for you."
            )
            return proposal

        if not d.requirements_ready(merged):
            missing = d.requirements_missing(merged)
            proposal["assistantMessage"] = (
                "Got it. To compare quotations I still need the " + ", ".join(missing) + "."
            )
            return proposal

        if not proposal.get("assistantMessage"):
            proposal["assistantMessage"] = "Updated your requirements. I'll run the comparison now."
        return proposal

    if d.requirements_ready(merged) and quotes:
        return {"action": "analyze", "requirements": {}, "supplier": supplier["supplier"] if supplier else None}

    if d.requirements_ready(merged) and not quotes:
        return {
            "action": "save_requirements",
            "requirements": {},
            "assistantMessage": (
                f"I have your requirement: {merged['quantity']} {merged['category']} within "
                f"{d.format_inr(merged['budget'])}. Upload quotation PDFs and I'll compare them."
            ),
        }

    missing = d.requirements_missing(merged)
    return {
        "action": "save_requirements",
        "requirements": {},
        "assistantMessage": "I can help with that. To compare quotations I need the " + ", ".join(missing) + ".",
    }


def _compose_analysis(payload: dict) -> dict:
    req = payload.get("requirements") or {}
    ranking = payload.get("ranking") or []
    sources = payload.get("sources") or []
    eligible = [row for row in ranking if row.get("eligible")]
    excluded = [row for row in ranking if not row.get("eligible")]
    citations = " ".join(f"[{item['id']}]" for item in sources[:2])

    if not eligible:
        lines = [
            f"None of the {len(ranking)} quotations meets all of your limits for {req.get('quantity')} {req.get('category')} "
            f"within {d.format_inr(req.get('budget', 0))}."
        ]
        for row in ranking:
            lines.append(f"{row['supplier']} is excluded: {', '.join(row.get('reasons') or ['not eligible'])}.")
        lines.append("You can upload revised quotations or change the requirement, and I'll re-check them.")
        if citations:
            lines.append("Checked against " + citations + ".")
        return {"message": " ".join(lines)}

    best = eligible[0]
    parts = [
        f"I found {len(ranking)} quotation{'s' if len(ranking) != 1 else ''}. "
        f"{best['supplier']} is the best eligible option at {d.format_inr(best['total'])} delivered for "
        f"{req.get('quantity')} {req.get('category')} — {best['days']}-day lead time, "
        f"{best.get('paymentTerms')} terms, {best.get('warrantyMonths', 0)}-month warranty."
    ]
    if len(eligible) > 1:
        runner = eligible[1]
        parts.append(
            f"Next is {runner['supplier']} at {d.format_inr(runner['total'])} delivered "
            f"({runner['days']} days)."
        )
    for row in excluded:
        reasons = list(row.get("reasons") or [])
        if "late" in reasons and row.get("days") is not None and req.get("maxDays"):
            parts.append(f"{row['supplier']} is excluded because its {row['days']}-day lead time exceeds your {req['maxDays']}-day limit.")
        elif "over budget" in reasons:
            parts.append(f"{row['supplier']} is excluded because its {d.format_inr(row['total'])} delivered total is over budget.")
        elif reasons:
            parts.append(f"{row['supplier']} is excluded: {', '.join(reasons)}.")
    benchmark = payload.get("benchmark")
    if not benchmark and req.get("quantity"):
        benchmark = benchmark_text(int(req["quantity"]))
    if benchmark:
        benchmark_clean = benchmark.replace("Market reference: ", "").rstrip(".")
        parts.append("For context, the synthetic market benchmark is " + benchmark_clean + ".")
    if citations:
        parts.append("Basis: " + citations + ".")
    parts.append(
        f"Would you like me to negotiate with {best['supplier']}? Tell me a target, for example: "
        f"'Try to bring {best['supplier']} below {d.format_inr(round_value(best['total'] * 0.95))}'."
    )
    return {"message": " ".join(parts)}


def round_value(amount: float) -> int:
    return int(round(amount / (10_000 if amount >= d.LAKH else 1_000)) * (10_000 if amount >= d.LAKH else 1_000))


def _summarize(payload: dict) -> dict:
    outcome = payload.get("outcome") or {}
    supplier = payload.get("supplier") or "The supplier"
    target = payload.get("targetTotal")
    ceiling = payload.get("ceilingTotal")
    rounds = payload.get("rounds") or []
    round_count = payload.get("roundCount") or max((int(item.get("round") or 0) for item in rounds), default=0)
    initial = payload.get("initialTotal")
    if outcome.get("status") == "accepted" and outcome.get("finalTotal") is not None:
        final = outcome["finalTotal"]
        offer = outcome.get("finalOffer") or {}
        saving = initial - final
        saving_text = (
            f"{d.format_inr(saving)} below the original quotation"
            if saving > 0
            else f"{d.format_inr(-saving)} above the original quotation"
        )
        message = (
            f"Negotiation completed. The simulated agent for {supplier} accepted {d.format_inr(final)} for "
            f"{offer.get('quantity')} units — {d.format_inr(offer.get('unit', 0))} per unit plus "
            f"{d.format_inr(offer.get('freight', 0))} freight, {offer.get('days')}-day delivery, "
            f"{offer.get('paymentTerms')} terms. That is {saving_text} and stays within your "
            f"{d.format_inr(ceiling)} ceiling"
            + (f" and at or below your {d.format_inr(target)} target" if final <= target else f"; your target was {d.format_inr(target)}")
            + f". The negotiation took {round_count} round{'s' if round_count != 1 else ''}. "
            "I've prepared the revised offer and comparison report for your approval. Nothing has been ordered."
        )
    else:
        last = outcome.get("lastSupplierOffer")
        last_text = (
            f" The last supplier position was {d.format_inr(outcome.get('lastSupplierTotal', 0))}."
            if last
            else ""
        )
        message = (
            f"Negotiation ended without an agreement after {round_count} round{'s' if round_count != 1 else ''}. "
            f"The simulated agent for {supplier} did not accept an offer inside the mandate "
            f"(target {d.format_inr(target)}, ceiling {d.format_inr(ceiling)}).{last_text} "
            "Review the draft report, then request revised terms or reject. Nothing has been ordered."
        )
    return {"message": message}


def _extract_quote(payload: dict) -> dict:
    text = str(payload.get("text") or "")
    lines = [line.strip() for line in text.splitlines() if line.strip()]

    def find(patterns: list[str], default=None):
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE | re.MULTILINE)
            if match:
                return match.group(1).strip()
        return default

    def number(patterns: list[str], default=0):
        raw = find(patterns)
        if raw is None:
            return default
        cleaned = re.sub(r"[^0-9.]", "", raw)
        try:
            return int(float(cleaned))
        except ValueError:
            return default

    supplier = find([r"^\s*Supplier\s*[:\-]?\s+(.+)$"], "")
    item = find([r"^\s*(?:Item|Description)\s*[:\-]?\s+(.+)$"], "")
    quantity = number([r"^\s*(?:Available\s+)?Quantity\s*[:\-]?\s+([\d,]+)", r"^\s*Stock\s*[:\-]?\s+([\d,]+)"])
    unit = number([r"^\s*(?:Unit\s+price|Price\s+per\s+unit|Rate)(?:\s*\([^)]*\))?\s*[:\-]?\s+(?:INR|Rs\.?|₹)?\s*([\d,]+)"])
    freight = number([r"^\s*(?:Freight|Shipping|Delivery\s+charges?)(?:\s*\([^)]*\))?\s*[:\-]?\s+(?:INR|Rs\.?|₹)?\s*([\d,]+)"], 0)
    tax_percent = number([r"^\s*(?:GST|Tax)(?:\s+rate)?\s*[:\-]?\s*(?:INR\s*)?(\d{1,2})\s*%"], 0)
    tax_line = find([r"^\s*(?:GST|Tax)\s*[:\-]?\s+(?:\d{1,2}\s*%\s*)?(.+)$"], "")
    if tax_line and "%" in tax_line:
        tax_percent = number([r"^\s*(?:GST|Tax)(?:\s+rate)?\s*[:\-]?\s*(?:INR\s*)?(\d{1,2})\s*%"], tax_percent)
    tax_included = not bool(
        re.search(r"\b(?:exclusive|excluded|excl\.?|extra|not included)\b", tax_line, re.IGNORECASE)
    )
    days = number([r"^\s*(?:Lead\s+time|Delivery(?:\s+time|\s+period)?|Dispatch)\s*[:\-]?\s+(\d+)\s*days?"], 0)
    payment_terms = find([r"^\s*(?:Payment\s+terms?|Terms)\s*[:\-]?\s+(.+)$"], "Not specified")
    validity = number([r"^\s*(?:Quote\s+)?(?:Validity|Valid\s+for)\s*[:\-]?\s+(\d+)\s*days?"], 15)
    warranty = number([r"^\s*(?:Warranty)\s*[:\-]?\s+(\d+)\s*months?"], 12)

    raw = {
        "supplier": supplier,
        "item": item,
        "quantity": quantity,
        "unit": unit,
        "freight": freight,
        "taxPercent": min(28, max(0, tax_percent)),
        "taxIncluded": tax_included,
        "days": days,
        "paymentTerms": payment_terms,
        "validityDays": validity or 15,
        "warrantyMonths": warranty,
    }
    try:
        quote = d.clean_quote_draft(raw, strict=False)
    except d.DomainError:
        quote = raw
    return {"quote": quote}


# ---------------------------------------------------------------------------
# Buyer simulation
# ---------------------------------------------------------------------------


def _last_offer(history: list[dict], actor: str, action: str | None = None) -> dict | None:
    for item in reversed(history or []):
        if item.get("actor") != actor:
            continue
        if action and item.get("action") != action:
            continue
        if item.get("offer"):
            return item["offer"]
    return None


def _buyer_message_offer(offer: dict, total: int, target: int, note: str = "") -> str:
    text = (
        f"We can offer {d.format_inr(total)} delivered for {offer['quantity']} units "
        f"({d.format_inr(offer['unit'])} per unit plus {d.format_inr(offer['freight'])} freight), "
        f"keeping {offer['days']}-day delivery and {offer['paymentTerms']} terms."
    )
    if total <= target:
        text += " That is at or below the buyer's target."
    return text + ((" " + note) if note else "")


def _buyer(payload: dict) -> dict:
    mandate = payload["mandate"]
    quote = payload["quote"]
    history = payload.get("history") or []
    last_supplier_offer = payload.get("lastSupplierOffer")
    round_no = int(payload.get("round") or 1)

    if last_supplier_offer:
        last_total = d.total_for(last_supplier_offer)
        if last_total <= mandate["targetTotal"]:
            return {
                "action": "accept",
                "message": (
                    f"We accept {d.format_inr(last_total)} for {last_supplier_offer['quantity']} units "
                    f"with {last_supplier_offer['days']}-day delivery and {last_supplier_offer['paymentTerms']} terms. "
                    "That meets the target."
                ),
            }
        if round_no >= mandate["maxRounds"] and last_total <= mandate["ceilingTotal"]:
            return {
                "action": "accept",
                "message": (
                    f"We accept {d.format_inr(last_total)} for {last_supplier_offer['quantity']} units "
                    "as the best achievable position inside the ceiling."
                ),
            }

    previous_buyer = _last_offer(history, "buyer", "offer")
    previous_qty = previous_buyer["quantity"] if previous_buyer else mandate["quantityMin"]
    target = mandate["targetTotal"]
    ceiling = mandate["ceilingTotal"]
    freight = quote["freight"]
    payment_terms = quote["paymentTerms"]

    def make_offer(unit: int, quantity: int, note: str = "") -> dict:
        unit = max(1, int(unit))
        offer = {
            "unit": unit,
            "quantity": int(quantity),
            "freight": freight,
            "days": min(quote["days"], mandate["maxDays"]),
            "paymentTerms": payment_terms,
        }
        return offer

    # Trading quantity for price is the Buyer agent's main lever inside a mandate.
    can_raise = bool(last_supplier_offer) and mandate["quantityMax"] > previous_qty
    if can_raise and d.total_for(last_supplier_offer) > target:
        qty = mandate["quantityMax"]
        unit = (target - 1 - freight) // qty
        if unit >= 1:
            offer = make_offer(unit, qty)
            total = d.total_for(offer)
            errors = d.mandate_errors(mandate, quote, offer)
            if not errors and total > 0:
                return {
                    "action": "offer",
                    "offer": offer,
                    "message": _buyer_message_offer(
                        offer,
                        total,
                        target,
                        f"We've increased the order from {previous_qty} to {qty} units to support this price.",
                    ),
                }

    qty = previous_qty
    if not last_supplier_offer:
        desired_total = target - 1
    else:
        previous_total = d.total_for(previous_buyer) if previous_buyer else target - 1
        gap = max(1, ceiling - previous_total)
        desired_total = min(ceiling, previous_total + max(100, gap // 4))
        desired_total = (desired_total // 100) * 100
        if desired_total <= previous_total:
            desired_total = min(ceiling, previous_total + 1)
    unit = (desired_total - freight) // qty
    if unit < 1:
        unit = 1
    offer = make_offer(unit, qty)
    total = d.total_for(offer)
    note = ""
    if last_supplier_offer:
        note = "We have moved from our previous position; this is inside the approved ceiling."
    return {"action": "offer", "offer": offer, "message": _buyer_message_offer(offer, total, target, note)}


# ---------------------------------------------------------------------------
# Supplier simulation
# ---------------------------------------------------------------------------


def _supplier(payload: dict) -> dict:
    profile = payload["profile"]
    quote = payload["quote"]
    buyer_offer = payload["buyerOffer"]
    buyer_total = d.total_for(buyer_offer)
    quantity = buyer_offer["quantity"]

    errors = d.supplier_policy_errors(profile, buyer_offer)
    if not errors:
        return {
            "action": "accept",
            "message": (
                f"We accept {d.format_inr(buyer_total)} for {quantity} units at "
                f"{d.format_inr(buyer_offer['unit'])} per unit plus {d.format_inr(buyer_offer['freight'])} freight, "
                f"{buyer_offer['days']}-day delivery and {buyer_offer['paymentTerms']} terms."
            ),
        }

    floor = d.supplier_floor_total(profile, quantity)
    history = payload.get("history") or []
    last_supplier = _last_offer(history, "supplier", "counter")
    if last_supplier:
        reference = d.total_for(last_supplier)
    else:
        reference = d.simulation_ceiling_total(profile, quantity)
    reference = max(reference, floor)
    desired = max(floor, (buyer_total + reference) // 2)
    desired = (desired // 1_000) * 1_000
    if desired < floor:
        desired = floor
    if desired > reference:
        desired = reference

    freight = profile["quotedFreight"]
    unit = max(1, (desired - freight) // quantity)
    offer = {
        "unit": unit,
        "quantity": quantity,
        "freight": freight,
        "days": min(profile["maxDays"], buyer_offer["days"]),
        "paymentTerms": (
            buyer_offer["paymentTerms"]
            if buyer_offer["paymentTerms"] in profile["allowedPaymentTerms"]
            else profile["quotedPaymentTerms"]
        ),
    }
    # Ensure the generated counter is admissible and never above the reference.
    while d.total_for(offer) < floor:
        offer["unit"] += 1
        if offer["unit"] > profile["quotedUnit"]:
            break
    if d.total_for(offer) > reference:
        offer["unit"] = max(1, (reference - freight) // quantity)
    if d.supplier_policy_errors(profile, offer):
        # Fall back to the original quote at this quantity, which is always
        # inside the policy because the floor cannot exceed it.
        offer = {
            "unit": profile["quotedUnit"],
            "quantity": quantity,
            "freight": profile["quotedFreight"],
            "days": min(profile["quotedDays"], profile["maxDays"]),
            "paymentTerms": profile["quotedPaymentTerms"],
        }
    total = d.total_for(offer)
    note = ""
    if quantity > profile["baseQty"]:
        note = f" for the increased order of {quantity} units"
    return {
        "action": "counter",
        "offer": offer,
        "message": (
            f"We can offer {d.format_inr(total)}{note}, at {d.format_inr(offer['unit'])} per unit plus "
            f"{d.format_inr(offer['freight'])} freight, with {offer['days']}-day delivery and "
            f"{offer['paymentTerms']} terms. We can't accept {d.format_inr(buyer_total)} at "
            f"{quantity} units."
        ),
    }


# ---------------------------------------------------------------------------
# Entry point used by the local service
# ---------------------------------------------------------------------------


def simulate(payload: dict) -> dict:
    """Dispatch one simulated agent turn. The payload mirrors deployed Runtime calls."""
    role = payload.get("role")
    flow = payload.get("flow")
    if role == "assistant" and flow == "plan":
        return _plan(payload)
    if role == "assistant" and flow == "compose_analysis":
        return _compose_analysis(payload)
    if role == "assistant" and flow == "summarize_negotiation":
        return _summarize(payload)
    if role == "assistant" and flow == "extract_quote":
        return _extract_quote(payload)
    if role == "buyer" and flow == "buyer_turn":
        return _buyer(payload)
    if role == "supplier" and flow == "supplier_turn":
        return _supplier(payload)
    raise ValueError(f"Unsupported simulated agent request: {role}/{flow}")
