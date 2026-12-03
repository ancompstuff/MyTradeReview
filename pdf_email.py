"""Email exported PDFs using SMTP settings from the process environment."""

from __future__ import annotations

from email.message import EmailMessage
from pathlib import Path
import os
import smtplib
import ssl


RECIPIENT = "andystradingstuff@gmail.com"


def send_pdf_email(pdf_path: str | Path, report_name: str) -> None:
    path = Path(pdf_path)
    if not path.is_file():
        raise FileNotFoundError(f"PDF does not exist: {path}")

    username = os.environ.get("MYTRADEREVIEW_SMTP_USERNAME", "").strip()
    password = os.environ.get("MYTRADEREVIEW_SMTP_PASSWORD", "")
    if not username or not password:
        raise RuntimeError(
            "Email settings are missing. Configure MYTRADEREVIEW_SMTP_USERNAME "
            "and MYTRADEREVIEW_SMTP_PASSWORD."
        )

    host = os.environ.get("MYTRADEREVIEW_SMTP_HOST", "smtp.gmail.com").strip()
    try:
        port = int(os.environ.get("MYTRADEREVIEW_SMTP_PORT", "587"))
    except ValueError as exc:
        raise RuntimeError("MYTRADEREVIEW_SMTP_PORT must be a number.") from exc
    sender = os.environ.get("MYTRADEREVIEW_SMTP_FROM", username).strip()
    if not host or not sender or not 1 <= port <= 65535:
        raise RuntimeError("SMTP host, sender, and a valid port are required.")

    message = EmailMessage()
    message["Subject"] = f"MyTradeReview - {report_name}"
    message["From"] = sender
    message["To"] = RECIPIENT
    message.set_content(f"Attached is the {report_name} PDF exported by MyTradeReview.")
    message.add_attachment(
        path.read_bytes(), maintype="application", subtype="pdf", filename=path.name
    )

    with smtplib.SMTP(host, port, timeout=30) as server:
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.ehlo()
        server.login(username, password)
        server.send_message(message)
