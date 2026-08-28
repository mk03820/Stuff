"""Read job alerts out of your own mailbox over IMAP.

LinkedIn publishes no job-search API and its terms prohibit scraping, so the
only durable way to cover it is the channel it already offers: email alerts.
You point LinkedIn job alerts and recruiter newsletters at a folder, and this
reads that folder - your own mail, with your own credentials, at rest on your
own machine.

Credentials come from environment variables, never from the config file:

    export JOB_AGENT_IMAP_HOST=imap.gmail.com
    export JOB_AGENT_IMAP_USER=you@example.com
    export JOB_AGENT_IMAP_PASSWORD=<app password, not your account password>

Parsing alert email is inherently best-effort - the layouts change without
notice. So anything that cannot be parsed is counted and (optionally) written
to state/unparsed/ rather than silently dropped.
"""

from __future__ import annotations

import email
import imaplib
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from email.header import decode_header, make_header
from email.message import Message
from pathlib import Path
from typing import Any

from ..models import Job
from .base import parse_posted, strip_html
from .feeds import extract_location

log = logging.getLogger(__name__)

LINKEDIN_JOB_URL = re.compile(
    r"https://[a-z.]*linkedin\.com/comm/jobs/view/(\d+)[^\"'\s>]*", re.I
)
ANCHOR = re.compile(
    r"<a\b[^>]*href=[\"'](?P<href>[^\"']+)[\"'][^>]*>(?P<text>.*?)</a>",
    re.I | re.S,
)
TITLE_HINT = re.compile(
    r"\b(chief (information|technology|digital|data)[^,\n]{0,30}officer|"
    r"head of (technology|information technology)|"
    r"(svp|evp|senior vice president|executive vice president)[^,\n]{0,30}"
    r"(technology|information))\b",
    re.I,
)
# Case-sensitive on purpose: "CIO" is a title, "/searches/cio" is a URL path.
TITLE_ABBREV = re.compile(r"\b(CIO|CTO|CDIO|CITO)\b")
URL_RE = re.compile(r"https?://\S+")
SEPARATORS = re.compile(r"\s*[·|•]\s*")


class InboxError(RuntimeError):
    pass


def _decode(value: str | None) -> str:
    if not value:
        return ""
    try:
        return str(make_header(decode_header(value)))
    except Exception:
        return value


def _body_parts(message: Message) -> tuple[str, str]:
    """Return (html, plain) bodies, decoded as best we can."""
    html_body, text_body = "", ""
    for part in message.walk():
        if part.get_content_maintype() != "text":
            continue
        try:
            payload = part.get_payload(decode=True)
            charset = part.get_content_charset() or "utf-8"
            decoded = payload.decode(charset, errors="replace") if payload else ""
        except Exception:
            continue
        if part.get_content_subtype() == "html" and not html_body:
            html_body = decoded
        elif part.get_content_subtype() == "plain" and not text_body:
            text_body = decoded
    return html_body, text_body


class LinkedInAlertParser:
    """Pull the job cards out of a LinkedIn job-alert email."""

    name = "linkedin"

    @staticmethod
    def matches(sender: str, subject: str) -> bool:
        return "linkedin.com" in sender.lower()

    def parse(self, html_body: str, text_body: str, received: str) -> list[Job]:
        jobs: list[Job] = []
        seen: set[str] = set()
        for match in ANCHOR.finditer(html_body):
            href = match.group("href")
            if not LINKEDIN_JOB_URL.match(href):
                continue
            job_id = LINKEDIN_JOB_URL.match(href).group(1)
            if job_id in seen:
                continue
            title = strip_html(match.group("text"), 200)
            if not title or len(title) > 160:
                continue
            # The company and location sit in the markup right after the title.
            tail = strip_html(html_body[match.end():match.end() + 600], 600)
            company, location = self._company_and_location(tail)
            seen.add(job_id)
            jobs.append(Job(
                title=title,
                company=company or "Employer not stated in the alert",
                location_raw=location,
                url=f"https://www.linkedin.com/jobs/view/{job_id}/",
                source="email:linkedin",
                posted_at=received,
                description=tail[:500],
                via="LinkedIn job alert",
                channel="email",
            ))
        return jobs

    @staticmethod
    def _company_and_location(tail: str) -> tuple[str, str]:
        head = tail.strip()
        parts = [p.strip() for p in SEPARATORS.split(head) if p.strip()]
        company = parts[0][:80] if parts else ""
        location = ""
        for part in parts[1:4]:
            found = extract_location(part)
            if found:
                location = found
                break
        if not location:
            location = extract_location(head)
        if company and extract_location(company) == company:
            company = ""
        return company, location


class GenericRecruiterParser:
    """Anything else: a recruiter writing to you, a firm's mailing list.

    Deliberately conservative - it only lifts lines that read like an executive
    technology title, and flags them for review rather than pretending to know
    the employer.
    """

    name = "generic"

    @staticmethod
    def matches(sender: str, subject: str) -> bool:
        return True

    def parse(self, html_body: str, text_body: str, received: str, sender: str = "") -> list[Job]:
        text = text_body or strip_html(html_body, 20000)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        urls = re.findall(r"https?://[^\s>\"')]+", text)
        jobs: list[Job] = []
        for index, line in enumerate(lines):
            # Strip URLs before matching so a link path cannot look like a title.
            bare = URL_RE.sub(" ", line).strip()
            if len(bare) > 140 or not bare:
                continue
            if not (TITLE_HINT.search(bare) or TITLE_ABBREV.search(bare)):
                continue
            context = " ".join(lines[index:index + 4])
            jobs.append(Job(
                title=bare[:140],
                company="Employer not stated in the email",
                location_raw=extract_location(context),
                url=urls[0] if urls else "",
                source=f"email:{sender.split('@')[-1].strip('>') or 'recruiter'}",
                posted_at=received,
                description=context[:500],
                via=sender or "recruiter email",
                channel="email",
            ))
            if len(jobs) >= 20:       # a digest, not a database
                break
        return jobs


class InboxSource:
    """Fetches and parses alert mail. Never stores or logs the password."""

    def __init__(self, config: dict[str, Any], state_dir: Path | None = None):
        self.config = config
        self.state_dir = Path(state_dir) if state_dir else None
        self.unparsed = 0
        self.messages = 0

    # ------------------------------------------------------------ credentials

    def credentials(self) -> tuple[str, str, str]:
        host = os.environ.get(self.config.get("host_env", "JOB_AGENT_IMAP_HOST"), "")
        user = os.environ.get(self.config.get("user_env", "JOB_AGENT_IMAP_USER"), "")
        password = os.environ.get(
            self.config.get("password_env", "JOB_AGENT_IMAP_PASSWORD"), ""
        )
        missing = [
            name for name, value in (
                (self.config.get("host_env", "JOB_AGENT_IMAP_HOST"), host),
                (self.config.get("user_env", "JOB_AGENT_IMAP_USER"), user),
                (self.config.get("password_env", "JOB_AGENT_IMAP_PASSWORD"), password),
            ) if not value
        ]
        if missing:
            raise InboxError(f"missing environment variable(s): {', '.join(missing)}")
        return host, user, password

    # ----------------------------------------------------------------- fetch

    def fetch(self) -> list[Job]:
        host, user, password = self.credentials()
        folder = self.config.get("folder", "INBOX")
        lookback = int(self.config.get("lookback_days", 14))
        since = (datetime.now(timezone.utc) - timedelta(days=lookback)).strftime("%d-%b-%Y")

        jobs: list[Job] = []
        try:
            connection = imaplib.IMAP4_SSL(host)
        except Exception as exc:
            raise InboxError(f"could not connect to {host}: {exc}") from exc
        try:
            connection.login(user, password)
            status, _ = connection.select(f'"{folder}"', readonly=True)
            if status != "OK":
                raise InboxError(f"folder {folder!r} not found on the server")
            status, data = connection.search(None, f'(SINCE {since})')
            if status != "OK":
                raise InboxError("IMAP search failed")
            ids = data[0].split()
            for message_id in ids:
                status, payload = connection.fetch(message_id, "(RFC822)")
                if status != "OK" or not payload or not isinstance(payload[0], tuple):
                    continue
                jobs.extend(self._parse_message(email.message_from_bytes(payload[0][1])))
        finally:
            try:
                connection.logout()
            except Exception:
                pass
        return jobs

    def _parse_message(self, message: Message) -> list[Job]:
        self.messages += 1
        sender = _decode(message.get("From", ""))
        subject = _decode(message.get("Subject", ""))
        allowed = [s.lower() for s in self.config.get("senders", [])]
        if allowed and not any(s in sender.lower() for s in allowed):
            return []
        received = parse_posted(message.get("Date")) or None
        html_body, text_body = _body_parts(message)

        if LinkedInAlertParser.matches(sender, subject):
            jobs = LinkedInAlertParser().parse(html_body, text_body, received)
        else:
            jobs = GenericRecruiterParser().parse(html_body, text_body, received, sender)

        if not jobs:
            self.unparsed += 1
            self._save_unparsed(subject, sender, text_body or strip_html(html_body, 20000))
        return jobs

    def _save_unparsed(self, subject: str, sender: str, body: str) -> None:
        if not (self.config.get("save_unparsed") and self.state_dir):
            return
        directory = self.state_dir / "unparsed"
        directory.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        safe = re.sub(r"[^a-z0-9]+", "-", subject.lower())[:60] or "message"
        path = directory / f"{stamp}-{safe}.txt"
        path.write_text(f"From: {sender}\nSubject: {subject}\n\n{body}", encoding="utf-8")
