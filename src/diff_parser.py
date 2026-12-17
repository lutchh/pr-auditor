"""Parse unified Git diffs into line-numbered, LLM-friendly hunks."""

import fnmatch
import re
from dataclasses import dataclass


_HUNK_HEADER = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")
_TRUNCATION_MARKER = "... [truncated]"


@dataclass
class _Hunk:
    line_number: int
    lines: list[str]


def _is_ignored(file_path: str, ignore_patterns: list[str]) -> bool:
    """Match both full paths and basename-only glob patterns."""
    basename = file_path.rsplit("/", 1)[-1]

    for raw_pattern in ignore_patterns:
        pattern = raw_pattern.strip().replace("\\", "/")
        if not pattern:
            continue
        if fnmatch.fnmatchcase(file_path, pattern):
            return True
        if "/" not in pattern and fnmatch.fnmatchcase(basename, pattern):
            return True
        if pattern.endswith("/") and file_path.startswith(pattern):
            return True

    return False


def _truncate_hunks(hunks: list[dict], max_chars: int) -> list[dict]:
    """Apply one character budget across all hunks belonging to a file."""
    if sum(len(hunk["content"]) for hunk in hunks) <= max_chars:
        return hunks

    # Always retain the complete marker, even for an unusually small budget.
    if max_chars <= len(_TRUNCATION_MARKER):
        truncated = hunks[0].copy()
        truncated["content"] = _TRUNCATION_MARKER
        return [truncated]

    # Reserve room for a newline and the marker within the file budget.
    content_budget = max_chars - len(_TRUNCATION_MARKER) - 1
    result = []
    used_chars = 0

    for hunk in hunks:
        content = hunk["content"]
        remaining = content_budget - used_chars

        if len(content) <= remaining:
            result.append(hunk.copy())
            used_chars += len(content)
            continue

        # Avoid returning a partially numbered line whenever possible.
        prefix = content[: max(remaining, 0)]
        if "\n" in prefix:
            prefix = prefix[: prefix.rfind("\n")]
        else:
            prefix = ""

        if prefix:
            truncated = hunk.copy()
            truncated["content"] = prefix + "\n" + _TRUNCATION_MARKER
            result.append(truncated)
        elif result:
            result[-1]["content"] += "\n" + _TRUNCATION_MARKER
        else:
            truncated = hunk.copy()
            truncated["content"] = _TRUNCATION_MARKER
            result.append(truncated)
        break

    return result


def _piece_line_number(lines: list[str], fallback: int) -> int:
    """Use the first actual new-file line in a piece, or its tracked position."""
    for line in lines:
        match = re.match(r"^(\d+):", line)
        if match:
            return int(match.group(1))
    return fallback


def _chunk_file_result(file_result: dict, max_chars: int) -> list[dict]:
    """Split a parsed file into review chunks without discarding any lines."""
    pieces = []
    for hunk in file_result["hunks"]:
        if len(hunk["content"]) <= max_chars:
            pieces.append(hunk)
            continue

        piece_lines = []
        piece_length = 0
        next_new_line_number = hunk["line_number"]
        piece_fallback = next_new_line_number
        for line in hunk["content"].split("\n"):
            next_length = len(line) if not piece_lines else piece_length + 1 + len(line)
            if piece_lines and next_length > max_chars:
                pieces.append(
                    {
                        "line_number": _piece_line_number(piece_lines, piece_fallback),
                        "content": "\n".join(piece_lines),
                    }
                )
                piece_lines = []
                piece_length = 0
                piece_fallback = next_new_line_number

            piece_lines.append(line)
            piece_length = len(line) if len(piece_lines) == 1 else next_length
            match = re.match(r"^(\d+):", line)
            if match:
                next_new_line_number = int(match.group(1)) + 1

        if piece_lines:
            pieces.append(
                {
                    "line_number": _piece_line_number(piece_lines, piece_fallback),
                    "content": "\n".join(piece_lines),
                }
            )

    chunks = []
    current_chunk = []
    current_length = 0
    for piece in pieces:
        content_length = len(piece["content"])
        if current_chunk and current_length + content_length > max_chars:
            chunks.append(current_chunk)
            current_chunk = []
            current_length = 0
        current_chunk.append(piece)
        current_length += content_length
    if current_chunk:
        chunks.append(current_chunk)

    # A single unusually long line is kept intact rather than losing its location.
    return [
        {"file_path": file_result["file_path"], "hunks": chunk}
        for chunk in chunks
    ]


def _build_file_result(
    file_path: str | None,
    hunks: list[_Hunk],
    is_binary: bool,
    ignore_patterns: list[str],
) -> dict | None:
    if (
        not file_path
        or is_binary
        or _is_ignored(file_path, ignore_patterns)
    ):
        return None

    rendered_hunks = [
        {"line_number": hunk.line_number, "content": "\n".join(hunk.lines)}
        for hunk in hunks
        if hunk.lines
    ]
    if not rendered_hunks:
        return None

    return {"file_path": file_path, "hunks": rendered_hunks}


def _prepare_file_result(
    file_path: str | None,
    hunks: list[_Hunk],
    is_binary: bool,
    ignore_patterns: list[str],
    max_chars: int,
    chunk_output: bool,
) -> list[dict]:
    file_result = _build_file_result(
        file_path,
        hunks,
        is_binary,
        ignore_patterns,
    )
    if file_result is None:
        return []
    if chunk_output:
        return _chunk_file_result(file_result, max_chars)

    file_result["hunks"] = _truncate_hunks(file_result["hunks"], max_chars)
    return [file_result]


def _new_file_path(header: str) -> str:
    """Extract the destination path from a unified diff +++ header."""
    file_path = header[4:].split("\t", 1)[0]
    if file_path.startswith('"') and file_path.endswith('"'):
        file_path = file_path[1:-1]
    if file_path.startswith("b/"):
        file_path = file_path[2:]
    return file_path


def parse_diff(
    diff_text: str,
    ignore_patterns: list[str],
    max_chars: int,
    chunk_output: bool = False,
) -> list[dict]:
    """Parse a unified Git diff and return text-file hunks with new line numbers.

    Each returned hunk has a ``line_number`` for its first new-file line and a
    ``content`` string. Every content line starts with its actual new-file line
    number and retains its unified diff prefix, so additions remain identifiable.
    Removed lines are included without line numbers for security context and do
    not increment the new-file line counter. When ``chunk_output`` is true, large
    files are split across multiple entries with the same path and no lines are
    discarded. The default retains the legacy truncation behavior for compatibility.
    """
    files = []
    current_path = None
    current_hunks: list[_Hunk] = []
    current_hunk = None
    current_binary = False
    awaiting_path = True
    new_line_number = 0

    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            files.extend(
                _prepare_file_result(
                    current_path,
                    current_hunks,
                    current_binary,
                    ignore_patterns,
                    max_chars,
                    chunk_output,
                )
            )

            current_path = None
            current_hunks = []
            current_hunk = None
            current_binary = False
            awaiting_path = True
            continue

        if line.startswith("Binary files ") or line == "GIT binary patch":
            current_binary = True
            continue

        if awaiting_path and line.startswith("+++ "):
            destination = _new_file_path(line)
            current_path = None if destination == "/dev/null" else destination
            awaiting_path = False
            continue

        hunk_match = _HUNK_HEADER.match(line)
        if hunk_match and current_path is not None and not current_binary:
            new_line_number = int(hunk_match.group(1))
            current_hunk = _Hunk(line_number=new_line_number, lines=[])
            current_hunks.append(current_hunk)
            continue

        if current_hunk is None or current_binary:
            continue

        if line == "\\ No newline at end of file":
            continue

        diff_prefix = line[:1]
        if diff_prefix in {" ", "+"}:
            current_hunk.lines.append(f"{new_line_number}: {line}")
            new_line_number += 1
        elif diff_prefix == "-":
            # Keep old-file context without inventing a new-file line number.
            current_hunk.lines.append(f"     {line}")

    files.extend(
        _prepare_file_result(
            current_path,
            current_hunks,
            current_binary,
            ignore_patterns,
            max_chars,
            chunk_output,
        )
    )

    return files


if __name__ == "__main__":
    sample_diff = (
        "diff --git a/src/app.py b/src/app.py\n"
        "index 1111111..2222222 100644\n"
        "--- a/src/app.py\n"
        "+++ b/src/app.py\n"
        "@@ -1,3 +1,4 @@\n"
        " import os\n"
        "-TOKEN = os.getenv(\"TOKEN\")\n"
        "+TOKEN = \"not-a-real-token\"\n"
        "+print(TOKEN)\n"
        " print(\"ready\")\n"
        "@@ -8,2 +9,2 @@\n"
        " def main():\n"
        "-    print(\"old\")\n"
        "+    print(\"new\")\n"
        "diff --git a/old.py b/old.py\n"
        "deleted file mode 100644\n"
        "--- a/old.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-obsolete = True\n"
        "diff --git a/image.png b/image.png\n"
        "Binary files a/image.png and b/image.png differ\n"
        "diff --git a/yarn.lock b/yarn.lock\n"
        "--- a/yarn.lock\n"
        "+++ b/yarn.lock\n"
        "@@ -0,0 +1 @@\n"
        "+dependency@1.0.0\n"
    )

    parsed = parse_diff(sample_diff, ["*.lock", "*.png"], max_chars=8000)
    assert [item["file_path"] for item in parsed] == ["src/app.py"]
    assert parsed[0]["hunks"][0]["content"].splitlines() == [
        "1:  import os",
        '     -TOKEN = os.getenv("TOKEN")',
        '2: +TOKEN = "not-a-real-token"',
        "3: +print(TOKEN)",
        '4:  print("ready")',
    ]
    assert parsed[0]["hunks"][1]["line_number"] == 9
    assert '10: +    print("new")' in parsed[0]["hunks"][1]["content"]
    assert parse_diff(sample_diff, ["*.py", "*.lock", "*.png"], max_chars=8000) == []

    truncated = parse_diff(sample_diff, ["*.lock", "*.png"], max_chars=60)
    truncated_content = truncated[0]["hunks"][-1]["content"]
    assert truncated_content.endswith(_TRUNCATION_MARKER)
    assert sum(len(hunk["content"]) for hunk in truncated[0]["hunks"]) <= 60

    print("Diff parser self-test passed.")
