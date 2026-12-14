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

This example uses the `main` branch. For reproducible workflows, pin the action to a release tag or full commit SHA. Checkout is required so the action can read the repository's rules file.

The Docker Action supports `openai` and `ollama` providers. Subscription CLI mode is supported for local use only because the Action does not include interactive CLI tools or their credentials.

## Rules

Customize `.pr-rules.yml` with file ignore globs, a per-file character limit, a failure severity threshold, and project-specific rules. If the file is absent, safe default security rules are used.

For remote pull request reviews, rules are read from the PR's immutable base SHA rather than the contributor-controlled workspace. Finding severity is derived from these trusted rules. Malformed or schema-invalid LLM responses fail closed with exit code `2`; removed diff lines are included as unnumbered security context.

## Local Verification

After selecting a usage mode, run:

```bash
pr-auditor --diff-file tests/fixtures/01_hardcoded_secret.diff --dry-run
```

The fixtures also include `02_sql_injection.diff` and `03_clean_code.diff`. A finding at or above `fail_on_severity` returns exit code `1`; a completed review below that threshold returns `0`.
