"""Email-channel parsing. Builds real MIME messages; never opens a socket."""

from email.message import EmailMessage

from job_agent.sources.inbox import (
    GenericRecruiterParser,
    InboxError,
    InboxSource,
    LinkedInAlertParser,
)

LINKEDIN_HTML = """
<html><body>
<table><tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/3912345678/?trackingId=abc">
    Chief Information Officer</a>
  <p>Liberty Mutual Insurance &middot; Boston, MA (Hybrid)</p>
</td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/3912345679/?trackingId=def">
    Chief Technology Officer</a>
  <p>The Hartford &middot; Hartford, CT (On-site)</p>
</td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/3912345678/?trackingId=zzz">
    Chief Information Officer</a>
  <p>Liberty Mutual Insurance &middot; Boston, MA</p>
</td></tr>
<tr><td><a href="https://www.linkedin.com/feed/">See all jobs</a></td></tr>
</table></body></html>
"""

RECRUITER_TEXT = """Matt,

I am running a retained search for a Fortune 500 carrier.

Chief Information Officer
Portsmouth, NH - hybrid, three days on site.

Details: https://firm.example/searches/cio

Best,
A Recruiter
"""


def build_message(sender, subject, html=None, text=None):
    message = EmailMessage()
    message["From"] = sender
    message["Subject"] = subject
    message["Date"] = "Mon, 17 Aug 2026 09:00:00 -0400"
    message.set_content(text or "plain")
    if html:
        message.add_alternative(html, subtype="html")
    return message


def test_linkedin_alert_yields_one_job_per_posting():
    jobs = LinkedInAlertParser().parse(LINKEDIN_HTML, "", "2026-08-17T09:00:00+00:00")
    assert len(jobs) == 2                      # the duplicate card is collapsed
    first = jobs[0]
    assert first.title == "Chief Information Officer"
    assert first.company == "Liberty Mutual Insurance"
    assert first.location_raw == "Boston, MA"
    assert first.url == "https://www.linkedin.com/jobs/view/3912345678/"
    assert first.channel == "email"
    assert first.via == "LinkedIn job alert"
    assert jobs[1].location_raw == "Hartford, CT"


def test_linkedin_parser_ignores_non_job_links():
    jobs = LinkedInAlertParser().parse(LINKEDIN_HTML, "", None)
    assert all("jobs/view" in job.url for job in jobs)


def test_generic_recruiter_email_lifts_executive_titles_only():
    jobs = GenericRecruiterParser().parse("", RECRUITER_TEXT, None, "recruiter@firm.example")
    assert len(jobs) == 1
    job = jobs[0]
    assert job.title == "Chief Information Officer"
    assert job.location_raw == "Portsmouth, NH"
    assert job.url.startswith("https://firm.example")
    assert job.channel == "email"


def test_generic_parser_ignores_ordinary_mail():
    jobs = GenericRecruiterParser().parse("", "Lunch on Thursday?\nSee you then.", None)
    assert jobs == []


def test_sender_allowlist_filters_messages(tmp_path):
    source = InboxSource({"senders": ["linkedin.com"], "save_unparsed": False},
                         state_dir=tmp_path)
    ignored = build_message("newsletter@example.com", "Weekly digest", text=RECRUITER_TEXT)
    assert source._parse_message(ignored) == []

    allowed = build_message("jobs-noreply@linkedin.com", "Your job alert",
                            html=LINKEDIN_HTML)
    assert len(source._parse_message(allowed)) == 2


def test_unparseable_mail_is_counted_and_saved(tmp_path):
    source = InboxSource({"senders": [], "save_unparsed": True}, state_dir=tmp_path)
    source._parse_message(build_message("someone@example.com", "Hello", text="Nothing here"))
    assert source.unparsed == 1
    saved = list((tmp_path / "unparsed").glob("*.txt"))
    assert len(saved) == 1
    assert "Nothing here" in saved[0].read_text()


def test_missing_credentials_names_the_variables(monkeypatch):
    for name in ("JOB_AGENT_IMAP_HOST", "JOB_AGENT_IMAP_USER", "JOB_AGENT_IMAP_PASSWORD"):
        monkeypatch.delenv(name, raising=False)
    source = InboxSource({})
    try:
        source.credentials()
    except InboxError as exc:
        assert "JOB_AGENT_IMAP_HOST" in str(exc)
    else:
        raise AssertionError("expected InboxError")


def test_credentials_come_from_the_environment_only(monkeypatch):
    monkeypatch.setenv("JOB_AGENT_IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("JOB_AGENT_IMAP_USER", "me@example.com")
    monkeypatch.setenv("JOB_AGENT_IMAP_PASSWORD", "app-password")
    host, user, password = InboxSource({}).credentials()
    assert (host, user, password) == ("imap.example.com", "me@example.com", "app-password")
