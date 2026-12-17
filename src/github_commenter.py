"""GitHub Pull Request diff, trusted rules, and inline review client."""

import logging
import os
from pathlib import PurePosixPath
import re
from urllib.parse import quote

import requests


logger = logging.getLogger(__name__)

BOT_SIGNATURE = "<!-- ai-pr-auditor -->"
_SEVERITY_BADGES = {"high": "🔴", "medium": "🟡", "low": "🔵"}
_NUMBERED_DIFF_LINE = re.compile(r"^(\d+):")
_GIT_SHA = re.compile(r"^[0-9a-fA-F]{40,64}$")


class GitHubCommenterError(RuntimeError):
    """Raised for GitHub configuration and API failures."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def format_finding_comment(finding: dict) -> str:
    """Format one finding as a readable, signed review comment."""
    severity = finding["severity"]
    badge = _SEVERITY_BADGES[severity]
    return (
        f"{BOT_SIGNATURE}\n"
        f"{badge} {severity.upper()}\n"
        f"**Rule:** `{finding['rule_id']}`\n\n"
        f"**Issue:** {finding['issue']}\n\n"
        f"**Suggestion:** {finding['suggestion']}"
    )


def validate_finding_locations(findings: list[dict], files: list[dict]) -> None:
    """Reject model-invented paths and lines before any GitHub mutation."""
    valid_lines = {}
    for file_data in files:
        file_lines = set()
        for hunk in file_data.get("hunks", []):
            for line in hunk.get("content", "").splitlines():
                match = _NUMBERED_DIFF_LINE.match(line)
                if match:
                    file_lines.add(int(match.group(1)))
        valid_lines.setdefault(file_data.get("file_path"), set()).update(file_lines)

    for finding in findings:
        file_path = finding["file_path"]
        line_number = finding["line_number"]
        if file_path not in valid_lines or line_number not in valid_lines[file_path]:
            raise GitHubCommenterError(
                f"Invalid finding location: {file_path}:{line_number} is not a numbered "
                "line in the parsed pull request diff."
            )


class GitHubCommenter:
    """Small GitHub REST API v3 client for pull request reviews."""

    def __init__(
        self,
        token: str | None = None,
        repository: str | None = None,
        pr_number: str | int | None = None,
        api_url: str | None = None,
        bot_login: str | None = None,
        session=None,
        timeout: float = 30,
    ) -> None:
        self.token = token or os.getenv("GITHUB_TOKEN")
        self.repository = repository or os.getenv("GITHUB_REPOSITORY")
        configured_pr = pr_number if pr_number is not None else os.getenv("PR_NUMBER")

        missing = [
            name
            for name, value in (
                ("GITHUB_TOKEN", self.token),
                ("GITHUB_REPOSITORY", self.repository),
                ("PR_NUMBER", configured_pr),
            )
            if not value
        ]
        if missing:
            raise GitHubCommenterError(
                "Missing required GitHub environment variables: " + ", ".join(missing)
            )

        try:
            self.pr_number = int(configured_pr)
        except (TypeError, ValueError) as exc:
            raise GitHubCommenterError("PR_NUMBER must be an integer.") from exc
        if self.pr_number < 1:
            raise GitHubCommenterError("PR_NUMBER must be a positive integer.")

        self.api_url = (api_url or os.getenv("GITHUB_API_URL", "https://api.github.com")).rstrip("/")
        configured_bot = bot_login if bot_login is not None else os.getenv("PR_AUDITOR_BOT_LOGIN")
        self.bot_login = configured_bot.strip() if configured_bot else None
        self.session = session or requests.Session()
        self.timeout = timeout
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "ai-pr-auditor",
        }

    def _request(self, method: str, path: str, **kwargs):
        headers = dict(self.headers)
        headers.update(kwargs.pop("headers", {}))
        allowed_statuses = kwargs.pop("allowed_statuses", set())
        kwargs.setdefault("timeout", self.timeout)

        try:
            response = self.session.request(
                method,
                f"{self.api_url}{path}",
                headers=headers,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise GitHubCommenterError(f"GitHub API request failed: {exc}") from exc

        if not response.ok and response.status_code not in allowed_statuses:
            detail = response.text.strip()[:1000]
            raise GitHubCommenterError(
                f"GitHub API {method} {path} returned {response.status_code}: {detail}",
                status_code=response.status_code,
            )
        return response

    @property
    def _pull_path(self) -> str:
        return f"/repos/{self.repository}/pulls/{self.pr_number}"

    def fetch_pr_base_sha(self) -> str:
        """Resolve the immutable base revision for trusted PR configuration."""
        response = self._request("GET", self._pull_path)
        payload = response.json()
        base_sha = (payload.get("base") or {}).get("sha") if isinstance(payload, dict) else None
        if not isinstance(base_sha, str) or not _GIT_SHA.fullmatch(base_sha):
            raise GitHubCommenterError("GitHub returned an invalid pull request base SHA.")
        return base_sha

    def fetch_repository_file(
        self,
        file_path: str,
        ref: str,
        missing_ok: bool = False,
    ) -> str | None:
        """Read a repository file at a specific trusted revision."""
        normalized = PurePosixPath(file_path.replace("\\", "/"))
        if (
            not file_path
            or normalized.is_absolute()
            or str(normalized) in {"", "."}
            or ".." in normalized.parts
            or ":" in normalized.parts[0]
        ):
            raise GitHubCommenterError("rules_file must be a safe repository-relative path.")

        response = self._request(
            "GET",
            f"/repos/{self.repository}/contents/{quote(str(normalized), safe='/')}",
            params={"ref": ref},
            headers={"Accept": "application/vnd.github.v3.raw"},
            allowed_statuses={404} if missing_ok else set(),
        )
        if response.status_code == 404 and missing_ok:
            return None
        return response.text

    def fetch_pr_diff(self) -> str:
        """Fetch the pull request's raw unified diff."""
        response = self._request(
            "GET",
            self._pull_path,
            headers={"Accept": "application/vnd.github.v3.diff"},
        )
        return response.text

    def _list_review_comments(self) -> list[dict]:
        comments = []
        page = 1
        while True:
            response = self._request(
                "GET",
                f"{self._pull_path}/comments",
                params={"per_page": 100, "page": page},
            )
            page_comments = response.json()
            if not isinstance(page_comments, list):
                raise GitHubCommenterError("GitHub returned an invalid review comment list.")
            comments.extend(page_comments)
            if len(page_comments) < 100:
                return comments
            page += 1

    def _resolve_bot_login(self) -> str:
        """Resolve the comment owner without trusting spoofable body signatures."""
        if self.bot_login:
            return self.bot_login

        try:
            response = self._request("GET", "/user")
        except GitHubCommenterError as exc:
            if (
                os.getenv("GITHUB_ACTIONS", "").lower() == "true"
                and exc.status_code in {403, 404}
            ):
                self.bot_login = "github-actions[bot]"
                return self.bot_login
            raise
        try:
            payload = response.json()
        except ValueError as exc:
            raise GitHubCommenterError("GitHub returned an invalid user response.") from exc
        login = payload.get("login") if isinstance(payload, dict) else None
        if not isinstance(login, str) or not login.strip():
            raise GitHubCommenterError("GitHub returned an invalid authenticated user.")
        self.bot_login = login.strip()
        return self.bot_login

    def _list_bot_comments(self) -> list[dict]:
        bot_login = self._resolve_bot_login().casefold()
        return [
            comment
            for comment in self._list_review_comments()
            if BOT_SIGNATURE in (comment.get("body") or "")
            and (((comment.get("user") or {}).get("login") or "").casefold() == bot_login)
        ]

    def _delete_comments(self, comments: list[dict]) -> int:
        deleted = 0
        for comment in comments:
            comment_id = comment.get("id")
            if comment_id is None:
                logger.warning("Skipping a signed bot comment without an id.")
                continue
            self._request(
                "DELETE",
                f"/repos/{self.repository}/pulls/comments/{comment_id}",
            )
            deleted += 1
        if deleted:
            logger.info("Removed %d previous bot review comment(s).", deleted)
        return deleted

    def clear_existing_comments(self) -> int:
        """Delete every previously signed bot comment on this pull request."""
        return self._delete_comments(self._list_bot_comments())

    def post_review_comments(self, findings: list[dict]) -> dict | None:
        """Publish new comments before removing comments captured as old."""
        previous_comments = self._list_bot_comments()
        if not findings:
            self._delete_comments(previous_comments)
            logger.info("No findings to submit to GitHub.")
            return None

        comments = [
            {
                "path": finding["file_path"],
                "line": finding["line_number"],
                "side": "RIGHT",
                "body": format_finding_comment(finding),
            }
            for finding in findings
        ]
        response = self._request(
            "POST",
            f"{self._pull_path}/reviews",
            json={"event": "COMMENT", "comments": comments},
        )
        try:
            review_result = response.json()
        except ValueError as exc:
            raise GitHubCommenterError("GitHub returned an invalid review response.") from exc
        if not isinstance(review_result, dict):
            raise GitHubCommenterError("GitHub returned an invalid review response.")

        # Only comments listed before a successful POST are eligible for deletion.
        self._delete_comments(previous_comments)
        logger.info("Submitted %d inline review comment(s) to GitHub.", len(comments))
        return review_result
