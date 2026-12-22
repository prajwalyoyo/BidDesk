import unittest

from tests.helpers import NEGOTIATE_REQUEST, SAMPLE_REQUEST, quote_bytes
from agents.biddesk_agents import runtime, simulation
from backend.pdfs import extract_pdf_text
from biddesk_core import domain as d
from biddesk_core.policies import retrieve_policies

from tests.test_domain import REQ, base_mandate, bay, bay_profile, offer, sample_quotes


def public_quotes():
    ranking = d.compare_quotes(REQ, sample_quotes())
    return [
        {
            "supplier": row["supplier"],
            "item": row["item"],
            "days": row["days"],
            "eligible": row["eligible"],
            "deliveredTotalAtRequestedQuantity": row["total"],
        }
        for row in ranking
    ]


def summarize_payload(round_count=2):
    turns = []
    for round_no in (1, 2):
        turns.append({"round": round_no, "actor": "buyer", "action": "offer", "total": 3_999_900, "message": "Offer"})
        turns.append({"round": round_no, "actor": "supplier", "action": "counter", "total": 4_109_000, "message": "Counter"})
    return {
        "supplier": "Bay Technologies",
        "outcome": {
            "status": "accepted",
            "acceptedBy": "supplier",
            "finalOffer": offer(35_272, quantity=110),
            "finalTotal": 3_999_920,
            "round": 2,
        },
        "targetTotal": 4_000_000,
        "ceilingTotal": 4_500_000,
        "initialTotal": 4_220_000,
        "roundCount": round_count,
        "rounds": turns,
    }


class ExtractionAndPlanning(unittest.TestCase):
    def test_pdf_text_and_extraction_for_all_samples(self):
        expected = {
            "aster": ("Aster Systems", 43_000, 50_000, 120, 21, "Net 15"),
            "bay": ("Bay Technologies", 41_000, 120_000, 150, 10, "Net 30"),
            "cedar": ("Cedar Devices", 44_500, 100_000, 110, 12, "Net 45"),
        }
        for slug, (supplier, unit, freight, qty, days, terms) in expected.items():
            text, pages = extract_pdf_text(quote_bytes(slug))
            self.assertEqual(pages, 1)
            result = simulation.simulate({"role": "assistant", "flow": "extract_quote", "text": text})
            quote = result["quote"]
            self.assertEqual(quote["supplier"], supplier)
            self.assertEqual(quote["unit"], unit)
            self.assertEqual(quote["freight"], freight)
            self.assertEqual(quote["quantity"], qty)
            self.assertEqual(quote["days"], days)
            self.assertEqual(quote["paymentTerms"], terms)
            self.assertTrue(quote["taxIncluded"])
            d.validate_quote(quote)

    def test_pdf_pii_is_redacted_before_model(self):
        text, _ = extract_pdf_text(quote_bytes("bay"))
        redacted = d.redact_pii(text)
        self.assertNotIn("demo@example.org", redacted)
        self.assertNotIn("9876543210", redacted)
        self.assertIn("[EMAIL]", redacted)
        self.assertIn("[PHONE]", redacted)

    def test_plan_from_initial_request(self):
        plan = simulation.simulate(
            {
                "role": "assistant",
                "flow": "plan",
                "requirements": {},
                "quotes": [],
                "history": [],
                "userMessage": SAMPLE_REQUEST,
                "trigger": "message",
            }
        )
        self.assertEqual(plan["action"], "save_requirements")
        self.assertEqual(plan["requirements"]["quantity"], 100)
        self.assertEqual(plan["requirements"]["category"], "laptops")
        self.assertEqual(plan["requirements"]["budget"], 4_500_000)
        self.assertIn("Upload quotation PDFs", plan["assistantMessage"])

    def test_plan_after_quotes_confirmed_requests_analysis(self):
        plan = simulation.simulate(
            {
                "role": "assistant",
                "flow": "plan",
                "requirements": REQ,
                "quotes": public_quotes(),
                "userMessage": "",
                "trigger": "quotes_confirmed",
            }
        )
        self.assertEqual(plan["action"], "analyze")

    def test_plan_negotiation_target_is_not_budget(self):
        plan = simulation.simulate(
            {
                "role": "assistant",
                "flow": "plan",
                "requirements": REQ,
                "quotes": public_quotes(),
                "history": [{"role": "assistant", "text": "Would you like me to negotiate?"}],
                "userMessage": NEGOTIATE_REQUEST,
                "trigger": "message",
            }
        )
        self.assertEqual(plan["action"], "negotiate")
        self.assertEqual(plan["supplier"], "Bay Technologies")
        self.assertEqual(plan["requirements"], {"target": 4_000_000})

    def test_plan_missing_requirements_asks(self):
        plan = simulation.simulate(
            {
                "role": "assistant",
                "flow": "plan",
                "requirements": {},
                "quotes": [],
                "history": [],
                "userMessage": "I want to buy 50 chairs.",
                "trigger": "message",
            }
        )
        self.assertEqual(plan["action"], "save_requirements")
        self.assertIn("budget", plan["assistantMessage"])

    def test_plan_supplier_cap(self):
        plan = simulation.simulate(
            {
                "role": "assistant",
                "flow": "plan",
                "requirements": REQ,
                "quotes": public_quotes(),
                "userMessage": "Yes, negotiate with Bay, bring it below 40 lakh, up to 105 units max.",
                "trigger": "message",
            }
        )
        self.assertEqual(plan["action"], "negotiate")
        self.assertEqual(plan["quantityMax"], 105)


class AgentSimulations(unittest.TestCase):
    def test_compose_analysis_uses_rules_and_citations(self):
        ranking = d.compare_quotes(REQ, sample_quotes())
        sources = retrieve_policies("compare delivered cost eligibility budget lead time")
        result = simulation.simulate(
            {
                "role": "assistant",
                "flow": "compose_analysis",
                "requirements": REQ,
                "ranking": ranking,
                "sources": sources,
            }
        )
        message = result["message"]
        self.assertIn("Bay Technologies", message)
        self.assertIn("₹42,20,000", message)
        self.assertIn("Aster Systems", message)
        self.assertIn("exceeds your 14-day limit", message)
        self.assertIn("Cedar Devices", message)
        self.assertIn("over budget", message)
        self.assertIn("Would you like me to negotiate", message)
        self.assertIn("[D1]", message)
        self.assertIn("synthetic market benchmark", message)
        self.assertNotIn("..", message)

    def test_summarize_reports_actual_round_count(self):
        result = simulation.simulate({"role": "assistant", "flow": "summarize_negotiation", **summarize_payload(2)})
        self.assertIn("took 2 rounds", result["message"])
        self.assertIn("₹39,99,920", result["message"])
        self.assertIn("₹2,20,080 below", result["message"])
        self.assertIn("Nothing has been ordered", result["message"])

    def test_summarize_no_deal(self):
        result = simulation.simulate(
            {
                "role": "assistant",
                "flow": "summarize_negotiation",
                "supplier": "Bay Technologies",
                "outcome": {
                    "status": "no_deal",
                    "reason": "round_limit",
                    "lastSupplierOffer": offer(39_890),
                    "lastSupplierTotal": 4_109_000,
                },
                "targetTotal": 4_000_000,
                "ceilingTotal": 4_500_000,
                "initialTotal": 4_220_000,
                "roundCount": 4,
                "rounds": [{"round": 4, "actor": "supplier", "action": "counter"}],
            }
        )
        self.assertIn("without an agreement after 4 rounds", result["message"])
        self.assertIn("₹41,09,000", result["message"])

    def test_buyer_opening_offer_and_volume_trade(self):
        mandate, _ = base_mandate()
        opening = simulation.simulate(
            {
                "role": "buyer",
                "flow": "buyer_turn",
                "mandate": mandate,
                "quote": bay(),
                "history": [],
                "lastSupplierOffer": None,
                "round": 1,
                "maxRounds": mandate["maxRounds"],
            }
        )
        self.assertEqual(opening["action"], "offer")
        self.assertEqual(opening["offer"]["quantity"], 100)
        self.assertEqual(d.total_for(opening["offer"]), 3_999_900)
        verified, errors = d.check_buyer_response(mandate, bay(), opening, None, 1)
        self.assertEqual(errors, [])
        self.assertEqual(verified["total"], 3_999_900)

        counter = offer(39_890)
        volume = simulation.simulate(
            {
                "role": "buyer",
                "flow": "buyer_turn",
                "mandate": mandate,
                "quote": bay(),
                "history": [
                    {"round": 1, "actor": "buyer", "action": "offer", "offer": opening["offer"], "total": 3_999_900},
                    {"round": 1, "actor": "supplier", "action": "counter", "offer": counter, "total": 4_109_000},
                ],
                "lastSupplierOffer": counter,
                "round": 2,
                "maxRounds": mandate["maxRounds"],
            }
        )
        self.assertEqual(volume["action"], "offer")
        self.assertEqual(volume["offer"]["quantity"], 110)
        self.assertEqual(d.total_for(volume["offer"]), 3_999_920)
        verified, errors = d.check_buyer_response(mandate, bay(), volume, counter, 2)
        self.assertEqual(errors, [])

    def test_buyer_accepts_counter_inside_target(self):
        mandate, _ = base_mandate()
        counter = offer(38_799)
        result = simulation.simulate(
            {
                "role": "buyer",
                "flow": "buyer_turn",
                "mandate": mandate,
                "quote": bay(),
                "history": [{"round": 1, "actor": "buyer", "action": "offer", "offer": offer(38_000), "total": 3_920_000}],
                "lastSupplierOffer": counter,
                "round": 2,
                "maxRounds": mandate["maxRounds"],
            }
        )
        self.assertEqual(result["action"], "accept")

    def test_supplier_counters_then_accepts_volume_offer(self):
        profile = bay_profile()
        buyer_offer = offer(38_799)
        counter = simulation.simulate(
            {
                "role": "supplier",
                "flow": "supplier_turn",
                "profile": profile,
                "quote": bay(),
                "buyerOffer": buyer_offer,
                "history": [],
                "round": 1,
            }
        )
        self.assertEqual(counter["action"], "counter")
        verified, errors = d.check_supplier_response(profile, bay(), counter, buyer_offer)
        self.assertEqual(errors, [])
        self.assertEqual(verified["total"], 4_109_000)

        volume_offer = offer(35_272, quantity=110)
        accepted = simulation.simulate(
            {
                "role": "supplier",
                "flow": "supplier_turn",
                "profile": profile,
                "quote": bay(),
                "buyerOffer": volume_offer,
                "history": [
                    {"round": 1, "actor": "buyer", "action": "offer", "offer": buyer_offer, "total": 3_999_900},
                    {"round": 1, "actor": "supplier", "action": "counter", "offer": counter["offer"], "total": 4_109_000},
                ],
                "round": 2,
            }
        )
        self.assertEqual(accepted["action"], "accept")
        self.assertEqual(d.total_for(volume_offer), 3_999_920)

    def test_benchmark_text_and_quantity_tier(self):
        self.assertIn("₹41,50,000", simulation.benchmark_text(100))
        self.assertIn("₹42,500", simulation.benchmark_text(10))


class RuntimeHelpers(unittest.TestCase):
    def test_extract_json_handles_fences_and_prose(self):
        self.assertEqual(runtime.extract_json('{"a": 1}'), {"a": 1})
        self.assertEqual(runtime.extract_json('```json\n{"action":"offer","n":2}\n```'), {"action": "offer", "n": 2})
        self.assertEqual(runtime.extract_json('Here is the plan: {"action":"reply"} thanks'), {"action": "reply"})
        with self.assertRaises(ValueError):
            runtime.extract_json("no json here")
        with self.assertRaises(ValueError):
            runtime.extract_json("[1,2,3]")

    def test_unknown_agent_request_rejected(self):
        with self.assertRaises(ValueError):
            runtime.handle_payload({"role": "buyer", "flow": "unknown"})

    def test_supplier_policy_check_helper_flags_acceptance(self):
        profile = bay_profile()
        low = runtime._supplier_policy_check({"profile": profile, "buyerOffer": offer(38_799)})
        self.assertFalse(low["buyerOfferMeetsPolicy"])
        self.assertEqual(low["minimumAcceptableTotalAtQuantity"], 4_056_000)
        high = runtime._supplier_policy_check({"profile": profile, "buyerOffer": offer(35_272, quantity=110)})
        self.assertTrue(high["buyerOfferMeetsPolicy"])
        self.assertEqual(high["minimumAcceptableTotalAtQuantity"], 3_843_500)


if __name__ == "__main__":
    unittest.main()
