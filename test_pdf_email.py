import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pdf_email import RECIPIENT, send_pdf_email


class PdfEmailTests(unittest.TestCase):
    def test_sends_pdf_as_attachment_over_starttls(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.pdf"
            path.write_bytes(b"%PDF-1.4 test")
            environment = {
                "MYTRADEREVIEW_SMTP_USERNAME": "sender@example.com",
                "MYTRADEREVIEW_SMTP_PASSWORD": "test-secret",
            }
            with (patch.dict(os.environ, environment, clear=True),
                  patch("pdf_email.smtplib.SMTP") as smtp_factory):
                server = smtp_factory.return_value.__enter__.return_value
                send_pdf_email(path, "Daily Review")

            smtp_factory.assert_called_once_with("smtp.gmail.com", 587, timeout=30)
            server.starttls.assert_called_once()
            server.login.assert_called_once_with("sender@example.com", "test-secret")
            message = server.send_message.call_args.args[0]
            self.assertEqual(message["To"], RECIPIENT)
            self.assertEqual(message["Subject"], "MyTradeReview - Daily Review")
            attachment = next(part for part in message.walk() if part.get_filename())
            self.assertEqual(attachment.get_filename(), "review.pdf")
            self.assertEqual(attachment.get_payload(decode=True), b"%PDF-1.4 test")

    def test_requires_credentials_and_existing_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "review.pdf"
            with self.assertRaises(FileNotFoundError):
                send_pdf_email(path, "Daily Review")
            path.write_bytes(b"%PDF")
            with patch.dict(os.environ, {}, clear=True):
                with self.assertRaisesRegex(RuntimeError, "SMTP_USERNAME"):
                    send_pdf_email(path, "Daily Review")
            with patch.dict(os.environ, {
                "MYTRADEREVIEW_SMTP_USERNAME": "sender@example.com",
                "MYTRADEREVIEW_SMTP_PASSWORD": "password",
                "MYTRADEREVIEW_SMTP_PORT": "not-a-port",
            }, clear=True):
                with self.assertRaisesRegex(RuntimeError, "PORT must be a number"):
                    send_pdf_email(path, "Daily Review")


if __name__ == "__main__":
    unittest.main()
