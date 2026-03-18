"""Email sender using Gmail OAuth2 — extracted from neptune-ai-evaluator."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

import aiohttp

logger = logging.getLogger(__name__)

CONFIG_DIR = Path(__file__).parent / "config"
OAUTH_CONFIG_PATH = CONFIG_DIR / "google_oauth_mail.json"
TOKEN_PATH = CONFIG_DIR / "gmail_token.json"

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105
GMAIL_SEND_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages/send"


class GmailOAuthClient:
    """Gmail OAuth2 client for sending emails."""

    def __init__(self) -> None:
        self.client_id = ""
        self.client_secret = ""
        self.refresh_token = ""
        self.access_token = ""
        self.sender_email = os.environ.get("GMAIL_SENDER_EMAIL", "")
        self._load_oauth_config()
        self._load_token()

    def _load_oauth_config(self) -> None:
        if not OAUTH_CONFIG_PATH.exists():
            logger.error("OAuth config not found: %s", OAUTH_CONFIG_PATH)
            return
        with open(OAUTH_CONFIG_PATH, encoding="utf-8") as f:
            config = json.load(f)
            oauth = config.get("installed") or config.get("web", {})
            self.client_id = oauth.get("client_id", "")
            self.client_secret = oauth.get("client_secret", "")

    def _load_token(self) -> None:
        if not TOKEN_PATH.exists():
            logger.warning("Token file not found: %s — need to run OAuth flow first", TOKEN_PATH)
            return
        with open(TOKEN_PATH, encoding="utf-8") as f:
            data = json.load(f)
            self.refresh_token = data.get("refresh_token", "")
            self.access_token = data.get("access_token", "")

    def _save_token(self, token_data: dict) -> None:
        if TOKEN_PATH.exists():
            with open(TOKEN_PATH, encoding="utf-8") as f:
                existing = json.load(f)
                if "refresh_token" not in token_data and "refresh_token" in existing:
                    token_data["refresh_token"] = existing["refresh_token"]
        with open(TOKEN_PATH, "w", encoding="utf-8") as f:
            json.dump(token_data, f, indent=2)
        self.access_token = token_data.get("access_token", "")
        if "refresh_token" in token_data:
            self.refresh_token = token_data["refresh_token"]

    async def _refresh_access_token(self) -> bool:
        if not self.refresh_token:
            logger.error("No refresh_token available")
            return False
        async with aiohttp.ClientSession() as session:
            data = {
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "refresh_token": self.refresh_token,
                "grant_type": "refresh_token",
            }
            async with session.post(GOOGLE_TOKEN_URL, data=data) as resp:
                result = await resp.json()
                if "access_token" in result:
                    self._save_token(result)
                    logger.info("Access token refreshed")
                    return True
                logger.error("Failed to refresh token: %s", result)
                return False

    async def send_email(
        self,
        to: str | list[str],
        subject: str,
        body: str,
        html: bool = False,
        cc: str | list[str] | None = None,
        attachments: list[tuple[str, str]] | None = None,
    ) -> bool:
        if not self.access_token and not await self._refresh_access_token():
            return False

        to_list = [to] if isinstance(to, str) else to
        cc_list = [cc] if isinstance(cc, str) else (cc or [])

        msg = MIMEMultipart("mixed")
        msg["From"] = self.sender_email
        msg["To"] = ", ".join(to_list)
        msg["Subject"] = subject
        if cc_list:
            msg["Cc"] = ", ".join(cc_list)

        content_type = "html" if html else "plain"
        msg.attach(MIMEText(body, content_type, "utf-8"))

        from email.mime.base import MIMEBase
        from email import encoders

        for filename, content in attachments or []:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(content.encode("utf-8"))
            encoders.encode_base64(part)
            part.add_header("Content-Disposition", "attachment", filename=filename)
            msg.attach(part)

        raw_message = base64.urlsafe_b64encode(msg.as_bytes()).decode("utf-8")

        async with aiohttp.ClientSession() as session:
            headers = {"Authorization": f"Bearer {self.access_token}", "Content-Type": "application/json"}
            async with session.post(GMAIL_SEND_URL, headers=headers, json={"raw": raw_message}) as resp:
                if resp.status == 401:
                    logger.warning("Token expired, refreshing...")
                    if await self._refresh_access_token():
                        return await self.send_email(to, subject, body, html, cc)
                    return False
                if resp.status == 200:
                    logger.info("Email sent: to=%s, subject=%s", to_list, subject)
                    return True
                result = await resp.json()
                logger.error("Email send failed: %s - %s", resp.status, result)
                return False


def _build_summary_html(body_text: str) -> str:
    """Convert plain text summary into styled HTML email body."""
    lines = body_text.strip().split("\n")
    rows = ""
    for line in lines:
        if not line.strip():
            rows += "<br>"
        elif line.startswith("FAQ:") or line.startswith("Scenario:"):
            parts = line.split(":", 1)
            rows += f'<tr><td style="padding:6px 12px;font-weight:bold;color:#2563eb;">{parts[0]}</td><td style="padding:6px 12px;">{parts[1].strip()}</td></tr>'
        else:
            rows += f"<p style='margin:4px 0;'>{line}</p>"

    table = f'<table style="border-collapse:collapse;margin:12px 0;">{rows}</table>' if "<tr>" in rows else rows

    return f"""\
<div style="font-family:Arial,sans-serif;max-width:700px;margin:0 auto;">
  <div style="background:#2563eb;color:white;padding:20px;border-radius:8px 8px 0 0;">
    <h2 style="margin:0;">🧪 Agent Quality Test Report</h2>
  </div>
  <div style="padding:20px;border:1px solid #ddd;border-top:none;border-radius:0 0 8px 8px;background:#fff;">
    <div style="font-size:15px;color:#333;line-height:1.8;">{table}</div>
    <p style="margin-top:16px;padding-top:12px;border-top:1px solid #eee;color:#666;font-size:13px;">
      📎 詳細報告請見附件
    </p>
  </div>
  <p style="color:#999;font-size:11px;margin-top:12px;text-align:center;">
    Sent by Agent Quality Testing System
  </p>
</div>"""


# ── Public API ──


async def send_report_email(
    to: list[str],
    subject: str,
    body_text: str,
    attachments: list[tuple[str, str]],
    **_kwargs,
) -> bool:
    """Send email concurrently — one email per recipient, each with file attachments.

    Args:
        to: Recipient emails (each gets their own email, sent concurrently).
        subject: Email subject.
        body_text: Plain text summary (email body).
        attachments: [(filename, markdown_content), ...] as file attachments.
    """
    if not to:
        logger.error("No recipients specified")
        return False

    body_html = _build_summary_html(body_text)
    client = GmailOAuthClient()

    async def _send_one(addr: str) -> bool:
        ok = await client.send_email(
            to=addr,
            subject=subject,
            body=body_html,
            html=True,
            attachments=attachments,
        )
        if not ok:
            logger.error("Failed to send to %s", addr)
        return ok

    results = await asyncio.gather(*[_send_one(addr) for addr in to])
    return all(results)


def _build_html(body_text: str, attachments: list[tuple[str, str]]) -> str:
    """Convert plain text summary + markdown attachments into HTML email."""
    summary_html = body_text.replace("\n", "<br>")

    attachment_sections = []
    for filename, md_content in attachments:
        # Convert markdown to basic HTML (headers, tables, code blocks)
        content_html = _md_to_basic_html(md_content)
        attachment_sections.append(
            f'<div style="margin-top:30px;padding:20px;border:1px solid #ddd;border-radius:8px;background:#fafafa;">'
            f'<h3 style="margin-top:0;color:#333;">📎 {filename}</h3>'
            f'<div style="font-size:14px;line-height:1.6;">{content_html}</div>'
            f"</div>"
        )

    return f"""
    <div style="font-family:Arial,sans-serif;max-width:900px;margin:0 auto;">
        <div style="background:#2563eb;color:white;padding:20px;border-radius:8px 8px 0 0;">
            <h2 style="margin:0;">🧪 Agent Quality Test Report</h2>
        </div>
        <div style="padding:20px;border:1px solid #ddd;border-top:none;border-radius:0 0 8px 8px;background:#fff;">
            <div style="font-size:15px;color:#333;line-height:1.8;">{summary_html}</div>
            {"".join(attachment_sections)}
        </div>
        <p style="color:#666;font-size:12px;margin-top:15px;text-align:center;">
            Sent by Agent Quality Testing System
        </p>
    </div>
    """


def _md_to_basic_html(md: str) -> str:
    """Minimal markdown → HTML (headers, bold, code blocks, horizontal rules)."""
    import re

    lines = md.split("\n")
    html_lines: list[str] = []
    in_code = False
    in_table = False

    for line in lines:
        # Code block toggle
        if line.strip().startswith("```"):
            if in_code:
                html_lines.append("</pre>")
                in_code = False
            else:
                html_lines.append('<pre style="background:#f0f0f0;padding:12px;border-radius:4px;overflow-x:auto;font-size:13px;">')
                in_code = True
            continue

        if in_code:
            html_lines.append(line)
            continue

        stripped = line.strip()

        # Horizontal rule
        if stripped in {"---", "***", "___"}:
            if in_table:
                html_lines.append("</table>")
                in_table = False
            html_lines.append("<hr>")
            continue

        # Headers
        if stripped.startswith("# "):
            html_lines.append(f'<h2 style="color:#1a1a1a;border-bottom:2px solid #2563eb;padding-bottom:8px;">{stripped[2:]}</h2>')
            continue
        if stripped.startswith("## "):
            html_lines.append(f'<h3 style="color:#333;">{stripped[3:]}</h3>')
            continue
        if stripped.startswith("### "):
            html_lines.append(f'<h4 style="color:#555;">{stripped[4:]}</h4>')
            continue

        # Table
        if "|" in stripped and stripped.startswith("|"):
            cells = [c.strip() for c in stripped.split("|")[1:-1]]
            # Skip separator rows
            if all(set(c) <= {"-", ":", " "} for c in cells):
                continue
            if not in_table:
                html_lines.append('<table style="width:100%;border-collapse:collapse;margin:10px 0;font-size:13px;">')
                # First row = header
                row = "".join(f'<th style="border:1px solid #ddd;padding:8px;background:#f5f5f5;text-align:left;">{c}</th>' for c in cells)
                html_lines.append(f"<tr>{row}</tr>")
                in_table = True
            else:
                row = "".join(f'<td style="border:1px solid #ddd;padding:8px;">{c}</td>' for c in cells)
                html_lines.append(f"<tr>{row}</tr>")
            continue

        # Close table if we leave table context
        if in_table and "|" not in stripped:
            html_lines.append("</table>")
            in_table = False

        # Bold
        line = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)

        # Blockquote
        if stripped.startswith("> "):
            html_lines.append(f'<blockquote style="border-left:3px solid #2563eb;padding-left:12px;color:#555;">{stripped[2:]}</blockquote>')
            continue

        # Normal line
        if stripped:
            html_lines.append(f"<p>{line}</p>")
        else:
            html_lines.append("<br>")

    if in_table:
        html_lines.append("</table>")
    if in_code:
        html_lines.append("</pre>")

    return "\n".join(html_lines)
