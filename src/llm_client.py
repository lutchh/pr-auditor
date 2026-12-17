"""Hybrid LLM client for subscription CLIs, Ollama, and OpenAI-compatible APIs."""

import argparse
import json
import logging
import os
from pathlib import Path
import re
import shlex
import subprocess


logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a focused application security and project-rule reviewer.
Review only the supplied changed code. Focus exclusively on the supplied project rules and obvious security vulnerabilities; do not report style preferences or unrelated issues.
Use the actual new-file line numbers embedded in the supplied hunks. Report only numbered lines that exist in the new file.
Unnumbered lines starting with "-" were removed from the old file. Analyze their security impact, but never target them for a new-file comment.
Return only one valid JSON object with this exact top-level shape: {"findings": [...]}.
Each finding must contain exactly these fields: file_path (string), line_number (integer), severity ("high", "medium", or "low"), rule_id (string), issue (short English explanation), and suggestion (short English remediation).
Use the matching project rule id, or "security" for an obvious vulnerability outside the project rules.
Return {"findings": []} when there are no qualifying findings. Do not use Markdown fences or add explanatory text."""

_FINDING_FIELDS = (
    "file_path",
    "line_number",
    "severity",
    "rule_id",
    "issue",
    "suggestion",
)
_REQUIRED_FIELDS = frozenset(_FINDING_FIELDS)
_VALID_SEVERITIES = {"high", "medium", "low"}
_FENCED_RESPONSE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.IGNORECASE | re.DOTALL)


class LLMClientError(RuntimeError):
    """Raised when an LLM provider cannot complete a request."""


class LLMResponseError(LLMClientError):
    """Raised when an LLM response is not trustworthy enough to fail open."""


def _decode_json_object(response_text: str) -> dict:
    """Decode the complete response as JSON, allowing one outer code fence."""
    stripped = response_text.strip()
    fenced = _FENCED_RESPONSE.fullmatch(stripped)
    if fenced:
        stripped = fenced.group(1).strip()

    try:
        decoded = json.loads(stripped)
    except json.JSONDecodeError as exc:
        raise ValueError(f"The complete LLM response is not valid JSON: {exc.msg}") from exc
    if not isinstance(decoded, dict):
        raise ValueError("The LLM response must be a JSON object.")
    return decoded


def parse_llm_response(response_text: str, strict: bool = True) -> list[dict]:
    """Validate all findings, failing closed unless lenient mode is explicit."""

    def reject(message: str) -> None:
        if strict:
            raise LLMResponseError(message)
        logger.error("%s", message)

    if not isinstance(response_text, str):
        reject("Invalid LLM response: expected text.")
        return []

    try:
        payload = _decode_json_object(response_text)
    except ValueError as exc:
        reject(str(exc))
        return []

    if set(payload) != {"findings"} or not isinstance(payload["findings"], list):
        reject("Invalid LLM JSON response: the object must contain only a findings list.")
        return []

    valid_findings = []
    for index, finding in enumerate(payload["findings"]):
        if not isinstance(finding, dict) or set(finding) != _REQUIRED_FIELDS:
            reject(f"Finding {index} does not match the required field schema.")
            continue

        if (
            isinstance(finding["line_number"], bool)
            or not isinstance(finding["line_number"], int)
            or finding["line_number"] < 1
        ):
            reject(f"Finding {index} line_number must be a positive integer.")
            continue

        if (
            not isinstance(finding["severity"], str)
            or finding["severity"] not in _VALID_SEVERITIES
        ):
            reject(f"Finding {index} severity is invalid.")
            continue

        if any(
            not isinstance(finding[field], str) or not finding[field].strip()
            for field in _FINDING_FIELDS
            if field not in {"line_number", "severity"}
        ):
            reject(f"Finding {index} text fields must be non-empty strings.")
            continue

        valid_findings.append({field: finding[field] for field in _FINDING_FIELDS})

    return valid_findings


def build_review_prompt(file_data: dict, rules: list[dict]) -> str:
    """Build the user prompt for one parsed file without losing line metadata."""
    rule_payload = [
        {"id": rule["id"], "severity": rule["severity"], "description": rule["description"]}
        for rule in rules
    ]
    return (
        "Review this file against these project rules (JSON):\n"
        + json.dumps(rule_payload, ensure_ascii=False, indent=2)
        + "\n\nChanged file and line-numbered unified diff hunks (JSON):\n"
        + json.dumps(file_data, ensure_ascii=False, indent=2)
    )


def _split_cli_command(command: str) -> list[str]:
    """Split a POSIX command without invoking a shell."""
    arguments = shlex.split(command)
    if not arguments:
        raise LLMClientError("LLM_CLI_CMD does not contain an executable command.")
    return arguments


class LLMClient:
    """Analyze parsed diff files through the configured LLM provider."""

    def __init__(
        self,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        cli_cmd: str | None = None,
        timeout: float = 120,
    ) -> None:
        self.provider = (provider or os.getenv("LLM_PROVIDER", "openai")).strip().lower()
        if self.provider not in {"cli", "ollama", "openai"}:
            raise ValueError("LLM_PROVIDER must be one of: cli, ollama, openai.")

        self.model = model or os.getenv("LLM_MODEL", "gpt-6-luna")
        self.cli_cmd = cli_cmd if cli_cmd is not None else os.getenv("LLM_CLI_CMD")
        self.timeout = timeout

        configured_key = api_key if api_key is not None else os.getenv("LLM_API_KEY")
        self.api_key = configured_key or ("ollama" if self.provider == "ollama" else None)

        configured_url = base_url if base_url is not None else os.getenv("LLM_BASE_URL")
        self.base_url = configured_url or (
            "http://localhost:11434/v1" if self.provider == "ollama" else None
        )
        self._openai_client = None

    def _run_cli(self, prompt: str) -> str:
        if not self.cli_cmd or not self.cli_cmd.strip():
            raise LLMClientError(
                "LLM_CLI_CMD is required in cli mode. Set it to an installed AI CLI, "
                "or use python -m src.llm_client --diff-file <path> --export-prompt [path]."
            )

        # Windows CreateProcess parses a command string natively. Passing the
        # string through also preserves quoted arguments without invoking a shell.
        arguments = self.cli_cmd if os.name == "nt" else None
        if arguments is None:
            try:
                arguments = _split_cli_command(self.cli_cmd)
            except ValueError as exc:
                raise LLMClientError(f"Invalid LLM_CLI_CMD: {exc}") from exc

        try:
            completed = subprocess.run(
                arguments,
                input=f"{SYSTEM_PROMPT}\n\n{prompt}",
                text=True,
                encoding="utf-8",
                capture_output=True,
                check=False,
                timeout=self.timeout,
            )
        except FileNotFoundError as exc:
            executable = arguments if isinstance(arguments, str) else arguments[0]
            raise LLMClientError(
                f"CLI executable not found: {executable}. Install it, update LLM_CLI_CMD, "
                "or use --export-prompt for a manual review workflow."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise LLMClientError(f"CLI request timed out after {self.timeout} seconds.") from exc

        if completed.returncode != 0:
            detail = completed.stderr.strip() or completed.stdout.strip()
            raise LLMClientError(
                f"CLI command failed with exit code {completed.returncode}: {detail[:1000]}"
            )
        return completed.stdout

    def _get_openai_client(self):
        if self._openai_client is not None:
            return self._openai_client

        if self.provider == "openai" and not self.api_key:
            raise LLMClientError("LLM_API_KEY is required in openai mode.")

        try:
            from openai import OpenAI
        except ImportError as exc:
            raise LLMClientError("The openai package is required for this provider.") from exc

        client_options = {"api_key": self.api_key, "timeout": self.timeout}
        if self.base_url:
            client_options["base_url"] = self.base_url
        self._openai_client = OpenAI(**client_options)
        return self._openai_client

    def _run_openai(self, prompt: str) -> str:
        client = self._get_openai_client()
        request_options = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0,
        }
        if self.model.startswith("gpt-6-"):
            # GPT-6 permits temperature only when reasoning effort is none.
            request_options["reasoning_effort"] = "none"

        try:
            response = client.chat.completions.create(**request_options)
        except Exception as exc:
            raise LLMClientError(f"{self.provider} request failed: {exc}") from exc

        if not response.choices:
            raise LLMClientError(f"{self.provider} returned no completion choices.")
        return response.choices[0].message.content or ""

    def analyze_file(self, file_data: dict, rules: list[dict]) -> list[dict]:
        """Analyze one file, then derive severity from trusted project rules."""
        prompt = build_review_prompt(file_data, rules)
        response_text = self._run_cli(prompt) if self.provider == "cli" else self._run_openai(prompt)
        findings = parse_llm_response(response_text, strict=True)
        rule_severities = {rule["id"]: rule["severity"] for rule in rules}

        for finding in findings:
            if finding["file_path"] != file_data["file_path"]:
                raise LLMResponseError(
                    f"Finding file_path does not match the analyzed file: {finding['file_path']}"
                )
            rule_id = finding["rule_id"]
            if rule_id == "security":
                finding["severity"] = "high"
            elif rule_id in rule_severities:
                finding["severity"] = rule_severities[rule_id]
            else:
                raise LLMResponseError(f"Finding contains an unknown rule_id: {rule_id}")

        return findings

    def analyze(self, files: list[dict], rules: list[dict]) -> list[dict]:
        """Analyze files independently and aggregate their findings."""
        findings = []
        for file_data in files:
            findings.extend(self.analyze_file(file_data, rules))
        return findings


def export_prompt(prompt: str, output_path: str | Path | None = None) -> None:
    """Print a combined system/user prompt or save it as UTF-8 text."""
    if output_path is None or str(output_path) == "-":
        print(prompt)
        return
    Path(output_path).write_text(prompt, encoding="utf-8")


def main() -> None:
    """Export prompts for users who do not have a supported AI CLI installed."""
    parser = argparse.ArgumentParser(description="Export an LLM-ready PR review prompt.")
    parser.add_argument("--diff-file", required=True, help="Path to a unified Git diff file.")
    parser.add_argument("--rules-file", default=".pr-rules.yml", help="Path to the rules YAML file.")
    parser.add_argument(
        "--export-prompt",
        nargs="?",
        const="-",
        metavar="PATH",
        help="Print the prompt to stdout, or write it to PATH when provided.",
    )
    args = parser.parse_args()
    if args.export_prompt is None:
        parser.error("--export-prompt is required when running this module directly.")

    from .config_loader import load_config
    from .diff_parser import parse_diff

    config = load_config(args.rules_file)
    diff_text = Path(args.diff_file).read_text(encoding="utf-8")
    files = parse_diff(
        diff_text,
        config["ignore_patterns"],
        config["max_chars_per_file"],
        chunk_output=True,
    )
    if not files:
        parser.error("No reviewable text files were found in the supplied diff.")

    prompts = [
        f"{SYSTEM_PROMPT}\n\n{build_review_prompt(file_data, config['rules'])}"
        for file_data in files
    ]
    export_prompt("\n\n--- NEXT FILE ---\n\n".join(prompts), args.export_prompt)


if __name__ == "__main__":
    main()
