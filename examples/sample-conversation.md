# Sample conversation (simulated agents)

This transcript matches the local demo flow and the deterministic tests. Totals and labels are produced by `biddesk_core/domain.py`; wording from the deployed Bedrock model may vary while the numbers and constraints do not.

**You:** I want to purchase 100 laptops within ₹45 lakh, delivered within 14 days. Find me the best supplier.

**BidDesk:** Requirements saved: 100 laptops with a delivered budget of ₹45,00,000 and delivery within 14 days. Upload quotation PDFs and I'll compare them for you.

*You load `aster.pdf`, `bay.pdf` and `cedar.pdf`. Each is extracted, redacted and confirmed.*

**BidDesk:** I found 3 quotations. Bay Technologies is the best eligible option at ₹42,20,000 delivered for 100 laptops — 10-day lead time, Net 30 terms, 12-month warranty. Aster Systems is excluded because its 21-day lead time exceeds your 14-day limit. Cedar Devices is excluded because its ₹45,50,000 delivered total is over budget. For context, the synthetic market benchmark is ₹41,50,000 for 100 units (₹41,500 per unit). Basis: [D1] [D2]. Would you like me to negotiate with Bay Technologies? Tell me a target, for example: 'Try to bring Bay Technologies below ₹40,10,000'.

*Quote comparison table appears: Bay eligible; Aster excluded (late); Cedar excluded (over budget).*

**You:** Yes, try to bring it below ₹40 lakh.

**BidDesk:** I'll negotiate with Bay Technologies for 100 laptops. The mandate is target ₹40,00,000, hard ceiling ₹45,00,000, quantity 100–110, delivery within 10 days, and at most 4 rounds. I'll pause for your approval before anything is final.

**Round 1 — Buyer agent** proposes **₹39,99,900**: 100 units at ₹38,799 per unit plus ₹1,20,000 freight, 10-day delivery, Net 30. "We can offer ₹39,99,900 delivered... That is at or below the buyer's target."

**Round 1 — Supplier agent (simulated)** counteroffers **₹41,09,000**: 100 units at ₹39,890 per unit plus ₹1,20,000 freight. "We can offer ₹41,09,000... We can't accept ₹39,99,900 at 100 units."

**Round 2 — Buyer agent** proposes **₹39,99,920**: 110 units at ₹35,272 per unit plus ₹1,20,000 freight. "We've increased the order from 100 to 110 units to support this price."

**Round 2 — Supplier agent (simulated)** accepts **₹39,99,920** at ₹35,272 per unit plus ₹1,20,000 freight, 10-day delivery, Net 30.

**BidDesk:** Negotiation completed. The simulated agent for Bay Technologies accepted ₹39,99,920 for 110 units — ₹35,272 per unit plus ₹1,20,000 freight, 10-day delivery, Net 30 terms. That is ₹2,20,080 below the original quotation and stays within your ₹45,00,000 ceiling and at or below your ₹40,00,000 target. The negotiation took 2 rounds. I've prepared the revised offer and comparison report for your approval. Nothing has been ordered.

*Approval card: final delivered total ₹39,99,920; original quote ₹42,20,000; simulated change −₹2,20,080; target ₹40,00,000; 110 units; 10-day delivery; Net 30; 12-month warranty; 2 of 4 rounds. Buttons: Approve final offer · Request changes · Reject · Draft report.*

**You:** Approve final offer → comment "Approved for the training demo." → Record approval.

**BidDesk:** Approved. The simulated offer of ₹39,99,920 from Bay Technologies is recorded as your decision. The final approval report is ready to download. No purchase order has been placed.

*The final PDF contains the requirement, ranking, mandate, round transcript, decision, decider subject, timestamp and simulation notice.*

## What is hidden from the Buyer

The default private supplier profile for Bay (visible only to the operator under **Simulation** and passed only to the Supplier runtime) is:

- maximum discount 4% off unit price at 100 units → base floor unit ₹39,360, floor at 100 units ₹40,56,000
- freight floor ₹1,20,000; maximum quantity 150; maximum lead time 10 days; maximum 4 rounds
- allowed payment terms: Net 30, Net 45
- volume concession: 7% off the base floor unit for each full 5% increase in quantity, capped at 14%
- floors: 105 units → ₹39,63,525; 110 units → ₹38,43,500

The Buyer's ₹39,99,900 opening offer is below ₹40,56,000, so the Supplier may counter. The 110-unit offer of ₹39,99,920 is above ₹38,43,500 and inside the Buyer's mandate (≤ ₹40,00,000 target, quantity ≤ 110), so the Supplier may accept. Neither agent decides whether an offer is valid; `domain.py` does.
