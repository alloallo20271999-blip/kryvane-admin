"""Authenticated switching against isolated schemas; no payment service traffic."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from backend import automatic_payments, paynora, saspay
from backend.app import app
from backend.db import transaction, row, uid
from .test_paynora import PaynoraFixture


class PaymentProviderControlTests(PaynoraFixture):
    def setUp(self):
        super().setUp()
        env = patch.dict("os.environ", {"SASPAY_API_KEY": "sk_test_FAKE_SASPAY_ROUTING_ONLY"})
        env.start()
        self.addCleanup(env.stop)
        choices = [{"id": "sas_" + iso, "name": "SasPay " + iso, "country_code": iso,
                    "currency": currency, "otp_required": False, "otp_instructions": "",
                    "_country_id": uid(), "_network_id": uid(), "_tiers": []}
                   for iso, currency in saspay.COUNTRIES.values() if iso != "NE"]
        catalog = patch.object(saspay, "catalog", return_value=choices)
        catalog.start()
        self.addCleanup(catalog.stop)
        process = patch.object(saspay, "process_payment",
                               side_effect=lambda payment_id, **kwargs: saspay.public_payment(self.stored(payment_id)))
        self.sas_process = process.start()
        self.addCleanup(process.stop)
        self.administrator = self.admin()

    def config(self):
        return self.req("GET", "/admin/payment-provider", client=self.administrator).json

    def select(self, provider, revision=None, client=None, path="/admin/payment-provider", country=None):
        return self.req("PATCH", path, {"provider": provider,
            **({"country": country} if country is not None else {}),
            "revision": self.config()["revision"] if revision is None else revision},
            client=client or self.administrator)

    def test_default_four_countries_use_paynora_and_ivory_coast_keeps_saspay(self):
        cfg = self.config()
        self.assertEqual(cfg["provider"], "default")
        self.assertEqual(cfg["revision"], 0)
        self.assertEqual({c["country"]: c["provider"] for c in cfg["countries"]},
                         {"+229": "paynora", "+228": "paynora", "+226": "paynora",
                          "+237": "paynora", "+225": "saspay", "+221": "saspay"})
        for country in ("+229", "+228", "+226", "+237"):
            self.assertIs(automatic_payments.provider_for_country(country), paynora)
        self.assertIs(automatic_payments.provider_for_country("+225"), saspay)

    def test_country_selection_changes_only_the_requested_country(self):
        before = {c["country"]: c["provider"] for c in self.config()["countries"]}
        result = self.select("saspay", country="+228")
        self.assertEqual(result.status_code, 200, result.json)
        after = {c["country"]: c["provider"] for c in self.config()["countries"]}
        self.assertEqual(after, {**before, "+228": "saspay"})
        self.assertIs(automatic_payments.provider_for_country("+228"), saspay)
        self.assertIs(automatic_payments.provider_for_country("+237"), paynora)
        user = self.register("+228")
        ops = self.req("GET", "/payments/operators").json
        self.assertEqual([op["id"] for op in ops], ["sas_TG"])
        created = self.req("POST", "/payments", {"client_request_id": uid(), "amount": 4000,
            "operator": ops[0]["id"], "payer_phone": user["phone"]})
        self.assertEqual(created.json["provider"], "saspay")
        with transaction() as conn:
            logged = row(conn, "SELECT target,detail FROM op_audit WHERE action='payment_provider_change'")
        self.assertEqual(logged["target"], "+228")
        self.assertEqual(logged["detail"]["country"], "+228")

    def test_country_choice_preserves_existing_global_choice_for_every_other_country(self):
        self.select("saspay")
        self.select("paynora", country="+237")
        cfg = self.config()
        self.assertEqual({c["country"]: c["provider"] for c in cfg["countries"]},
            {"+229": "saspay", "+228": "saspay", "+226": "saspay", "+237": "paynora", "+225": "saspay", "+221": "saspay"})
        self.assertEqual(cfg["revision"], 2)
        self.assertIs(automatic_payments.provider_for_country("+237"), paynora)

    def test_country_selection_is_persistent_and_shared_by_both_administrations(self):
        self.select("paynora", country="+225", path="/archive-admin/payment-provider-controls")
        self.select("saspay", country="+226")
        loaded = self.req("GET", "/archive-admin/payment-provider-controls", client=self.admin()).json
        providers = {c["country"]: c["provider"] for c in loaded["countries"]}
        self.assertEqual(providers["+225"], "paynora")
        self.assertEqual(providers["+226"], "saspay")
        self.assertEqual(providers["+229"], "paynora")
        self.assertEqual(loaded["revision"], 2)

    def test_country_switch_never_changes_an_in_progress_payment(self):
        _, body, created = self.create(country="+237", operator="mtn_momo")
        self.select("saspay", country="+237")
        self.status = "success"
        self.age(created.json["id"])
        checked = self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(checked.json["provider"], "paynora")
        self.assertEqual(checked.json["status"], "successful")
        self.req("POST", "/payments", body)
        self.assertEqual(sum("/confirm/" in call[1] for call in self.calls), 1)
        self.sas_process.assert_not_called()

    def test_stale_country_update_cannot_erase_another_country_selection(self):
        self.select("saspay", country="+228", revision=0)
        conflict = self.select("saspay", country="+237", revision=0)
        self.assertEqual(conflict.status_code, 409)
        self.assertEqual(self.select("saspay", country="+237", revision=1).status_code, 200)
        providers = {c["country"]: c["provider"] for c in self.config()["countries"]}
        self.assertEqual(providers["+228"], "saspay")
        self.assertEqual(providers["+237"], "saspay")
        self.assertEqual(providers["+229"], "paynora")

    def test_invalid_or_manual_country_cannot_be_configured(self):
        for country in ("+227", "NE", "+999", None, ["+228"], {"country": "+228"}):
            response = self.req("PATCH", "/admin/payment-provider",
                {"country": country, "provider": "saspay", "revision": 0}, client=self.administrator)
            self.assertEqual(response.status_code, 400, response.json)
        self.assertEqual(self.config()["revision"], 0)

    def test_missing_key_does_not_change_any_country(self):
        before = self.config()["countries"]
        with patch.dict("os.environ", {"SASPAY_API_KEY": ""}):
            result = self.select("saspay", country="+228")
        self.assertEqual(result.status_code, 503)
        self.assertEqual(self.config()["countries"], before)

    def test_global_saspay_selection_updates_catalogs_and_new_requests_immediately(self):
        changed = self.select("saspay")
        self.assertEqual(changed.status_code, 200, changed.json)
        self.assertEqual(changed.json["revision"], 1)
        for prefix, (iso, _) in saspay.COUNTRIES.items():
            if iso == "NE":
                continue
            user = self.register(prefix)
            ops = self.req("GET", "/payments/operators").json
            self.assertEqual([op["id"] for op in ops], ["sas_" + iso])
            created = self.req("POST", "/payments", {"client_request_id": uid(), "amount": 4000,
                "operator": ops[0]["id"], "payer_phone": user["phone"]})
            self.assertEqual(created.status_code, 201, created.json)
            self.assertEqual(created.json["provider"], "saspay")
        self.assertEqual(self.calls, [])

    def test_global_paynora_selection_supports_ci_without_wave_or_niger(self):
        changed = self.select("paynora")
        self.assertEqual(changed.status_code, 200, changed.json)
        self.assertTrue(all(c["provider"] == "paynora" for c in changed.json["countries"]))
        user, _, created = self.create(country="+225", operator="orange_money")
        self.assertEqual(created.status_code, 201, created.json)
        self.assertEqual(created.json["provider"], "paynora")
        ops = self.req("GET", "/payments/operators").json
        self.assertEqual({op["id"] for op in ops}, {"mtn_momo", "moov_money", "orange_money"})
        for wave in ("wave", "wave_ci"):
            response = self.req("POST", "/payments", {"client_request_id": uid(), "amount": 4000,
                "operator": wave, "payer_phone": user["phone"]})
            self.assertEqual(response.status_code, 400)
        self.register("+227")
        self.assertEqual(self.req("GET", "/payments/operators").json, [])

    def test_active_payment_stays_on_paynora_after_global_switch_and_can_credit_once(self):
        _, body, created = self.create()
        self.select("saspay")
        self.status = "success"
        self.age(created.json["id"])
        checked = self.req("GET", f"/payments/{created.json['id']}")
        self.assertEqual(checked.json["provider"], "paynora")
        self.assertEqual(checked.json["status"], "successful", checked.json)
        self.req("POST", "/payments", body)
        self.assertEqual(sum(c[1] == "/payments/create" for c in self.calls), 1)
        self.assertEqual(sum("/confirm/" in c[1] for c in self.calls), 1)
        self.sas_process.assert_not_called()

    def test_change_is_persistent_audited_and_shared_between_admin_interfaces(self):
        self.assertEqual(self.select("saspay").status_code, 200)
        another = self.admin()
        cfg = self.req("GET", "/archive-admin/payment-provider-controls", client=another).json
        self.assertEqual((cfg["provider"], cfg["revision"]), ("saspay", 1))
        changed = self.select("paynora", revision=1, client=another,
                              path="/archive-admin/payment-provider-controls")
        self.assertEqual(changed.status_code, 200, changed.json)
        self.assertEqual((self.config()["provider"], self.config()["revision"]), ("paynora", 2))
        with transaction() as conn:
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_audit WHERE action='payment_provider_change'")["n"], 2)
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_ledger")["n"], 0)

    def test_unconfigured_provider_cannot_be_selected_and_does_not_change_state(self):
        for provider, secret in (("paynora", "PAYNORA_SECRET_KEY"), ("saspay", "SASPAY_API_KEY")):
            with patch.dict("os.environ", {secret: ""}):
                response = self.select(provider)
                self.assertEqual(response.status_code, 503, response.json)
                self.assertEqual(self.config()["provider"], "default")
                self.assertFalse(self.config()[provider + "Configured"])
        self.assertEqual(self.config()["revision"], 0)

    def test_stale_admin_change_is_rejected_not_silently_overwritten(self):
        self.select("saspay", revision=0)
        stale = self.select("paynora", revision=0)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json["code"], "routing_revision_conflict")
        self.assertEqual(self.config()["provider"], "saspay")

    def test_concurrent_admin_changes_allow_only_one_winner(self):
        clients = [self.admin(), self.admin()]
        def change(index):
            return self.select(("saspay", "paynora")[index], revision=0, client=clients[index]).status_code
        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(change, range(2)))
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(self.config()["revision"], 1)

    def test_anonymous_and_customer_sessions_cannot_read_or_change_provider(self):
        self.register()
        for client in (self.client, app.test_client()):
            for path in ("/admin/payment-provider", "/archive-admin/payment-provider-controls"):
                self.assertIn(self.req("GET", path, client=client).status_code, (401, 403))
                self.assertIn(self.req("PATCH", path, {"provider": "paynora", "revision": 0},
                                       client=client).status_code, (401, 403))
        self.assertEqual(self.config()["provider"], "default")

    def test_mutation_requires_origin_and_csrf_header(self):
        response = self.administrator.patch("/api/admin/payment-provider",
            json={"provider": "paynora", "revision": 0}, base_url="https://localhost")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.config()["revision"], 0)

    def test_invalid_selection_does_not_mutate_configuration(self):
        for provider, revision in (("bad", 0), ("paynora", True), ("paynora", -1), ("paynora", None)):
            response = self.req("PATCH", "/admin/payment-provider",
                {"provider": provider, "revision": revision}, client=self.administrator)
            self.assertEqual(response.status_code, 400, response.json)
        self.assertEqual(self.config()["revision"], 0)

    def test_provider_change_during_catalog_lookup_cannot_start_any_payment(self):
        self.register("+229")
        with patch.object(automatic_payments, "provider_for_country", side_effect=[paynora, saspay]):
            result = self.req("POST", "/payments", {"client_request_id": uid(), "amount": 4000,
                "operator": "mtn_momo", "payer_phone": "+2290100000001"})
        self.assertEqual(result.status_code, 409, result.json)
        self.assertEqual(result.json["code"], "payment_routing_changed")
        self.assertEqual(self.calls, [])
        with transaction() as conn:
            self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_payment_requests")["n"], 0)
