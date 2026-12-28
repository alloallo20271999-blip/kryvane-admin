"""Catalog policy checks without database access or real provider requests."""
import unittest
from unittest.mock import patch

from backend import saspay


class CatalogPolicyTests(unittest.TestCase):
    def test_togo_excludes_mixx_by_code_or_name_without_removing_other_networks(self):
        self.check_catalog("TG", "XOF", [
            ("mixx_tg", "Mixx Togo"), ("legacy_tg", "MIXX Money"),
            ("moov_tg", "Moov Money Togo"), ("togocel", "Togocel Money"),
        ], ["moov_tg", "togocel"])

    def test_ivory_coast_wave_remains_manual(self):
        self.check_catalog("CI", "XOF", [
            ("wave_ci", "Wave"), ("orange_ci", "Orange Money"),
        ], ["orange_ci"])

    def test_senegal_wave_remains_manual(self):
        self.check_catalog("SN", "XOF", [
            ("wave_sn", "Wave"), ("orange_sn", "Orange Money"),
            ("free_sn", "Free Money"),
        ], ["orange_sn", "free_sn"])

    def test_other_countries_are_unchanged(self):
        self.check_catalog("BJ", "XOF", [("mtn_bj", "MTN Money")], ["mtn_bj"])

    def check_catalog(self, iso, currency, operators, expected):
        networks = [
            {"id": str(i), "country": "country", "code": code, "name": name, "is_active": True}
            for i, (code, name) in enumerate(operators)
        ]
        responses = {
            "/countries/": [{"id": "country", "iso_code": iso, "is_active": True}],
            "/pricing/my-rates/": [
                {"country_code": iso, "network_code": code, "currency": currency,
                 "payin": {"available": True}}
                for code, _ in operators
            ],
            "/networks/?page_size=100&page=1": {"results": networks, "next": None},
        }
        with patch.dict(saspay._cache, {}, clear=True), \
                patch.object(saspay, "configured", return_value=True), \
                patch.object(saspay, "fingerprint", return_value="catalog-policy-test"), \
                patch.object(saspay, "provider_request",
                             side_effect=lambda method, path: responses[path]):
            self.assertEqual([item["id"] for item in saspay.catalog()], expected)
