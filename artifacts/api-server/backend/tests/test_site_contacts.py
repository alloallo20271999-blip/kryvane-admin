from . import test_platform as fixtures
from backend.config import SITE_CONTACTS, HONOR_SITE_CONTACTS, LEGACY_SITE_CONTACTS, PREVIOUS_SITE_CONTACTS
from backend.db import transaction, uid
from psycopg.types.json import Jsonb


class SiteContactsTests(fixtures.PlatformTestCase):
    def test_public_contacts_without_login(self):
        config = self.req("GET", "/config").json
        self.assertEqual(config["site"], SITE_CONTACTS)
        self.assertEqual(config["site"]["support_url"], "https://t.me/Kryvanser")
        self.assertNotIn("whatsapp_url", config["site"])
        self.assertEqual(config["site"]["telegram_group_url"], "https://t.me/+r9TCBZVCunkyNzNk")
        self.assertNotIn("telegram_channel_url", config["site"])

    def test_saved_honor_contacts_are_replaced_with_kryvane_contacts(self):
        with transaction() as conn:
            conn.execute("INSERT INTO op_resources(id,kind,data,active) VALUES(%s,'settings',%s,true)",
                         (uid(), Jsonb({**HONOR_SITE_CONTACTS, "about_text": "Texte KRYVANE"})))
        site = self.req("GET", "/config").json["site"]
        self.assertEqual(site["support_url"], "https://t.me/Kryvanser")
        self.assertEqual(site["telegram_group_url"], "https://t.me/+r9TCBZVCunkyNzNk")
        self.assertNotIn("telegram_channel_url", site)
        self.assertEqual(site["about_text"], "Texte KRYVANE")

    def test_saved_legacy_contacts_are_updated_without_losing_other_settings(self):
        with transaction() as conn:
            conn.execute("INSERT INTO op_resources(id,kind,data,active) VALUES(%s,'settings',%s,true)",
                         (uid(), Jsonb({**LEGACY_SITE_CONTACTS, "about_text": "Texte conservé"})))
        site = self.req("GET", "/config").json["site"]
        for field, expected in SITE_CONTACTS.items():
            self.assertEqual(site[field], expected)
        self.assertEqual(site["about_text"], "Texte conservé")

    def test_previous_contacts_are_updated_and_saved_whatsapp_is_not_public(self):
        with transaction() as conn:
            conn.execute("INSERT INTO op_resources(id,kind,data,active) VALUES(%s,'settings',%s,true)",
                         (uid(), Jsonb({**PREVIOUS_SITE_CONTACTS, "telegram_channel_url": "",
                                       "whatsapp_url": "https://example.com/retired"})))
        self.assertEqual(self.req("GET", "/config").json["site"], SITE_CONTACTS)

    def test_admin_can_override_contacts_without_losing_unrelated_settings(self):
        admin = self.admin()
        body = {"active": True, "data": {
            "about_text": "Notre entreprise",
            "support_url": "https://t.me/another_support",
            "telegram_group_url": SITE_CONTACTS["telegram_group_url"],
        }}
        result = self.req("POST", "/admin/resources/settings", body, client=admin)
        self.assertEqual(result.status_code, 201, result.json)
        site = self.req("GET", "/config").json["site"]
        self.assertEqual(site["support_url"], body["data"]["support_url"])
        self.assertEqual(site["about_text"], body["data"]["about_text"])
