#!/usr/bin/env python3
"""
local_mail_mcp — a tiny local MCP server that sends email via the local
`sendmail` interface (Postfix on macOS).

Design notes
------------
* The only tool, `local_mail_send_email`, builds a standard RFC-5322 message
  and pipes it to `/usr/sbin/sendmail -t`.
* Delivery/relay/auth is handled entirely by your local MTA (Postfix) and the
  relay you configure for it. **No SMTP username or token lives in this file.**
  Rotating the relay credential is an MTA-only change; this server never needs
  to know it.
* Because it shells out to sendmail, it works with whatever your MTA is already
  configured to do.

Scope / status: see README.md. Tested with Postfix relaying through ProtonMail
on macOS. Provided as-is, unsupported.

Dependencies: the `mcp` package (`pip install mcp`). Everything else is stdlib.

Environment overrides (all optional):
    LOCAL_MAIL_SENDMAIL   path to the sendmail binary (default /usr/sbin/sendmail)
    LOCAL_MAIL_FROM       default From address (no built-in default; required
                          unless from_addr is passed per-call)
    LOCAL_MAIL_DEFAULT_TO default recipient if a call omits `to`
"""

from __future__ import annotations

import os
import re
import subprocess
from email.message import EmailMessage
from email.utils import formatdate, make_msgid, parseaddr
from pathlib import Path
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator, ConfigDict
from mcp.server.fastmcp import FastMCP

# --------------------------------------------------------------------------- #
# Configuration (no secrets here by design)
# --------------------------------------------------------------------------- #
SENDMAIL_PATH = os.environ.get("LOCAL_MAIL_SENDMAIL", "/usr/sbin/sendmail")
DEFAULT_FROM = os.environ.get("LOCAL_MAIL_FROM", "")   # no personal default
DEFAULT_TO = os.environ.get("LOCAL_MAIL_DEFAULT_TO", "")

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

mcp = FastMCP("local_mail_mcp")


# --------------------------------------------------------------------------- #
# Input model
# --------------------------------------------------------------------------- #
class SendEmailInput(BaseModel):
    """Validated input for sending a single email via local sendmail."""

    model_config = ConfigDict(
        str_strip_whitespace=True,
        validate_assignment=True,
        extra="forbid",
    )

    to: List[str] = Field(
        default_factory=list,
        description="Recipient email addresses. If empty, LOCAL_MAIL_DEFAULT_TO is used "
        "(e.g. ['you@example.com']).",
        max_items=50,
    )
    subject: str = Field(
        ...,
        description="Email subject line.",
        min_length=1,
        max_length=998,
    )
    body_text: str = Field(
        ...,
        description="Plain-text body. Always sent; also used as the fallback part when "
        "body_html is provided.",
        min_length=1,
    )
    body_html: Optional[str] = Field(
        default=None,
        description="Optional HTML body. When present the message is multipart/alternative "
        "(text + HTML).",
    )
    from_addr: Optional[str] = Field(
        default=None,
        description="Sender address. Falls back to the LOCAL_MAIL_FROM env var. Must be an "
        "address your relay is allowed to send as.",
    )
    cc: List[str] = Field(default_factory=list, description="CC addresses.", max_items=50)
    attachments: List[str] = Field(
        default_factory=list,
        description="Absolute paths of files to attach. Each must exist and be readable.",
        max_items=10,
    )
    dry_run: bool = Field(
        default=False,
        description="If true, build and return the raw message WITHOUT invoking sendmail. "
        "Use to preview exactly what would be sent.",
    )

    @field_validator("to", "cc")
    @classmethod
    def _validate_addrs(cls, v: List[str]) -> List[str]:
        for addr in v:
            _, email = parseaddr(addr)
            if not _EMAIL_RE.match(email):
                raise ValueError(f"Invalid email address: {addr!r}")
        return v


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #
def _build_message(params: SendEmailInput) -> tuple[EmailMessage, str]:
    """Assemble an EmailMessage from validated input. Pure/testable."""
    recipients = params.to or ([DEFAULT_TO] if DEFAULT_TO else [])
    if not recipients:
        raise ValueError(
            "No recipient given and LOCAL_MAIL_DEFAULT_TO is unset. "
            "Pass `to`, or set the env var."
        )

    from_addr = params.from_addr or DEFAULT_FROM
    if not from_addr:
        raise ValueError(
            "No sender address. Pass `from_addr`, or set the LOCAL_MAIL_FROM env var "
            "to an address your relay is allowed to send as."
        )
    _, from_email = parseaddr(from_addr)
    if not _EMAIL_RE.match(from_email):
        raise ValueError(f"Invalid sender address: {from_addr!r}")
    msgid_domain = from_email.rsplit("@", 1)[-1]

    msg = EmailMessage()
    msg["From"] = from_addr
    msg["To"] = ", ".join(recipients)
    if params.cc:
        msg["Cc"] = ", ".join(params.cc)
    msg["Subject"] = params.subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain=msgid_domain)

    msg.set_content(params.body_text)
    if params.body_html:
        msg.add_alternative(params.body_html, subtype="html")

    for path_str in params.attachments:
        path = Path(path_str).expanduser()
        if not path.is_file():
            raise ValueError(f"Attachment not found or not a file: {path_str}")
        data = path.read_bytes()
        # Best-effort content typing; default to octet-stream.
        subtype = "html" if path.suffix.lower() in {".html", ".htm"} else "octet-stream"
        maintype = "text" if subtype == "html" else "application"
        if maintype == "text":
            msg.add_attachment(
                data.decode("utf-8", errors="replace"),
                subtype=subtype,
                filename=path.name,
            )
        else:
            msg.add_attachment(
                data, maintype=maintype, subtype=subtype, filename=path.name
            )
    return msg, from_email


def _send_via_sendmail(msg: EmailMessage, envelope_from: str) -> None:
    """Pipe the message to `sendmail -t` (envelope recipients read from headers).

    `-f` pins the envelope sender (MAIL FROM) to the message's From: address;
    without it, sendmail defaults to the invoking OS user, and relays that
    reject unauthorized envelope senders will bounce the message regardless
    of the From: header.
    """
    if not Path(SENDMAIL_PATH).exists():
        raise FileNotFoundError(
            f"sendmail not found at {SENDMAIL_PATH!r}. On macOS this is normally "
            "/usr/sbin/sendmail once Postfix is enabled (`sudo postfix start`), or "
            "set LOCAL_MAIL_SENDMAIL to the correct path."
        )
    proc = subprocess.run(
        [SENDMAIL_PATH, "-t", "-oi", "-f", envelope_from],
        input=bytes(msg),
        capture_output=True,
        timeout=30,
    )
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"sendmail exited {proc.returncode}: {err or '(no stderr)'}. "
            "Check `mailq` and your mail log for relay/auth errors."
        )


# --------------------------------------------------------------------------- #
# Tool
# --------------------------------------------------------------------------- #
@mcp.tool(
    name="local_mail_send_email",
    annotations={
        "title": "Send Email via local sendmail/Postfix",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": True,
    },
)
async def local_mail_send_email(params: SendEmailInput) -> str:
    """Send an email through the local `sendmail` interface (Postfix on macOS).

    Postfix relays the message onward using its own configured credentials — this
    tool holds no secrets. Supports plain-text and HTML bodies plus file
    attachments.

    Args:
        params (SendEmailInput): Validated parameters:
            - to (List[str]): recipients; falls back to LOCAL_MAIL_DEFAULT_TO
            - subject (str): subject line
            - body_text (str): plain-text body (required)
            - body_html (Optional[str]): HTML body -> multipart/alternative
            - from_addr (Optional[str]): sender; falls back to LOCAL_MAIL_FROM
            - cc (List[str]): CC recipients
            - attachments (List[str]): absolute file paths to attach
            - dry_run (bool): build & return the message without sending

    Returns:
        str: On send -> "OK: sent to <recipients> (subject: <subject>)".
             On dry_run -> the raw RFC-5322 message as text.
             On failure -> "Error: <actionable message>".
    """
    try:
        msg, from_email = _build_message(params)
        recipients = params.to or ([DEFAULT_TO] if DEFAULT_TO else [])
        if params.dry_run:
            return "DRY RUN — message not sent:\n\n" + msg.as_string()
        _send_via_sendmail(msg, from_email)
        return f"OK: sent to {', '.join(recipients)} (subject: {params.subject!r})"
    except (ValueError, FileNotFoundError, RuntimeError, subprocess.TimeoutExpired) as e:
        return f"Error: {e}"
    except Exception as e:  # noqa: BLE001 — last-resort guard for a local tool
        return f"Error: unexpected {type(e).__name__}: {e}"


if __name__ == "__main__":
    mcp.run()
