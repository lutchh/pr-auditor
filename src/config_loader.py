"""Load and validate PR auditor rules from YAML."""

from copy import deepcopy
import logging
from pathlib import Path

import yaml


logger = logging.getLogger(__name__)
VALID_SEVERITIES = {"high", "medium", "low"}

DEFAULT_CONFIG = {
    "ignore_patterns": ["*.lock", "package-lock.json", "yarn.lock", "*.png", "dist/*"],
    "max_chars_per_file": 8000,
    "max_chunks_per_run": 100,
    "fail_on_severity": "high",
    "rules": [
        {
            "id": "no-hardcoded-secrets",
            "severity": "high",
            "description": "Do not commit API keys, passwords, tokens, or other secrets.",
        },
        {
            "id": "no-dynamic-sql",
            "severity": "high",
            "description": "Use parameterized queries instead of dynamically constructed SQL.",
        },
        {
            "id": "use-logger",
            "severity": "low",
            "description": "Use the project logger instead of print() for application output.",
        },
    ],
}


def _validate_config(config: dict) -> dict:
    if not isinstance(config, dict):
        raise ValueError("The rules configuration must be a YAML object.")

    validated = deepcopy(DEFAULT_CONFIG)
    for key in validated:
        if key in config:
            validated[key] = config[key]

    ignore_patterns = validated["ignore_patterns"]
    if not isinstance(ignore_patterns, list) or not all(
        isinstance(pattern, str) and pattern.strip() for pattern in ignore_patterns
    ):
        raise ValueError("ignore_patterns must be a list of non-empty strings.")

    max_chars = validated["max_chars_per_file"]
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars <= 0:
        raise ValueError("max_chars_per_file must be a positive integer.")

    max_chunks = validated["max_chunks_per_run"]
    if isinstance(max_chunks, bool) or not isinstance(max_chunks, int) or max_chunks <= 0:
        raise ValueError("max_chunks_per_run must be a positive integer.")

    fail_on_severity = validated["fail_on_severity"]
    if fail_on_severity not in VALID_SEVERITIES:
        raise ValueError("fail_on_severity must be one of: high, medium, low.")

    rules = validated["rules"]
    if not isinstance(rules, list) or not rules:
        raise ValueError("rules must be a non-empty list.")

    rule_ids = set()
    for index, rule in enumerate(rules):
        if not isinstance(rule, dict):
            raise ValueError(f"Rule at index {index} must be an object.")

        for field in ("id", "description"):
            if not isinstance(rule.get(field), str) or not rule[field].strip():
                raise ValueError(f"Rule at index {index} requires a non-empty {field}.")

        if rule.get("severity") not in VALID_SEVERITIES:
            raise ValueError(
                f"Rule '{rule['id']}' severity must be one of: high, medium, low."
            )
        if rule["id"] in rule_ids:
            raise ValueError(f"Duplicate rule id: {rule['id']}")
        rule_ids.add(rule["id"])

    return validated


def load_config_text(config_text: str | None, source: str = "configuration") -> dict:
    """Validate YAML text from a local file or a trusted remote revision."""
    if config_text is None:
        logger.warning("Rules file not found: %s. Using default security rules.", source)
        return deepcopy(DEFAULT_CONFIG)

    try:
        raw_config = yaml.safe_load(config_text)
    except yaml.YAMLError as exc:
        raise ValueError(f"Invalid YAML in configuration '{source}': {exc}") from exc

    try:
        return _validate_config(raw_config)
    except ValueError as exc:
        raise ValueError(f"Invalid configuration in '{source}': {exc}") from exc


def load_config(config_path: str | Path = ".pr-rules.yml") -> dict:
    """Load a local rules file, falling back to safe defaults when it is absent."""
    path = Path(config_path)
    try:
        config_text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.warning(
            "Configuration file not found: %s. Using default security rules.", path
        )
        return deepcopy(DEFAULT_CONFIG)
    return load_config_text(config_text, source=str(path))
