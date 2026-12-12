"""The monthly email: subject, escaping, both layouts."""
import unittest

from home_energy import mail_html

MODEL = {"month": "Nov 2026", "url": "https://energy.example/",
         "actions": ["Check <this> & that"],
         "tiles": [{"label": "Bill", "value": "−£169", "state": "ok"}, {"label": "Saving", "value": "£53/yr", "state": "warn"}],
         "sections": [("Nov 2026", ["Energy cost £40.38."])]}


class MonthlyEmail(unittest.TestCase):
    def test_subject(self):
        self.assertEqual(mail_html.subject(MODEL), "Home energy · ⚠ 1 to look at · Nov 2026")
        self.assertEqual(mail_html.subject({**MODEL, "actions": []}), "Home energy · all clear · Nov 2026")

    def test_html_escapes_and_declares_utf8(self):
        h = mail_html.email_html(MODEL)
        self.assertIn('<meta charset="utf-8">', h)
        self.assertIn("Check &lt;this&gt; &amp; that", h)
        self.assertNotIn("<this>", h)
        self.assertIn("Open the report", h)
        self.assertNotIn("<script", h.lower())

    def test_all_clear_banner(self):
        self.assertIn("Nothing to change this month", mail_html.email_html({**MODEL, "actions": []}))

    def test_text_version(self):
        t = mail_html.text(MODEL)
        self.assertIn("NEEDS ATTENTION", t)
        self.assertIn("!!  Saving: £53/yr", t)
        self.assertIn("Full report: https://energy.example/", t)


if __name__ == "__main__":
    unittest.main()
