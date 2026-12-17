# PR Auditor

PR Auditor reviews pull request diffs for project-rule violations and obvious security vulnerabilities. It uses your existing AI subscription CLI, a local Ollama model, or an OpenAI-compatible API and can publish inline GitHub review comments.

## Quick Install (One-liner)

```bash
curl -sSL https://raw.githubusercontent.com/lutchh/pr-auditor/main/install.sh | PR_AUDITOR_PACKAGE=https://github.com/lutchh/pr-auditor/archive/refs/heads/main.zip bash
```

The repository links are configured for `lutchh/pr-auditor`. The source archive URL installs directly from GitHub, so publishing to PyPI is not required. The installer requires Python 3.10 or newer, uses `pipx` when available, and otherwise creates an isolated environment at `~/.pr-auditor/venv`.

To install from a source checkout instead:

```bash
pipx install .
# Or, for development:
pip install -e .
```

## Usage Modes

### 1. Subscription Users: No API Key Required

Use an installed AI CLI such as Claude Code, Gemini CLI, or another command that accepts a prompt on standard input and writes the response to standard output.

```bash
export LLM_PROVIDER=cli
export LLM_CLI_CMD="claude -p"
pr-auditor --diff-file tests/fixtures/01_hardcoded_secret.diff --dry-run
```

For another AI CLI, set `LLM_CLI_CMD` to the command that reads a prompt from standard input. No `LLM_API_KEY` is needed in CLI mode.

If no supported AI CLI is installed, export the prompt and paste it into a chat interface:

```bash
python -m src.llm_client \
  --diff-file tests/fixtures/01_hardcoded_secret.diff \
  --export-prompt review-prompt.txt
```

Omit `review-prompt.txt` to print the prompt to the terminal.

### 2. Local Models: Ollama, 100% Private

Start Ollama and pull a model before running the review.

```bash
export LLM_PROVIDER=ollama
export LLM_MODEL=llama3.1
export LLM_BASE_URL=http://localhost:11434/v1
pr-auditor --diff-file tests/fixtures/01_hardcoded_secret.diff --dry-run
```

Ollama mode defaults to `http://localhost:11434/v1` and does not require an API key.

### 3. Cloud API: OpenAI or Compatible

```bash
export LLM_PROVIDER=openai
export LLM_API_KEY=your-api-key
export LLM_MODEL=gpt-6-luna
pr-auditor --diff-file tests/fixtures/01_hardcoded_secret.diff --dry-run
```

For an OpenAI-compatible service, also set `LLM_BASE_URL` to its API endpoint.

### 4. GitHub Action

```yaml
name: PR Audit

on:
  pull_request:
    types: [opened, synchronize, reopened]

permissions:
  contents: read
  pull-requests: write

concurrency:
  group: pr-auditor-${{ github.event.pull_request.number }}
  cancel-in-progress: true

jobs:
  audit:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: lutchh/pr-auditor@main
        with:
          github_token: ${{ secrets.GITHUB_TOKEN }}
          llm_provider: openai
          llm_api_key: ${{ secrets.OPENAI_API_KEY }}
          llm_model: gpt-6-luna
          rules_file: .pr-rules.yml
```

This example uses the `main` branch. For reproducible workflows, pin the action to a full commit SHA. Checkout is required so the action can read the repository's rules file.

The default `GITHUB_TOKEN` and PATs need no comment-owner override. For a custom GitHub App token, set the optional `bot_login` input to the App's bot login (for example, `my-app[bot]`).

The Docker Action supports `openai` and `ollama` providers. Subscription CLI mode is supported for local use only because the Action does not include interactive CLI tools or their credentials.

## Rules

Customize `.pr-rules.yml` with file ignore globs, `max_chars_per_file` as the target character budget for each review chunk, `max_chunks_per_run` as the global chunk limit (default `100`), a failure severity threshold, and project-specific rules. If the file is absent, safe default security rules are used.

The CLI and GitHub Action split large files into multiple review chunks, so content beyond the configured `max_chars_per_file` target is still analyzed. An individual unusually long line is kept intact to preserve its review location. Before initializing the LLM, PR Auditor checks the total chunk count for the run. If the review requires more than `max_chunks_per_run`, it reports the required and configured counts in a clear error and exits with code `2`; the diff is not silently truncated to fit the limit. Remote PRs requiring more than the default 100 chunks must raise `max_chunks_per_run` in the trusted base `.pr-rules.yml`.

For remote pull request reviews, rules are read from the PR's immutable base SHA rather than the contributor-controlled workspace. Finding severity is derived from these trusted rules. Malformed or schema-invalid LLM responses fail closed with exit code `2`; removed diff lines are included as unnumbered security context.

Old comments are removed only when both the hidden bot signature and the authenticated comment owner match. Without an override, `/user` resolves the token identity, so PATs are recognized automatically. Identity resolution falls back to `github-actions[bot]` only when `GITHUB_ACTIONS=true` and `/user` returns `403` or `404`. Custom GitHub App tokens must set the Action's optional `bot_login` input, or `PR_AUDITOR_BOT_LOGIN` outside the Action, to the App's bot login.

## Local Verification

After selecting a usage mode, run:

```bash
pr-auditor --diff-file tests/fixtures/01_hardcoded_secret.diff --dry-run
```

The fixtures also include `02_sql_injection.diff` and `03_clean_code.diff`. A finding at or above `fail_on_severity` returns exit code `1`; a completed review below that threshold returns `0`.

Use `pr-auditor --version` to verify the installed package version.

## Development

Install the development dependencies and run the test suite:

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
```

CI also verifies Python 3.10-3.13, Windows console behavior, package builds, installer syntax, and the Docker Action image.

## Release

1. Update `__version__` in `src/__init__.py` and add the release entry to `CHANGELOG.md`.
2. Add detailed GitHub Release notes at `docs/releases/vX.Y.Z.md`.
3. Commit and push the reviewed changes to `main`.
4. Create and push an annotated `vX.Y.Z` tag whose version matches the package.

The tag workflow runs the tests, verifies the tag against the package version, builds the wheel and source distribution, generates SHA256 checksums, and publishes the GitHub Release with the prepared notes and artifacts. All GitHub Actions used by the CI and release workflows are pinned to full commit SHAs.
