"""All amounts are whole INR. Only this module makes eligibility decisions."""

import math
import re


def clean(text):
    text = re.sub(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]+", "[EMAIL]", text)
    return re.sub(r"(?<!\w)\+?\d[\d ().-]{7,}\d(?!\w)", "[PHONE]", text)


def validate(data):
    def require(ok):
        if not ok:
            raise ValueError("Invalid tender")

    def number(x):
        require(type(x) is int and 1 <= x <= 10000000)

    require(
        type(data) is dict
        and set(data)
        == {"quantity", "max_days", "budget", "quotes", "documents", "question"}
    )
    for k in ["quantity", "max_days", "budget"]:
        number(data[k])
    rows = data["quotes"]
    require(type(rows) is list and 2 <= len(rows) <= 8)
    seen = set()
    for row in rows:
        require(
            type(row) is dict and set(row) == {"supplier", "unit", "freight", "days"}
        )
        name = row["supplier"]
        require(
            isinstance(name, str)
            and re.fullmatch("[A-Za-z]{2,20}", name)
            and name.lower() not in seen
        )
        seen.add(name.lower())
        for k in ["unit", "days"]:
            number(row[k])
        require(type(row["freight"]) is int and 0 <= row["freight"] <= 10000000)
    docs = data["documents"]
    require(type(docs) is list and 1 <= len(docs) <= 6)
    for s in docs + [data["question"]]:
        require(isinstance(s, str) and 1 <= len(s.strip()) and len(s) <= 600)
    return dict(
        data, documents=list(map(clean, docs)), question=clean(data["question"])
    )


def compare(data):
    rows = []
    for q in data["quotes"]:
        total = q["unit"] * data["quantity"] + q["freight"]
        reasons = []
        if q["days"] > data["max_days"]:
            reasons.append("late")
        if total > data["budget"]:
            reasons.append("over budget")
        rows.append(dict(q, total=total, excluded=reasons))
    rows.sort(key=lambda r: (bool(r["excluded"]), r["total"], r["days"], r["supplier"]))
    return rows


def negotiate(rows, quantity):
    if rows[0]["excluded"]:
        return {"decision": "REVIEW", "reason": "No eligible supplier"}
    best = rows[0]
    rate = 5 if quantity >= 100 else 2
    saving = best["total"] * rate // 100
    return dict(
        decision="PROPOSE",
        supplier=best["supplier"],
        quoted=best["total"],
        ask=best["total"] - saving,
        potential_saving=saving,
        discount_pct=rate,
    )


def retrieve(data, embed):
    def cosine(x, y):
        return sum(a * b for a, b in zip(x, y, strict=True)) / (
            math.hypot(*x) * math.hypot(*y) or 1
        )

    query = embed(data["question"])
    index = [
        dict(id=f"D{i}", text=s, score=round(cosine(query, embed(s)), 5))
        for i, s in enumerate(data["documents"], 1)
    ]
    return sorted(index, key=lambda x: -x["score"])[:2]


def render(result):
    d = result["proposal"]
    lines = [
        "# BidDesk | Buyer review",
        "",
        "INR, including freight. No order has been placed.",
        "",
        "| Supplier | Days | Total | Eligibility |",
        "|---|---:|---:|---|",
    ]
    for r in result["ranking"]:
        lines.append(
            f"| {r['supplier']} | {r['days']} | {r['total']:,} | {', '.join(r['excluded']) or 'Eligible'} |"
        )
    lines += ["", "## Proposed action", ""]
    if d["decision"] == "REVIEW":
        lines.append("No eligible supplier. Request revised quotes.")
    else:
        lines.append(
            f"Ask {d['supplier']} for INR {d['ask']:,}. Potential saving INR {d['potential_saving']:,} ({d['discount_pct']}%)."
        )
    lines += [
        "",
        *([result["market"], ""] if "market" in result else []),
        "## Advisory notes",
        "",
        result["notes"],
        "",
        "## Retrieved evidence",
        "",
    ]
    lines.extend(f"- [{x['id']}] {x['text']}" for x in result["sources"])
    return "\n".join(lines) + "\n"
