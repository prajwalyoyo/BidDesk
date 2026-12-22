"""Deterministic procurement rules.

Only this module decides totals, eligibility, mandate compliance and whether a
simulated supplier may accept or counter an offer. Agents may propose terms;
they never decide whether those terms are valid.
"""

from __future__ import annotations

import hashlib
import re

LAKH = 100_000
CRORE = 10_000_000
MAX_MONEY = 10**12

REQUIREMENT_KEYS = ("category", "quantity", "budget", "target", "maxDays")
QUOTE_FIELDS = (
    "supplier",
    "item",
    "quantity",
    "unit",
    "freight",
    "taxPercent",
    "taxIncluded",
    "days",
    "paymentTerms",
    "validityDays",
    "warrantyMonths",
)
PROFILE_EDITABLE = (
    "maxDiscountPct",
    "maxQty",
    "maxRounds",
    "freightFloor",
    "maxDays",
    "allowedPaymentTerms",
)

VOLUME_STEP_PCT = 5
VOLUME_BONUS_BPS_PER_STEP = 700
MAX_VOLUME_BONUS_BPS = 1400
DEFAULT_MAX_ROUNDS = 4
DEFAULT_MAX_DISCOUNT_PCT = 4


class DomainError(ValueError):
    """A rule or input validation failed."""


def _is_int(value) -> bool:
    return type(value) is int


def _int(value, name: str, minimum: int, maximum: int) -> int:
    if not _is_int(value) or not minimum <= value <= maximum:
        raise DomainError(f"{name} must be a whole number between {minimum} and {maximum}")
    return value


def clean_text(value, name: str, minimum: int = 1, maximum: int = 200) -> str:
    if not isinstance(value, str):
        raise DomainError(f"{name} must be text")
    text = " ".join(value.replace("\x00", " ").split())
    if not minimum <= len(text) <= maximum:
        raise DomainError(f"{name} must be between {minimum} and {maximum} characters")
    return text


SUPPLIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 &.,()'\-]{1,39}$")


def clean_supplier(value) -> str:
    text = clean_text(value, "supplier", 2, 40)
    if not SUPPLIER_RE.fullmatch(text):
        raise DomainError("supplier must be 2-40 letters, digits or simple punctuation")
    return text


def supplier_key(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().lower()


def supplier_id(conversation_id: str, name: str) -> str:
    raw = f"{conversation_id}:{supplier_key(name)}".encode()
    return "sup_" + hashlib.sha256(raw).hexdigest()[:16]


def redact_pii(text: str) -> str:
    """Mask common email and phone patterns before text is stored or sent to a model."""
    if not isinstance(text, str):
        raise DomainError("text must be a string")
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", "[EMAIL]", text)
    return re.sub(r"(?<!\w)\+?\d[\d ().-]{7,}\d(?!\w)", "[PHONE]", text)


# ---------------------------------------------------------------------------
# Money and formatting
# ---------------------------------------------------------------------------


def format_inr(amount: int) -> str:
    """Format whole rupees using Indian digit grouping, with the rupee symbol."""
    sign = "-" if amount < 0 else ""
    digits = str(abs(int(amount)))
    if len(digits) <= 3:
        return f"{sign}₹{digits}"
    last3, rest = digits[-3:], digits[:-3]
    groups = []
    while len(rest) > 2:
        groups.insert(0, rest[-2:])
        rest = rest[:-2]
    if rest:
        groups.insert(0, rest)
    return f"{sign}₹{','.join(groups + [last3])}"


def format_inr_ascii(amount: int) -> str:
    """PDF-safe currency formatting (Helvetica has no rupee glyph)."""
    return format_inr(amount).replace("₹", "INR ")


def format_lakh(amount: int) -> str:
    return f"₹{amount / LAKH:.2f} lakh"


def total_for(terms: dict, quantity: int | None = None) -> int:
    """Delivered total in whole INR, including tax when quoted exclusive of tax."""
    qty = _int(terms.get("quantity") if quantity is None else quantity, "quantity", 1, 10**7)
    unit = _int(terms.get("unit"), "unit", 1, MAX_MONEY)
    freight = _int(terms.get("freight"), "freight", 0, MAX_MONEY)
    tax_percent = _int(terms.get("taxPercent", 0), "taxPercent", 0, 100)
    tax_included = terms.get("taxIncluded", True)
    if type(tax_included) is not bool:
        raise DomainError("taxIncluded must be true or false")
    base = unit * qty + freight
    if base > 10**15:
        raise DomainError("total is too large")
    if not tax_included and tax_percent:
        base += (base * tax_percent + 50) // 100
    return base


# ---------------------------------------------------------------------------
# Requirements
# ---------------------------------------------------------------------------


def empty_requirements() -> dict:
    return {"category": None, "quantity": None, "budget": None, "target": None, "maxDays": None}


def requirements_patch(patch) -> dict:
    if not isinstance(patch, dict):
        raise DomainError("requirements must be an object")
    unknown = set(patch) - set(REQUIREMENT_KEYS)
    if unknown:
        raise DomainError("unknown requirement field: " + ", ".join(sorted(unknown)))
    cleaned = {}
    for key in REQUIREMENT_KEYS:
        if key not in patch or patch[key] is None:
            continue
        value = patch[key]
        if key == "category":
            text = clean_text(value, "category", 2, 60)
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 &/().'\-]*", text):
                raise DomainError("category contains unsupported characters")
            cleaned[key] = text
        elif key == "quantity":
            cleaned[key] = _int(value, "quantity", 1, 1_000_000)
        elif key in ("budget", "target"):
            cleaned[key] = _int(value, key, 1, MAX_MONEY)
        elif key == "maxDays":
            cleaned[key] = _int(value, "maxDays", 1, 3650)
    if "target" in cleaned and "budget" in cleaned and cleaned["target"] > cleaned["budget"]:
        raise DomainError("target cannot exceed the budget ceiling")
    return cleaned


def merge_requirements(current: dict | None, patch: dict) -> dict:
    merged = empty_requirements()
    if current:
        for key in REQUIREMENT_KEYS:
            if current.get(key) is not None:
                merged[key] = current[key]
    merged.update(requirements_patch(patch))
    if merged["target"] is not None and merged["budget"] is not None and merged["target"] > merged["budget"]:
        raise DomainError("target cannot exceed the budget ceiling")
    return merged


def requirements_missing(req: dict | None) -> list[str]:
    req = req or {}
    missing = [key for key in ("category", "quantity", "budget") if not req.get(key)]
    return missing


def requirements_ready(req: dict | None) -> bool:
    return not requirements_missing(req)


# ---------------------------------------------------------------------------
# Quotes
# ---------------------------------------------------------------------------


def _bool(value) -> bool:
    if type(value) is not bool:
        raise DomainError("expected true or false")
    return value


def clean_quote_draft(raw, strict: bool = False) -> dict:
    """Normalize a quote draft.

    In strict mode every field must be valid. In draft mode missing or invalid
    optional fields fall back to safe visible defaults, while core fields stay
    empty so the preview can ask the buyer to correct them.
    """
    if not isinstance(raw, dict):
        raise DomainError("quote must be an object")

    def value(key, default):
        return raw[key] if key in raw and raw[key] not in (None, "") else default

    def text(key, default, fallback):
        try:
            candidate = clean_text(value(key, default), key, 1, 120)
            return candidate
        except DomainError:
            if strict or fallback is None:
                raise
            return fallback

    supplier_raw = raw.get("supplier")
    if strict:
        supplier = clean_supplier(supplier_raw)
    else:
        try:
            supplier = clean_supplier(supplier_raw)
        except DomainError:
            supplier = ""

    item_raw = raw.get("item")
    if strict:
        item = clean_text(item_raw, "item", 2, 120)
    else:
        try:
            item = clean_text(item_raw, "item", 2, 120)
        except DomainError:
            item = ""

    def number(key, minimum, maximum, default, optional=False):
        candidate = value(key, default if optional else (0 if key not in raw else raw.get(key)))
        if candidate is None:
            candidate = default
        if isinstance(candidate, str):
            digits = re.sub(r"[^0-9.]", "", candidate)
            try:
                candidate = int(float(digits)) if digits else 0
            except ValueError:
                candidate = 0
        if type(candidate) is float and candidate.is_integer():
            candidate = int(candidate)
        if not _is_int(candidate) or not minimum <= candidate <= maximum:
            if strict:
                raise DomainError(f"{key} must be between {minimum} and {maximum}")
            return minimum if minimum >= 0 else default
        return candidate

    quantity = number("quantity", 0 if not strict else 1, 10**7, 0)
    unit = number("unit", 0 if not strict else 1, MAX_MONEY, 0)
    freight = number("freight", 0, MAX_MONEY, 0)
    tax_percent = number("taxPercent", 0, 28, 0, optional=True)
    days = number("days", 0 if not strict else 1, 365, 0)
    validity_days = number("validityDays", 1, 365, 15, optional=True) or 15
    warranty_months = number("warrantyMonths", 0, 120, 12, optional=True)

    if strict:
        tax_included = _bool(raw.get("taxIncluded", True))
    else:
        tax_included = raw.get("taxIncluded", True)
        if type(tax_included) is not bool:
            tax_included = True

    payment_terms = text("paymentTerms", "Not specified", "Not specified")
    item = item or ("" if not strict else text("item", "", None))

    return {
        "supplier": supplier,
        "item": item,
        "quantity": quantity,
        "unit": unit,
        "freight": freight,
        "taxPercent": tax_percent,
        "taxIncluded": tax_included,
        "days": days,
        "paymentTerms": payment_terms,
        "validityDays": validity_days,
        "warrantyMonths": warranty_months,
    }


def validate_quote(raw, quote_id: str | None = None, source_upload_id: str | None = None) -> dict:
    quote = clean_quote_draft(raw, strict=True)
    quote["quoteId"] = quote_id or ""
    if source_upload_id is not None:
        quote["sourceUploadId"] = source_upload_id
    return quote


def compare_quotes(req: dict | None, quotes: list[dict]) -> list[dict]:
    """Rank confirmed quotes for the requested quantity.

    Eligibility requires enough stock, a deadline within the stated maximum and
    a delivered total within budget. Ineligible quotes sort after eligible ones.
    """
    req = req or {}
    quantity = req.get("quantity")
    budget = req.get("budget")
    max_days = req.get("maxDays")
    rows = []
    for quote in quotes or []:
        reasons = []
        if quantity and quote.get("quantity", 0) < quantity:
            reasons.append("insufficient quantity")
        try:
            total = total_for(quote, quantity or 1)
        except DomainError:
            total = 0
            reasons.append("invalid pricing")
        if quantity and total > budget:
            reasons.append("over budget")
        if max_days and quote.get("days", 0) > max_days:
            reasons.append("late")
        rows.append(
            {
                **quote,
                "total": total,
                "eligible": not reasons and bool(quantity),
                "reasons": reasons,
            }
        )
    rows.sort(
        key=lambda row: (
            not row["eligible"],
            row["total"],
            row["days"],
            supplier_key(row["supplier"]),
        )
    )
    return rows


def best_eligible(ranking: list[dict]) -> dict | None:
    for row in ranking:
        if row.get("eligible"):
            return row
    return None


# ---------------------------------------------------------------------------
# Supplier simulation policy (private to the supplier side)
# ---------------------------------------------------------------------------


def _validated_profile_fields(fields: dict, *, base_qty: int, quote: dict) -> dict:
    out = {}
    if "maxDiscountPct" in fields:
        out["maxDiscountPct"] = _int(fields["maxDiscountPct"], "maxDiscountPct", 0, 30)
    if "maxQty" in fields:
        out["maxQty"] = _int(fields["maxQty"], "maxQty", base_qty, quote["quantity"])
    if "maxRounds" in fields:
        out["maxRounds"] = _int(fields["maxRounds"], "maxRounds", 1, 6)
    if "freightFloor" in fields:
        out["freightFloor"] = _int(fields["freightFloor"], "freightFloor", 0, quote["freight"])
    if "maxDays" in fields:
        out["maxDays"] = _int(fields["maxDays"], "maxDays", 1, 365)
    if "allowedPaymentTerms" in fields:
        terms = fields["allowedPaymentTerms"]
        if isinstance(terms, str):
            terms = [part.strip() for part in terms.split(",") if part.strip()]
        if not isinstance(terms, list) or not 1 <= len(terms) <= 6:
            raise DomainError("allowedPaymentTerms must contain 1-6 entries")
        cleaned = []
        seen = set()
        for term in terms:
            text = clean_text(term, "payment term", 1, 40)
            if text.lower() not in seen:
                seen.add(text.lower())
                cleaned.append(text)
        if supplier_key(quote["paymentTerms"]) not in seen:
            cleaned.append(quote["paymentTerms"])
        out["allowedPaymentTerms"] = cleaned[:6]
    return out


def make_supplier_profile(quote: dict, base_qty: int, overrides: dict | None = None) -> dict:
    """Build the hidden supplier simulation policy from a confirmed quote.

    The profile tells the simulated supplier how far it may concede. It is
    stored separately from public conversation data and is never sent to the
    Buyer or Assistant runtime.
    """
    base_qty = _int(base_qty, "base quantity", 1, 10**7)
    if base_qty > quote["quantity"]:
        raise DomainError("the quoted quantity does not cover the requested base quantity")
    defaults = {
        "maxDiscountPct": DEFAULT_MAX_DISCOUNT_PCT,
        "maxQty": quote["quantity"],
        "maxRounds": DEFAULT_MAX_ROUNDS,
        "freightFloor": quote["freight"],
        "maxDays": quote["days"],
        "allowedPaymentTerms": [quote["paymentTerms"]],
    }
    defaults.update(_validated_profile_fields(overrides or {}, base_qty=base_qty, quote=quote))
    allowed = []
    seen = set()
    for term in defaults["allowedPaymentTerms"]:
        if term.lower() not in seen:
            seen.add(term.lower())
            allowed.append(term)
    for term in (quote["paymentTerms"], "Net 30", "Net 45"):
        if len(allowed) >= 6:
            break
        if term.lower() not in seen:
            seen.add(term.lower())
            allowed.append(term)

    profile = {
        "quoteId": quote.get("quoteId", ""),
        "supplier": quote["supplier"],
        "baseQty": base_qty,
        "quotedUnit": quote["unit"],
        "quotedFreight": quote["freight"],
        "quotedDays": quote["days"],
        "quotedPaymentTerms": quote["paymentTerms"],
        "quotedAvailability": quote["quantity"],
        "quotedTotalAtBase": total_for(quote, base_qty),
        "taxPercent": quote.get("taxPercent", 0),
        "taxIncluded": quote.get("taxIncluded", True),
        "warrantyMonths": quote.get("warrantyMonths", 12),
        **defaults,
        "allowedPaymentTerms": allowed,
    }
    profile["floorUnitBase"] = _floor_unit_base(profile)
    profile["floorTotalAtBase"] = supplier_floor_total(profile, base_qty)
    profile["_simulation"] = True
    return profile


def update_supplier_profile(profile: dict, patch: dict) -> dict:
    if not isinstance(patch, dict):
        raise DomainError("profile update must be an object")
    unknown = set(patch) - set(PROFILE_EDITABLE)
    if unknown:
        raise DomainError("unknown simulation field: " + ", ".join(sorted(unknown)))
    quote = {
        "supplier": profile["supplier"],
        "quantity": profile["maxQty"],
        "unit": profile["quotedUnit"],
        "freight": profile["quotedFreight"],
        "days": profile["quotedDays"],
        "paymentTerms": profile["quotedPaymentTerms"],
        "taxPercent": profile["taxPercent"],
        "taxIncluded": profile["taxIncluded"],
    }
    availability = profile.get("quotedAvailability", profile["maxQty"])
    validation_quote = dict(quote, quantity=availability)
    fields = _validated_profile_fields(patch, base_qty=profile["baseQty"], quote=validation_quote)
    updated = dict(profile)
    updated.update(fields)
    if "allowedPaymentTerms" in fields:
        updated["allowedPaymentTerms"] = fields["allowedPaymentTerms"]
    updated["floorUnitBase"] = _floor_unit_base(updated)
    updated["floorTotalAtBase"] = supplier_floor_total(updated, updated["baseQty"])
    return updated


def profile_overrides(profile: dict) -> dict:
    return {key: profile[key] for key in PROFILE_EDITABLE if key in profile}


def _floor_unit_base(profile: dict) -> int:
    return (profile["quotedUnit"] * (10000 - profile["maxDiscountPct"] * 100) + 5000) // 10000


def _volume_steps(profile: dict, quantity: int) -> int:
    extra = max(0, quantity - profile["baseQty"]) * 100
    return extra // (profile["baseQty"] * VOLUME_STEP_PCT)


def simulation_floor_unit(profile: dict, quantity: int) -> int:
    steps = _volume_steps(profile, quantity)
    bonus_bps = min(MAX_VOLUME_BONUS_BPS, steps * VOLUME_BONUS_BPS_PER_STEP)
    base = _floor_unit_base(profile)
    return (base * (10000 - bonus_bps) + 5000) // 10000


def supplier_floor_total(profile: dict, quantity: int) -> int:
    terms = {
        "unit": simulation_floor_unit(profile, quantity),
        "freight": profile["freightFloor"],
        "taxPercent": profile["taxPercent"],
        "taxIncluded": profile["taxIncluded"],
    }
    return total_for(terms, quantity)


def simulation_ceiling_total(profile: dict, quantity: int) -> int:
    """A counteroffer may never be worse than the original quote at that quantity."""
    terms = {
        "unit": profile["quotedUnit"],
        "freight": profile["quotedFreight"],
        "taxPercent": profile["taxPercent"],
        "taxIncluded": profile["taxIncluded"],
    }
    return total_for(terms, quantity)


def _canonical_payment_term(terms: list[str], candidate: str) -> str | None:
    key = supplier_key(candidate)
    for term in terms:
        if supplier_key(term) == key:
            return term
    return None


def _offer_common_errors(offer: dict, quote: dict) -> list[str]:
    errors = []
    if offer["unit"] > quote["unit"]:
        errors.append("unit price cannot exceed the quoted unit price")
    if offer["freight"] > quote["freight"]:
        errors.append("freight cannot exceed the quoted freight")
    return errors


def supplier_policy_errors(profile: dict, offer: dict) -> list[str]:
    """Check whether a supplier offer is permitted by its own private policy."""
    errors = []
    qty = offer["quantity"]
    if qty < profile["baseQty"]:
        errors.append(f"quantity is below the supplier base quantity of {profile['baseQty']}")
    if qty > profile["maxQty"]:
        errors.append(f"quantity exceeds the supplier ceiling of {profile['maxQty']}")
    if offer["days"] > profile["maxDays"]:
        errors.append(f"lead time exceeds the supplier limit of {profile['maxDays']} days")
    if _canonical_payment_term(profile["allowedPaymentTerms"], offer["paymentTerms"]) is None:
        errors.append("payment terms are not permitted by the supplier")
    if offer["freight"] < profile["freightFloor"]:
        errors.append("freight is below the supplier freight floor")
    if offer["unit"] > profile["quotedUnit"]:
        errors.append("unit price exceeds the supplier's quoted unit price")
    total = total_for(offer, qty)
    floor = supplier_floor_total(profile, qty)
    if total < floor:
        errors.append("offer is below the supplier's private reservation total")
    ceiling = simulation_ceiling_total(profile, qty)
    if total > ceiling:
        errors.append("counteroffer is worse than the supplier's original quote at that quantity")
    return errors


# ---------------------------------------------------------------------------
# Mandates and offers
# ---------------------------------------------------------------------------


def make_mandate(req: dict, quote: dict, target_total: int, quantity_max: int, profile: dict) -> dict:
    if not requirements_ready(req):
        raise DomainError("requirements are incomplete")
    _int(target_total, "target", 1, req["budget"])
    _int(quantity_max, "maximum quantity", req["quantity"], quote["quantity"])
    max_rounds = profile.get("maxRounds", DEFAULT_MAX_ROUNDS)
    return {
        "supplier": quote["supplier"],
        "quoteId": quote.get("quoteId", ""),
        "targetTotal": target_total,
        "ceilingTotal": req["budget"],
        "quantityMin": req["quantity"],
        "quantityMax": quantity_max,
        "maxDays": min(req["maxDays"], quote["days"]) if req.get("maxDays") else quote["days"],
        "allowedPaymentTerms": list(profile["allowedPaymentTerms"]),
        "maxRounds": min(6, max(1, int(max_rounds))),
        "roundsCompleted": 0,
    }


def _normalize_offer(raw, quote: dict) -> dict:
    if not isinstance(raw, dict):
        raise DomainError("offer must be an object")
    offer = {
        "unit": _int(raw.get("unit"), "unit", 1, MAX_MONEY),
        "quantity": _int(raw.get("quantity"), "quantity", 1, 10**7),
        "freight": _int(raw.get("freight"), "freight", 0, quote["freight"]),
        "days": _int(raw.get("days"), "days", 1, 365),
        "paymentTerms": clean_text(raw.get("paymentTerms"), "paymentTerms", 1, 40),
        "taxPercent": quote.get("taxPercent", 0),
        "taxIncluded": quote.get("taxIncluded", True),
        "warrantyMonths": quote.get("warrantyMonths", 12),
    }
    if offer["freight"] > quote["freight"]:
        raise DomainError("freight cannot exceed the quoted freight")
    return offer


def mandate_errors(mandate: dict, quote: dict, offer: dict) -> list[str]:
    errors = _offer_common_errors(offer, quote)
    total = total_for(offer, offer["quantity"])
    if total > mandate["ceilingTotal"]:
        errors.append(f"delivered total {format_inr(total)} exceeds the mandate ceiling")
    if offer["quantity"] < mandate["quantityMin"]:
        errors.append(f"quantity is below the mandate minimum of {mandate['quantityMin']}")
    if offer["quantity"] > mandate["quantityMax"]:
        errors.append(f"quantity exceeds the mandate maximum of {mandate['quantityMax']}")
    if offer["days"] > mandate["maxDays"]:
        errors.append(f"lead time exceeds the mandate limit of {mandate['maxDays']} days")
    if _canonical_payment_term(mandate["allowedPaymentTerms"], offer["paymentTerms"]) is None:
        errors.append("payment terms are outside the mandate")
    if quote.get("quoteId") and mandate.get("quoteId") and quote["quoteId"] != mandate["quoteId"]:
        errors.append("offer does not belong to the mandated quotation")
    return errors


def normalize_message(value) -> str:
    return clean_text(value, "message", 1, 600)


def check_buyer_response(
    mandate: dict,
    quote: dict,
    raw_response,
    last_supplier_offer: dict | None,
    round_no: int,
) -> tuple[dict | None, list[str]]:
    """Validate the Buyer agent's reply against the buyer's mandate."""
    if not isinstance(raw_response, dict):
        return None, ["buyer response must be an object"]
    action = raw_response.get("action")
    if action not in ("offer", "accept", "walk_away"):
        return None, ["buyer action must be offer, accept or walk_away"]
    try:
        message = normalize_message(raw_response.get("message"))
    except DomainError as exc:
        return None, [str(exc)]

    if action == "offer":
        try:
            offer = _normalize_offer(raw_response.get("offer"), quote)
        except DomainError as exc:
            return None, [str(exc)]
        errors = mandate_errors(mandate, quote, offer)
        if errors:
            return None, errors
        return {"action": "offer", "offer": offer, "total": total_for(offer), "message": message}, []

    if action == "accept":
        if round_no <= 1 or not last_supplier_offer:
            return None, ["there is no supplier counteroffer to accept yet"]
        try:
            offer = _normalize_offer(last_supplier_offer, quote)
        except DomainError as exc:
            return None, [str(exc)]
        errors = mandate_errors(mandate, quote, offer)
        if errors:
            return None, ["the supplier's offer is outside the buyer mandate: " + "; ".join(errors)]
        return {"action": "accept", "total": total_for(offer), "message": message}, []

    return {"action": "walk_away", "message": message}, []


def check_supplier_response(
    profile: dict,
    quote: dict,
    raw_response,
    buyer_offer: dict,
) -> tuple[dict | None, list[str]]:
    """Validate the simulated supplier's reply against its private policy."""
    if not isinstance(raw_response, dict):
        return None, ["supplier response must be an object"]
    action = raw_response.get("action")
    if action not in ("accept", "counter", "reject"):
        return None, ["supplier action must be accept, counter or reject"]
    try:
        message = normalize_message(raw_response.get("message"))
    except DomainError as exc:
        return None, [str(exc)]

    if action == "accept":
        errors = supplier_policy_errors(profile, buyer_offer)
        if errors:
            return None, ["buyer offer is not acceptable under the supplier policy: " + "; ".join(errors)]
        return {"action": "accept", "total": total_for(buyer_offer), "message": message}, []

    if action == "counter":
        try:
            offer = _normalize_offer(raw_response.get("offer"), quote)
        except DomainError as exc:
            return None, [str(exc)]
        errors = supplier_policy_errors(profile, offer)
        if errors:
            return None, errors
        return {"action": "counter", "offer": offer, "total": total_for(offer), "message": message}, []

    return {"action": "reject", "message": message}, []


def public_history(rounds: list[dict], limit: int = 8) -> list[dict]:
    """Offers and messages safe to show to both negotiating agents."""
    history = []
    for row in rounds:
        buyer = row.get("buyer")
        if buyer:
            history.append(
                {
                    "round": row.get("round"),
                    "actor": "buyer",
                    "action": buyer.get("action"),
                    "offer": buyer.get("offer"),
                    "total": buyer.get("total"),
                    "message": buyer.get("message"),
                }
            )
        supplier = row.get("supplier")
        if supplier:
            history.append(
                {
                    "round": row.get("round"),
                    "actor": "supplier",
                    "action": supplier.get("action"),
                    "offer": supplier.get("offer"),
                    "total": supplier.get("total"),
                    "message": supplier.get("message"),
                }
            )
    return history[-limit:]
