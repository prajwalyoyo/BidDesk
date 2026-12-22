"""Generate synthetic text-layer quotation PDFs used by the demo and tests."""

from __future__ import annotations

import shutil
from pathlib import Path

from fpdf import FPDF

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "examples" / "quotes"
WEB_OUT = ROOT / "web" / "public" / "samples"

SAMPLES = {
    "aster": {
        "Supplier": "Aster Systems",
        "Item": "Business Laptop Pro 14 (16GB RAM, 512GB SSD)",
        "Available quantity": "120 units",
        "Unit price (INR)": "43,000",
        "Freight (INR)": "50,000",
        "GST": "Included",
        "Lead time": "21 days",
        "Payment terms": "Net 15",
        "Quote validity": "12 days",
        "Warranty": "24 months",
    },
    "bay": {
        "Supplier": "Bay Technologies",
        "Item": "Business Laptop Pro 14 (16GB RAM, 512GB SSD)",
        "Available quantity": "150 units",
        "Unit price (INR)": "41,000",
        "Freight (INR)": "1,20,000",
        "GST": "Included",
        "Lead time": "10 days",
        "Payment terms": "Net 30",
        "Quote validity": "15 days",
        "Warranty": "12 months",
    },
    "cedar": {
        "Supplier": "Cedar Devices",
        "Item": "Business Laptop Pro 14 (16GB RAM, 512GB SSD)",
        "Available quantity": "110 units",
        "Unit price (INR)": "44,500",
        "Freight (INR)": "1,00,000",
        "GST": "Included",
        "Lead time": "12 days",
        "Payment terms": "Net 45",
        "Quote validity": "20 days",
        "Warranty": "12 months",
    },
}


def make_pdf(slug: str, fields: dict) -> bytes:
    pdf = FPDF(format="A4", unit="mm")
    pdf.set_auto_page_break(False)
    pdf.set_margins(20, 18, 20)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 18)
    pdf.set_text_color(20, 35, 31)
    pdf.cell(0, 10, fields["Supplier"], new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(85, 95, 90)
    pdf.cell(0, 6, "Synthetic supplier quotation for BidDesk training", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 6, f"Reference: BD-Q-{slug.upper()}-2026", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)
    pdf.set_draw_color(15, 91, 78)
    pdf.set_line_width(0.8)
    pdf.line(20, pdf.get_y(), 190, pdf.get_y())
    pdf.ln(6)
    for index, (label, value) in enumerate(fields.items()):
        pdf.set_font("Helvetica", "B", 10.5)
        pdf.set_text_color(20, 35, 31)
        pdf.cell(58, 9, label, new_x="RIGHT", new_y="TOP")
        pdf.set_font("Helvetica", "", 10.5)
        pdf.cell(0, 9, value, new_x="LMARGIN", new_y="NEXT")
        pdf.set_draw_color(220, 214, 200)
        pdf.set_line_width(0.2)
        pdf.line(20, pdf.get_y() + 1, 190, pdf.get_y() + 1)
        pdf.ln(1.5)
    pdf.ln(5)
    pdf.set_font("Helvetica", "", 9)
    pdf.set_text_color(85, 95, 90)
    pdf.multi_cell(
        0,
        5,
        "This is a fictional quotation created for a procurement workflow demo. Prices are in Indian rupees. "
        "Contact for this demonstration: demo@example.org, +91 9876543210. These details are redacted before any "
        "model sees the document.",
    )
    pdf.ln(4)
    pdf.multi_cell(
        0,
        5,
        "Commercial terms: Prices include packing and standard delivery. Order acceptance and final terms are "
        "subject to written confirmation. Supplier agents in BidDesk are simulations and are not authorised to "
        "bind this supplier.",
    )
    return bytes(pdf.output())


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    WEB_OUT.mkdir(parents=True, exist_ok=True)
    for slug, fields in SAMPLES.items():
        data = make_pdf(slug, fields)
        target = OUT / f"{slug}.pdf"
        target.write_bytes(data)
        shutil.copyfile(target, WEB_OUT / f"{slug}.pdf")
        print(f"wrote {target.relative_to(ROOT)} ({len(data):,} bytes)")


if __name__ == "__main__":
    main()
