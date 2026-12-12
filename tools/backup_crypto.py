#!/usr/bin/env python3
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

RECIPIENT_ENV = "CASEFORGE_BACKUP_AGE_RECIPIENT"
SUFFIX = ".age"


class BackupEncryptionError(RuntimeError):
    pass


def recipients() -> list[str]:
    raw = os.environ.get(RECIPIENT_ENV, "")
    keys = [k for k in re.split(r"[,\s]+", raw) if k]
    bad = [k for k in keys if not k.startswith("age1")]
    if not keys or bad:
        raise BackupEncryptionError(
            f"{RECIPIENT_ENV} must hold at least one age public key (age1...); refusing to upload an unencrypted backup"
        )
    return keys


def encrypt_file(src: Path) -> Path:
    src = Path(src)
    out = src.with_name(src.name + SUFFIX)
    cmd = ["age", "-o", str(out)]
    for key in recipients():
        cmd += ["-r", key]
    cmd.append(str(src))
    try:
        subprocess.run(cmd, check=True, capture_output=True, timeout=3600)
    except (OSError, subprocess.SubprocessError) as exc:
        out.unlink(missing_ok=True)
        detail = getattr(exc, "stderr", b"") or b""
        raise BackupEncryptionError(f"age failed for {src.name}: {exc} {detail.decode(errors='replace')[:200]}") from exc
    src.unlink()
    return out


def decrypt_file(src: Path, identity: Path, dest: Path) -> Path:
    subprocess.run(["age", "-d", "-i", str(identity), "-o", str(dest), str(src)], check=True, capture_output=True, timeout=3600)
    return dest
