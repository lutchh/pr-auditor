"""GitHub Pull Request diff and inline review comment client."""

import logging
import os

import requests


logger = logging.getLogger(__name__)

BOT_SIGNATURE = "<!-- ai-pr-auditor -->"
_SEVERITY_BADGES = {"high": "🔴", "medium": "🟡", "low": "🔵"}


class GitHubCommenterError(RuntimeError):
    """Raised for GitHub configuration and API failures."""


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


class GitHubCommenter:
    """Small GitHub REST API v3 client for pull request reviews."""

    def __init__(
        self,
        token: str | None = None,
        repository: str | None = None,
        pr_number: str | int | None = None,
        api_url: str | None = None,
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

        if not response.ok:
            detail = response.text.strip()[:1000]
            raise GitHubCommenterError(
                f"GitHub API {method} {path} returned {response.status_code}: {detail}"
            )
        return response

    @property
    def _pull_path(self) -> str:
        return f"/repos/{self.repository}/pulls/{self.pr_number}"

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

    def clear_existing_comments(self) -> int:
        """Delete every previously signed bot comment on this pull request."""
        bot_comments = [
            comment
            for comment in self._list_review_comments()
            if BOT_SIGNATURE in (comment.get("body") or "")
        ]
        for comment in bot_comments:
            comment_id = comment.get("id")
            if comment_id is None:
                logger.warning("Skipping a signed bot comment without an id.")
                continue
            self._request(
                "DELETE",
                f"/repos/{self.repository}/pulls/comments/{comment_id}",
            )
        if bot_comments:
            logger.info("Removed %d previous bot review comment(s).", len(bot_comments))
        return len(bot_comments)

    def post_review_comments(self, findings: list[dict]) -> dict | None:
        """Replace old bot comments and submit findings as one inline review."""
        self.clear_existing_comments()
        if not findings:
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
        logger.info("Submitted %d inline review comment(s) to GitHub.", len(comments))
        return response.json()
