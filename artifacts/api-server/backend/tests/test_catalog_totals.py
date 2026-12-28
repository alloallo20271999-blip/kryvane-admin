"""The customer catalog exposes the same projected total as administration."""
from psycopg.types.json import Jsonb
from backend.archive_resources import public_resource
from backend.db import transaction, uid, row
from . import test_platform as fixtures


class CatalogTotalTests(fixtures.PlatformTestCase):
    def test_customer_totals_match_admin_without_changing_stored_terms(self):
        expected = {}
        with transaction() as conn:
            for daily, days, total in (
                (990, 90, 89100), (3300, 90, 297000),
                (6600, 90, 594000), (16500, 90, 1485000),
                (0, 90, 0), (37, 27, 999),
            ):
                product_id = uid()
                data = {"name": "Catalog total test", "price": 3000,
                        "daily_income": daily, "duration_days": days}
                conn.execute("INSERT INTO op_resources(id,kind,data,active) VALUES(%s,'products',%s,true)",
                             (product_id, Jsonb(data)))
                saved = row(conn, "SELECT * FROM op_resources WHERE id=%s", (product_id,))
                expected[product_id] = (data, total, public_resource(conn, saved)["totalIncome"])
        response = self.req("GET", "/products")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json), len(expected))
        for product in response.json:
            original, total, admin_total = expected[product["id"]]
            self.assertEqual(product["data"], {**original, "total_income": total})
            self.assertEqual(product["data"]["total_income"], admin_total)
            with transaction() as conn:
                stored = row(conn, "SELECT data FROM op_resources WHERE id=%s", (product["id"],))
                self.assertEqual(stored["data"], original)
                self.assertEqual(row(conn, "SELECT count(*) AS n FROM op_ledger")["n"], 0)

    def test_legacy_product_without_daily_income_displays_zero_like_admin(self):
        with transaction() as conn:
            conn.execute("INSERT INTO op_resources(id,kind,data,active) VALUES(%s,'products',%s,true)",
                         (uid(), Jsonb({"name": "Legacy", "price": 3000, "duration_days": 90})))
        self.assertEqual(self.req("GET", "/products").json[0]["data"]["total_income"], 0)
