"""Command-line orchestration for AI-assisted pull request reviews."""

import argparse
import logging
import os
from pathlib import Path
import sys

from . import __version__
from .config_loader import load_config, load_config_text
from .diff_parser import parse_diff
from .github_commenter import (
    GitHubCommenter,
    GitHubCommenterError,
    validate_finding_locations,
)
from .llm_client import LLMClient, LLMClientError


logger = logging.getLogger(__name__)
_SEVERITY_RANK = {"low": 1, "medium": 2, "high": 3}


def has_failing_finding(findings: list[dict], fail_on_severity: str) -> bool:
    """Return whether any finding meets the configured severity threshold."""
    threshold = _SEVERITY_RANK[fail_on_severity]
    return any(
        _SEVERITY_RANK.get(finding.get("severity"), 0) >= threshold
        for finding in findings
    )


def _configure_console_output() -> None:
    """Prevent unsupported terminal characters from crashing local reviews."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="backslashreplace")


def _print_dry_run(findings: list[dict]) -> None:
    print("Dry run: no GitHub comments were submitted.")
    if not findings:
        print("No findings.")
        return

    for finding in findings:
        print()
        print(f"Location: {finding['file_path']}:{finding['line_number']}")
        print(f"Severity: {finding['severity'].upper()}")
        print(f"Rule: {finding['rule_id']}")
        print(f"Issue: {finding['issue']}")
        print(f"Suggestion: {finding['suggestion']}")


def main(argv: list[str] | None = None) -> int:
    """Run the review workflow and return a process exit code."""
    parser = argparse.ArgumentParser(description="Review a pull request with project rules and an LLM.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--diff-file", help="Read a unified diff from this file instead of GitHub.")
    parser.add_argument(
        "--rules-file",
        default=".pr-rules.yml",
        help="Local rules path, or a base-revision repository path for remote PR reviews.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print review comments instead of submitting them to GitHub.",
    )
    args = parser.parse_args(argv)
    _configure_console_output()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")

    try:
        if (
            os.getenv("GITHUB_ACTIONS", "").lower() == "true"
            and os.getenv("LLM_PROVIDER", "openai").strip().lower() == "cli"
        ):
            raise LLMClientError(
                "The cli provider is supported for local use only. "
                "Use openai or ollama with this Docker Action."
            )

        commenter = None
        if args.diff_file:
            config = load_config(args.rules_file)
            diff_text = Path(args.diff_file).read_text(encoding="utf-8")
        else:
            commenter = GitHubCommenter()
            base_sha = commenter.fetch_pr_base_sha()
            rules_text = commenter.fetch_repository_file(
                args.rules_file,
                base_sha,
                missing_ok=True,
            )
            config = load_config_text(
                rules_text,
                source=f"{args.rules_file}@{base_sha}",
            )
            diff_text = commenter.fetch_pr_diff()

        files = parse_diff(
            diff_text,
            config["ignore_patterns"],
            config["max_chars_per_file"],
            chunk_output=True,
        )
        max_chunks = config["max_chunks_per_run"]
        if len(files) > max_chunks:
            raise ValueError(
                f"Review requires {len(files)} chunks, exceeding the configured "
                f"max_chunks_per_run limit of {max_chunks}. No chunks were discarded."
            )
        if not files:
            print("No reviewable changed text files were found.")
            if commenter is not None and not args.dry_run:
                commenter.post_review_comments([])
            return 0

        llm_client = LLMClient()
        findings = llm_client.analyze(files, config["rules"])
        validate_finding_locations(findings, files)
        analyzed_paths = {file_data["file_path"] for file_data in files}
        print(
            f"Analyzed {len(analyzed_paths)} file(s) in {len(files)} chunk(s); "
            f"found {len(findings)} finding(s)."
        )

        if args.dry_run:
            _print_dry_run(findings)
        else:
            if commenter is None:
                commenter = GitHubCommenter()
            commenter.post_review_comments(findings)

    except (OSError, UnicodeError, ValueError, LLMClientError, GitHubCommenterError) as exc:
        logger.error("%s", exc)
        return 2

    if has_failing_finding(findings, config["fail_on_severity"]):
        logger.error(
            "At least one finding meets the fail_on_severity threshold: %s.",
            config["fail_on_severity"],
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
