"""Outbound payment descriptions must not disclose the platform's brand."""
import json
from unittest import TestCase

from backend import paynora, saspay


class PaymentDescriptorTests(TestCase):
    def test_all_eligible_countries_use_neutral_customer_and_deposit_labels(self):
        user_id = "11111111-2222-4333-8444-555555555555"
        payment_id = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"
        for prefix, (iso, currency, networks) in paynora.COUNTRIES.items():
            user = {"id": user_id, "country": prefix}
            phone = prefix + "90000000"
            operator = {"id": networks[0], "country_code": iso, "currency": currency,
                        "_country_id": "country-reference", "_network_id": "network-reference",
                        "otp_required": False, "otp_instructions": ""}
            for provider in (paynora, saspay):
                with self.subTest(country=iso, provider=provider.__name__):
                    snap = provider.snapshot(user, payment_id, phone, 3000, operator)
                    serialized = json.dumps(snap).lower()
                    for brand in ("honor", "athlon", "openi"):
                        self.assertNotIn(brand, serialized)
                    customer = snap["payer"] if provider is paynora else snap["body"]["customer"]
                    alias = user_id.replace("-", "")
                    self.assertEqual(customer["email"], f"depot-{alias}@customer.invalid")
                    self.assertNotEqual(customer["email"], f"client-{alias}@customer.invalid")
                    repeated = provider.snapshot(user, payment_id, phone, 3000, operator)
                    self.assertEqual(snap, repeated)
                    if provider is paynora:
                        self.assertEqual(snap["create"]["title"], "Dépôt")
                        self.assertEqual(snap["create"]["amount"], 3000)
                        self.assertEqual(snap["create"]["currency"], currency)
                        self.assertEqual(snap["payer"]["phone"], "90000000")
                        self.assertEqual(snap["payer"]["name"], "Client 111111112222")
                    else:
                        body = snap["body"]
                        self.assertEqual(body["description"], f"Dépôt:{payment_id}")
                        self.assertEqual(body["metadata"], {"payment_id": payment_id})
                        self.assertEqual(body["customer"]["first_name"], "Client")
                        self.assertEqual(body["customer"]["last_name"], "111111112222")
                        self.assertEqual(body["customer"]["phone"], phone)
                        self.assertEqual(body["amount"], "3000.00")
                        self.assertEqual(body["currency"], currency)
