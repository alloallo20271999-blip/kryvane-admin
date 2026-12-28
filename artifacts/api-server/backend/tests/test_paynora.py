"""Paynora fixtures use disposable schemas and fake transports, never live debits."""
import copy
import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase
from unittest.mock import patch
import requests

from backend import paynora, saspay
from backend.app import app
from backend.db import transaction, row, uid, balance
from backend.paynora_processing import reconcile_once
from . import test_platform as fixtures

KEY = "sk_live_TEST_ONLY_NOT_A_REAL_PAYNORA_KEY"


class PaynoraFixture(fixtures.PlatformTestCase):
    def setUp(self):
        super().setUp()
        self.env = patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.guard = patch("requests.sessions.Session.request",
                           side_effect=AssertionError("Real payment transport is forbidden in tests"))
        self.guard.start()
        self.addCleanup(self.guard.stop)
        self.remote, self.calls = {}, []
        self.status = "pending"
        self.mode = "live"
        self.overrides = {}
        self.action = "confirm_on_phone"
        self.redirect = "https://paynora.online/pay/test-only-operator-redirect"
        self.payment_reference = None
        self.transport = patch.object(paynora, "provider_request", side_effect=self.provider_call)
        self.mock = self.transport.start()
        self.addCleanup(self.transport.stop)

    def provider_call(self, method, path, body=None, idempotency_key=None):
        self.calls.append((method, path, copy.deepcopy(body), idempotency_key))
        if path == "/payments/create":
            provider_id = "api-" + hashlib.sha1(str(idempotency_key).encode()).hexdigest()
            self.remote.setdefault(provider_id, {"body": copy.deepcopy(body), "confirmed": False})
            return {"id": provider_id, "mode": self.mode, "status": "not_started",
                    "checkout_url": "https://paynora.online/pay/creation-is-not-a-redirect"}
        provider_id = path.split("/")[-1]
        remote = self.remote[provider_id]
        if path.startswith("/payments/confirm/"):
            self.assertFalse(remote["confirmed"], "A payment confirmation was sent twice")
            remote["confirmed"] = True
            remote["payer"] = copy.deepcopy(body)
            # A POST claiming success is never enough to credit.
            return {"id": provider_id, "status": "success", "next_action": self.action,
                    "redirect_url": self.redirect}
        self.assertEqual(method, "GET")
        self.assertTrue(path.startswith("/payments/verify/"))
        status = self.status
        payments = []
        if status == "success":
            payments = [{"status": "success", "amount": remote["body"]["amount"],
                         "currency": remote["body"]["currency"],
                         "reference": self.payment_reference or f"PAYNORA-{provider_id}"}]
        return {"id": provider_id, "mode": "live", "status": status,
                "payments": payments, **copy.deepcopy(self.overrides)}

    def create(self, country="+229", operator="mtn_momo", amount=4000):
        user = self.register(country)
        body = {"amount": amount, "operator": operator, "payer_phone": user["phone"],
                "client_request_id": uid(), "name": "INJECTED", "email": "injected@example.invalid"}
        response = self.req("POST", "/payments", body)
        return user, body, response

    def age(self, payment_id):
        with transaction() as conn:
            conn.execute("UPDATE op_payment_requests SET checked_at=now()-interval '20 seconds',locked_until=NULL WHERE id=%s",
                         (payment_id,))

    def stored(self, payment_id):
        with transaction() as conn:
            return row(conn, "SELECT * FROM op_payment_requests WHERE id=%s", (payment_id,))


class PaynoraTests(PaynoraFixture):
    def test_benin_networks_and_generated_payer_aliases_without_frontend_identity(self):
        for network in paynora.COUNTRIES["+229"][2]:
            user, _, created = self.create(operator=network)
            self.assertEqual(created.status_code, 201, created.json)
            self.assertEqual(created.json["provider"], "paynora")
            self.assertEqual(created.json["status"], "pending")
            self.assertIsNone(created.json["credited_at"])
            self.assertIsNone(created.json["checkout_url"])  # Direct flow, not creation URL.
            payer = [call[2] for call in self.calls if "/confirm/" in call[1]][-1]
            self.assertEqual(payer["phone"], user["phone"].removeprefix("+229"))
            self.assertTrue(payer["phone"].startswith("01"))
            self.assertEqual(payer["country"], "BJ")
            self.assertEqual(payer["operator"], network)
            self.assertTrue(payer["name"].startswith("Client "))
            create_body = [call[2] for call in self.calls if call[1] == "/payments/create"][-1]
            self.assertEqual(create_body["title"], "Dépôt")
            self.assertNotIn("honor", json.dumps([create_body, payer]).lower())
            self.assertTrue(payer["email"].endswith("@customer.invalid"))
            self.assertNotIn("INJECTED", json.dumps(payer))
            self.assertNotIn("customer", created.json)
            self.assertNotIn("payer", created.json)
        self.assertEqual({op["id"] for op in self.req("GET", "/payments/operators").json},
                         set(paynora.COUNTRIES["+229"][2]))

    def test_verified_success_credits_once_and_replay_never_reconfirms(self):
        user, body, created = self.create()
        self.status = "success"
        self.age(created.json["id"])
        checked = self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(checked.json["status"], "successful", checked.json)
        self.assertIsNotNone(checked.json["credited_at"])
        replay = self.req("POST", "/payments", body)
        self.assertEqual(replay.json["id"], created.json["id"])
        self.assertEqual(sum("/confirm/" in c[1] for c in self.calls), 1)
        self.assertEqual(sum(c[1] == "/payments/create" for c in self.calls), 1)
        with transaction() as conn:
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_deposits WHERE user_id=%s", (user["id"],))["n"], 1)
            self.assertEqual(row(conn, "SELECT sum(amount) AS n FROM op_ledger WHERE user_id=%s AND kind='deposit'", (user["id"],))["n"], 4000)

    def test_amount_currency_reference_or_order_mismatch_never_credits(self):
        for change in ({"amount": 3999}, {"amount": "NaN"}, {"currency": "USD"},
                       {"reference": None}, {"reference": " "}, {"reference": " padded "}):
            with self.subTest(change=change):
                self.overrides = {"payments": [{"status": "success", "amount": 4000,
                    "currency": "XOF", "reference": "test-reference", **change}]}
                _, _, created = self.create()
                self.assertEqual(created.json["status"], "review", created.json)
                self.assertIsNone(created.json["credited_at"])
        for override in ({"id": "api-" + "f" * 40}, {"mode": "test"}):
            self.overrides = override
            self.status = "success"
            _, _, created = self.create()
            self.assertEqual(created.json["status"], "review", created.json)
        with transaction() as conn:
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_deposits")["n"], 0)

    def test_summary_success_without_transaction_and_multiple_successes_never_credit(self):
        self.overrides = {"status": "success", "payments": []}
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "unknown")
        self.assertEqual(created.json["error_code"], "paynora_verification_incomplete")
        success = {"status": "success", "amount": 4000, "currency": "XOF", "reference": "A"}
        self.overrides = {"payments": [success, {**success, "reference": "B"}]}
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "review")
        self.assertIsNone(created.json["credited_at"])

    def test_lost_confirm_response_is_verified_without_any_second_post(self):
        def lost(method, path, body=None, idempotency_key=None):
            result = self.provider_call(method, path, body, idempotency_key)
            if "/confirm/" in path:
                raise paynora.PaynoraError("network_uncertain")
            return result
        self.mock.side_effect = lost
        _, body, created = self.create()
        self.assertEqual(created.json["status"], "unknown")
        self.assertTrue(self.stored(created.json["id"])["request_snapshot"]["confirmation_attempted"])
        self.status = "success"
        self.age(created.json["id"])
        start = len(self.calls)
        retried = self.req("POST", "/payments", body)
        self.assertEqual(retried.json["status"], "successful", retried.json)
        self.assertTrue(all(call[0] == "GET" for call in self.calls[start:]))

    def test_lost_create_response_reuses_exact_key_and_body_only_on_explicit_retry(self):
        fail = True
        def lost(method, path, body=None, idempotency_key=None):
            nonlocal fail
            result = self.provider_call(method, path, body, idempotency_key)
            if path == "/payments/create" and fail:
                fail = False
                raise paynora.PaynoraError("network_uncertain")
            return result
        self.mock.side_effect = lost
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "unknown")
        self.age(created.json["id"])
        start = len(self.calls)
        self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(len(self.calls), start)
        replay = self.req("POST", f"/payments/{created.json['id']}/retry", {})
        self.assertEqual(replay.json["status"], "pending", replay.json)
        creates = [c for c in self.calls if c[1] == "/payments/create"]
        self.assertEqual(len(creates), 2)
        self.assertEqual(creates[0][2:], creates[1][2:])
        self.assertEqual(len(self.remote), 1)
        self.assertEqual(sum("/confirm/" in c[1] for c in self.calls), 1)

    def test_test_key_validation_never_confirms_debits_or_credits(self):
        self.mode = "test"
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "failed")
        self.assertEqual(created.json["error_code"], "paynora_test_mode")
        self.assertFalse(any("/confirm/" in c[1] for c in self.calls))
        self.assertIsNone(created.json["credited_at"])

    def test_redirect_only_uses_confirm_action_and_rejects_unsafe_urls(self):
        self.action = "redirect"
        _, _, created = self.create()
        self.assertEqual(created.json["checkout_url"], self.redirect)
        for bad in ("javascript:alert(1)", "http://paynora.online/pay/x", "https://localhost/x"):
            self.redirect = bad
            _, _, created = self.create()
            self.assertEqual(created.json["status"], "unknown")
            self.assertIsNone(created.json["checkout_url"])
            self.assertIsNone(created.json["credited_at"])

    def test_key_rotation_never_recreates_uncertain_order_or_reconfirms_known_order(self):
        _, _, known = self.create()
        self.age(known.json["id"])
        start = len(self.calls)
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY + "_rotated"}):
            self.req("POST", f"/payments/{known.json['id']}/retry", {})
        self.assertTrue(all(call[0] == "GET" for call in self.calls[start:]))
        self.mock.side_effect = paynora.PaynoraError("network_uncertain")
        _, _, unknown = self.create()
        self.age(unknown.json["id"])
        self.mock.reset_mock()
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY + "_rotated"}):
            retried = self.req("POST", f"/payments/{unknown.json['id']}/retry", {"confirm_key_rotation": True})
        self.assertEqual(retried.json["status"], "review")
        self.assertEqual(retried.json["error_code"], "paynora_key_changed")
        self.mock.assert_not_called()

    def test_concurrent_successes_and_reused_provider_reference_credit_only_once(self):
        user, body, created = self.create()
        self.status, self.payment_reference = "success", "SHARED-REFERENCE"
        verified = self.provider_call("GET", f"/payments/verify/{self.stored(created.json['id'])['provider_payment_id']}")
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: paynora.settle(created.json["id"], verified), range(4)))
        self.assertTrue(all(r["credited_at"] for r in results))
        body["client_request_id"] = uid()
        second = self.req("POST", "/payments", body)
        self.assertEqual(second.json["status"], "review", second.json)
        self.assertIsNone(second.json["credited_at"])
        with transaction() as conn:
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_deposits WHERE user_id=%s", (user["id"],))["n"], 1)

    def test_background_reconciliation_is_get_only_after_customer_leaves(self):
        _, _, created = self.create()
        self.status = "success"
        self.age(created.json["id"])
        start = len(self.calls)
        reconcile_once()
        self.assertTrue(self.stored(created.json["id"])["credited_at"])
        self.assertTrue(all(call[0] == "GET" for call in self.calls[start:]))

    def test_other_countries_and_manual_exclusions_do_not_use_paynora(self):
        with patch.object(saspay, "configured", return_value=True), patch.object(saspay, "catalog", return_value=[
            {"id": "orange_ci", "name": "Orange Money", "country_code": "CI", "currency": "XOF",
             "otp_required": False, "otp_instructions": "", "_tiers": []}]):
            self.register("+225")
            ops = self.req("GET", "/payments/operators").json
            self.assertEqual([op["id"] for op in ops], ["orange_ci"])
            bad = self.req("POST", "/payments", {"amount": 4000, "operator": "mtn_momo",
                "payer_phone": "+2250000000001", "client_request_id": uid()})
            self.assertEqual(bad.status_code, 400)
        self.register("+227")
        self.assertEqual(self.req("GET", "/payments/operators").json, [])
        self.mock.assert_not_called()

    def test_benin_does_not_silently_fall_back_to_saspay_without_paynora_key(self):
        self.register("+229")
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": "", "SASPAY_API_KEY": "test-only"}), \
                patch.object(saspay, "catalog") as catalog:
            self.assertEqual(self.req("GET", "/payments/operators").json, [])
            catalog.assert_not_called()

    def test_new_paynora_countries_use_correct_network_currency_phone_and_verified_credit(self):
        for prefix in ("+228", "+226", "+237"):
            iso, currency, networks = paynora.COUNTRIES[prefix]
            for network in networks:
                with self.subTest(country=iso, network=network):
                    self.status = "pending"
                    user, body, created = self.create(country=prefix, operator=network)
                    self.assertEqual(created.status_code, 201, created.json)
                    self.assertEqual(created.json["provider"], "paynora")
                    self.assertEqual(created.json["currency"], currency)
                    self.assertIsNone(created.json["credited_at"])
                    ops = self.req("GET", "/payments/operators").json
                    self.assertEqual({op["id"] for op in ops}, set(networks))
                    self.assertTrue(all(op["country_code"] == iso and op["currency"] == currency for op in ops))
                    remote = self.remote[self.stored(created.json["id"])["provider_payment_id"]]
                    self.assertEqual(remote["body"]["eligible_countries"], [iso])
                    self.assertEqual(remote["body"]["currency"], currency)
                    self.assertEqual(remote["payer"]["country"], iso)
                    self.assertEqual(remote["payer"]["phone"], user["phone"].removeprefix(prefix))
                    self.assertEqual(remote["payer"]["operator"], network)
                    self.status = "success"
                    self.age(created.json["id"])
                    checked = self.req("GET", f"/payments/{created.json['id']}")
                    self.assertEqual(checked.json["status"], "successful", checked.json)
                    self.assertIsNotNone(checked.json["credited_at"])
                    count = len(self.calls)
                    self.req("POST", "/payments", body)
                    self.assertEqual(len(self.calls), count)
                    with transaction() as conn:
                        self.assertEqual(balance(conn, user["id"]), user["balance"] + 4000)

    def test_cameroon_xof_transaction_cannot_credit_an_xaf_request(self):
        self.overrides = {"payments": [{"status": "success", "amount": 4000,
                                      "currency": "XOF", "reference": "WRONG-CM-CURRENCY"}]}
        _, _, created = self.create(country="+237", operator="orange_money")
        self.assertEqual(created.json["status"], "review", created.json)
        self.assertIsNone(created.json["credited_at"])

    def test_cameroon_reconciles_without_an_open_browser_or_another_confirm(self):
        _, _, created = self.create(country="+237", operator="mtn_momo")
        self.status = "success"
        self.age(created.json["id"])
        start = len(self.calls)
        reconcile_once()
        self.assertIsNotNone(self.stored(created.json["id"])["credited_at"])
        self.assertTrue(all(call[0] == "GET" for call in self.calls[start:]))

    def test_new_countries_never_fall_back_to_saspay_when_paynora_is_unconfigured(self):
        for prefix in ("+228", "+226", "+237"):
            self.register(prefix)
            with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": "", "SASPAY_API_KEY": "test-only"}), \
                    patch.object(saspay, "catalog") as catalog:
                self.assertEqual(self.req("GET", "/payments/operators").json, [])
                catalog.assert_not_called()

    def test_saspay_benin_history_stays_with_saspay_after_rollout(self):
        from backend.automatic_payments import dispatch
        self.register("+229")
        # No Paynora call for a legacy Benin row.
        p = {"id": uid(), "provider": "saspay", "reference": "legacy", "attempts": 1}
        with patch.object(saspay, "process_payment", return_value={"status": "pending"}) as legacy:
            self.assertEqual(dispatch(p), {"status": "pending"})
        legacy.assert_called_once_with(p["id"], retry=False, otp=None, confirm_key_rotation=False)
        self.mock.assert_not_called()

    def test_limits_invalid_network_otp_ownership_and_replay_payload_are_enforced(self):
        for amount, operator, expected in ((2999, "mtn_momo", 400), (10000001, "mtn_momo", 422),
                                           (4000, "mtn_bj", 400)):
            _, _, response = self.create(amount=amount, operator=operator)
            self.assertEqual(response.status_code, expected, response.json)
        self.assertEqual(self.calls, [])
        _, body, created = self.create()
        changed = self.req("POST", "/payments", {**body, "amount": 4001})
        self.assertEqual(changed.status_code, 409)
        otp = self.req("POST", f"/payments/{created.json['id']}/retry", {"otp": "123456"})
        self.assertEqual(otp.status_code, 400)
        stranger = app.test_client()
        self.register("+229", client=stranger)
        self.assertEqual(self.req("GET", f"/payments/{created.json['id']}", client=stranger).status_code, 404)

    def test_confirm_and_verified_pending_never_credit_even_when_post_claims_success(self):
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "pending")
        self.assertIsNone(created.json["credited_at"])
        self.assertIn("reste à vérifier", created.json["instructions"])
        with transaction() as conn:
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_deposits")["n"], 0)

    def test_provider_failure_remains_explicit_without_customer_data(self):
        self.mock.side_effect = paynora.PaynoraError("paynora_merchant_not_ready")
        _, _, created = self.create()
        self.assertEqual(created.json["status"], "unknown")
        self.assertEqual(created.json["error_code"], "paynora_merchant_not_ready")
        self.assertNotIn(KEY, json.dumps(created.json))
        self.assertIsNone(created.json["credited_at"])

    def test_reading_an_unsubmitted_intent_never_starts_it(self):
        with patch.object(paynora, "process_payment",
                          side_effect=lambda payment_id, **kwargs: paynora.public_payment(self.stored(payment_id))):
            _, _, created = self.create()
        self.assertEqual(created.status_code, 201)
        self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(self.calls, [])
        self.assertEqual(self.stored(created.json["id"])["attempts"], 0)


class PaynoraTransportTests(TestCase):
    def test_server_transport_uses_bearer_idempotency_timeout_and_no_redirects(self):
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY}), \
                patch("backend.paynora.requests.request",
                      return_value=fixtures.FakeResponse({"id": "test-response"})) as transport:
            result = paynora.provider_request("POST", "/payments/create", {"amount": 4000}, "test-order")
        self.assertEqual(result, {"id": "test-response"})
        args, kwargs = transport.call_args
        self.assertEqual(args, ("POST", "https://paynora.online/api/public/v1/payments/create"))
        self.assertEqual(kwargs["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertEqual(kwargs["headers"]["Idempotency-Key"], "test-order")
        self.assertFalse(kwargs["allow_redirects"])
        self.assertEqual(kwargs["timeout"], (5, 20))

    def test_provider_errors_are_allowlisted_not_raw_messages(self):
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY}), \
                patch("backend.paynora.requests.request", return_value=fixtures.FakeResponse(
                    {"error": {"message": "private-provider-data"}}, status=403)):
            with self.assertRaises(paynora.PaynoraError) as caught:
                paynora.provider_request("GET", "/payments/verify/test")
        self.assertEqual(caught.exception.code, "paynora_merchant_not_ready")
        self.assertNotIn("private-provider-data", str(caught.exception))

    def test_timeout_and_malformed_json_are_unknown_not_success(self):
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY}), \
                patch("backend.paynora.requests.request", side_effect=requests.Timeout):
            with self.assertRaises(paynora.PaynoraError) as caught:
                paynora.provider_request("POST", "/payments/create", {})
        self.assertEqual(caught.exception.code, "network_uncertain")
        with patch.dict("os.environ", {"PAYNORA_SECRET_KEY": KEY}), \
                patch("backend.paynora.requests.request", return_value=fixtures.FakeResponse([])):
            with self.assertRaises(paynora.PaynoraError) as caught:
                paynora.provider_request("GET", "/payments/verify/test")
        self.assertEqual(caught.exception.code, "provider_schema")
