"""Delivery of in-app problem reports as GitHub issues (``bug_reports``).

Runs the worker's sync lane against the test database and a mock GitHub API
(``httpx.MockTransport``): the issue text and what stays out of it, labels,
retries of transient errors, permanent errors, the token never in a stored
error, the refusal of a repository that is not private, the "no target"
case and the sweep of stale pending reports.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import List

import httpx
import pytest
from sqlalchemy import update

import bug_reports as reports
from models import BugReport, User
from tests.integration.test_bug_reports import _context

pytestmark = [pytest.mark.integration]

def _stored_report(db, **extra) -> BugReport:
    user_id = None
    if extra.pop("signed_in", True):
        user = User(
            id=str(uuid.uuid4()),
            username=f"brd-{uuid.uuid4().hex[:8]}",
            email=f"brd-{uuid.uuid4().hex[:8]}@example.com",
            name="Visible Name",
            is_active=True,
        )
        db.add(user)
        db.flush()
        user_id = user.id
    ctx = reports.clean_context(_context())
    ctx["server"] = {"received_at": "2026-11-26T10:00:01+00:00", "core_version": "2.89"}
    row = BugReport(
        reporter_id=user_id,
        title="Save ```button``` @someone does nothing\nsecond line",
        description="Steps: click save.\n```\nstill text\n```\n@octocat please look",
        expected="Saved.",
        context=ctx,
        screenshot_key="bug_reports/2026/11/x.png",
        status="pending",
        **extra,
    )
    db.add(row)
    db.commit()
    return row


class FakeGitHub:
    """Records issue posts and answers them from a script of responses; the
    repository lookup (``GET /repos/{repo}``) answers from ``repo`` (default:
    a private repository) and is recorded in ``lookups``. The issue list
    (``GET /repos/{repo}/issues``) answers with the issues created so far,
    newest first, and is recorded in ``searches``. A scripted ``"lost"``
    response creates the issue and then fails the request on the client's
    side, as when the answer never arrives."""

    def __init__(self, *responses, repo=None):
        self.responses = list(responses)
        self.repo_responses = list(repo or [])
        self.requests: List[httpx.Request] = []
        self.lookups: List[httpx.Request] = []
        self.searches: List[httpx.Request] = []
        self.issues: List[dict] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/issues"):
            self.searches.append(request)
            return httpx.Response(200, json=list(reversed(self.issues)))
        if request.method == "GET":
            self.lookups.append(request)
            status, payload = self.repo_responses.pop(0) if self.repo_responses else (200, {"private": True})
            return httpx.Response(status, json=payload)
        self.requests.append(request)
        status, payload = self.responses.pop(0) if self.responses else (201, None)
        if status in (201, "lost") and payload is None:
            n = len(self.issues) + 1
            payload = {"number": n, "html_url": f"https://github.example/o/r/issues/{n}"}
            self.issues.append({**payload, "body": json.loads(request.content)["body"]})
        if status == "lost":
            raise httpx.ReadTimeout("no answer", request=request)
        return httpx.Response(status, json=payload)

    def create_issue(self, target, title, body, **kwargs):
        client = httpx.Client(transport=httpx.MockTransport(self.handler))
        return reports.create_github_issue(target, title, body, client=client, **kwargs)


@pytest.fixture(autouse=True)
def _fresh_private_check(monkeypatch):
    monkeypatch.setattr(reports, "_private_until", {})


@pytest.fixture
def target(monkeypatch):
    monkeypatch.setenv("BUG_REPORT_GITHUB_REPO", "example-owner/example-repo")
    monkeypatch.setenv("BUG_REPORT_GITHUB_TOKEN", "secret-token-value")
    monkeypatch.delenv("BUG_REPORT_GITHUB_LABELS", raising=False)
    monkeypatch.setenv("BUG_REPORT_GITHUB_API_URL", "https://github.example/api/")


def test_delivery_creates_the_issue_and_records_it(test_db, target):
    row = _stored_report(test_db)
    github = FakeGitHub()
    outcome = reports.deliver_report(
        test_db, row.id, final=False, frontend_url="https://app.example", create_issue=github.create_issue
    )
    assert outcome.state == "delivered" and not outcome.retry
    test_db.refresh(row)
    assert row.status == "delivered"
    assert row.issue_number == 1 and row.issue_url == "https://github.example/o/r/issues/1"
    assert row.delivery_attempts == 1 and row.delivery_error is None and row.delivered_at

    (lookup,) = github.lookups
    assert lookup.url == "https://github.example/api/repos/example-owner/example-repo"
    assert lookup.headers["authorization"] == "Bearer secret-token-value"
    (request,) = github.requests
    assert request.url == "https://github.example/api/repos/example-owner/example-repo/issues"
    assert request.headers["authorization"] == "Bearer secret-token-value"
    payload = json.loads(request.content)
    assert payload["labels"] == ["bug", "user-report"]
    assert payload["title"] == "Save ```button``` @someone does nothing second line"
    body = payload["body"]
    # The reporter's text is fenced so no backtick run inside can close it.
    assert "````text\nSteps: click save.\n```\nstill text\n```\n@octocat please look\n````" in body
    user = test_db.get(User, row.reporter_id)
    # The target is private, so the reporter is named next to the id, but
    # never with the e-mail address.
    assert f"Reporter: Visible Name (@{user.username}), user {row.reporter_id}" in body
    assert user.email not in body and "@example.com" not in body
    assert "Page: /projects/0b7e5a51-1d41-4b8e-9d6c-4b0d0a6c1f11/tasks" in body
    assert "Viewport: 1280x800 @2x" in body
    assert "GET /api/projects/1 -> 500 request-id r-1" in body
    assert "TypeError: x is undefined" in body
    assert f"https://app.example/api/bug-reports/{row.id}/screenshot" in body
    assert f"https://app.example/admin/bug-reports?report={row.id}" in body
    assert "secret-token-value" not in body

    again = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert again.state == "skipped" and len(github.requests) == 1


def _claim(db, row, at):
    db.execute(update(BugReport).where(BugReport.id == row.id).values(delivery_claimed_at=at))
    db.commit()


def test_a_report_claimed_by_a_running_attempt_is_skipped(test_db, target):
    row = _stored_report(test_db)
    _claim(test_db, row, datetime.now(timezone.utc) - timedelta(minutes=1))
    github = FakeGitHub()
    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert outcome.state == "skipped" and not outcome.retry
    assert github.requests == [] and github.lookups == []
    test_db.refresh(row)
    assert row.status == "pending" and row.delivery_attempts == 0


def test_an_expired_claim_no_longer_blocks_delivery(test_db, target):
    row = _stored_report(test_db)
    _claim(test_db, row, datetime.now(timezone.utc) - reports.CLAIM_TIMEOUT - timedelta(minutes=1))
    github = FakeGitHub()
    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert outcome.state == "delivered" and len(github.requests) == 1
    test_db.refresh(row)
    assert row.status == "delivered" and row.delivery_claimed_at is None


def test_the_github_calls_run_with_no_transaction_open_and_the_claim_held(test_db, target):
    """The worker connection ends a session idle in a transaction for over
    60 s, so the GitHub calls, which may take longer, must run between
    transactions; the claim, already committed, keeps a second send out."""
    row = _stored_report(test_db)
    github = FakeGitHub()
    seen = {}

    def create_issue(target, title, body, **kwargs):
        seen["in_transaction"] = test_db.in_transaction()
        seen["second_send"] = reports.deliver_report(
            test_db, row.id, final=False, create_issue=github.create_issue
        ).state
        seen["in_transaction_after"] = test_db.in_transaction()
        return github.create_issue(target, title, body, **kwargs)

    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=create_issue)
    assert outcome.state == "delivered"
    assert seen["in_transaction"] is False and seen["in_transaction_after"] is False
    assert seen["second_send"] == "skipped"
    assert len(github.requests) == 1
    test_db.refresh(row)
    assert row.delivery_claimed_at is None and row.delivery_attempts == 1


def test_a_retry_after_a_lost_answer_finds_the_issue_instead_of_creating_another(test_db, target):
    row = _stored_report(test_db)
    github = FakeGitHub(("lost", None))
    first = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert first.retry and first.state == "pending"
    assert len(github.issues) == 1 and github.searches == []

    second = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert second.state == "delivered"
    assert len(github.requests) == 1 and len(github.issues) == 1
    (search,) = github.searches
    assert search.url.params["state"] == "all" and search.url.params["since"]
    test_db.refresh(row)
    assert row.issue_number == 1 and row.issue_url == "https://github.example/o/r/issues/1"
    assert row.delivery_attempts == 2 and row.delivery_error is None


def test_a_retry_without_an_earlier_issue_creates_one(test_db, target):
    row = _stored_report(test_db)
    other = _stored_report(test_db)
    github = FakeGitHub()
    reports.deliver_report(test_db, other.id, final=False, create_issue=github.create_issue)
    github.responses.append((502, {"message": "Bad gateway"}))
    assert reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue).retry
    again = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert again.state == "delivered" and len(github.searches) == 1
    test_db.refresh(row)
    assert row.issue_number == 2


def test_anonymous_contact_address_stays_out_of_the_issue(test_db, target):
    row = _stored_report(test_db, signed_in=False, contact_email="someone@example.com")
    github = FakeGitHub()
    reports.deliver_report(test_db, row.id, final=False, frontend_url="https://app.example", create_issue=github.create_issue)
    body = json.loads(github.requests[0].content)["body"]
    assert "someone@example.com" not in body
    assert "Reporter: not signed in, left a contact address (see BenGER)" in body


def test_transient_errors_retry_then_fail_on_the_last_attempt(test_db, target):
    row = _stored_report(test_db)
    github = FakeGitHub((502, {"message": "Bad gateway"}), (403, {"message": "API rate limit exceeded"}), (503, {}))
    first = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert first.retry and first.state == "pending"
    test_db.refresh(row)
    assert row.status == "pending" and row.delivery_attempts == 1
    assert row.delivery_error == "GitHub answered 502: Bad gateway"

    second = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert second.retry  # a rate-limit 403 is worth waiting for

    last = reports.deliver_report(test_db, row.id, final=True, create_issue=github.create_issue)
    assert not last.retry and last.state == "failed"
    test_db.refresh(row)
    assert row.status == "failed" and row.delivery_attempts == 3


def test_permanent_errors_fail_at_once_without_leaking_the_token(test_db, target):
    row = _stored_report(test_db)
    github = FakeGitHub((401, {"message": "Bad credentials"}))
    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert not outcome.retry and outcome.state == "failed"
    test_db.refresh(row)
    assert row.delivery_error == "GitHub answered 401: Bad credentials"
    assert "secret-token-value" not in row.delivery_error


def test_render_without_identity_keeps_the_id_only_line(test_db):
    row = _stored_report(test_db)
    _, body = reports.render_issue(row, frontend_url="https://app.example")
    assert f"Reporter: user {row.reporter_id}\n" in body
    assert "Visible Name" not in body


def test_the_issue_names_the_exam_support_entry_point(test_db):
    row = _stored_report(test_db)
    row.context = reports.clean_context({**_context(), "source": "exam-support"})
    _, body = reports.render_issue(row, frontend_url="https://app.example")
    assert "Opened from: exam-support" in body


def test_reporter_identity_label():
    ident = reports.ReporterIdentity
    assert ident("Ann Lee", "ann").label() == "Ann Lee (@ann)"
    assert ident("ann", "ann").label() == "@ann"
    assert ident(None, "ann").label() == "@ann"
    assert ident("Ann\nLee", None).label() == "Ann Lee"
    assert reports.reporter_identity(None, None) is None


@pytest.mark.parametrize("repo_answer", [{"private": False}, {"full_name": "o/r"}, {"private": "true"}])
def test_a_repository_that_is_not_private_is_refused(test_db, target, repo_answer):
    row = _stored_report(test_db)
    github = FakeGitHub(repo=[(200, repo_answer)])
    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert outcome.state == "failed" and not outcome.retry
    assert github.requests == []
    test_db.refresh(row)
    assert row.status == "failed" and row.issue_url is None
    assert row.delivery_error == "Delivery refused: the target repository is not private"

    # Once the repository is private, delivering the report again works.
    row.status = "pending"
    test_db.commit()
    again = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert again.state == "delivered" and len(github.lookups) == 2 and len(github.requests) == 1


def test_a_confirmed_private_repository_is_not_looked_up_again(test_db, target, monkeypatch):
    github = FakeGitHub()
    for _ in range(2):
        row = _stored_report(test_db)
        assert reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue).state == "delivered"
    assert len(github.lookups) == 1 and len(github.requests) == 2

    clock = reports.time.monotonic() + reports.PRIVATE_CHECK_TTL_SECONDS + 1
    monkeypatch.setattr(reports.time, "monotonic", lambda: clock)
    row = _stored_report(test_db)
    reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert len(github.lookups) == 2


@pytest.mark.parametrize(
    "repo_answer, retry, error",
    [
        ((502, {"message": "Bad gateway"}), True, "GitHub answered 502: Bad gateway"),
        ((403, {"message": "API rate limit exceeded"}), True, "GitHub answered 403: API rate limit exceeded"),
        ((404, {"message": "Not Found"}), False, "GitHub answered 404: Not Found"),
        ((401, {"message": "Bad credentials"}), False, "GitHub answered 401: Bad credentials"),
    ],
)
def test_a_failing_repository_lookup_is_a_delivery_error(test_db, target, repo_answer, retry, error):
    row = _stored_report(test_db)
    github = FakeGitHub(repo=[repo_answer])
    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert outcome.retry is retry
    assert outcome.state == ("pending" if retry else "failed")
    assert github.requests == []
    test_db.refresh(row)
    assert row.delivery_error == error


def test_refused_labels_still_create_the_issue(test_db, target):
    row = _stored_report(test_db)
    github = FakeGitHub((422, {"message": "Validation Failed", "errors": [{"field": "labels"}]}))
    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=github.create_issue)
    assert outcome.state == "delivered"
    assert "labels" in json.loads(github.requests[0].content)
    assert "labels" not in json.loads(github.requests[1].content)


def test_network_errors_are_transient(test_db, target):
    row = _stored_report(test_db)

    def unreachable(request):
        raise httpx.ConnectError("refused")

    def create_issue(target, title, body, **kwargs):
        client = httpx.Client(transport=httpx.MockTransport(unreachable))
        return reports.create_github_issue(target, title, body, client=client, **kwargs)

    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=create_issue)
    assert outcome.retry
    test_db.refresh(row)
    assert row.delivery_error == "GitHub unreachable (ConnectError)"


def test_without_a_target_the_report_is_only_stored(test_db, monkeypatch):
    monkeypatch.delenv("BUG_REPORT_GITHUB_REPO", raising=False)
    monkeypatch.setenv("BUG_REPORT_GITHUB_TOKEN", "t")
    row = _stored_report(test_db)

    def never(*args, **kwargs):
        raise AssertionError("no delivery without a target")

    outcome = reports.deliver_report(test_db, row.id, final=False, create_issue=never)
    assert outcome.state == "stored"
    test_db.refresh(row)
    assert row.status == "stored" and row.delivery_attempts == 0


def test_delivery_target_from_env(monkeypatch):
    monkeypatch.setenv("BUG_REPORT_GITHUB_REPO", "owner/repo")
    monkeypatch.setenv("BUG_REPORT_GITHUB_TOKEN", "t")
    monkeypatch.setenv("BUG_REPORT_GITHUB_LABELS", " user-report, ,triage,user-report")
    monkeypatch.delenv("BUG_REPORT_GITHUB_API_URL", raising=False)
    target = reports.delivery_target()
    assert target.labels == ("user-report", "triage")
    assert target.api_url == "https://api.github.com"
    monkeypatch.setenv("BUG_REPORT_GITHUB_TOKEN", "very-secret")
    assert "very-secret" not in repr(reports.delivery_target())
    monkeypatch.setenv("BUG_REPORT_GITHUB_REPO", "not a repo")
    assert reports.delivery_target() is None
    monkeypatch.setenv("BUG_REPORT_GITHUB_REPO", "owner/repo")
    monkeypatch.setenv("BUG_REPORT_GITHUB_TOKEN", " ")
    assert reports.delivery_target() is None


def test_sweep_requeues_only_stale_pending_reports(test_db):
    stale = _stored_report(test_db)
    fresh = _stored_report(test_db)
    done = _stored_report(test_db)
    done.status = "delivered"
    test_db.commit()
    long_ago = datetime.now(timezone.utc) - timedelta(hours=2)
    test_db.execute(
        update(BugReport).where(BugReport.id.in_([stale.id, done.id])).values(updated_at=long_ago)
    )
    test_db.commit()
    sent: List[str] = []
    queued_ids = reports.requeue_stale(test_db, sent.append)
    assert stale.id in queued_ids and fresh.id not in queued_ids and done.id not in queued_ids
    assert sent == queued_ids


def test_clean_context_helpers():
    assert reports.clean_path("https://h/x/activate/abc?x=1") == "/x/activate/[redacted]"
    assert reports.clean_path("/projects/0b7e5a51-1d41-4b8e-9d6c-4b0d0a6c1f11") == (
        "/projects/0b7e5a51-1d41-4b8e-9d6c-4b0d0a6c1f11"
    )
    assert reports.clean_path("/shares/" + "q" * 30) == "/shares/[redacted]"
    assert reports.clean_context("nope") == {}
    assert reports.clean_context({"viewport": {"width": "1"}, "device_pixel_ratio": float("nan")}) == {}
    assert reports.sniff_screenshot_type(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert reports.sniff_screenshot_type(b"RIFF\x00\x00\x00\x00WEBPVP8 ") == "image/webp"
    assert reports.sniff_screenshot_type(b"GIF89a") is None
    assert [reports.retry_countdown(n) for n in range(8)] == [60, 120, 240, 480, 960, 1920, 3600, 3600]
