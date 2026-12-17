# Changelog

All notable changes to PR Auditor are documented in this file. The project uses semantic versioning.

## [1.2.0] - 2026-12-16

### Added

- Full-coverage review chunks for large files, preserving every changed line instead of silently dropping content beyond the configured prompt budget.
- `max_chunks_per_run` (default `100`) applies a global review-chunk budget. Runs requiring more chunks report the required and configured counts in a clear error and exit with code `2` before the LLM is initialized; no chunks are silently truncated. Remote PRs requiring more than the default 100 chunks must raise the limit in the trusted base `.pr-rules.yml`.
- `pr-auditor --version` with package metadata sourced from one version constant.
- Cross-platform CI for Python 3.10-3.13, package verification, installer syntax checks, and Docker Action builds.
- Tag-driven GitHub Releases with version validation, detailed notes, distributions, and SHA256 checksums.

### Fixed

- Windows dry runs no longer fail when the terminal cannot encode a review character.
- Dry-run findings now include their exact file and line location.
- Non-string and otherwise malformed severity values now produce a controlled operational error instead of a traceback.
- Remote reviews with no reviewable files now remove stale bot findings; dry runs remain read-only.
- Token identity is resolved through `/user` when no owner override is set, so PATs are recognized automatically. The `github-actions[bot]` fallback is used only when `GITHUB_ACTIONS=true` and `/user` returns `403` or `404`. Custom GitHub App tokens must set the new optional `bot_login` Action input or `PR_AUDITOR_BOT_LOGIN`.

### Security

- Comment cleanup verifies the authenticated comment owner as well as the bot signature, preventing signed human comments from being deleted.
- CI and release workflows pin all GitHub Action dependencies to full commit SHAs, reducing mutable-tag supply-chain risk.

[1.2.0]: https://github.com/lutchh/pr-auditor/releases/tag/v1.2.0
