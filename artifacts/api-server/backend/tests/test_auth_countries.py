from . import test_platform as fixtures
from backend.db import transaction, uid
from backend.security import password_hash


class AuthCountriesTests(fixtures.PlatformTestCase):
    def test_countries_endpoint_excludes_benin_and_niger(self):
        response = self.req("GET", "/countries")
        self.assertEqual(response.status_code, 200)
        codes = [c["code"] for c in response.json]
        self.assertEqual(codes, ["+228", "+225", "+226", "+237", "+221"])
        self.assertNotIn("+229", codes)
        self.assertNotIn("+227", codes)

    def test_register_and_login_reject_benin_and_niger(self):
        for code, phone in (("+229", "0190000001"), ("+227", "90000001")):
            reg = self.req("POST", "/auth/register", {
                "country": code, "phone": phone, "password": fixtures.PASSWORD,
            })
            self.assertEqual(reg.status_code, 400)
            self.assertIn("Pays non autorisé", reg.json["error"])

            salt, hashed = password_hash(fixtures.PASSWORD)
            with transaction() as conn:
                conn.execute(
                    """INSERT INTO op_users(id,phone,country,salt,password_hash,referral_code)
                       VALUES(%s,%s,%s,%s,%s,%s)""",
                    (uid(), code + phone, code, salt, hashed, f"REF{code[1:]}"),
                )
            login = self.req("POST", "/auth/login", {
                "country": code, "phone": phone, "password": fixtures.PASSWORD,
            })
            self.assertEqual(login.status_code, 400)
            self.assertIn("Pays non autorisé", login.json["error"])

    def test_register_and_login_succeed_for_remaining_five_countries(self):
        for code in ("+228", "+225", "+226", "+237", "+221"):
            account = self.register(code)
            self.assertEqual(account["country"], code)
            local = account["phone"].removeprefix(code)
            login = self.req("POST", "/auth/login", {
                "country": code, "phone": local, "password": fixtures.PASSWORD,
            })
            self.assertEqual(login.status_code, 200, login.json)
