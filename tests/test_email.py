import os
import unittest
from unittest.mock import patch

import main


class EmailTests(unittest.TestCase):
    def test_send_email_uses_resend_with_the_recipient(self):
        response = {"id": "test-email-id"}
        with patch.object(main.resend, "api_key", "re_test_key"):
            with patch.object(
                main.resend.Emails, "send", return_value=response
            ) as send:
                main.send_email("Test subject", "Test body", "user@example.com")

        send.assert_called_once_with(
            {
                "from": "PrcDrop Alerts <alerts@mail.prcdrop.me>",
                "to": ["user@example.com"],
                "subject": "Test subject",
                "html": unittest.mock.ANY,
                "text": "Test body",
            }
        )

    def test_send_email_requires_an_api_key(self):
        with patch.object(main.resend, "api_key", None):
            with patch.object(main.resend.Emails, "send") as send:
                with self.assertRaisesRegex(ValueError, "Missing RESEND_API_KEY"):
                    main.send_email(
                        "Test subject", "Test body", "user@example.com"
                    )

        send.assert_not_called()

    def test_unsupported_site_requires_a_support_email(self):
        with patch.dict(os.environ, {"SUPPORT_EMAIL": ""}):
            with patch.object(main, "send_email") as send:
                response = main.app.test_client().post(
                    "/track",
                    json={
                        "url": "https://unsupported.example/product",
                        "email": "user@example.com",
                    },
                )
                send.assert_not_called()

        self.assertEqual(response.status_code, 200)


if __name__ == "__main__":
    unittest.main()
