#!/usr/bin/env python3
from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable, Sequence

Runner = Callable[[Sequence[str]], "subprocess.CompletedProcess[str]"]


def _az(args: Sequence[str]) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(["az", *args], capture_output=True, text=True, timeout=120, check=False)


def _shred(path: Path) -> None:
    try:
        size = path.stat().st_size
        with open(path, "r+b") as handle:
            handle.write(b"\0" * size)
            handle.flush()
            os.fsync(handle.fileno())
    except OSError:
        pass
    path.unlink(missing_ok=True)


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def copy_secret(src: str, dst: str, name: str, *, run: Runner = _az) -> dict[str, object]:
    workdir = Path(tempfile.mkdtemp(prefix="kvcopy-"))
    os.chmod(workdir, 0o700)
    first, second = workdir / "src", workdir / "back"
    out: dict[str, object] = {"name": name, "ok": False, "length": 0, "identical": False, "error": ""}
    try:
        got = run(["keyvault", "secret", "download", "--vault-name", src, "--name", name, "--file", str(first), "--encoding", "utf-8", "-o", "none"])
        if got.returncode != 0 or not first.exists():
            out["error"] = f"could not read from {src} (az exit {got.returncode})"
            return out
        os.chmod(first, 0o600)
        out["length"] = first.stat().st_size
        put = run(["keyvault", "secret", "set", "--vault-name", dst, "--name", name, "--file", str(first), "--encoding", "utf-8",
                   "--tags", f"copied-from={src}", "-o", "none"])
        if put.returncode != 0:
            out["error"] = f"could not write to {dst} (az exit {put.returncode})"
            return out
        back = run(["keyvault", "secret", "download", "--vault-name", dst, "--name", name, "--file", str(second), "--encoding", "utf-8", "-o", "none"])
        if back.returncode != 0 or not second.exists():
            out["error"] = f"written, but could not read back from {dst} (az exit {back.returncode})"
            return out
        out["identical"] = _digest(first) == _digest(second)
        out["ok"] = bool(out["identical"])
        if not out["identical"]:
            out["error"] = "the copy read back different"
        return out
    finally:
        for path in (first, second):
            _shred(path)
        shutil.rmtree(workdir, ignore_errors=True)


def main(argv: list[str] | None = None, *, run: Runner = _az) -> int:
    parser = argparse.ArgumentParser(description="Copy vault secrets between vaults without printing a value.")
    parser.add_argument("--from", dest="src", required=True, help="source vault name")
    parser.add_argument("--to", dest="dst", required=True, help="destination vault name")
    parser.add_argument("names", nargs="+", help="secret name(s) to copy")
    args = parser.parse_args(argv)
    if args.src == args.dst:
        print("source and destination are the same vault", file=sys.stderr)
        return 2
    failed = 0
    for name in args.names:
        result = copy_secret(args.src, args.dst, name, run=run)
        if result["ok"]:
            print(f"{name}: copied, {result['length']} bytes, reads back identical")
        else:
            failed += 1
            print(f"{name}: NOT copied - {result['error']}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
