
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import fnmatch
import json
import os
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Iterable, Sequence


REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLS_DIR = REPO_ROOT / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

try:
    from . import job_queue
except ImportError:
    import job_queue

import firm_profile

DEFAULT_RETENTION_DAYS = 30
GIT_LOCATION_ENV_VARS = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_NAMESPACE",
    "GIT_PREFIX",
)
DEFAULT_CLEANUP_ROOTS = ("tmp", "artifacts")
PROTECTED_KEEP_NAMES = {".gitkeep"}
ALLOWED_CLEANUP_TOP_LEVELS = {"tmp", "artifacts"}

SENSITIVE_TRACKED_EXTENSIONS = {
    ".bacpac",
    ".bak",
    ".bmp",
    ".csv",
    ".db",
    ".doc",
    ".docm",
    ".docx",
    ".gif",
    ".heic",
    ".jpeg",
    ".jpg",
    ".mp3",
    ".mp4",
    ".pdf",
    ".png",
    ".sqlite",
    ".sqlite3",
    ".tar",
    ".tgz",
    ".wav",
    ".xls",
    ".xlsm",
    ".xlsx",
    ".zip",
}

SENSITIVE_EXTENSION_ALLOW_GLOBS = (
    "templates/**",
    "context/brand/**",
    "clients/.gitkeep",
    "tmp/.gitkeep",
    "artifacts/.gitkeep",
)

CONTENT_SKIP_GLOBS = (
    "context/courts-data.json",
)

TEXT_EXTENSIONS = {
    "",
    ".cfg",
    ".css",
    ".eml",
    ".env",
    ".example",
    ".html",
    ".ini",
    ".js",
    ".json",
    ".md",
    ".py",
    ".sh",
    ".sql",
    ".toml",
    ".txt",
    ".yaml",
    ".yml",
}

PERSONAL_EMAIL_DOMAINS = {
    "aol.com",
    "btinternet.com",
    "gmail.com",
    "googlemail.com",
    "hotmail.co.uk",
    "hotmail.com",
    "icloud.com",
    "live.co.uk",
    "live.com",
    "me.com",
    "msn.com",
    "outlook.co.uk",
    "outlook.com",
    "proton.me",
    "protonmail.com",
    "yahoo.co.uk",
    "yahoo.com",
}

PUBLIC_OR_SAFE_EMAIL_DOMAINS = {
    "lab-two.example",
    "lab-four.example",
    "lab-three.example",
    "referralpartner.org.uk",
    "example.com",
    "example.net",
    "example.org",
    "example.test",
    "process-server.example",
    "partner.example",
    "lab-one.example",
    "charity.example",
}

PUBLIC_OR_SAFE_EMAIL_DOMAINS |= set(firm_profile.load_profile().mail_domains) | set(firm_profile.load_profile().instructed_chambers_domains)

EMAIL_RE = re.compile(r"\b[A-Z0-9._%+-]+@([A-Z0-9.-]+\.[A-Z]{2,})\b(?!:)", re.IGNORECASE)
POSTCODE_RE = re.compile(
    r"\b(?:GIR 0AA|[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2})\b",
    re.IGNORECASE,
)
DOB_RE = re.compile(r"\b(?:dob|date of birth|born)\b.{0,40}\b\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b", re.IGNORECASE)
BANK_DETAIL_RE = re.compile(
    r"\b(?:sort\s*code|account\s*(?:number|no\.?))\b.{0,80}"
    r"(?:\b\d{2}[- ]?\d{2}[- ]?\d{2}\b|\b\d{8}\b)",
    re.IGNORECASE,
)
PRIVATE_KEY_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
SECRET_LITERAL_RE = re.compile(
    r"\b(?:api[_-]?key|client[_-]?secret|access[_-]?token|refresh[_-]?token|password)\b"
    r"\s*[:=]\s*['\"]([A-Za-z0-9_./+=:-]{24,})['\"]",
    re.IGNORECASE,
)
AZURE_CONNECTION_RE = re.compile(
    r"\b(?:AccountKey|SharedAccessKey|Password|Pwd)\s*=\s*[^;\s]{12,}",
    re.IGNORECASE,
)

DEFAULT_RETIRED_TERMS = (
    "Contingency Certificate",
    "contingency certificate",
    "bad Legal Aid draft",
    "AI PROCESSED",
    "processed category",
)

NEGATIVE_RULE_RE = re.compile(r"\b(?:do not|don't|must not|never|avoid|forbidden|blocked|do\s+n't)\b", re.IGNORECASE)
STALE_HINT_RE = re.compile(r"\b(?:bad|retired|deprecated|obsolete|superseded)\b", re.IGNORECASE)
POWERSHELL_RE = re.compile(r"\b(?:PowerShell|pwsh|\.ps1)\b", re.IGNORECASE)
BUNDLE_RETIRED_RE = re.compile(r"\b(?:C#|\.NET|csproj|BundleTool\.exe|legacy)\b", re.IGNORECASE)
MEMORY_SHAPED_DATE_RE = re.compile(r"\b(?:19|20)\d{2}-\d{2}-\d{2}\b")
MEMORY_SHAPED_INCIDENT_RE = re.compile(
    r"\b(?:regressed|regression|re-?occurred|recurred|found again|fixed on|"
    r"broke|broken|caused an outage|went down|stopped working|discovered on|incident)\b",
    re.IGNORECASE,
)
HARDCODED_REPO_PATH_RE = re.compile(r"(?:/root|/home/[\w.-]+)/caseforge-automation(?![\w-])")
HARDCODED_PATH_CODE_EXTENSIONS = {".py", ".sh", ".service", ".conf", ".yml", ".yaml", ".toml"}
HARDCODED_PATH_TEMPLATE_DIR_PREFIXES = ("deploy/systemd/", "tools/caseforge-logrotate.conf")

MODEL_POLICY_DRIFT_RE = re.compile("claude" + "-sonnet-4" + r"[\w.-]*")
MODEL_POLICY_DRIFT_CODE_EXTENSIONS = {".py", ".sh", ".md"}
MODEL_POLICY_DRIFT_EXCLUDE_PREFIXES = ("tests/",)

ZERO_BYTE_ALLOWLIST_NAMES = {".gitkeep", "__init__.py"}

DEFAULT_AGENTS_LINE_THRESHOLD = 180
AGENT_AUTHORITY_CLAIM_RE = re.compile(
    r"\b(?:single source of truth|source-of-truth|master policy|policy authority|standing policy file)\b",
    re.IGNORECASE,
)
README_AGENT_RULE_SURFACE_RE = re.compile(
    r"\b(?:agent|draft|drafting|filing|live matter|onedrive|azure sql|graph|startup|workflow|casework)\b",
    re.IGNORECASE,
)
RULE_WORD_RE = re.compile(r"\b(?:must|should|do not|don't|never|always|prefer|use)\b", re.IGNORECASE)


@dataclass(frozen=True)
class MaintenanceIssue:
    issue_type: str
    severity: str
    path: str
    message: str
    suggested_action: str
    line: int | None = None
    evidence: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class CleanupCandidate:
    path: str
    kind: str
    age_days: float
    size_bytes: int
    mtime_utc: str
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def iso_z(value: dt.datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _normalise_repo_root(repo_root: str | Path | None = None) -> Path:
    return Path(repo_root or REPO_ROOT).resolve()


def _rel(path: Path, root: Path) -> str:
    root_resolved = root.resolve()
    try:
        return path.resolve().relative_to(root_resolved).as_posix()
    except ValueError:
        pass
    lexical = Path(os.path.normpath(os.path.abspath(path)))
    for base in (root_resolved, Path(os.path.normpath(os.path.abspath(root)))):
        try:
            return lexical.relative_to(base).as_posix()
        except ValueError:
            continue
    raise ValueError(f"{path} is not under {root}")


def _symlinked_component(root: Path, rel: Path) -> Path | None:
    current = root
    for part in rel.parts:
        current = current / part
        if current.is_symlink():
            return current
    return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _matches_any(path: str, patterns: Sequence[str]) -> bool:
    return any(fnmatch.fnmatch(path, pattern) for pattern in patterns)


def _candidate_from_path(path: Path, root: Path, kind: str, now: dt.datetime, reason: str) -> CleanupCandidate:
    stat = path.stat()
    mtime = dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc)
    size = stat.st_size if path.is_file() else 0
    return CleanupCandidate(
        path=_rel(path, root),
        kind=kind,
        age_days=round((now - mtime).total_seconds() / 86400, 2),
        size_bytes=int(size),
        mtime_utc=iso_z(mtime),
        reason=reason,
    )


def _normalise_cleanup_targets(
    repo_root: Path,
    roots: Sequence[str] | None,
    skipped: list[dict[str, str]] | None = None,
) -> tuple[list[Path], list[str]]:
    warnings: list[str] = []
    targets: list[Path] = []
    for raw in roots or DEFAULT_CLEANUP_ROOTS:
        rel = Path(str(raw or "").strip())
        if not rel.parts or rel.is_absolute() or ".." in rel.parts:
            warnings.append(f"Rejected cleanup root outside repo-relative tmp/artifacts scope: {raw}")
            continue
        if rel.parts[0] not in ALLOWED_CLEANUP_TOP_LEVELS:
            warnings.append(f"Rejected cleanup root outside tmp/artifacts scope: {raw}")
            continue
        link = _symlinked_component(repo_root, rel)
        if link is not None:
            if skipped is not None:
                skipped.append({
                    "path": link.relative_to(repo_root).as_posix(),
                    "reason": "symlink cleanup root skipped (not followed)",
                })
            continue
        target = repo_root / rel
        allowed_top = repo_root / rel.parts[0]
        if not _is_under(target, allowed_top):
            warnings.append(f"Rejected cleanup root that escaped allowed top-level: {raw}")
            continue
        targets.append(target)
    return targets, warnings


def scan_cleanup(
    *,
    repo_root: str | Path | None = None,
    roots: Sequence[str] | None = None,
    older_than_days: int = DEFAULT_RETENTION_DAYS,
    delete: bool = False,
    now: dt.datetime | None = None,
) -> dict[str, Any]:

    root = _normalise_repo_root(repo_root)
    current = now or utc_now()
    cutoff = current - dt.timedelta(days=max(0, int(older_than_days)))
    candidates: list[CleanupCandidate] = []
    skipped: list[dict[str, str]] = []
    targets, warnings = _normalise_cleanup_targets(root, roots, skipped)

    for target in targets:
        if not target.exists():
            continue
        for dirpath, dirnames, filenames in os.walk(target, topdown=False, followlinks=False):
            current_dir = Path(dirpath)
            for filename in filenames:
                path = current_dir / filename
                rel = _rel(path, root)
                if filename in PROTECTED_KEEP_NAMES:
                    continue
                if path.is_symlink():
                    skipped.append({"path": rel, "reason": "symlink skipped"})
                    continue
                try:
                    mtime = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc)
                except OSError as exc:
                    skipped.append({"path": rel, "reason": f"stat failed: {exc}"})
                    continue
                if mtime <= cutoff:
                    candidates.append(
                        _candidate_from_path(
                            path,
                            root,
                            "file",
                            current,
                            f"file older than {older_than_days} days",
                        )
                    )
            for dirname in dirnames:
                path = current_dir / dirname
                if path == target or path.name in PROTECTED_KEEP_NAMES:
                    continue
                rel = _rel(path, root)
                if path.is_symlink():
                    skipped.append({"path": rel, "reason": "symlink directory skipped"})
                    continue
                try:
                    mtime = dt.datetime.fromtimestamp(path.stat().st_mtime, dt.timezone.utc)
                    is_empty = not any(path.iterdir())
                except OSError as exc:
                    skipped.append({"path": rel, "reason": f"directory check failed: {exc}"})
                    continue
                if is_empty and mtime <= cutoff:
                    candidates.append(
                        _candidate_from_path(
                            path,
                            root,
                            "empty_dir",
                            current,
                            f"empty directory older than {older_than_days} days",
                        )
                    )

    deleted: list[dict[str, str]] = []
    delete_errors: list[dict[str, str]] = []
    if delete:
        for candidate in sorted(candidates, key=lambda item: (0 if item.kind == "file" else 1, -item.path.count("/"))):
            path = (root / candidate.path).resolve()
            if not any(_is_under(path, target) for target in targets):
                delete_errors.append({"path": candidate.path, "error": "candidate escaped cleanup target"})
                continue
            try:
                if path.is_symlink():
                    delete_errors.append({"path": candidate.path, "error": "symlink refused"})
                elif candidate.kind == "file" and path.is_file():
                    path.unlink()
                    deleted.append({"path": candidate.path, "kind": candidate.kind})
                elif candidate.kind == "empty_dir" and path.is_dir():
                    path.rmdir()
                    deleted.append({"path": candidate.path, "kind": candidate.kind})
            except OSError as exc:
                delete_errors.append({"path": candidate.path, "error": str(exc)})

    return {
        "worker": "repo-cleanup",
        "mode": "delete" if delete else "preview",
        "repo_root": str(root),
        "retention_days": int(older_than_days),
        "roots": [_rel(target, root) for target in targets],
        "candidate_count": len(candidates),
        "candidate_bytes": sum(item.size_bytes for item in candidates),
        "candidates": [item.to_dict() for item in candidates],
        "deleted_count": len(deleted),
        "deleted": deleted,
        "skipped": skipped,
        "warnings": warnings,
        "errors": delete_errors,
    }


def _git_subprocess_env() -> dict[str, str]:

    env = os.environ.copy()
    for name in GIT_LOCATION_ENV_VARS:
        env.pop(name, None)
    return env


def git_paths(repo_root: str | Path | None = None, *, include_untracked: bool = False) -> list[str]:
    root = _normalise_repo_root(repo_root)
    commands = [["git", "-C", str(root), "ls-files", "-z"]]
    if include_untracked:
        commands.append(["git", "-C", str(root), "ls-files", "--others", "--exclude-standard", "-z"])
    env = _git_subprocess_env()
    paths: list[str] = []
    for command in commands:
        proc = subprocess.run(command, check=True, capture_output=True, env=env, timeout=300)
        paths.extend(item.decode("utf-8") for item in proc.stdout.split(b"\0") if item)
    seen: set[str] = set()
    unique: list[str] = []
    for path in paths:
        if path in seen:
            continue
        seen.add(path)
        unique.append(path)
    return unique


def _safe_text_lines(path: Path, max_bytes: int) -> list[str] | None:
    try:
        if path.stat().st_size > max_bytes:
            return None
        sample = path.read_bytes()
    except OSError:
        return None
    if b"\0" in sample[:4096]:
        return None
    try:
        text = sample.decode("utf-8")
    except UnicodeDecodeError:
        text = sample.decode("utf-8", errors="ignore")
    return text.splitlines()


def _email_domain_is_safe(domain: str) -> bool:
    domain = domain.lower().strip(".")
    return (
        domain in PUBLIC_OR_SAFE_EMAIL_DOMAINS
        or domain.endswith(".gov.uk")
        or domain.endswith(".justice.gov.uk")
        or domain.endswith(".nhs.uk")
    )


def _line_looks_like_placeholder_or_code(line: str) -> bool:
    placeholder_tokens = (
        "<",
        ">",
        "${",
        "{",
        "}",
        "os.getenv",
        ".get(",
        "getpass.",
        "_prompt_password",
        "hashpw(",
        "_toml_string(",
        "argparse.",
        "args.",
    )
    return any(token in line for token in placeholder_tokens)


def _line_looks_like_example(line: str) -> bool:
    lowered = line.lower()
    return any(
        token in lowered
        for token in (
            "example",
            "e.g.",
            "usually",
            "--court-postcode",
            "sw1a 1aa",
            "example family law solicitors",
            "example street",
            "zz99 9zz",
        )
    )


def _path_issue_for_tracked_file(rel_path: str) -> list[MaintenanceIssue]:
    issues: list[MaintenanceIssue] = []
    parts = Path(rel_path).parts
    suffix = Path(rel_path).suffix.lower()
    if parts and parts[0] in {"tmp", "artifacts"} and Path(rel_path).name not in PROTECTED_KEEP_NAMES:
        issues.append(
            MaintenanceIssue(
                issue_type="tracked_scratch_file",
                severity="high",
                path=rel_path,
                message="A disposable tmp/artifacts path is tracked by git.",
                suggested_action="Review the file, move any reusable generic code into tools/, then remove the scratch path from git.",
            )
        )
    if (
        parts
        and parts[0] in {".secrets", "telemetry", "ops", "clients"}
        and Path(rel_path).name not in PROTECTED_KEEP_NAMES | {"README.md"}
    ):
        issues.append(
            MaintenanceIssue(
                issue_type="tracked_high_risk_runtime_path",
                severity="critical",
                path=rel_path,
                message="A high-risk runtime/client-data path is tracked by git.",
                suggested_action="Stop and remove this path from git after confirming no required source file lives there.",
            )
        )
    if "Clients Live Files" in rel_path or "Company_Data" in rel_path:
        issues.append(
            MaintenanceIssue(
                issue_type="tracked_live_matter_path",
                severity="critical",
                path=rel_path,
                message="A path that looks like live matter storage is tracked by git.",
                suggested_action="Remove live matter data from the repo and keep it in Graph-backed OneDrive only.",
            )
        )
    if suffix in SENSITIVE_TRACKED_EXTENSIONS and not _matches_any(rel_path, SENSITIVE_EXTENSION_ALLOW_GLOBS):
        issues.append(
            MaintenanceIssue(
                issue_type="tracked_sensitive_extension",
                severity="high",
                path=rel_path,
                message=f"A tracked {suffix} file may contain client or case material.",
                suggested_action="Confirm it is not client material; if it is, remove it from git and retain only in the authorised live store.",
            )
        )
    return issues


def scan_pii(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
    max_bytes: int = 1_000_000,
) -> dict[str, Any]:

    root = _normalise_repo_root(repo_root)
    checked_paths = list(paths) if paths is not None else git_paths(root, include_untracked=include_untracked)
    issues: list[MaintenanceIssue] = []
    for rel_path in checked_paths:
        rel_path = rel_path.replace("\\", "/")
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or not path.exists() or path.is_dir():
            continue
        issues.extend(_path_issue_for_tracked_file(rel_path))
        if _matches_any(rel_path, CONTENT_SKIP_GLOBS):
            continue
        if Path(rel_path).suffix.lower() not in TEXT_EXTENSIONS:
            continue
        lines = _safe_text_lines(path, max_bytes)
        if lines is None:
            continue
        is_test_fixture = rel_path.startswith("tests/")
        for line_no, line in enumerate(lines, 1):
            if PRIVATE_KEY_RE.search(line):
                issues.append(
                    MaintenanceIssue(
                        issue_type="private_key_literal",
                        severity="critical",
                        path=rel_path,
                        line=line_no,
                        evidence="private key marker",
                        message="A private-key marker appears in tracked text.",
                        suggested_action="Remove the key from git and rotate it if it was ever live.",
                    )
                )
            has_secret_literal = bool(SECRET_LITERAL_RE.search(line) or AZURE_CONNECTION_RE.search(line))
            if has_secret_literal and not _line_looks_like_placeholder_or_code(line):
                issues.append(
                    MaintenanceIssue(
                        issue_type="secret_literal",
                        severity="critical",
                        path=rel_path,
                        line=line_no,
                        evidence="credential-looking literal",
                        message="A credential-looking literal appears in tracked text.",
                        suggested_action="Remove the value from git and rotate the credential if it was ever live.",
                    )
                )
            if is_test_fixture:
                continue
            if BANK_DETAIL_RE.search(line) and not _line_looks_like_example(line):
                issues.append(
                    MaintenanceIssue(
                        issue_type="bank_detail",
                        severity="critical",
                        path=rel_path,
                        line=line_no,
                        evidence="bank-detail pattern",
                        message="A bank-detail pattern appears in tracked text.",
                        suggested_action="Remove client financial data from git and keep it only in authorised case systems.",
                    )
                )
            if DOB_RE.search(line) and not _line_looks_like_example(line):
                issues.append(
                    MaintenanceIssue(
                        issue_type="date_of_birth",
                        severity="high",
                        path=rel_path,
                        line=line_no,
                        evidence="DOB/date pattern",
                        message="A date-of-birth pattern appears in tracked text.",
                        suggested_action="Check whether this is real client PII; remove it from git if so.",
                    )
                )
            if (
                POSTCODE_RE.search(line)
                and re.search(r"\b(?:client|applicant|respondent|address|postcode|c8)\b", line, re.IGNORECASE)
                and not _line_looks_like_example(line)
            ):
                issues.append(
                    MaintenanceIssue(
                        issue_type="address_or_postcode",
                        severity="medium",
                        path=rel_path,
                        line=line_no,
                        evidence="postcode near person/address wording",
                        message="A postcode appears near person/address wording in tracked text.",
                        suggested_action="Check whether this is real matter address data; remove it from git if so.",
                    )
                )
            for email_match in EMAIL_RE.finditer(line):
                domain = email_match.group(1).lower()
                if domain in PERSONAL_EMAIL_DOMAINS or not _email_domain_is_safe(domain):
                    issues.append(
                        MaintenanceIssue(
                            issue_type="personal_email",
                            severity="medium",
                            path=rel_path,
                            line=line_no,
                            evidence=f"email domain: {domain}",
                            message="A non-approved email domain appears in tracked text.",
                            suggested_action="Check whether this is a real client or third-party email address; remove client PII from git.",
                        )
                    )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path, item.line or 0, item.issue_type))
    return {
        "worker": "repo-pii-scan",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "path_count": len(checked_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


def scan_hardcoded_paths(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
    max_bytes: int = 1_000_000,
) -> dict[str, Any]:

    root = _normalise_repo_root(repo_root)
    checked_paths = list(paths) if paths is not None else git_paths(root, include_untracked=include_untracked)
    issues: list[MaintenanceIssue] = []
    for rel_path in checked_paths:
        rel_path = rel_path.replace("\\", "/")
        if Path(rel_path).suffix.lower() not in HARDCODED_PATH_CODE_EXTENSIONS:
            continue
        if rel_path.startswith("tests/") or rel_path.startswith(HARDCODED_PATH_TEMPLATE_DIR_PREFIXES):
            continue
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or not path.exists() or path.is_dir():
            continue
        lines = _safe_text_lines(path, max_bytes)
        if lines is None:
            continue
        for line_no, line in enumerate(lines, 1):
            if line.strip().startswith("#"):
                continue
            if "hardcoded-path-ok:" in line:
                continue
            match = HARDCODED_REPO_PATH_RE.search(line)
            if match:
                issues.append(
                    MaintenanceIssue(
                        issue_type="hardcoded_repo_path",
                        severity="high",
                        path=rel_path,
                        line=line_no,
                        evidence=match.group(0),
                        message="A hardcoded absolute repo-root path appears in a script/hook — breaks on any checkout at a different path.",
                        suggested_action="Resolve dynamically: $CLAUDE_PROJECT_DIR in settings.json, Path(__file__).resolve()... in Python, or `git rev-parse --show-toplevel` in shell.",
                    )
                )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path, item.line or 0))
    return {
        "worker": "repo-hardcoded-path-scan",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "path_count": len(checked_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


RUNTIME_SCRIPT_PATH_RE = re.compile(
    r'\b(TOOLS_DIR|_TOOLS_DIR|REPO_ROOT|_REPO_ROOT)\s*/\s*((?:"[^"]+"\s*/\s*)*"[^"]+\.(?:py|sh))"'
)


def scan_missing_script_paths(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
    max_bytes: int = 1_000_000,
) -> dict[str, Any]:
    root = _normalise_repo_root(repo_root)
    checked_paths = list(paths) if paths is not None else git_paths(root, include_untracked=include_untracked)
    issues: list[MaintenanceIssue] = []
    for rel_path in checked_paths:
        rel_path = rel_path.replace("\\", "/")
        if Path(rel_path).suffix.lower() != ".py":
            continue
        if rel_path.startswith("tests/"):
            continue
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or not path.exists() or path.is_dir():
            continue
        lines = _safe_text_lines(path, max_bytes)
        if lines is None:
            continue
        for line_no, line in enumerate(lines, 1):
            if line.strip().startswith("#"):
                continue
            for match in RUNTIME_SCRIPT_PATH_RE.finditer(line):
                anchor = match.group(1)
                segments = re.findall(r'"([^"]+)"', match.group(2) + '"')
                if not segments:
                    continue
                base = ("tools",) if "TOOLS_DIR" in anchor else ()
                target_rel = Path(*base, *segments)
                if (root / target_rel).exists():
                    continue
                issues.append(
                    MaintenanceIssue(
                        issue_type="missing_script_path",
                        severity="high",
                        path=rel_path,
                        line=line_no,
                        evidence=match.group(0),
                        message=f"A script path built at run time points at {target_rel}, which does not exist — the caller fails only when that code path runs.",
                        suggested_action=f"Find where {segments[-1]} actually lives and correct the path segments.",
                    )
                )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path, item.line or 0))
    return {
        "worker": "repo-missing-script-path-scan",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "path_count": len(checked_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


def scan_model_policy_drift(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
    max_bytes: int = 1_000_000,
) -> dict[str, Any]:
    root = _normalise_repo_root(repo_root)
    checked_paths = list(paths) if paths is not None else git_paths(root, include_untracked=include_untracked)
    issues: list[MaintenanceIssue] = []
    for rel_path in checked_paths:
        rel_path = rel_path.replace("\\", "/")
        if Path(rel_path).suffix.lower() not in MODEL_POLICY_DRIFT_CODE_EXTENSIONS:
            continue
        if rel_path.startswith(MODEL_POLICY_DRIFT_EXCLUDE_PREFIXES):
            continue
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or not path.exists() or path.is_dir():
            continue
        lines = _safe_text_lines(path, max_bytes)
        if lines is None:
            continue
        for line_no, line in enumerate(lines, 1):
            match = MODEL_POLICY_DRIFT_RE.search(line)
            if match:
                issues.append(
                    MaintenanceIssue(
                        issue_type="stale_sonnet_model_id",
                        severity="high",
                        path=rel_path,
                        line=line_no,
                        evidence=match.group(0),
                        message="A prior Sonnet release id appears as a live default — policy is Claude-first with the current latest Sonnet only.",
                        suggested_action="Use the current latest Sonnet, set in runtime-data/model-roles.env (or the CLI's floating sonnet alias).",
                    )
                )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path, item.line or 0))
    return {
        "worker": "repo-model-policy-drift-scan",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "path_count": len(checked_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


AI_CLI_BINARY_NAMES = ("codex", "gemini", "cursor-agent", "copilot", "antigravity", "amp", "agy")
AI_CLI_INVENTORY_CODE_EXTENSIONS = {".py", ".sh"}
AI_CLI_INVENTORY_EXCLUDE_PREFIXES = ("tests/", "tools/model_backend.py", "tools/ARCHIVED/")
AI_CLI_SOLE_LOOP_RE = re.compile(
    r'for\s+model\s+in\s+["\']?(' + "|".join(AI_CLI_BINARY_NAMES) + r')["\']?\s*;\s*do\b'
)
AI_CLI_INVOCATION_RE = re.compile(
    r'\b(?:' + "|".join(AI_CLI_BINARY_NAMES) + r')\s+exec\b'
    r'|command -v (?:' + "|".join(AI_CLI_BINARY_NAMES) + r')\b'
    r'|\[\s*["\'](?:' + "|".join(AI_CLI_BINARY_NAMES) + r')["\']'
)


def scan_ai_cli_inventory(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
    max_bytes: int = 1_000_000,
) -> dict[str, Any]:
    root = _normalise_repo_root(repo_root)
    checked_paths = list(paths) if paths is not None else git_paths(root, include_untracked=include_untracked)
    issues: list[MaintenanceIssue] = []
    for rel_path in checked_paths:
        rel_path = rel_path.replace("\\", "/")
        if Path(rel_path).suffix.lower() not in AI_CLI_INVENTORY_CODE_EXTENSIONS:
            continue
        if rel_path.startswith(AI_CLI_INVENTORY_EXCLUDE_PREFIXES):
            continue
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or not path.exists() or path.is_dir():
            continue
        lines = _safe_text_lines(path, max_bytes)
        if lines is None:
            continue
        for line_no, line in enumerate(lines, 1):
            sole_loop = AI_CLI_SOLE_LOOP_RE.search(line)
            if sole_loop:
                issues.append(
                    MaintenanceIssue(
                        issue_type="ai_cli_sole_fallback_entry",
                        severity="high",
                        path=rel_path,
                        line=line_no,
                        evidence=line.strip(),
                        message=(
                            f'A model loop\'s only entry is "{sole_loop.group(1)}" -- silently '
                            "produces nothing wherever that CLI isn't installed, with no Claude option."
                        ),
                        suggested_action=(
                            "Route through tools/model_backend.py (run_text/run_single_shot) so "
                            "Claude-first + fallback + telemetry apply, or add a claude entry to the loop."
                        ),
                    )
                )
                continue
            match = AI_CLI_INVOCATION_RE.search(line)
            if match:
                issues.append(
                    MaintenanceIssue(
                        issue_type="ai_cli_direct_invocation",
                        severity="low",
                        path=rel_path,
                        line=line_no,
                        evidence=line.strip(),
                        message=(
                            "Direct non-Claude AI CLI invocation found (inventory only -- legitimate "
                            "if gated behind model_backend.py's active-backend check)."
                        ),
                        suggested_action=(
                            "Confirm this is gated behind model_backend.primary_backend()/"
                            "backend_order(), not an unconditional default."
                        ),
                    )
                )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path, item.line or 0))
    return {
        "worker": "repo-ai-cli-inventory-scan",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "path_count": len(checked_paths),
        "issue_count": len(issues),
        "high_severity_count": sum(1 for i in issues if i.severity == "high"),
        "issues": [issue.to_dict() for issue in issues],
    }


def scan_zero_byte_files(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
) -> dict[str, Any]:

    root = _normalise_repo_root(repo_root)
    checked_paths = list(paths) if paths is not None else git_paths(root, include_untracked=include_untracked)
    issues: list[MaintenanceIssue] = []
    for rel_path in checked_paths:
        rel_path = rel_path.replace("\\", "/")
        if Path(rel_path).name in ZERO_BYTE_ALLOWLIST_NAMES:
            continue
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or path.is_symlink() or not path.exists() or path.is_dir():
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size != 0:
            continue
        issues.append(
            MaintenanceIssue(
                issue_type="zero_byte_file",
                severity="medium",
                path=rel_path,
                message="A tracked file is zero bytes — likely a write that never landed, not something meant to stay empty.",
                suggested_action="Confirm the file is not supposed to be empty; if not, populate it or remove it through a reviewed cleanup change (git rm).",
            )
        )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path))
    return {
        "worker": "repo-zero-byte-scan",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "path_count": len(checked_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


def default_doc_paths(repo_root: str | Path | None = None, *, include_runtime_data: bool = False) -> list[str]:
    root = _normalise_repo_root(repo_root)
    paths: set[str] = set()
    single_files = [
        "AGENTS.md",
    ]
    for rel in single_files:
        if (root / rel).exists():
            paths.add(rel)
    for dirname in ("context", "tasks", "skills", "templates", ".github/agents"):
        base = root / dirname
        if not base.exists():
            continue
        for suffix in ("*.md", "*.json"):
            for path in base.rglob(suffix):
                paths.add(_rel(path, root))
    for path in (root / "tools").glob("*README.md"):
        paths.add(_rel(path, root))
    for path in (root / "tools").glob("*/README.md"):
        if "/ARCHIVED/" not in f"/{_rel(path, root)}/":
            paths.add(_rel(path, root))
    if include_runtime_data and (root / "runtime-data").exists():
        for path in (root / "runtime-data").rglob("*.md"):
            paths.add(_rel(path, root))
    return sorted(paths)


def _doc_issue(
    issue_type: str,
    path: str,
    line_no: int,
    message: str,
    suggested_action: str,
    evidence: str,
    severity: str = "medium",
) -> MaintenanceIssue:
    return MaintenanceIssue(
        issue_type=issue_type,
        severity=severity,
        path=path,
        line=line_no,
        evidence=evidence.strip()[:180],
        message=message,
        suggested_action=suggested_action,
    )


def scan_doc_discipline(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_runtime_data: bool = False,
    retired_terms: Sequence[str] | None = None,
) -> dict[str, Any]:

    root = _normalise_repo_root(repo_root)
    doc_paths = list(paths) if paths is not None else default_doc_paths(root, include_runtime_data=include_runtime_data)
    terms = tuple(retired_terms or DEFAULT_RETIRED_TERMS)
    issues: list[MaintenanceIssue] = []

    for rel_path in doc_paths:
        rel_path = rel_path.replace("\\", "/")
        path = (root / rel_path).resolve()
        if not _is_under(path, root) or not path.exists() or path.is_dir():
            continue
        lines = _safe_text_lines(path, 2_000_000)
        if lines is None:
            continue
        for line_no, line in enumerate(lines, 1):
            lower = line.lower()
            for term in terms:
                if term.lower() in lower:
                    issues.append(
                        _doc_issue(
                            "retired_term",
                            rel_path,
                            line_no,
                            "Retired or stale wording appears in an active documentation surface.",
                            "Suggest deleting the stale reference, or moving genuinely historical detail into an archive-only note.",
                            f"term: {term}",
                            severity="high",
                        )
                    )
            if (
                rel_path not in {"AGENTS.md", "skills/doc-review/SKILL.md"}
                and NEGATIVE_RULE_RE.search(line)
                and STALE_HINT_RE.search(line)
            ):
                issues.append(
                    _doc_issue(
                        "negative_rule_leakage",
                        rel_path,
                        line_no,
                        "A negative rule appears to preserve a stale concept in active instructions.",
                        "Suggest replacing it with the current positive rule, or deleting it if the positive rule is already authoritative.",
                        "negative/stale wording",
                    )
                )
            if POWERSHELL_RE.search(line) and "ARCHIVED" not in rel_path and "archive" not in lower:
                issues.append(
                    _doc_issue(
                        "active_powershell_reference",
                        rel_path,
                        line_no,
                        "Active documentation mentions PowerShell or a .ps1 workflow path.",
                        "Suggest replacing active workflow text with the current Python/Linux-native command, or deleting the reference if stale.",
                        "PowerShell/.ps1 reference",
                        severity="high",
                    )
                )
            if "BundleTool" in line and BUNDLE_RETIRED_RE.search(line):
                issues.append(
                    _doc_issue(
                        "bundletool_retired_path",
                        rel_path,
                        line_no,
                        "BundleToolCLI wording mentions a retired implementation path.",
                        "Suggest keeping only current Python command examples in active BundleToolCLI docs.",
                        "retired BundleToolCLI wording",
                    )
                )
            if (
                rel_path != "AGENTS.md"
                and "category" in lower
                and "processed" in lower
                and "hidden" not in lower
            ):
                issues.append(
                    _doc_issue(
                        "visible_processed_state",
                        rel_path,
                        line_no,
                        "Processed-state wording may imply visible mailbox category marking.",
                        "Suggest wording this as hidden state or telemetry, not a visible Outlook category.",
                        "processed/category wording",
                    )
                )
            if (
                rel_path == "AGENTS.md"
                and MEMORY_SHAPED_DATE_RE.search(line)
                and MEMORY_SHAPED_INCIDENT_RE.search(line)
            ):
                issues.append(
                    _doc_issue(
                        "memory_shaped_policy_text",
                        rel_path,
                        line_no,
                        "A dated incident narrative (what broke, when, which files) is welded onto a durable rule.",
                        "Keep only the general rule here; move the incident-specific detail (dates, file names, what "
                        "broke/was fixed) into a project memory note instead.",
                        "date + incident wording in a standing rule",
                    )
                )

    issues.sort(key=lambda item: (item.path, item.line or 0, item.issue_type))
    return {
        "worker": "doc-discipline",
        "repo_root": str(root),
        "include_runtime_data": bool(include_runtime_data),
        "path_count": len(doc_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


def _fallback_repo_paths(root: Path) -> list[str]:
    paths: list[str] = []
    skipped_dirs = {".git", ".mypy_cache", ".pytest_cache", "__pycache__", "node_modules"}
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = [name for name in dirnames if name not in skipped_dirs]
        current_dir = Path(dirpath)
        for filename in filenames:
            path = current_dir / filename
            try:
                if path.is_symlink():
                    continue
                paths.append(_rel(path, root))
            except ValueError:
                continue
    return sorted(paths)


def _repo_paths_for_scan(root: Path, *, paths: Sequence[str] | None = None, include_untracked: bool = False) -> list[str]:
    if paths is not None:
        return sorted({str(path).replace("\\", "/") for path in paths})
    try:
        tracked = git_paths(root, include_untracked=include_untracked)
    except (OSError, subprocess.CalledProcessError):
        return _fallback_repo_paths(root)
    return tracked or _fallback_repo_paths(root)


def _agent_friction_issue(
    issue_type: str,
    severity: str,
    path: str,
    message: str,
    suggested_action: str,
    *,
    line: int | None = None,
    evidence: str = "",
) -> MaintenanceIssue:
    return MaintenanceIssue(
        issue_type=issue_type,
        severity=severity,
        path=path,
        line=line,
        evidence=evidence.strip()[:180],
        message=message,
        suggested_action=suggested_action,
    )


def _text_for_rel_path(root: Path, rel_path: str, max_bytes: int = 2_000_000) -> tuple[list[str], str] | None:
    path = (root / rel_path).resolve()
    if not _is_under(path, root) or not path.exists() or path.is_dir():
        return None
    lines = _safe_text_lines(path, max_bytes)
    if lines is None:
        return None
    return lines, "\n".join(lines)


def _tool_readme_text(root: Path, repo_paths: Sequence[str]) -> str:
    chunks: list[str] = []
    for rel_path in repo_paths:
        rel_path = rel_path.replace("\\", "/")
        if not rel_path.startswith("tools/") or Path(rel_path).suffix.lower() != ".md":
            continue
        result = _text_for_rel_path(root, rel_path)
        if result is None:
            continue
        _, text = result
        chunks.append(text.lower())
    return "\n".join(chunks)


def _tool_script_paths(repo_paths: Sequence[str]) -> list[str]:
    scripts: list[str] = []
    for rel_path in repo_paths:
        rel_path = rel_path.replace("\\", "/")
        parts = Path(rel_path).parts
        if len(parts) < 2 or parts[0] != "tools":
            continue
        if "__pycache__" in parts or "ARCHIVED" in parts or Path(rel_path).name in {"__init__.py", "__main__.py"}:
            continue
        if Path(rel_path).suffix.lower() == ".py":
            scripts.append(rel_path)
    return sorted(scripts)


def _tool_pair_distinction_is_documented(left: str, right: str, readme_text: str) -> bool:
    text = readme_text.lower()
    if left.lower() not in text or right.lower() not in text:
        return False
    return any(
        marker in text
        for marker in (
            "wrapper",
            "delegates",
            "implementation",
            "direct cli",
            "direct entry point",
            "stable short command",
        )
    )


def scan_agent_friction(
    *,
    repo_root: str | Path | None = None,
    paths: Sequence[str] | None = None,
    include_untracked: bool = False,
    agents_line_threshold: int = DEFAULT_AGENTS_LINE_THRESHOLD,
) -> dict[str, Any]:

    root = _normalise_repo_root(repo_root)
    repo_paths = _repo_paths_for_scan(root, paths=paths, include_untracked=include_untracked)
    path_set = set(repo_paths)
    text_paths = sorted(
        rel_path
        for rel_path in repo_paths
        if Path(rel_path).suffix.lower() in {".md", ".txt"} or Path(rel_path).name in {"README", "AGENTS"}
    )
    issues: list[MaintenanceIssue] = []

    agents_path = "AGENTS.md"
    agents_result = _text_for_rel_path(root, agents_path)
    if agents_result is None and not (Path(root) / "tests").is_dir():
        pass
    elif agents_result is None:
        issues.append(
            _agent_friction_issue(
                "missing_agents_file",
                "critical",
                agents_path,
                "The repository has no readable AGENTS.md authority file.",
                "Create or restore AGENTS.md with authority order, hard stops, and navigation pointers.",
            )
        )
    else:
        agents_lines, _ = agents_result
        if len(agents_lines) > int(agents_line_threshold):
            severity = "high" if len(agents_lines) >= int(agents_line_threshold) * 2 else "medium"
            issues.append(
                _agent_friction_issue(
                    "agents_over_length",
                    severity,
                    agents_path,
                    "AGENTS.md is long enough to slow agent orientation.",
                    "Move explanations and detailed workflow recipes to context/, tasks/, or skills/ while keeping hard stops in AGENTS.md.",
                    evidence=f"{len(agents_lines)} lines; threshold {int(agents_line_threshold)}",
                )
            )

    for rel_path in text_paths:
        result = _text_for_rel_path(root, rel_path)
        if result is None:
            continue
        lines, _ = result
        is_symlink = (root / rel_path).is_symlink()
        for line_no, line in enumerate(lines, 1):
            lower = line.lower()
            if (
                rel_path != "AGENTS.md"
                and not is_symlink
                and AGENT_AUTHORITY_CLAIM_RE.search(line)
                and "agents.md" not in lower
            ):
                issues.append(
                    _agent_friction_issue(
                        "duplicate_authority_claim",
                        "medium",
                        rel_path,
                        "A non-AGENTS document appears to claim policy authority.",
                        "Rewrite this as a pointer to AGENTS.md or narrow it to a data/source-specific claim.",
                        line=line_no,
                        evidence="authority/source-of-truth wording",
                    )
                )
            if (
                rel_path == "README.md"
                and RULE_WORD_RE.search(line)
                and README_AGENT_RULE_SURFACE_RE.search(line)
                and "agents.md" not in lower
            ):
                issues.append(
                    _agent_friction_issue(
                        "readme_agent_behaviour_rule",
                        "low",
                        rel_path,
                        "README.md contains agent/workflow behaviour wording that may duplicate AGENTS.md.",
                        "Keep README focused on rebuild/runtime overview and point agent behaviour to AGENTS.md.",
                        line=line_no,
                        evidence="agent/workflow rule wording",
                    )
                )

    for rel_path in repo_paths:
        for path_issue in _path_issue_for_tracked_file(rel_path.replace("\\", "/")):
            if path_issue.issue_type not in {
                "tracked_scratch_file",
                "tracked_high_risk_runtime_path",
                "tracked_live_matter_path",
            }:
                continue
            issues.append(
                _agent_friction_issue(
                    path_issue.issue_type,
                    path_issue.severity,
                    path_issue.path,
                    path_issue.message,
                    path_issue.suggested_action,
                    evidence=path_issue.evidence,
                )
            )

    tool_scripts = _tool_script_paths(repo_paths)
    tool_readme_text = _tool_readme_text(root, repo_paths)

    comparable_scripts = [
        rel_path
        for rel_path in tool_scripts
        if len(Path(rel_path).stem) >= 8 and len(Path(rel_path).parts) <= 3
    ]
    for index, left in enumerate(comparable_scripts):
        left_stem = Path(left).stem.lower()
        left_norm = re.sub(r"[^a-z0-9]", "", left_stem)
        if len(left_norm) < 8:
            continue
        for right in comparable_scripts[index + 1 :]:
            right_stem = Path(right).stem.lower()
            right_norm = re.sub(r"[^a-z0-9]", "", right_stem)
            if len(right_norm) < 8:
                continue
            ratio = difflib.SequenceMatcher(None, left_norm, right_norm).ratio()
            if ratio >= 0.92:
                if _tool_pair_distinction_is_documented(left, right, tool_readme_text):
                    continue
                issues.append(
                    _agent_friction_issue(
                        "similarly_named_tool_scripts",
                        "low",
                        left,
                        "Two tool scripts have very similar names, which can make entrypoint choice ambiguous.",
                        "Rename, archive, or document the distinction in a companion .README.md beside the tools.",
                        evidence=f"{left} ~= {right} ({ratio:.2f})",
                    )
                )

    severity_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    issues.sort(key=lambda item: (severity_order.get(item.severity, 9), item.path, item.line or 0, item.issue_type))
    return {
        "worker": "agent-friction",
        "repo_root": str(root),
        "include_untracked": bool(include_untracked),
        "agents_line_threshold": int(agents_line_threshold),
        "path_count": len(repo_paths),
        "issue_count": len(issues),
        "issues": [issue.to_dict() for issue in issues],
    }


def markdown_report(result: dict[str, Any]) -> str:
    worker = result.get("worker", "repo-maintenance")
    lines = [f"# {worker}", ""]
    if worker == "repo-cleanup":
        lines.extend(
            [
                f"- Mode: {result.get('mode')}",
                f"- Retention: {result.get('retention_days')} days",
                f"- Candidates: {result.get('candidate_count', 0)}",
                f"- Deleted: {result.get('deleted_count', 0)}",
                "",
            ]
        )
        for candidate in result.get("candidates", []):
            lines.append(
                f"- {candidate['path']} ({candidate['kind']}, {candidate['age_days']} days, {candidate['size_bytes']} bytes): {candidate['reason']}"
            )
        if result.get("warnings"):
            lines.append("")
            lines.extend(f"- Warning: {item}" for item in result["warnings"])
        if result.get("errors"):
            lines.append("")
            lines.extend(f"- Error: {item['path']}: {item['error']}" for item in result["errors"])
        return "\n".join(lines).rstrip() + "\n"

    issues = result.get("issues", [])
    for issue in issues:
        line_label = issue.get("line") or ""
        lines.extend(
            [
                f"FILE: {issue.get('path')}",
                f"LINE(S): {line_label}",
                f"TYPE: {issue.get('issue_type')}",
                f"ISSUE: {issue.get('message')}",
                f"FIX: {issue.get('suggested_action')}",
                "",
            ]
        )
    lines.append(f"{len(issues)} issues found")
    return "\n".join(lines).rstrip() + "\n"


def _record_runtime_event(event_name: str, command: str, result: dict[str, Any], files_read: list[str], files_written: list[str]) -> None:
    try:
        from telemetry_sqlite import record_runtime_event, utc_now_z

        record_runtime_event(
            {
                "timestamp": utc_now_z(),
                "event_name": event_name,
                "runtime_label": os.environ.get("CASEFORGE_RUNTIME_LABEL", ""),
                "model_label": os.environ.get("CASEFORGE_MODEL_LABEL", ""),
                "command": command,
                "files_read": files_read,
                "files_written": files_written,
                "metrics": {
                    "worker": result.get("worker"),
                    "issue_count": result.get("issue_count", 0),
                    "candidate_count": result.get("candidate_count", 0),
                    "deleted_count": result.get("deleted_count", 0),
                },
            }
        )
    except Exception:
        pass


def run_cleanup_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_cleanup(
        repo_root=payload.get("repo_root") or None,
        roots=payload.get("roots") or None,
        older_than_days=int(payload.get("older_than_days") or payload.get("retention_days") or DEFAULT_RETENTION_DAYS),
        delete=bool(payload.get("delete") or payload.get("allow_delete")),
    )
    job_queue.add_artifact(str(job["job_id"]), "repo_cleanup_report", "Repository cleanup report", result, db_path=db_path)
    if result["errors"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="failed",
            state=result,
            error_text="Cleanup encountered filesystem errors.",
            event_type="failed",
            event_message="Repository cleanup failed",
            db_path=db_path,
        )
    if result["candidate_count"] and result["mode"] == "preview":
        return job_queue.update_job(
            str(job["job_id"]),
            status="waiting_approval",
            state=result,
            blocker_text="Cleanup candidates require review before deletion.",
            event_type="waiting_approval",
            event_message="Cleanup candidates require review",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Repository cleanup completed",
        db_path=db_path,
    )


def run_pii_scan_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_pii(
        repo_root=payload.get("repo_root") or None,
        paths=payload.get("paths") or None,
        include_untracked=bool(payload.get("include_untracked")),
    )
    job_queue.add_artifact(str(job["job_id"]), "repo_pii_scan_report", "Committed PII scan report", result, db_path=db_path)
    if result["issue_count"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="blocked",
            state=result,
            blocker_text="Potential committed PII or secrets need review/removal.",
            event_type="blocked",
            event_message="Potential committed PII found",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Committed PII scan completed",
        db_path=db_path,
    )


def run_hardcoded_paths_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_hardcoded_paths(
        repo_root=payload.get("repo_root") or None,
        paths=payload.get("paths") or None,
        include_untracked=bool(payload.get("include_untracked")),
    )
    job_queue.add_artifact(str(job["job_id"]), "hardcoded_path_report", "Hardcoded repo-path scan report", result, db_path=db_path)
    if result["issue_count"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="blocked",
            state=result,
            blocker_text="Hardcoded absolute repo-root paths need to be resolved dynamically.",
            event_type="blocked",
            event_message="Hardcoded repo-root path found",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Hardcoded repo-path scan completed",
        db_path=db_path,
    )


def run_model_policy_drift_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_model_policy_drift(
        repo_root=payload.get("repo_root") or None,
        paths=payload.get("paths") or None,
        include_untracked=bool(payload.get("include_untracked")),
    )
    job_queue.add_artifact(str(job["job_id"]), "model_policy_drift_report", "Model-policy drift scan report", result, db_path=db_path)
    if result["issue_count"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="blocked",
            state=result,
            blocker_text="A stale Sonnet model id is live somewhere in the repo as a default.",
            event_type="blocked",
            event_message="Stale Sonnet model id found",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Model-policy drift scan completed",
        db_path=db_path,
    )


def run_doc_discipline_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_doc_discipline(
        repo_root=payload.get("repo_root") or None,
        paths=payload.get("paths") or None,
        include_runtime_data=bool(payload.get("include_runtime_data")),
        retired_terms=payload.get("retired_terms") or None,
    )
    job_queue.add_artifact(str(job["job_id"]), "doc_discipline_report", "Documentation discipline report", result, db_path=db_path)
    if result["issue_count"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="waiting_approval",
            state=result,
            blocker_text="Documentation issues require human review before deletion or rewrite.",
            event_type="waiting_approval",
            event_message="Documentation discipline findings require review",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Documentation discipline scan completed",
        db_path=db_path,
    )


def run_zero_byte_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_zero_byte_files(
        repo_root=payload.get("repo_root") or None,
        paths=payload.get("paths") or None,
        include_untracked=bool(payload.get("include_untracked")),
    )
    job_queue.add_artifact(str(job["job_id"]), "zero_byte_report", "Zero-byte file report", result, db_path=db_path)
    if result["issue_count"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="waiting_approval",
            state=result,
            blocker_text="Zero-byte files require human review before deletion.",
            event_type="waiting_approval",
            event_message="Zero-byte file findings require review",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Zero-byte file scan completed",
        db_path=db_path,
    )


def run_agent_friction_job(job: dict[str, Any], *, db_path: str | Path | None = None) -> dict[str, Any]:
    payload = dict(job.get("payload") or {})
    result = scan_agent_friction(
        repo_root=payload.get("repo_root") or None,
        paths=payload.get("paths") or None,
        include_untracked=bool(payload.get("include_untracked")),
        agents_line_threshold=int(payload.get("agents_line_threshold") or DEFAULT_AGENTS_LINE_THRESHOLD),
    )
    job_queue.add_artifact(str(job["job_id"]), "agent_friction_report", "Agent-friction report", result, db_path=db_path)
    if result["issue_count"]:
        return job_queue.update_job(
            str(job["job_id"]),
            status="waiting_approval",
            state=result,
            blocker_text="Agent-readability findings require human review before rewrite.",
            event_type="waiting_approval",
            event_message="Agent-friction findings require review",
            db_path=db_path,
        )
    return job_queue.update_job(
        str(job["job_id"]),
        status="done",
        state=result,
        event_type="completed",
        event_message="Agent-friction scan completed",
        db_path=db_path,
    )


def _print_result(result: dict[str, Any], *, output_json: bool) -> None:
    if output_json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(markdown_report(result), end="")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Run CaseForge repository maintenance workers.")
    parser.add_argument("--repo-root", default="", help=argparse.SUPPRESS)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_cleanup = sub.add_parser("cleanup", help="Preview or delete old tmp/artifacts files")
    p_cleanup.add_argument("--older-than-days", type=int, default=DEFAULT_RETENTION_DAYS)
    p_cleanup.add_argument("--root", action="append", dest="roots", default=[])
    p_cleanup.add_argument("--delete", action="store_true", help="Delete listed old files and empty directories")
    p_cleanup.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_pii = sub.add_parser("pii-scan", help="Scan committed repo files for likely PII/secrets")
    p_pii.add_argument("--include-untracked", action="store_true")
    p_pii.add_argument("--fail-on-findings", action="store_true")
    p_pii.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_hardcoded = sub.add_parser("hardcoded-paths", help="Scan scripts/hooks for a hardcoded absolute repo-root path")
    p_hardcoded.add_argument("--include-untracked", action="store_true")
    p_hardcoded.add_argument("--fail-on-findings", action="store_true")
    p_hardcoded.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_missing = sub.add_parser("missing-script-paths", help="Scan for run-time-built script paths whose target file does not exist")
    p_missing.add_argument("--include-untracked", action="store_true")
    p_missing.add_argument("--fail-on-findings", action="store_true")
    p_missing.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_model = sub.add_parser("model-policy-drift", help="Scan tracked code/docs for a stale Sonnet model id used as a live default")
    p_model.add_argument("--include-untracked", action="store_true")
    p_model.add_argument("--fail-on-findings", action="store_true")
    p_model.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_ai_cli = sub.add_parser("ai-cli-inventory", help="Inventory direct non-Claude AI-CLI invocations across tracked code")
    p_ai_cli.add_argument("--include-untracked", action="store_true")
    p_ai_cli.add_argument("--fail-on-findings", action="store_true")
    p_ai_cli.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_doc = sub.add_parser("doc-discipline", help="Scan active docs for stale or duplicated rule wording")
    p_doc.add_argument("--include-runtime-data", action="store_true")
    p_doc.add_argument("--retired-term", action="append", default=[])
    p_doc.add_argument("--fail-on-findings", action="store_true")
    p_doc.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_zero = sub.add_parser("zero-byte-scan", help="Scan tracked repo paths for unexpected zero-byte files")
    p_zero.add_argument("--include-untracked", action="store_true")
    p_zero.add_argument("--fail-on-findings", action="store_true")
    p_zero.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_agent = sub.add_parser("agent-friction", help="Scan repo surfaces for agent-readability friction")
    p_agent.add_argument("--include-untracked", action="store_true")
    p_agent.add_argument("--agents-line-threshold", type=int, default=DEFAULT_AGENTS_LINE_THRESHOLD)
    p_agent.add_argument("--fail-on-findings", action="store_true")
    p_agent.add_argument("--json", action="store_true", help="Print JSON instead of markdown")

    p_cron = sub.add_parser("cron-lines", help="Print example cron lines")
    p_cron.add_argument("--python", default="python3")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    repo_root = args.repo_root or None

    if args.cmd == "cleanup":
        result = scan_cleanup(
            repo_root=repo_root,
            roots=args.roots or None,
            older_than_days=args.older_than_days,
            delete=args.delete,
        )
        _record_runtime_event(
            "repo_maintenance_cleanup",
            "tools/maintenance/repo_maintenance.py cleanup",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["tmp", "artifacts"] if args.delete else ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if result.get("errors") else 0

    if args.cmd == "pii-scan":
        result = scan_pii(repo_root=repo_root, include_untracked=args.include_untracked)
        _record_runtime_event(
            "repo_maintenance_pii_scan",
            "tools/maintenance/repo_maintenance.py pii-scan",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "hardcoded-paths":
        result = scan_hardcoded_paths(repo_root=repo_root, include_untracked=args.include_untracked)
        _record_runtime_event(
            "repo_maintenance_hardcoded_paths",
            "tools/maintenance/repo_maintenance.py hardcoded-paths",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "missing-script-paths":
        result = scan_missing_script_paths(repo_root=repo_root, include_untracked=args.include_untracked)
        _record_runtime_event(
            "repo_maintenance_missing_script_paths",
            "tools/agents/repo_maintenance.py missing-script-paths",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "model-policy-drift":
        result = scan_model_policy_drift(repo_root=repo_root, include_untracked=args.include_untracked)
        _record_runtime_event(
            "repo_maintenance_model_policy_drift",
            "tools/maintenance/repo_maintenance.py model-policy-drift",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "ai-cli-inventory":
        result = scan_ai_cli_inventory(repo_root=repo_root, include_untracked=args.include_untracked)
        _record_runtime_event(
            "repo_maintenance_ai_cli_inventory",
            "tools/maintenance/repo_maintenance.py ai-cli-inventory",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["high_severity_count"] else 0

    if args.cmd == "doc-discipline":
        retired_terms = tuple(DEFAULT_RETIRED_TERMS) + tuple(args.retired_term or [])
        result = scan_doc_discipline(
            repo_root=repo_root,
            include_runtime_data=args.include_runtime_data,
            retired_terms=retired_terms,
        )
        _record_runtime_event(
            "repo_maintenance_doc_discipline",
            "tools/maintenance/repo_maintenance.py doc-discipline",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "zero-byte-scan":
        result = scan_zero_byte_files(repo_root=repo_root, include_untracked=args.include_untracked)
        _record_runtime_event(
            "repo_maintenance_zero_byte_scan",
            "tools/maintenance/repo_maintenance.py zero-byte-scan",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "agent-friction":
        result = scan_agent_friction(
            repo_root=repo_root,
            include_untracked=args.include_untracked,
            agents_line_threshold=args.agents_line_threshold,
        )
        _record_runtime_event(
            "repo_maintenance_agent_friction",
            "tools/maintenance/repo_maintenance.py agent-friction",
            result,
            ["tools/agents/repo_maintenance.py"],
            ["telemetry/"],
        )
        _print_result(result, output_json=args.json)
        return 1 if args.fail_on_findings and result["issue_count"] else 0

    if args.cmd == "cron-lines":
        py = args.python
        repo = _normalise_repo_root(repo_root)
        print(f"# Preview cleanup candidates daily; review before adding --delete.")
        print(f"0 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py cleanup --older-than-days 30 --json > telemetry/repo-maintenance-cleanup.json")
        print(f"10 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py pii-scan --json > telemetry/repo-maintenance-pii.json")
        print(f"15 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py hardcoded-paths --json > telemetry/repo-maintenance-hardcoded-paths.json")
        print(f"18 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py model-policy-drift --json > telemetry/repo-maintenance-model-drift.json")
        print(f"20 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py doc-discipline --json > telemetry/repo-maintenance-discipline.json")
        print(f"25 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py zero-byte-scan --json > telemetry/repo-maintenance-zero-byte.json")
        print(f"30 3 * * * cd {repo} && {py} tools/maintenance/repo_maintenance.py agent-friction --json > telemetry/repo-maintenance-agent-friction.json")
        return 0

    parser.error("unknown command")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
