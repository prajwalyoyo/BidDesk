"""PDF report generation from authoritative stored records (never model prose alone)."""

from __future__ import annotations

from datetime import datetime, timezone

from biddesk_core import domain as d

INK = (22, 35, 31)
FOREST = (15, 91, 78)
MUTED = (92, 105, 99)
RULE = (205, 198, 181)
PAPER = (248, 245, 238)


def _safe(value) -> str:
    text = "" if value is None else str(value)
    text = text.replace("₹", "INR ").replace("–", "-").replace("—", "-").replace("•", "-")
    return text.encode("latin-1", "replace").decode("latin-1")


class _ReportPDF:
    def __init__(self, data: dict):
        from fpdf import FPDF

        self.data = data
        self.pdf = FPDF(orientation="P", unit="mm", format="A4")
        self.pdf.set_auto_page_break(auto=True, margin=16)
        self.pdf.set_margins(14, 14, 14)
        self.pdf.set_title(_safe("BidDesk procurement report"))
        self.pdf.set_author("BidDesk")
        self.width = 210 - 28

    def text(self, value, height=5, size=9, style="", color=INK, align="L"):
        self.pdf.set_font("Helvetica", style, size)
        self.pdf.set_text_color(*color)
        self.pdf.set_x(self.pdf.l_margin)
        self.pdf.multi_cell(self.width, height, _safe(value), align=align)
        self.pdf.ln(1.2)

    def heading(self, title: str):
        if self.pdf.get_y() > 250:
            self.pdf.add_page()
        self.pdf.ln(2)
        self.pdf.set_font("Helvetica", "B", 11)
        self.pdf.set_text_color(*FOREST)
        self.pdf.cell(0, 7, _safe(title), new_x="LMARGIN", new_y="NEXT")
        self.pdf.set_draw_color(*RULE)
        self.pdf.line(14, self.pdf.get_y(), 14 + self.width, self.pdf.get_y())
        self.pdf.ln(2.5)

    def table(self, headers: list[str], rows: list[list[str]], widths: list[str]):
        self.pdf.set_font("Helvetica", "B", 8)
        self.pdf.set_fill_color(*INK)
        self.pdf.set_text_color(255, 255, 255)
        for header, width in zip(headers, widths):
            self.pdf.cell(width, 6.5, _safe(header), border=0, fill=True, new_x="RIGHT", new_y="TOP")
        self.pdf.ln(6.5)
        self.pdf.set_text_color(*INK)
        self.pdf.set_font("Helvetica", "", 8)
        for index, row in enumerate(rows):
            fill = index % 2 == 0
            self.pdf.set_fill_color(*(PAPER if fill else (255, 255, 255)))
            for value, width in zip(row, widths):
                self.pdf.cell(width, 6.2, _safe(value)[:70], border=0, fill=True, new_x="RIGHT", new_y="TOP")
            self.pdf.ln(6.2)
        self.pdf.ln(2)

    def key_values(self, pairs: list[tuple[str, str]]):
        for label, value in pairs:
            if not value:
                continue
            self.pdf.set_font("Helvetica", "B", 8.5)
            self.pdf.set_text_color(*MUTED)
            self.pdf.cell(48, 5.4, _safe(label), new_x="RIGHT", new_y="TOP")
            self.pdf.set_font("Helvetica", "", 8.5)
            self.pdf.set_text_color(*INK)
            self.pdf.multi_cell(self.width - 48, 5.4, _safe(value))
            self.pdf.ln(0.7)

    def build(self) -> bytes:
        data = self.data
        kind = data.get("kind", "draft")
        final = kind == "final"
        decision = data.get("decision") or {}
        self.pdf.add_page()

        # Header band
        self.pdf.set_fill_color(*INK)
        self.pdf.rect(0, 0, 210, 31, style="F")
        self.pdf.set_xy(14, 8)
        self.pdf.set_font("Helvetica", "B", 19)
        self.pdf.set_text_color(255, 255, 255)
        self.pdf.cell(90, 8, "BidDesk", new_x="RIGHT", new_y="TOP")
        self.pdf.set_font("Helvetica", "", 8.5)
        self.pdf.set_text_color(214, 225, 219)
        self.pdf.cell(92, 6, "Procurement negotiation report", align="R", new_x="LMARGIN", new_y="NEXT")
        self.pdf.set_x(14)
        self.pdf.set_font("Helvetica", "", 8)
        self.pdf.cell(0, 5, "APPROVAL RECORD" if final else "DRAFT FOR BUYER APPROVAL", new_x="LMARGIN", new_y="NEXT")
        self.pdf.set_y(36)

        generated = data.get("generatedAt") or datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.key_values(
            [
                ("Status", "Final decision recorded" if final else "Awaiting buyer approval"),
                ("Supplier (simulated)", data.get("supplier", "")),
                ("Conversation", data.get("conversationId", "")),
                ("Run / negotiation", f"{data.get('runId', '')} / {data.get('negotiationId', '')}"),
                ("Generated (UTC)", generated),
            ]
        )

        req = data.get("requirements") or {}
        self.heading("Buyer requirement")
        self.key_values(
            [
                ("Item", f"{req.get('quantity', '')} {req.get('category', '')}".strip()),
                ("Total budget", d.format_inr_ascii(req["budget"]) if req.get("budget") else ""),
                ("Negotiation target", d.format_inr_ascii(req["target"]) if req.get("target") else "No explicit target"),
                ("Delivery limit", f"{req.get('maxDays')} days" if req.get("maxDays") else "Not specified"),
            ]
        )

        ranking = data.get("ranking") or []
        if ranking:
            self.heading("Quotation comparison")
            rows = []
            for row in ranking:
                status = "Eligible" if row.get("eligible") else "; ".join(row.get("reasons") or ["Excluded"])
                rows.append(
                    [
                        row.get("supplier", ""),
                        d.format_inr_ascii(row.get("total", 0)),
                        str(row.get("days", "")),
                        status,
                    ]
                )
            self.table(
                ["Supplier", "Delivered total", "Days", "Eligibility"],
                rows,
                [48, 48, 20, 66],
            )
            self.text(
                "Delivered total = unit price x requested quantity + freight, including tax when quoted exclusive of tax. "
                "The ranking above is computed by deterministic rules, not by a language model.",
                size=8,
                color=MUTED,
            )

        mandate = data.get("mandate") or {}
        self.heading("Negotiation mandate and authority")
        self.key_values(
            [
                ("Authorised supplier", mandate.get("supplier", "")),
                ("Target total", d.format_inr_ascii(mandate["targetTotal"]) if mandate.get("targetTotal") is not None else ""),
                ("Hard ceiling", d.format_inr_ascii(mandate["ceilingTotal"]) if mandate.get("ceilingTotal") is not None else ""),
                (
                    "Quantity range",
                    f"{mandate.get('quantityMin', '')} - {mandate.get('quantityMax', '')} units"
                    if mandate
                    else "",
                ),
                ("Delivery limit", f"{mandate.get('maxDays')} days" if mandate.get("maxDays") else ""),
                ("Payment terms allowed", ", ".join(mandate.get("allowedPaymentTerms") or [])),
                ("Round limit", str(mandate.get("maxRounds", "")) if mandate else ""),
            ]
        )

        rounds = data.get("rounds") or []
        self.heading("Negotiation transcript")
        if not rounds:
            self.text("No negotiation rounds were recorded.", color=MUTED)
        for row in rounds:
            self.pdf.set_font("Helvetica", "B", 9)
            self.pdf.set_text_color(*FOREST)
            self.pdf.cell(0, 6, _safe(f"Round {row.get('round')}"), new_x="LMARGIN", new_y="NEXT")
            self._turn("Buyer agent", row.get("buyer") or {})
            if row.get("supplier"):
                self._turn("Supplier agent (simulated)", row.get("supplier") or {}, show_action=True)
            self.pdf.ln(1.5)

        outcome = data.get("outcome") or {}
        self.heading("Outcome")
        accepted = outcome.get("status") == "accepted" and outcome.get("finalTotal") is not None
        final_offer = outcome.get("finalOffer") or {}
        if accepted:
            initial = data.get("initialTotal")
            final_total = outcome.get("finalTotal")
            saving = (initial - final_total) if initial is not None else None
            self.key_values(
                [
                    ("Result", "Offer accepted inside the mandate"),
                    (
                        "Final offer",
                        f"{d.format_inr_ascii(final_total)} for {final_offer.get('quantity')} units "
                        f"({d.format_inr_ascii(final_offer.get('unit', 0))}/unit + "
                        f"{d.format_inr_ascii(final_offer.get('freight', 0))} freight)",
                    ),
                    ("Original quotation", d.format_inr_ascii(initial) if initial is not None else ""),
                    (
                        "Simulated change",
                        f"{d.format_inr_ascii(-saving)} saving" if saving is not None and saving >= 0 else (f"{d.format_inr_ascii(-saving)} increase" if saving is not None else ""),
                    ),
                    ("Delivery", f"{final_offer.get('days')} days" if final_offer else ""),
                    ("Payment terms", final_offer.get("paymentTerms", "")),
                ]
            )
        else:
            last = outcome.get("lastSupplierOffer")
            self.key_values(
                [
                    ("Result", "No agreement inside the mandate"),
                    (
                        "Last supplier position",
                        f"{d.format_inr_ascii(outcome.get('lastSupplierTotal', 0))} for {last.get('quantity')} units"
                        if last
                        else "No counteroffer recorded",
                    ),
                ]
            )

        self.heading("Recommended next step" if not final else "Buyer decision")
        if final:
            decision_name = {"approve": "Approved", "reject": "Rejected"}.get(decision.get("decision"), str(decision.get("decision", "")))
            self.key_values(
                [
                    ("Decision", decision_name),
                    ("Decided by", decision.get("decidedBy", "")),
                    ("Decided at (UTC)", decision.get("decidedAt", "")),
                    ("Comment", decision.get("comment", "") or "No comment provided"),
                ]
            )
            self.text(
                "This record confirms the buyer's decision on the simulated offer above. No purchase order, payment, "
                "email or contact with a real supplier was created by BidDesk.",
                size=8.5,
            )
        else:
            self.text(
                "Approve records acceptance of the final offer shown above. Reject closes the negotiation. "
                "Request changes reopens negotiation under a revised mandate. Approving does not place an order.",
                size=8.5,
            )
        self.text(data.get("summaryMessage", ""), size=8.5)

        sources = data.get("sources") or []
        if sources:
            self.heading("Policy passages used by the assistant")
            for source in sources:
                self.text(f"[{source.get('id')}] {source.get('title', '')}: {source.get('text', '')}", size=8, height=4.5)

        self.pdf.ln(2)
        self.pdf.set_draw_color(*RULE)
        self.pdf.line(14, self.pdf.get_y(), 14 + self.width, self.pdf.get_y())
        self.pdf.ln(2)
        self.pdf.set_font("Helvetica", "", 7.5)
        self.pdf.set_text_color(*MUTED)
        self.pdf.set_x(self.pdf.l_margin)
        self.pdf.multi_cell(
            self.width,
            4,
            _safe(
                "Simulation notice: supplier agents are synthetic and non-binding; no real vendor was contacted. "
                "The market benchmark is fictional training data. Quotes containing PII were redacted before model use. "
                "Amounts are whole INR and generated from stored structured records."
            ),
        )
        return bytes(self.pdf.output())

    def _turn(self, label: str, turn: dict, show_action: bool = False):
        action = str(turn.get("action") or "").upper()
        total = turn.get("total")
        offer = turn.get("offer") or {}
        bits = []
        if show_action and action:
            bits.append(action)
        if total is not None:
            bits.append(d.format_inr_ascii(total))
        if offer:
            bits.append(f"{offer.get('quantity')} units at {d.format_inr_ascii(offer.get('unit', 0))}/unit")
            bits.append(f"{offer.get('days')}-day delivery")
            bits.append(str(offer.get("paymentTerms", "")))
        head = f"{label}" + ((" - " + " | ".join(bits)) if bits else "")
        self.pdf.set_font("Helvetica", "B", 8.2)
        self.pdf.set_text_color(*INK)
        self.pdf.set_x(self.pdf.l_margin)
        self.pdf.multi_cell(self.width, 4.8, _safe(head))
        message = turn.get("message")
        if message:
            self.pdf.set_font("Helvetica", "I", 8.2)
            self.pdf.set_text_color(*MUTED)
            self.pdf.set_x(self.pdf.l_margin)
            self.pdf.multi_cell(self.width, 4.6, _safe('"' + str(message) + '"'))
        self.pdf.ln(1)


def generate_pdf(data: dict) -> bytes:
    return _ReportPDF(data).build()
