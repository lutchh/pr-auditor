import requests
import pytest

from src.github_commenter import BOT_SIGNATURE, GitHubCommenter, GitHubCommenterError


API_URL = "https://github.test"
USER_URL = f"{API_URL}/user"
COMMENTS_URL = f"{API_URL}/repos/owner/repo/pulls/7/comments"


def comment_url(comment_id):
    return f"{API_URL}/repos/owner/repo/pulls/comments/{comment_id}"


def signed_comment(comment_id, login):
    return {
        "id": comment_id,
        "body": BOT_SIGNATURE,
        "user": {"login": login},
    }


class FakeResponse:
    def __init__(self, status=200, payload=None, text=""):
        self.status_code = status
        self.ok = 200 <= status < 400
        self.text = text
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def request(self, method, url, headers=None, **kwargs):
        key = (method, url)
        self.calls.append(key)
        assert key in self.routes, f"Unexpected request: {key}"
        response = self.routes[key]
        if isinstance(response, Exception):
            raise response
        return response


def make_commenter(session, **kwargs):
    return GitHubCommenter(
        token="test",
        repository="owner/repo",
        pr_number=7,
        api_url=API_URL,
        session=session,
        **kwargs,
    )


def deleted_urls(session):
    return [url for method, url in session.calls if method == "DELETE"]


@pytest.fixture(autouse=True)
def clear_identity_override(monkeypatch):
    monkeypatch.delenv("PR_AUDITOR_BOT_LOGIN", raising=False)


def test_actions_pat_identity_deletes_only_pat_comments(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    session = FakeSession({
        ("GET", USER_URL): FakeResponse(payload={"login": "pat-owner"}),
        ("GET", COMMENTS_URL): FakeResponse(payload=[
            signed_comment(1, "pat-owner"),
            signed_comment(2, "github-actions[bot]"),
        ]),
        ("DELETE", comment_url(1)): FakeResponse(status=204),
    })
    commenter = make_commenter(session)

    assert commenter.clear_existing_comments() == 1
    assert commenter.bot_login == "pat-owner"
    assert deleted_urls(session) == [comment_url(1)]


@pytest.mark.parametrize("status", [403, 404])
def test_actions_identity_error_uses_actions_fallback(monkeypatch, status):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    session = FakeSession({
        ("GET", USER_URL): FakeResponse(status=status, text="identity unavailable"),
        ("GET", COMMENTS_URL): FakeResponse(payload=[
            signed_comment(11, "github-actions[bot]"),
            signed_comment(12, "pat-owner"),
        ]),
        ("DELETE", comment_url(11)): FakeResponse(status=204),
    })
    commenter = make_commenter(session)

    assert commenter.clear_existing_comments() == 1
    assert commenter.bot_login == "github-actions[bot]"
    assert deleted_urls(session) == [comment_url(11)]


def test_local_identity_deletes_only_local_token_comments(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    session = FakeSession({
        ("GET", USER_URL): FakeResponse(payload={"login": "local-user"}),
        ("GET", COMMENTS_URL): FakeResponse(payload=[
            signed_comment(21, "local-user"),
            signed_comment(22, "github-actions[bot]"),
        ]),
        ("DELETE", comment_url(21)): FakeResponse(status=204),
    })
    commenter = make_commenter(session)

    assert commenter.clear_existing_comments() == 1
    assert commenter.bot_login == "local-user"
    assert deleted_urls(session) == [comment_url(21)]


@pytest.mark.parametrize(
    ("failure", "expected_status"),
    [
        (FakeResponse(status=401, text="unauthorized"), 401),
        (requests.ConnectionError("offline"), None),
    ],
    ids=["unauthorized", "network"],
)
def test_actions_identity_failures_do_not_fall_back(
    monkeypatch, failure, expected_status
):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    session = FakeSession({("GET", USER_URL): failure})
    commenter = make_commenter(session)

    with pytest.raises(GitHubCommenterError) as caught:
        commenter.clear_existing_comments()

    assert caught.value.status_code == expected_status
    assert commenter.bot_login is None
    assert session.calls == [("GET", USER_URL)]


def test_actions_invalid_identity_payload_does_not_fall_back(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    session = FakeSession({
        ("GET", USER_URL): FakeResponse(payload={"login": " "}),
    })
    commenter = make_commenter(session)

    with pytest.raises(GitHubCommenterError, match="invalid authenticated user"):
        commenter.clear_existing_comments()

    assert commenter.bot_login is None
    assert session.calls == [("GET", USER_URL)]


def test_local_identity_error_does_not_fall_back(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "false")
    session = FakeSession({
        ("GET", USER_URL): FakeResponse(status=403, text="forbidden"),
    })
    commenter = make_commenter(session)

    with pytest.raises(GitHubCommenterError) as caught:
        commenter.clear_existing_comments()

    assert caught.value.status_code == 403
    assert commenter.bot_login is None
    assert session.calls == [("GET", USER_URL)]


def test_explicit_override_skips_identity_request(monkeypatch):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    session = FakeSession({
        ("GET", COMMENTS_URL): FakeResponse(payload=[
            signed_comment(31, "configured-bot"),
            signed_comment(32, "github-actions[bot]"),
        ]),
        ("DELETE", comment_url(31)): FakeResponse(status=204),
    })
    commenter = make_commenter(session, bot_login="configured-bot")

    assert commenter.clear_existing_comments() == 1
    assert deleted_urls(session) == [comment_url(31)]
    assert ("GET", USER_URL) not in session.calls
