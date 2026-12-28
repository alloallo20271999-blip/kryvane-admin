"""Signed webhook deliveries against an isolated ledger; no real provider calls."""
import hashlib
import hmac
import json
import time
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend import saspay
from backend.app import app
from backend.config import BONUS
from backend.db import transaction, row, balance, uid
from .test_saspay import SaspayFixture
from .test_platform import FakeResponse

TEST_SECRET = "test-only-webhook-signing-secret-not-a-real-secret"


class SaspayWebhookTests(SaspayFixture):
    def setUp(self):
        super().setUp()
        self.hook_env = patch.dict("os.environ", {"SASPAY_WEBHOOK_SECRET": TEST_SECRET})
        self.hook_env.start()
        self.addCleanup(self.hook_env.stop)

    def delivery(self, payload, timestamp=None, raw=None, headers=None, client=None):
        raw = raw if raw is not None else json.dumps(payload, indent=2).encode()
        timestamp = str(int(time.time())) if timestamp is None else str(timestamp)
        signature = hmac.new(TEST_SECRET.encode(), timestamp.encode() + b"." + raw,
                             hashlib.sha256).hexdigest()
        signed_headers = {"X-Webhook-Signature": signature,
                          "X-Webhook-Timestamp": timestamp,
                          "X-Webhook-Event": payload.get("event", "")}
        signed_headers.update(headers or {})
        return (client or self.client).post("/api/webhooks/saspay", data=raw,
            headers=signed_headers, content_type="application/json", base_url="https://localhost")

    def pending(self):
        user, _, response = self.create()
        self.assertEqual(response.status_code, 201, response.json)
        with transaction() as conn:
            payment = row(conn, "SELECT * FROM op_payment_requests WHERE id=%s", (response.json["id"],))
        self.mock_provider.reset_mock()
        self.calls.clear()
        return user, payment, {"event": "transaction.success",
            "data": {"id": payment["provider_payment_id"], "type": "PAIEMENT", "status": "SUCCESS",
                     "amount": "99999999.00", "user_id": "UNTRUSTED-RECIPIENT"}}

    def test_signed_success_verifies_and_credits_only_local_amount_once(self):
        user, payment, payload = self.pending()
        self.status = "SUCCESS"
        delivered = self.delivery(payload)
        self.assertEqual(delivered.status_code, 200, delivered.json)
        self.assertEqual(delivered.json["status"], "successful")
        self.mock_provider.assert_called_once_with("GET",
            f"/payments/{payment['provider_payment_id']}/verify/", timeout=(3, 7))
        repeated = self.delivery(payload)
        self.assertEqual(repeated.json["status"], "already_credited")
        self.assertEqual(self.mock_provider.call_count, 1)
        self.assertEqual(len(self.bodies), 1)
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS + 4000)

    def test_parallel_deliveries_credit_once(self):
        user, _, payload = self.pending()
        self.status = "SUCCESS"

        def send(_):
            with app.test_client() as client:
                return self.delivery(payload, client=client).status_code

        with ThreadPoolExecutor(max_workers=4) as executor:
            self.assertEqual(list(executor.map(send, range(4))), [200] * 4)
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS + 4000)
        self.assertTrue(all(method == "GET" for method, *_ in self.calls))

    def test_invalid_missing_stale_and_future_signatures_do_not_verify(self):
        _, _, payload = self.pending()
        cases = [
            {"headers": {"X-Webhook-Signature": ""}},
            {"headers": {"X-Webhook-Signature": "a" * 64}},
            {"headers": {"X-Webhook-Timestamp": "NaN"}},
            {"headers": {"X-Webhook-Timestamp": str(int(time.time()) + 60)}},
            {"timestamp": int(time.time()) - 301},
            {"timestamp": int(time.time()) + 301},
        ]
        for case in cases:
            with self.subTest(case=case):
                self.assertEqual(self.delivery(payload, **case).status_code, 401)
        self.mock_provider.assert_not_called()

    def test_signature_is_over_exact_raw_bytes_and_event_header_must_match(self):
        payload = {"event": "webhook.test", "data": {}}
        self.assertEqual(self.delivery(payload, raw=b' { "event": "webhook.test", "data": {} } \n').status_code, 200)
        self.assertEqual(self.delivery(payload, headers={"X-Webhook-Event": "transaction.success"}).status_code, 400)
        raw = json.dumps(payload).encode()
        timestamp = str(int(time.time()))
        old_signature = hmac.new(TEST_SECRET.encode(), timestamp.encode() + b"." + raw,
                                 hashlib.sha256).hexdigest()
        self.assertEqual(self.delivery(payload, timestamp=timestamp, raw=raw + b"\n",
            headers={"X-Webhook-Signature": old_signature}).status_code, 401)
        self.mock_provider.assert_not_called()

    def test_missing_secret_fails_closed(self):
        with patch.dict("os.environ", {"SASPAY_WEBHOOK_SECRET": ""}):
            response = self.delivery({"event": "webhook.test"})
        self.assertEqual(response.status_code, 503)
        self.mock_provider.assert_not_called()

    def test_tests_unknown_payments_other_events_and_payouts_do_not_credit(self):
        for payload in [
            {"event": "webhook.test"},
            {"event": "wallet_transfer.completed", "data": {}},
            {"event": "transaction.success", "data": {"id": uid(), "type": "PAIEMENT"}},
            {"event": "transaction.success", "data": {"id": uid(), "type": "PAYOUT"}},
        ]:
            with self.subTest(payload=payload):
                self.assertEqual(self.delivery(payload).status_code, 200)
        self.mock_provider.assert_not_called()

    def test_success_notification_does_not_override_pending_verification(self):
        user, _, payload = self.pending()
        response = self.delivery(payload)
        self.assertEqual(response.status_code, 503, response.json)
        self.assertEqual(response.json["code"], "webhook_verification_pending")
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS)
        self.status = "SUCCESS"
        self.assertEqual(self.delivery(payload).json["status"], "successful")

    def test_provider_outage_requests_redelivery_without_new_debit(self):
        user, _, payload = self.pending()
        self.mock_provider.side_effect = saspay.SaspayError("network_uncertain")
        response = self.delivery(payload)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(len(self.bodies), 1)
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS)

    def test_mismatched_verification_moves_to_review_without_credit(self):
        user, _, payload = self.pending()
        self.status = "SUCCESS"
        self.override = {"requested_amount": "9999.00"}
        response = self.delivery(payload)
        self.assertEqual(response.json["status"], "review")
        self.mock_provider.reset_mock()
        self.override = {}
        self.assertEqual(self.delivery(payload).json["status"], "review")
        self.mock_provider.assert_not_called()
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS)

    def test_out_of_order_failure_never_removes_confirmed_credit(self):
        user, _, payload = self.pending()
        self.status = "SUCCESS"
        self.delivery(payload)
        self.mock_provider.reset_mock()
        self.status = "FAILED"
        payload["event"] = "transaction.failed"
        self.assertEqual(self.delivery(payload).json["status"], "already_credited")
        self.mock_provider.assert_not_called()
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS + 4000)

    def test_verification_finishing_after_review_cannot_credit(self):
        user, payment, _ = self.pending()
        self.status = "SUCCESS"
        verified = self.provider_call("GET", f"/payments/{payment['provider_payment_id']}/verify/")
        with transaction() as conn:
            conn.execute("UPDATE op_payment_requests SET status='review' WHERE id=%s", (payment["id"],))
        self.assertEqual(saspay.settle(payment["id"], verified)["status"], "review")
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS)

    def test_later_verified_success_can_recover_an_earlier_failure(self):
        user, _, payload = self.pending()
        self.status = "FAILED"
        payload["event"] = "transaction.failed"
        self.assertEqual(self.delivery(payload).json["status"], "failed")
        self.status = "SUCCESS"
        payload["event"] = "transaction.success"
        self.assertEqual(self.delivery(payload).json["status"], "successful")
        with transaction() as conn:
            self.assertEqual(balance(conn, user["id"]), BONUS + 4000)

    def test_only_webhook_route_is_exempt_from_browser_csrf(self):
        response = self.client.post("/api/payments", json={}, base_url="https://localhost")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json["code"], "csrf")
        self.mock_provider.assert_not_called()

    def test_reachability_pings_return_200_without_test_status_or_provider_calls(self):
        self.assertEqual(self.client.get("/api/webhooks/saspay", base_url="https://localhost").status_code, 200)
        self.assertEqual(self.client.head("/api/webhooks/saspay", base_url="https://localhost").status_code, 200)
        for body in (b"", b"{}", b'{"event":"ping"}', b'{"event":"webhook.ping"}', b'{"ping":true}'):
            with self.subTest(body=body):
                resp = self.client.post("/api/webhooks/saspay", data=body,
                    content_type="application/json", base_url="https://localhost")
                self.assertEqual(resp.status_code, 200)
                self.assertEqual(resp.json, {"ok": True, "received": True})
                self.assertNotIn("test", json.dumps(resp.json).lower())
        signed_test = self.delivery({"event": "webhook.test", "data": {}})
        self.assertEqual(signed_test.status_code, 200)
        self.assertEqual(signed_test.json, {"ok": True, "received": True})
        self.assertNotIn("test", json.dumps(signed_test.json).lower())
        self.mock_provider.assert_not_called()

    def test_transport_uses_bounded_webhook_timeout(self):
        self.provider.stop()
        with patch("requests.request", return_value=FakeResponse({"success": True, "data": {}})) as send:
            saspay.provider_request("GET", f"/payments/{uid()}/verify/", timeout=(3, 7))
        self.assertEqual(send.call_args.kwargs["timeout"], (3, 7))
