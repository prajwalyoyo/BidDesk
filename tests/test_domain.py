import unittest

from tests.helpers import ROOT  # noqa: F401  (ensures repo root is on sys.path)
from biddesk_core import domain as d

REQ = {
    "category": "laptops",
    "quantity": 100,
    "budget": 4_500_000,
    "target": 4_000_000,
    "maxDays": 14,
}


def sample_quotes():
    return [
        {
            "quoteId": "q-aster",
            "supplier": "Aster Systems",
            "item": "Business Laptop Pro 14",
            "quantity": 120,
            "unit": 43_000,
            "freight": 50_000,
            "taxPercent": 0,
            "taxIncluded": True,
            "days": 21,
            "paymentTerms": "Net 15",
            "validityDays": 12,
            "warrantyMonths": 24,
        },
        {
            "quoteId": "q-bay",
            "supplier": "Bay Technologies",
            "item": "Business Laptop Pro 14",
            "quantity": 150,
            "unit": 41_000,
            "freight": 120_000,
            "taxPercent": 0,
            "taxIncluded": True,
            "days": 10,
            "paymentTerms": "Net 30",
            "validityDays": 15,
            "warrantyMonths": 12,
        },
        {
            "quoteId": "q-cedar",
            "supplier": "Cedar Devices",
            "item": "Business Laptop Pro 14",
            "quantity": 110,
            "unit": 44_500,
            "freight": 100_000,
            "taxPercent": 0,
            "taxIncluded": True,
            "days": 12,
            "paymentTerms": "Net 45",
            "validityDays": 20,
            "warrantyMonths": 12,
        },
    ]


def bay():
    return sample_quotes()[1]


def bay_profile(qty=100, **overrides):
    return d.make_supplier_profile(bay(), qty, overrides or None)


def base_mandate():
    profile = bay_profile()
    return d.make_mandate(REQ, bay(), 4_000_000, 110, profile), profile


def offer(unit, quantity=100, freight=120_000, days=10, paymentTerms="Net 30"):
    return {"unit": unit, "quantity": quantity, "freight": freight, "days": days, "paymentTerms": paymentTerms}


class MoneyAndRequirements(unittest.TestCase):
    def test_totals_and_tax(self):
        self.assertEqual(d.total_for(bay(), 100), 4_220_000)
        inclusive = {"unit": 100, "quantity": 2, "freight": 50, "taxPercent": 18, "taxIncluded": True}
        exclusive = dict(inclusive, taxIncluded=False)
        self.assertEqual(d.total_for(inclusive), 250)
        self.assertEqual(d.total_for(exclusive), 295)

    def test_format_inr(self):
        self.assertEqual(d.format_inr(4_500_000), "₹45,00,000")
        self.assertEqual(d.format_inr(999), "₹999")
        self.assertEqual(d.format_inr(123_456_789), "₹12,34,56,789")
        self.assertEqual(d.format_inr_ascii(4_500_000), "INR 45,00,000")
        self.assertEqual(d.format_lakh(4_220_000), "₹42.20 lakh")

    def test_merge_requirements_is_explicit_and_validated(self):
        first = d.merge_requirements(None, {"category": "laptops", "quantity": 100, "budget": 4_500_000})
        self.assertEqual(first["quantity"], 100)
        second = d.merge_requirements(first, {"target": 4_000_000})
        self.assertEqual(second["target"], 4_000_000)
        self.assertEqual(second["quantity"], 100)
        self.assertTrue(d.requirements_ready(second))
        with self.assertRaises(d.DomainError):
            d.merge_requirements({"budget": 4_000_000}, {"target": 4_500_000})
        for bad in [{"quantity": True}, {"quantity": 0}, {"unknown": 1}, {"category": "x"}, {"maxDays": "14"}]:
            with self.assertRaises(d.DomainError):
                d.merge_requirements(first, bad)

    def test_redaction(self):
        self.assertEqual(d.redact_pii("Write a@b.co or +91 98765 43210"), "Write [EMAIL] or [PHONE]")


class QuotesAndRanking(unittest.TestCase):
    def test_compare_sample(self):
        ranking = d.compare_quotes(REQ, sample_quotes())
        self.assertEqual([row["supplier"] for row in ranking], ["Bay Technologies", "Aster Systems", "Cedar Devices"])
        self.assertEqual(ranking[0]["total"], 4_220_000)
        self.assertTrue(ranking[0]["eligible"])
        self.assertEqual(ranking[1]["reasons"], ["late"])
        self.assertEqual(ranking[2]["reasons"], ["over budget"])

    def test_insufficient_quantity_is_excluded(self):
        q = dict(bay(), quantity=90)
        row = d.compare_quotes(REQ, [q])[0]
        self.assertFalse(row["eligible"])
        self.assertIn("insufficient quantity", row["reasons"])

    def test_tax_exclusive_quote_affects_eligibility(self):
        q = dict(bay(), unit=40_000, freight=50_000, taxPercent=18, taxIncluded=False)
        row = d.compare_quotes(dict(REQ, budget=4_700_000), [q])[0]
        self.assertFalse(row["eligible"])
        self.assertIn("over budget", row["reasons"])

    def test_quote_draft_and_validation(self):
        draft = d.clean_quote_draft({"supplier": "Bay Technologies", "unit": "41,000", "freight": None, "item": "Laptop"})
        self.assertEqual(draft["unit"], 41000)
        self.assertEqual(draft["freight"], 0)
        self.assertIn("taxIncluded", draft)
        complete = d.validate_quote({**bay(), "supplier": "Bay Technologies"}, quote_id="q1")
        self.assertEqual(complete["quoteId"], "q1")
        for bad in [
            dict(bay(), unit=0),
            dict(bay(), days=0),
            dict(bay(), taxPercent=40),
            dict(bay(), supplier=""),
            dict(bay(), supplier="Bay <script>"),
            dict(bay(), taxIncluded="yes"),
            dict(bay(), freight=-1),
        ]:
            with self.assertRaises(d.DomainError):
                d.validate_quote(bad)


class SupplierSimulation(unittest.TestCase):
    def test_default_profile_and_floors(self):
        profile = bay_profile()
        self.assertEqual(profile["maxDiscountPct"], 4)
        self.assertEqual(profile["maxRounds"], 4)
        self.assertEqual(profile["quotedTotalAtBase"], 4_220_000)
        self.assertEqual(profile["floorUnitBase"], 39_360)
        self.assertEqual(profile["floorTotalAtBase"], 4_056_000)
        self.assertEqual(d.supplier_floor_total(profile, 100), 4_056_000)
        self.assertEqual(d.supplier_floor_total(profile, 105), 3_963_525)
        self.assertEqual(d.supplier_floor_total(profile, 110), 3_843_500)
        self.assertEqual(d.simulation_ceiling_total(profile, 100), 4_220_000)

    def test_profile_prefers_volume_and_caps(self):
        profile = bay_profile(maxDiscountPct=10, maxQty=130, maxRounds=2, freightFloor=50_000, maxDays=12)
        self.assertEqual(profile["maxDiscountPct"], 10)
        self.assertLess(d.supplier_floor_total(profile, 120), d.supplier_floor_total(profile, 100) * 1.2)
        self.assertEqual(profile["maxQty"], 130)
        self.assertIn("Net 30", profile["allowedPaymentTerms"])

    def test_profile_update_limits(self):
        profile = bay_profile()
        updated = d.update_supplier_profile(profile, {"maxDiscountPct": 5, "allowedPaymentTerms": "Net 45, Net 60"})
        self.assertEqual(updated["maxDiscountPct"], 5)
        self.assertEqual(updated["allowedPaymentTerms"], ["Net 45", "Net 60", "Net 30"])
        self.assertLess(updated["floorUnitBase"], profile["floorUnitBase"])
        for bad in [{"maxQty": 200}, {"maxQty": 50}, {"maxDiscountPct": 31}, {"maxRounds": 0}, {"unknown": 1}, {"maxDays": 0}]:
            with self.assertRaises(d.DomainError):
                d.update_supplier_profile(profile, bad)

    def test_supplier_cannot_accept_below_private_floor(self):
        _, profile = base_mandate()
        low_offer = d.check_buyer_response(base_mandate()[0], bay(), {"action": "offer", "offer": offer(38_799), "message": "Opening offer"}, None, 1)[0]["offer"]
        accepted, errors = d.check_supplier_response(profile, bay(), {"action": "accept", "message": "Accepted"}, low_offer)
        self.assertIsNone(accepted)
        self.assertTrue(any("reservation" in error for error in errors))

    def test_supplier_counter_must_stay_inside_policy(self):
        _, profile = base_mandate()
        buyer_offer = offer(38_799)
        too_low, errors = d.check_supplier_response(
            profile, bay(), {"action": "counter", "offer": offer(39_000), "message": "Counter"}, buyer_offer
        )
        self.assertIsNone(too_low)
        self.assertTrue(any("reservation" in error for error in errors))

        above_quote, errors = d.check_supplier_response(
            profile, bay(), {"action": "counter", "offer": offer(43_000), "message": "Counter"}, buyer_offer
        )
        self.assertIsNone(above_quote)
        self.assertTrue(any("worse" in error or "exceeds" in error for error in errors))

        too_many, errors = d.check_supplier_response(
            profile, bay(), {"action": "counter", "offer": offer(39_890, quantity=151), "message": "Counter"}, buyer_offer
        )
        self.assertIsNone(too_many)
        self.assertTrue(any("quantity" in error for error in errors))

        valid, errors = d.check_supplier_response(
            profile, bay(), {"action": "counter", "offer": offer(39_890), "message": "We can offer"}, buyer_offer
        )
        self.assertEqual(errors, [])
        self.assertEqual(valid["action"], "counter")
        self.assertEqual(valid["total"], 4_109_000)

    def test_supplier_can_accept_volume_offer(self):
        _, profile = base_mandate()
        volume_offer = offer(35_272, quantity=110)
        self.assertEqual(d.total_for(volume_offer), 3_999_920)
        self.assertGreaterEqual(d.total_for(volume_offer), d.supplier_floor_total(profile, 110))
        accepted, errors = d.check_supplier_response(profile, bay(), {"action": "accept", "message": "Accepted"}, volume_offer)
        self.assertEqual(errors, [])
        self.assertEqual(accepted["action"], "accept")
        self.assertEqual(accepted["total"], 3_999_920)


class MandateChecks(unittest.TestCase):
    def test_mandate_defaults(self):
        mandate, profile = base_mandate()
        self.assertEqual(mandate["supplier"], "Bay Technologies")
        self.assertEqual(mandate["targetTotal"], 4_000_000)
        self.assertEqual(mandate["ceilingTotal"], 4_500_000)
        self.assertEqual((mandate["quantityMin"], mandate["quantityMax"]), (100, 110))
        self.assertEqual(mandate["maxDays"], 10)
        self.assertEqual(mandate["maxRounds"], 4)
        self.assertEqual(mandate["allowedPaymentTerms"], ["Net 30", "Net 45"])
        with self.assertRaises(d.DomainError):
            d.make_mandate(REQ, bay(), 4_000_000, 151, profile)
        with self.assertRaises(d.DomainError):
            d.make_mandate({"category": "laptops"}, bay(), 4_000_000, 105, profile)

    def test_buyer_offer_validation(self):
        mandate, _ = base_mandate()
        opening, errors = d.check_buyer_response(
            mandate, bay(), {"action": "offer", "offer": offer(38_799), "message": "Opening offer"}, None, 1
        )
        self.assertEqual(errors, [])
        self.assertEqual(opening["total"], 3_999_900)

        cases = [
            offer(45_000, freight=120_000),  # over ceiling
            offer(38_799, quantity=99),  # below mandate minimum
            offer(38_799, quantity=111),  # above mandate maximum
            offer(35_000, quantity=100, days=11),  # too slow
            offer(38_799, paymentTerms="Net 60"),  # outside allowed terms
            offer(41_500),  # above quoted unit price
        ]
        for bad in cases:
            response, errors = d.check_buyer_response(
                mandate, bay(), {"action": "offer", "offer": bad, "message": "Try this"}, None, 1
            )
            self.assertIsNone(response, bad)
            self.assertTrue(errors, bad)

    def test_buyer_accept_requires_supplier_offer_inside_mandate(self):
        mandate, _ = base_mandate()
        no_offer, errors = d.check_buyer_response(mandate, bay(), {"action": "accept", "message": "Accept"}, None, 1)
        self.assertIsNone(no_offer)
        self.assertTrue(errors)

        supplier_counter = offer(39_890)
        accepted, errors = d.check_buyer_response(
            mandate, bay(), {"action": "accept", "message": "We accept"}, supplier_counter, 2
        )
        self.assertEqual(errors, [])
        self.assertEqual(accepted["action"], "accept")
        self.assertEqual(accepted["total"], 4_109_000)

        above_ceiling = offer(41_000, quantity=110)
        rejected, errors = d.check_buyer_response(
            mandate, bay(), {"action": "accept", "message": "Accept"}, above_ceiling, 2
        )
        self.assertIsNone(rejected)
        self.assertTrue(any("ceiling" in error for error in errors))

    def test_buyer_walk_away(self):
        mandate, _ = base_mandate()
        response, errors = d.check_buyer_response(mandate, bay(), {"action": "walk_away", "message": "No deal"}, None, 2)
        self.assertEqual(errors, [])
        self.assertEqual(response["action"], "walk_away")


if __name__ == "__main__":
    unittest.main()
