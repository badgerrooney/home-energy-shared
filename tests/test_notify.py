"""Email via a mock Resend: skipped when not configured, never raises."""
import unittest
from unittest import mock

from home_energy import notify

CONF = {"RESEND_API_KEY": "re_test", "MAIL_FROM": "Home energy <home-energy@example.com>", "MAIL_TO": "a@example.com, b@example.com"}


class Email(unittest.TestCase):
    def test_not_configured_is_skipped(self):
        with mock.patch.object(notify.requests, "post") as post:
            self.assertIsNone(notify.send({}, "s", "t"))
            post.assert_not_called()

    def test_sends_from_alias_to_all_recipients(self):
        r = mock.Mock(status_code=200); r.json.return_value = {"id": "msg_1"}
        with mock.patch.object(notify.requests, "post", return_value=r) as post:
            self.assertEqual(notify.send(CONF, "Subject", "Body <b>"), "msg_1")
            body = post.call_args.kwargs["json"]
            self.assertEqual(body["from"], CONF["MAIL_FROM"])
            self.assertEqual(body["to"], ["a@example.com", "b@example.com"])
            self.assertIn("&lt;b&gt;", body["html"])  # text is escaped in the HTML version

    def test_failures_do_not_raise(self):
        with mock.patch.object(notify.requests, "post", return_value=mock.Mock(status_code=403)):
            self.assertIsNone(notify.send(CONF, "s", "t"))
        with mock.patch.object(notify.requests, "post", side_effect=notify.requests.ConnectionError()):
            self.assertIsNone(notify.send(CONF, "s", "t"))


if __name__ == "__main__":
    unittest.main()
