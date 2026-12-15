"""Input validation, create-only output safety, redaction, and safe subprocess environment."""

from __future__ import annotations

import hashlib
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from mcpshimkit.errors import BlockedError, UnableError

MAX_INPUT_BYTES = 16 * 1024 * 1024  # 16 MiB hard cap for offline JSON/catalog files

BASELINE_SAFE_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "COMSPEC",
    "WINDIR",
    "PATHEXT",
    "TEMP",
    "TMP",
    "TMPDIR",
    "LANG",
    "LC_ALL",
    "PYTHONUTF8",
    "PYTHONIOENCODING",
)

_ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

_REDACTION_PATTERNS: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "windows_user_path",
        re.compile(r"(?i)[A-Za-z]:\\Users\\[^\\\s\"',;<>|]+"),
        "<REDACTED_USER_PATH>",
    ),
    (
        "windows_user_path_posix",
        re.compile(r"(?i)[A-Za-z]:/Users/[^/\s\"',;<>|]+"),
        "<REDACTED_USER_PATH>",
    ),
    (
        "macos_user_path",
        re.compile(r"/Users/[^/\s\"',;<>|]+"),
        "<REDACTED_USER_PATH>",
    ),
    (
        "linux_user_path",
        re.compile(r"/home/[^/\s\"',;<>|]+"),
        "<REDACTED_USER_PATH>",
    ),
    (
        "secret_github_pat",
        re.compile(r"\bgithub_pat_[A-Za-z0-9_]{6,}\b"),
        "<REDACTED_SECRET>",
    ),
    (
        "secret_github_classic",
        re.compile(r"\bghp_[A-Za-z0-9_]{6,}\b"),
        "<REDACTED_SECRET>",
    ),
    (
        "secret_sk_prefix",
        re.compile(r"\bsk-[A-Za-z0-9._-]{8,}\b"),
        "<REDACTED_SECRET>",
    ),
    (
        "secret_aws_akia",
        re.compile(r"\bAKIA[0-9A-Z]{8,}\b"),
        "<REDACTED_SECRET>",
    ),
    (
        "secret_google_aiza",
        re.compile(r"\bAIza[0-9A-Za-z_-]{8,}\b"),
        "<REDACTED_SECRET>",
    ),
)


@dataclass
class RedactionReport:
    """Summary of redactions applied to text or structured data."""

    total_redactions: int = 0
    counts_by_category: dict[str, int] = field(default_factory=dict)

    def record(self, category: str, count: int) -> None:
        if count <= 0:
            return
        self.total_redactions += count
        self.counts_by_category[category] = self.counts_by_category.get(category, 0) + count

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_redactions": self.total_redactions,
            "counts_by_category": dict(sorted(self.counts_by_category.items())),
        }


def redact_text(text: str, report: RedactionReport | None = None) -> tuple[str, RedactionReport]:
    """Redact host user paths and common secret prefixes from text."""
    rep = report if report is not None else RedactionReport()
    redacted = text
    for category, pattern, replacement in _REDACTION_PATTERNS:
        redacted, n = pattern.subn(replacement, redacted)
        if n:
            rep.record(category, n)
    return redacted, rep


def redact_data(value: Any, report: RedactionReport | None = None) -> tuple[Any, RedactionReport]:
    """Recursively redact strings inside JSON-compatible Python data structures."""
    rep = report if report is not None else RedactionReport()
    if isinstance(value, str):
        cleaned, _ = redact_text(value, rep)
        return cleaned, rep
    if isinstance(value, list):
        return [redact_data(item, rep)[0] for item in value], rep
    if isinstance(value, dict):
        out: dict[Any, Any] = {}
        for k, v in value.items():
            rk = redact_text(k, rep)[0] if isinstance(k, str) else k
            out[rk] = redact_data(v, rep)[0]
        return out, rep
    return value, rep


def check_not_symlink(path: Path, label: str = "path") -> None:
    """Reject symbolic links explicitly."""
    if os.path.islink(path):
        raise UnableError(
            "E_SYMLINK_REJECTED",
            f"Refusing symlink for {label}: {path}",
        )


def read_text_file(path: Path, max_bytes: int = MAX_INPUT_BYTES, label: str = "input") -> tuple[bytes, str]:
    """Read a regular UTF-8 file safely (no symlinks, bounded size)."""
    check_not_symlink(path, label=label)
    if not path.exists():
        raise UnableError("E_INPUT_NOT_FOUND", f"Input file not found: {path}")
    if not path.is_file():
        raise UnableError("E_INPUT_NOT_FILE", f"Input path is not a regular file: {path}")

    size = path.stat().st_size
    if size > max_bytes:
        raise UnableError(
            "E_INPUT_TOO_LARGE",
            f"Input file exceeds {max_bytes} byte safety limit ({size} bytes): {path}",
        )

    try:
        raw_bytes = path.read_bytes()
    except OSError as exc:
        raise UnableError("E_INPUT_READ_FAILED", f"Failed to read {path}: {exc}") from exc

    try:
        raw_text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UnableError("E_INPUT_NOT_UTF8", f"Input file is not valid UTF-8: {path}") from exc

    return raw_bytes, raw_text


def read_json_file(path: Path, max_bytes: int = MAX_INPUT_BYTES, label: str = "JSON input") -> tuple[Any, bytes, str, str]:
    """Read and parse a UTF-8 JSON file, returning (data, raw_bytes, raw_text, sha256_hex)."""
    raw_bytes, raw_text = read_text_file(path, max_bytes=max_bytes, label=label)
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise UnableError(
            "E_MALFORMED_JSON",
            f"Malformed JSON in {path} at line {exc.lineno}, column {exc.colno}: {exc.msg}",
        ) from exc
    digest = hashlib.sha256(raw_bytes).hexdigest()
    return data, raw_bytes, raw_text, digest


def write_create_only_file(path: Path, content: str, executable: bool = False) -> Path:
    """Atomically write a brand-new UTF-8 file; refuses existing files or symlinks."""
    check_not_symlink(path, label="output file")
    if os.path.lexists(path):
        raise UnableError(
            "E_OUTPUT_EXISTS",
            f"Refusing to overwrite existing output path: {path}",
        )

    parent = path.parent
    if os.path.islink(parent):
        raise UnableError(
            "E_SYMLINK_REJECTED",
            f"Refusing symlink parent directory: {parent}",
        )
    if parent.exists() and not parent.is_dir():
        raise UnableError(
            "E_OUTPUT_PARENT_INVALID",
            f"Output parent exists and is not a directory: {parent}",
        )
    parent.mkdir(parents=True, exist_ok=True)

    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    if hasattr(os, "O_BINARY"):
        flags |= os.O_BINARY
    mode = 0o755 if executable else 0o644
    try:
        fd = os.open(str(path), flags, mode)
    except FileExistsError as exc:
        raise UnableError(
            "E_OUTPUT_EXISTS",
            f"Refusing to overwrite existing output path: {path}",
        ) from exc
    except OSError as exc:
        raise UnableError("E_OUTPUT_WRITE_FAILED", f"Failed to create {path}: {exc}") from exc

    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content.encode("utf-8"))
    except OSError as exc:
        raise UnableError("E_OUTPUT_WRITE_FAILED", f"Failed to write {path}: {exc}") from exc

    if executable and os.name != "nt":
        try:
            os.chmod(path, 0o755)
        except OSError:
            pass
    return path


def create_output_dir(path: Path) -> Path:
    """Create a brand-new output directory; refuses symlinks or any existing file/directory."""
    check_not_symlink(path, label="output directory")
    if os.path.lexists(path):
        raise UnableError(
            "E_OUTPUT_EXISTS",
            f"Refusing to write into existing output target: {path}",
        )
    parent = path.parent
    if os.path.islink(parent):
        raise UnableError(
            "E_SYMLINK_REJECTED",
            f"Refusing symlink parent directory: {parent}",
        )
    try:
        path.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise UnableError(
            "E_OUTPUT_EXISTS",
            f"Refusing to write into existing output target: {path}",
        ) from exc
    except OSError as exc:
        raise UnableError("E_OUTPUT_CREATE_FAILED", f"Failed to create directory {path}: {exc}") from exc
    return path


def write_overflow_file(overflow_dir: Path, tool_name: str, redacted_content: str) -> Path:
    """Create a brand-new overflow file inside overflow_dir without overwriting existing files."""
    check_not_symlink(overflow_dir, label="overflow directory")
    if overflow_dir.exists() and not overflow_dir.is_dir():
        raise UnableError(
            "E_OUTPUT_EXISTS",
            f"Overflow target exists and is not a directory: {overflow_dir}",
        )
    if not overflow_dir.exists():
        create_output_dir(overflow_dir)

    safe_tool = re.sub(r"[^A-Za-z0-9_.-]+", "_", tool_name).strip("_") or "tool"
    content_hash = hashlib.sha256(redacted_content.encode("utf-8")).hexdigest()[:12]
    base_name = f"overflow-{safe_tool}-{content_hash}"
    candidate = overflow_dir / f"{base_name}.txt"
    suffix = 1
    while os.path.lexists(candidate):
        candidate = overflow_dir / f"{base_name}-{suffix}.txt"
        suffix += 1
    return write_create_only_file(candidate, redacted_content)


def build_safe_env(
    allow_env: list[str] | tuple[str, ...] | None = None,
    policy_allowlist: list[str] | tuple[str, ...] | None = None,
    source_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """Construct a minimal subprocess environment with explicit allowlist enforcement."""
    src = os.environ if source_env is None else source_env
    safe_env: dict[str, str] = {}

    # Preserve baseline OS keys required to spawn binaries cleanly
    for key in BASELINE_SAFE_ENV_KEYS:
        if key in src:
            safe_env[key] = src[key]

    allowed_policy_set = set(policy_allowlist) if policy_allowlist is not None else None

    for var in allow_env or ():
        if not _ENV_NAME_RE.match(var):
            raise BlockedError(
                "E_DISALLOWED_ENV",
                f"Disallowed or invalid environment variable name in --allow-env: {var!r}",
            )
        if allowed_policy_set is not None and var not in allowed_policy_set:
            raise BlockedError(
                "E_DISALLOWED_ENV",
                f"Environment variable {var!r} is not permitted by manifest safe_env_allowlist.",
            )
        if var in src:
            safe_env[var] = src[var]

    return safe_env
