import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from src.diff_parser import parse_diff
from src.github_commenter import (
    GitHubCommenter,
    GitHubCommenterError,
    validate_finding_locations,
)
from src.llm_client import LLMClient, LLMResponseError
from src.main import main


BASE_SHA = "a" * 40
RULES = [
    {
        "id": "no-hardcoded-secrets",
        "severity": "high",
        "description": "Do not commit secrets.",
    }
]
FILE_DATA = {
    "file_path": "src/config.py",
    "hunks": [{"line_number": 1, "content": "1: +API_KEY = 'fake'"}],
}
SECRET_DIFF = (
    "diff --git a/src/config.py b/src/config.py\n"
    "new file mode 100644\n"
    "--- /dev/null\n"
    "+++ b/src/config.py\n"
    "@@ -0,0 +1 @@\n"
    "+API_KEY = 'fake'\n"
)


def make_finding(**overrides):
    finding = {
        "file_path": "src/config.py",
        "line_number": 1,
        "severity": "high",
        "rule_id": "no-hardcoded-secrets",
        "issue": "A hardcoded secret was added.",
        "suggestion": "Read the secret from a secret store.",
    }
    finding.update(overrides)
    return finding


class LLMResponseSecurityTests(unittest.TestCase):
    def analyze_response(self, response_text):
        client = LLMClient(provider="cli", cli_cmd="unused")
        client._run_cli = Mock(return_value=response_text)
        return client.analyze_file(FILE_DATA, RULES)

    def test_rule_severity_overrides_model_low_rating(self):
        response = json.dumps({"findings": [make_finding(severity="low")]})
        findings = self.analyze_response(response)
        self.assertEqual(findings[0]["severity"], "high")

    def test_complete_json_supports_code_fence_inside_suggestion(self):
        suggestion = "Use this example:\n```json\n{}\n```"
        response = json.dumps({"findings": [make_finding(suggestion=suggestion)]})
        findings = self.analyze_response(response)
        self.assertEqual(findings[0]["suggestion"], suggestion)

    def test_one_outer_json_fence_is_accepted(self):
        response = json.dumps({"findings": []})
        self.assertEqual(self.analyze_response(f"```json\n{response}\n```"), [])

    def test_untrusted_or_malformed_responses_fail_closed(self):
        valid = json.dumps({"findings": [make_finding()]})
        cases = {
            "refusal": "I cannot review this code.",
            "truncated": valid[:-5],
            "prose": f"Review complete. {valid}",
            "extra field": json.dumps({"findings": [make_finding(extra="value")]}),
            "uppercase severity": json.dumps({"findings": [make_finding(severity="High")]}),
            "unknown rule": json.dumps({"findings": [make_finding(rule_id="other")]}),
            "wrong file": json.dumps({"findings": [make_finding(file_path="other.py")]}),
            "extra top-level field": json.dumps({"findings": [], "summary": "clean"}),
        }
        for name, response in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(LLMResponseError):
                    self.analyze_response(response)

    def test_gpt6_request_uses_compatible_reasoning_parameters(self):
        client = LLMClient(provider="openai", model="gpt-6-luna", api_key="test")
        create = Mock(
            return_value=SimpleNamespace(
                choices=[SimpleNamespace(message=SimpleNamespace(content='{"findings": []}'))]
            )
        )
        client._openai_client = SimpleNamespace(
            chat=SimpleNamespace(completions=SimpleNamespace(create=create))
        )
        self.assertEqual(client._run_openai("prompt"), '{"findings": []}')
        request = create.call_args.kwargs
        self.assertEqual(request["model"], "gpt-6-luna")
        self.assertEqual(request["reasoning_effort"], "none")
        self.assertEqual(request["temperature"], 0)

    def test_gpt6_luna_is_the_default_model(self):
        with patch.dict(os.environ, {}, clear=True):
            client = LLMClient(provider="cli")
        self.assertEqual(client.model, "gpt-6-luna")


class DiffAndLocationTests(unittest.TestCase):
    def test_removed_security_logic_is_included_without_a_new_line_number(self):
        diff = (
            "diff --git a/app.py b/app.py\n"
            "--- a/app.py\n"
            "+++ b/app.py\n"
            "@@ -1,2 +1,2 @@\n"
            "-def verify_signature(payload):\n"
            "+def parse_payload(payload):\n"
            "    return payload\n"
        )
        parsed = parse_diff(diff, [], 8000)
        lines = parsed[0]["hunks"][0]["content"].splitlines()
        self.assertEqual(
            lines,
            [
                "     -def verify_signature(payload):",
                "1: +def parse_payload(payload):",
                "2:     return payload",
            ],
        )
        validate_finding_locations([make_finding(file_path="app.py", line_number=1)], parsed)
        with self.assertRaises(GitHubCommenterError):
            validate_finding_locations([make_finding(file_path="app.py", line_number=3)], parsed)

    def test_deleted_or_unknown_lines_cannot_be_targeted(self):
        files = [{"file_path": "app.py", "hunks": [{"content": "     -old\n1: +new"}]}]
        for finding in (
            make_finding(file_path="app.py", line_number=2),
            make_finding(file_path="unknown.py", line_number=1),
        ):
            with self.subTest(finding=finding):
                with self.assertRaises(GitHubCommenterError):
                    validate_finding_locations([finding], files)


class FakeResponse:
    def __init__(self, status=200, text="", payload=None):
        self.status_code = status
        self.text = text
        self.ok = 200 <= status < 400
        self._payload = payload

    def json(self):
        return self._payload


class FakeSession:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def request(self, method, url, headers=None, **kwargs):
        self.calls.append((method, url, headers or {}, kwargs))
        return self.handler(method, url, headers or {}, kwargs)


def make_commenter(session):
    return GitHubCommenter(
        token="test",
        repository="owner/repo",
        pr_number=7,
        api_url="https://github.test",
        session=session,
    )


class GitHubSecurityTests(unittest.TestCase):
    def test_rules_are_fetched_from_immutable_base_sha(self):
        def handler(method, url, headers, kwargs):
            if method == "GET" and url.endswith("/pulls/7"):
                return FakeResponse(payload={"base": {"sha": BASE_SHA}})
            if method == "GET" and url.endswith("/contents/.pr-rules.yml"):
                self.assertEqual(kwargs["params"], {"ref": BASE_SHA})
                self.assertEqual(headers["Accept"], "application/vnd.github.v3.raw")
                return FakeResponse(text="rules: []\n")
            raise AssertionError((method, url))

        commenter = make_commenter(FakeSession(handler))
        self.assertEqual(commenter.fetch_pr_base_sha(), BASE_SHA)
        self.assertEqual(
            commenter.fetch_repository_file(".pr-rules.yml", BASE_SHA),
            "rules: []\n",
        )
        with self.assertRaises(GitHubCommenterError):
            commenter.fetch_repository_file("../secret", BASE_SHA)

    def test_old_comments_are_deleted_only_after_successful_review_post(self):
        def handler(method, url, headers, kwargs):
            if method == "GET" and url.endswith("/comments"):
                return FakeResponse(payload=[
                    {"id": 11, "body": "old <!-- ai-pr-auditor -->"},
                    {"id": 12, "body": "human"},
                ])
            if method == "POST" and url.endswith("/reviews"):
                return FakeResponse(status=201, payload={"id": 99})
            if method == "DELETE" and url.endswith("/11"):
                return FakeResponse(status=204)
            raise AssertionError((method, url))

        session = FakeSession(handler)
        result = make_commenter(session).post_review_comments([make_finding()])
        self.assertEqual(result, {"id": 99})
        operations = [call[0] for call in session.calls]
        self.assertLess(operations.index("POST"), operations.index("DELETE"))
        self.assertFalse(any(call[0] == "DELETE" and call[1].endswith("/12") for call in session.calls))
        self.assertFalse(any(call[0] == "DELETE" and call[1].endswith("/99") for call in session.calls))

    def test_failed_review_post_preserves_old_comments(self):
        def handler(method, url, headers, kwargs):
            if method == "GET" and url.endswith("/comments"):
                return FakeResponse(payload=[{"id": 11, "body": "<!-- ai-pr-auditor -->"}])
            if method == "POST" and url.endswith("/reviews"):
                return FakeResponse(status=422, text="invalid line")
            raise AssertionError((method, url))

        session = FakeSession(handler)
        with self.assertRaises(GitHubCommenterError):
            make_commenter(session).post_review_comments([make_finding()])
        self.assertFalse(any(call[0] == "DELETE" for call in session.calls))


class MainSecurityTests(unittest.TestCase):
    fixture = Path(__file__).parent / "fixtures" / "01_hardcoded_secret.diff"

    def test_malformed_llm_output_returns_operational_error(self):
        with patch("src.main.LLMClient") as client_class:
            client_class.return_value.analyze.side_effect = LLMResponseError("invalid JSON")
            self.assertEqual(main(["--diff-file", str(self.fixture), "--dry-run"]), 2)

    def test_invalid_model_line_returns_error_before_github_post(self):
        with patch("src.main.LLMClient") as client_class:
            client_class.return_value.analyze.return_value = [make_finding(line_number=999)]
            self.assertEqual(main(["--diff-file", str(self.fixture), "--dry-run"]), 2)

    def test_remote_review_uses_base_rules_not_workspace_rules(self):
        base_rules = (
            "ignore_patterns: []\n"
            "max_chars_per_file: 8000\n"
            "fail_on_severity: high\n"
            "rules:\n"
            "  - id: no-hardcoded-secrets\n"
            "    severity: high\n"
            "    description: Do not commit secrets.\n"
        )
        commenter = Mock()
        commenter.fetch_pr_base_sha.return_value = BASE_SHA
        commenter.fetch_repository_file.return_value = base_rules
        commenter.fetch_pr_diff.return_value = SECRET_DIFF
        llm = Mock()
        llm.analyze.return_value = [make_finding()]

        with patch("src.main.GitHubCommenter", return_value=commenter), patch(
            "src.main.LLMClient", return_value=llm
        ), patch("src.main.load_config", side_effect=AssertionError("workspace rules used")), patch(
            "builtins.print"
        ):
            self.assertEqual(main(["--dry-run"]), 1)
        commenter.fetch_repository_file.assert_called_once_with(
            ".pr-rules.yml", BASE_SHA, missing_ok=True
        )

    def test_action_cli_mode_is_rejected_clearly(self):
        with patch.dict(os.environ, {"GITHUB_ACTIONS": "true", "LLM_PROVIDER": "cli"}):
            self.assertEqual(main(["--diff-file", str(self.fixture), "--dry-run"]), 2)


if __name__ == "__main__":
    unittest.main()
