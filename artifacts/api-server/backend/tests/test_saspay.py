"""Disposable-schema payment tests. All mutating provider requests are mocked."""
import copy
import json
from unittest.mock import patch
from backend import saspay
from backend.config import BONUS
from backend.db import transaction, row, balance, uid
from . import test_platform as fixtures


class SaspayFixture(fixtures.PlatformTestCase):
    payment_fixture = fixtures.PlatformTests.payment_fixture

    def setUp(self):
        super().setUp()
        self.env = patch.dict("os.environ", {"SASPAY_API_KEY": "sk_test_NOT_A_REAL_KEY"})
        self.env.start()
        self.addCleanup(self.env.stop)
        saspay._cache.clear()
        self.choices = []
        for prefix, (iso, currency) in saspay.COUNTRIES.items():
            code = {"TG": "togocel", "CI": "orange_ci", "BJ": "mtn_bj",
                    "BF": "orange_bf", "NE": "airtel_ne", "CM": "mtn_cm",
                    "SN": "orange_sn"}[iso]
            self.choices.append({"id": code, "name": code, "country_code": iso, "currency": currency,
                "otp_required": iso in ("CI", "BF"), "otp_instructions": "TEST OTP INSTRUCTION",
                "_country_id": uid(), "_network_id": uid(), "_tiers": []})
        self.bodies, self.calls, self.remote = [], [], {}
        self.status, self.checkout = "PENDING", ""
        self.override = {}
        self.catalog_mock = patch.object(saspay, "catalog", return_value=self.choices)
        self.catalog_mock.start()
        self.addCleanup(self.catalog_mock.stop)
        self.provider = patch.object(saspay, "provider_request", side_effect=self.provider_call)
        self.mock_provider = self.provider.start()
        self.addCleanup(self.provider.stop)

    def provider_call(self, method, path, body=None, idempotency_key=None, *, timeout=None):
        self.calls.append((method, path, copy.deepcopy(body), idempotency_key))
        if method == "POST" and path == "/payments/softpay/":
            self.bodies.append(copy.deepcopy(body))
            key = str(idempotency_key)
            self.remote.setdefault(key, {"id": uid(), "body": copy.deepcopy(body)})
            return {"id": self.remote[key]["id"], "status": "SUCCESS", "checkout_url": self.checkout}
        if method == "POST":
            return {"status": "SUCCESS"}  # Never sufficient to credit.
        provider_id = path.split("/")[2]
        remote = next(v for v in self.remote.values() if v["id"] == provider_id)
        body = remote["body"]
        choice = next(c for c in self.choices if c["id"] == body["network"])
        return {"id": provider_id, "reference": f"TEST-SAS-{provider_id}",
                "country": choice["_country_id"], "network": choice["_network_id"],
                "currency": body["currency"], "description": body["description"],
                "transaction_type": "PAIEMENT", "flow_direction": "INBOUND",
                "requested_amount": body["amount"], "status": self.status, **self.override}

    def create(self, country="+228", otp=None):
        user = self.register(country)
        choice = next(c for c in self.choices if c["country_code"] == saspay.COUNTRIES[country][0])
        body = {"client_request_id": uid(), "amount": 4000, "operator": choice["id"], "payer_phone": user["phone"],
                "customer": {"first_name": "INJECTED", "last_name": "INJECTED", "email": "injected@example.invalid"}}
        if otp:
            body["otp"] = otp
        # Seed historical SasPay intents even for countries since moved to Paynora.
        # Normal reads/retries below must still use their stored SasPay provider.
        with patch("backend.automatic_payments.provider_for_country", return_value=saspay):
            response = self.req("POST", "/payments", body)
        return user, body, response

    def age(self, payment_id):
        with transaction() as conn:
            conn.execute("UPDATE op_payment_requests SET checked_at=now()-interval '10 seconds' WHERE id=%s", (payment_id,))

class SaspayTests(SaspayFixture):
    def test_existing_saspay_requests_in_paynora_countries_keep_their_provider(self):
        for country in ("+229", "+228", "+226", "+237"):
            with self.subTest(country=country):
                self.status = "PENDING"
                _, body, created = self.create(country, "OTP123" if country == "+226" else None)
                self.assertEqual(created.status_code, 201, created.json)
                self.status = "SUCCESS"
                self.age(created.json["id"])
                checked = self.req("GET", f"/payments/{created.json['id']}")
                self.assertEqual(checked.json["provider"], "saspay")
                self.assertEqual(checked.json["status"], "successful", checked.json)
                count = len(self.bodies)
                self.req("POST", "/payments", body)
                self.assertEqual(len(self.bodies), count)

    def test_saspay_countries_receive_generated_aliases_without_client_identity(self):
        for country in (prefix for prefix, (iso, _) in saspay.COUNTRIES.items()
                        if iso == "CI"):
            with self.subTest(country=country):
                user, _, result = self.create(country, "ABC123" if country in ("+225", "+226") else None)
                self.assertEqual(result.status_code, 201, result.json)
                self.assertEqual(result.json["provider"], "saspay")
                self.assertEqual(result.json["status"], "pending")
                self.assertIsNone(result.json["credited_at"])  # Creation claimed SUCCESS; verify says PENDING.
                sent = self.bodies[-1]
                self.assertEqual(sent["customer"]["phone"], user["phone"])
                self.assertEqual(sent["customer"]["first_name"], "Client")
                self.assertTrue(sent["customer"]["email"].endswith("@customer.invalid"))
                self.assertEqual(sent["description"], f"Dépôt:{result.json['id']}")
                self.assertEqual(sent["metadata"], {"payment_id": result.json["id"]})
                self.assertNotIn("honor", json.dumps(sent).lower())
                self.assertNotIn("INJECTED", json.dumps(sent))
                self.assertNotIn("customer", result.json)
                self.assertEqual(sent["amount"], "4000.00")
                self.assertEqual(sent["currency"], "XAF" if country == "+237" else "XOF")

    def test_niger_remains_manual_even_if_provider_catalog_contains_airtel(self):
        _, _, result = self.create("+227")
        self.assertEqual(result.status_code, 403, result.json)
        self.assertEqual(result.json["code"], "manual_only")
        self.assertEqual(self.req("GET", "/payments/operators").json, [])
        self.assertEqual(self.bodies, [])

    def test_legacy_customer_snapshot_survives_verification_and_replay(self):
        original_snapshot = saspay.snapshot

        def legacy_snapshot(user, payment_id, phone, amount, operator):
            snap = original_snapshot(user, payment_id, phone, amount, operator)
            alias = str(user["id"]).replace("-", "")
            snap["body"]["description"] = f"HONOR:{payment_id}"
            snap["body"]["customer"]["last_name"] = f"HONOR{alias[:12]}"
            snap["body"]["customer"]["email"] = f"client-{alias}@customer.invalid"
            snap["body"]["metadata"] = {"honor_payment_id": str(payment_id)}
            return snap

        with patch.object(saspay, "snapshot", side_effect=legacy_snapshot):
            _, request, created = self.create()
        self.assertEqual(created.status_code, 201, created.json)
        original_body = copy.deepcopy(self.bodies[-1])
        self.status = "SUCCESS"
        self.age(created.json["id"])
        verified = self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(verified.json["status"], "successful", verified.json)
        replay = self.req("POST", "/payments", request)
        self.assertEqual(replay.json["id"], created.json["id"])
        self.assertEqual(len(self.bodies), 1)
        with transaction() as conn:
            stored = row(conn, "SELECT request_snapshot FROM op_payment_requests WHERE id=%s",
                         (created.json["id"],))
        self.assertEqual(stored["request_snapshot"]["body"], original_body)

    def test_verified_success_credits_once_and_replay_has_no_new_payment(self):
        user, body, result = self.create()
        self.status = "SUCCESS"
        self.age(result.json["id"])
        checked = self.req("GET", f"/payments/{result.json['id']}")
        self.assertEqual(checked.json["status"], "successful", checked.json)
        self.assertIsNotNone(checked.json["credited_at"])
        replay = self.req("POST", "/payments", body)
        self.assertEqual(replay.json["id"], result.json["id"])
        self.assertEqual(len(self.bodies), 1)
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS+4000)
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_deposits WHERE user_id=%s", (user["id"],))["n"], 1)

    def test_verified_mismatches_never_credit(self):
        for field, bad in (("requested_amount", "4001.00"), ("currency", "USD"), ("network", uid()),
                           ("country", uid()), ("description", "foreign-payment"),
                           ("id", uid()), ("flow_direction", "OUTBOUND")):
            with self.subTest(field=field):
                self.status, self.override = "SUCCESS", {field: bad}
                user, _, result = self.create()
                self.assertEqual(result.json["status"], "review", result.json)
                self.assertIsNone(result.json["credited_at"])
                with transaction() as conn:
                    self.assertEqual(balance(conn, user["id"]), BONUS)

    def test_prepayment_otp_is_required_not_stored_and_replay_verifies_only(self):
        _, _, missing = self.create("+226")
        self.assertEqual(missing.status_code, 422)
        self.assertEqual(self.bodies, [])
        _, body, created = self.create("+226", "OTP123")
        self.assertEqual(created.status_code, 201, created.json)
        self.assertEqual(self.bodies[0]["otp"], "OTP123")
        with transaction() as conn:
            snap = row(conn, "SELECT request_snapshot FROM op_payment_requests WHERE id=%s", (created.json["id"],))["request_snapshot"]
        self.assertNotIn("OTP123", json.dumps(snap))
        self.age(created.json["id"])
        replay = self.req("POST", "/payments", body)
        self.assertEqual(replay.status_code, 201, replay.json)
        self.assertEqual(len(self.bodies), 1)
        self.assertFalse(any("/confirm-otp/" in c[1] for c in self.calls))

    def test_timeout_recovery_keeps_the_exact_payload_and_idempotency_key(self):
        normal = self.provider_call
        fail = True
        def uncertain(method, path, body=None, idempotency_key=None):
            nonlocal fail
            result = normal(method, path, body, idempotency_key)
            if fail and method == "POST":
                fail = False
                raise saspay.SaspayError("network_uncertain")
            return result
        self.mock_provider.side_effect = uncertain
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "unknown")
        count = len(self.calls)
        self.age(created.json["id"])
        self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(len(self.calls), count)
        resumed = self.req("POST", f"/payments/{created.json['id']}/retry", {})
        self.assertEqual(resumed.json["status"], "pending", resumed.json)
        self.assertEqual(self.bodies[0], self.bodies[1])
        posts = [c for c in self.calls if c[0] == "POST"]
        self.assertEqual(posts[0][3], posts[1][3])
        self.assertEqual(len(self.remote), 1)

    def test_post_payment_otp_is_not_credit_authority(self):
        user, _, created = self.create()
        result = self.req("POST", f"/payments/{created.json['id']}/retry", {"otp": "654321"})
        self.assertEqual(result.json["status"], "pending", result.json)
        self.assertTrue(any("/confirm-otp/" in c[1] for c in self.calls))
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS)

    def test_checkout_link_survives_reload_without_new_creation(self):
        self.checkout = "https://checkout.saspay.me/test-only"
        _, _, created = self.create()
        self.assertEqual(created.json["checkout_url"], self.checkout)
        loaded = self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(loaded.json["checkout_url"], self.checkout)
        self.assertEqual(len(self.bodies), 1)

    def test_wave_ci_and_foreign_country_operator_are_rejected_server_side(self):
        user = self.register("+225")
        for op in ("wave_ci", "mtn_bj"):
            result = self.req("POST", "/payments", {"client_request_id": uid(), "amount": 4000,
                "operator": op, "payer_phone": user["phone"]})
            self.assertEqual(result.status_code, 400)
        self.assertEqual(self.bodies, [])

    def test_existing_sonarapay_is_dispatched_to_its_original_provider(self):
        _, payment_id, payload = self.payment_fixture()
        with patch("backend.sonarapay.provider_request", return_value=payload) as legacy:
            result = self.req("GET", f"/payments/{payment_id}")
        self.assertEqual(result.status_code, 200, result.json)
        self.assertTrue(legacy.called)
        self.mock_provider.assert_not_called()

    def test_different_key_never_recreates_an_uncertain_payment(self):
        self.mock_provider.side_effect = saspay.SaspayError("network_uncertain")
        _, _, created = self.create()
        self.age(created.json["id"])
        count = len(self.calls)
        with patch.dict("os.environ", {"SASPAY_API_KEY": "sk_test_DIFFERENT_FAKE_KEY"}):
            result = self.req("POST", f"/payments/{created.json['id']}/retry", {"confirm_key_rotation": True})
        self.assertEqual(result.json["error_code"], "saspay_key_changed")
        self.assertEqual(len(self.calls), count)

    def test_rotated_key_can_verify_a_known_provider_id_without_post(self):
        _, _, created = self.create()
        self.age(created.json["id"])
        start = len(self.calls)
        with patch.dict("os.environ", {"SASPAY_API_KEY": "sk_test_DIFFERENT_FAKE_KEY"}):
            result = self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(result.json["status"], "pending")
        self.assertEqual([c[0] for c in self.calls[start:]], ["GET"])

    def test_catalog_filters_real_payin_flags_country_and_wave(self):
        self.catalog_mock.stop()
        self.provider.stop()
        country_id = uid()
        networks = [{"id": uid(), "country": country_id, "code": c, "name": c, "is_active": True}
                    for c in ("orange_ci", "wave_ci", "mtn_ci")]
        rates = [{"country_code": "CI", "currency": "XOF", "network_code": n["code"],
                  "payin": {"available": n["code"] != "mtn_ci", "otp_required": n["code"] == "orange_ci",
                            "otp_instructions": "ACTUAL TEST INSTRUCTION"}} for n in networks]
        def read(method, path, *args):
            self.assertEqual(method, "GET")
            if path == "/countries/":
                return [{"id": country_id, "iso_code": "CI", "is_active": True}]
            if path == "/pricing/my-rates/":
                return rates
            return {"results": networks, "next": None}
        with patch.object(saspay, "provider_request", side_effect=read):
            result = saspay.catalog()
        self.assertEqual([r["id"] for r in result], ["orange_ci"])
        self.assertTrue(result[0]["otp_required"])

    def test_checkout_url_rejects_unsafe_schemes_and_local_hosts(self):
        for url in ("javascript:alert(1)", "http://checkout.saspay.me/x", "https://localhost/x",
                    "https://127.0.0.1/x", "https://user:pass@example.com"):
            with self.subTest(url=url), self.assertRaises(saspay.SaspayError):
                saspay.safe_checkout_url(url)
