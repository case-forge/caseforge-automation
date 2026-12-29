#!/usr/bin/env python3
"module_sync.py -- parts of this repository that run from their own repository, pinned here."

from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
MANIFEST = REPO_ROOT / "deploy" / "modules.json"

GIT_TIMEOUT_SECONDS = 120

_NAME_RE = re.compile(r"^[a-z0-9-]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_UNIT_RE = re.compile(r"^[A-Za-z0-9@._-]+$")


class ModuleError(Exception):
    pass


def _git(args: list[str], *, cwd: Path, check: bool = True) -> str:
    try:
        done = subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired as exc:
        raise ModuleError(f"git {args[0]} did not finish in {GIT_TIMEOUT_SECONDS}s") from exc
    if check and done.returncode != 0:
        raise ModuleError(f"git {args[0]} failed ({done.returncode}): {done.stderr.strip()[:300]}")
    return done.stdout.strip()


def load_manifest(path: Path = MANIFEST) -> dict[str, dict[str, Any]]:
    "The modules, validated. Anything malformed is an error, never a guess."
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except json.JSONDecodeError as exc:
        raise ModuleError(f"{path.name} is not valid JSON: {exc}") from exc
    modules = raw.get("modules")
    if not isinstance(modules, dict):
        raise ModuleError(f"{path.name} needs a 'modules' object")
    for name, mod in modules.items():
        if not _NAME_RE.match(name):
            raise ModuleError(f"module name {name!r} must be lower-case letters, digits and hyphens")
        for key in ("repo", "commit", "tree", "source", "dest"):
            if not isinstance(mod.get(key), str) or not mod[key].strip():
                raise ModuleError(f"module {name}: '{key}' is required")
        for key in ("commit", "tree"):
            if not _SHA_RE.match(mod[key]):
                raise ModuleError(f"module {name}: '{key}' must be a full 40-character id")
        if not Path(mod["dest"]).is_absolute():
            raise ModuleError(f"module {name}: 'dest' must be an absolute path")
        if Path(mod["source"]).is_absolute() or ".." in Path(mod["source"]).parts:
            raise ModuleError(f"module {name}: 'source' must be a path inside this repository")
        units = mod.get("units", [])
        if not isinstance(units, list) or not all(isinstance(u, str) and _UNIT_RE.match(u) for u in units):
            raise ModuleError(f"module {name}: 'units' must be a list of unit names")
    return modules


def source_tree(source: str, *, repo: Path = REPO_ROOT) -> str:
    "The git tree id of a folder at HEAD, or '' when the folder is not in this repository."
    return _git(["rev-parse", "--verify", "--quiet", f"HEAD:{source.rstrip('/')}"], cwd=repo, check=False)


def check(modules: dict[str, dict[str, Any]], *, repo: Path = REPO_ROOT) -> list[str]:
    "What is wrong with the pins, as plain lines. A folder that has left this repository is fine:"
    problems = []
    for name, mod in sorted(modules.items()):
        tree = source_tree(mod["source"], repo=repo)
        if tree and tree != mod["tree"]:
            problems.append(
                f"{name}: {mod['source']} has changed since it was published "
                f"(folder {tree[:12]}, pinned {mod['tree'][:12]}). Run: python3 tools/maintenance/module_sync.py --publish {name}"
            )
    return problems


def _checkout_state(dest: Path) -> tuple[str, str]:
    return _git(["rev-parse", "HEAD"], cwd=dest), _git(["rev-parse", "HEAD^{tree}"], cwd=dest)


def apply_one(name: str, mod: dict[str, Any]) -> bool:
    "Put one module on its pinned commit. True when the checkout moved."
    dest = Path(mod["dest"])
    if not (dest / ".git").exists():
        print(f"module {name}: {dest} is not set up on this box -- skipping")
        return False
    head, _tree = _checkout_state(dest)
    if head == mod["commit"]:
        return False
    if _git(["status", "--porcelain"], cwd=dest):
        raise ModuleError(f"module {name}: {dest} has local changes; not touching it")
    _git(["fetch", "--quiet", "--no-tags", "--depth", "1", "origin", mod["commit"]], cwd=dest)
    fetched_tree = _git(["rev-parse", f"{mod['commit']}^{{tree}}"], cwd=dest)
    if fetched_tree != mod["tree"]:
        raise ModuleError(
            f"module {name}: commit {mod['commit'][:12]} holds tree {fetched_tree[:12]}, the manifest says {mod['tree'][:12]}; left on {head[:12]}"
        )
    _git(["checkout", "--quiet", "--detach", mod["commit"]], cwd=dest)
    print(f"module {name}: {head[:12]} -> {mod['commit'][:12]}")
    return True


def apply(modules: dict[str, dict[str, Any]]) -> int:
    failed = 0
    for name, mod in sorted(modules.items()):
        try:
            if apply_one(name, mod):
                for unit in mod.get("units", []):
                    print(f"RESTART {unit}")
        except ModuleError as exc:
            failed = 1
            print(f"module {name}: FAILED {exc}")
    return failed


def setup(name: str, mod: dict[str, Any]) -> None:
    dest = Path(mod["dest"])
    if (dest / ".git").exists():
        print(f"module {name}: {dest} is already set up")
        return
    if dest.exists() and any(dest.iterdir()):
        raise ModuleError(f"{dest} exists and is not empty; not touching it")
    dest.mkdir(parents=True, exist_ok=True)
    _git(["init", "--quiet"], cwd=dest)
    _git(["remote", "add", "origin", mod["repo"]], cwd=dest)
    _git(["config", "remote.origin.tagOpt", "--no-tags"], cwd=dest)
    _git(["fetch", "--quiet", "--no-tags", "--depth", "1", "origin", mod["commit"]], cwd=dest)
    tree = _git(["rev-parse", f"{mod['commit']}^{{tree}}"], cwd=dest)
    if tree != mod["tree"]:
        raise ModuleError(f"commit {mod['commit'][:12]} holds tree {tree[:12]}, the manifest says {mod['tree'][:12]}")
    _git(["checkout", "--quiet", "--detach", mod["commit"]], cwd=dest)
    print(f"module {name}: set up at {mod['commit'][:12]} in {dest}")


def publish(name: str, mod: dict[str, Any], *, manifest: Path = MANIFEST, repo: Path = REPO_ROOT, remote: str = "") -> str:
    "Push the folder at HEAD to the module repository as one new commit on its main branch, and"
    tree = source_tree(mod["source"], repo=repo)
    if not tree:
        raise ModuleError(f"{mod['source']} is not in this repository at HEAD")
    url = remote or mod.get("publish_url") or mod["repo"]
    _git(["fetch", "--quiet", "--no-tags", url, "main"], cwd=repo)
    parent = _git(["rev-parse", "FETCH_HEAD"], cwd=repo)
    if _git(["rev-parse", f"{parent}^{{tree}}"], cwd=repo) == tree:
        commit = parent
    else:
        head = _git(["rev-parse", "--short=12", "HEAD"], cwd=repo)
        commit = _git(["commit-tree", tree, "-p", parent, "-m", f"{name}: published from {head}"], cwd=repo)
        _git(["push", "--quiet", url, f"{commit}:refs/heads/main"], cwd=repo)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    raw["modules"][name]["commit"] = commit
    raw["modules"][name]["tree"] = tree
    manifest.write_text(json.dumps(raw, indent=2) + "\n", encoding="utf-8")
    return commit


DEPLOY_BRANCHES = ("main", "deploy/green")
DEPLOY_IDENTITY = {"GIT_AUTHOR_NAME": "CaseForge", "GIT_AUTHOR_EMAIL": "hello@caseforge.uk",
                   "GIT_COMMITTER_NAME": "CaseForge", "GIT_COMMITTER_EMAIL": "hello@caseforge.uk"}
_SOURCE_RE = re.compile(r"^Source: ([0-9a-f]{40})$", re.MULTILINE)


def deploy_source(message: str) -> str:
    "The source commit a deploy commit's message names, or '' when it names none."
    found = _SOURCE_RE.search(message)
    return found.group(1) if found else ""


DEPLOY_EXCLUDE = "deploy/deploy-exclude.txt"


def _exclude_rules(text: str) -> tuple[list[str], list[str]]:
    drops, keeps = [], []
    for raw in text.splitlines():
        line = raw.strip()
        if line and not line.startswith("#"):
            (keeps if line.startswith("!") else drops).append(line.lstrip("!"))
    return drops, keeps


def _rule_matches(path: str, rule: str) -> bool:
    if rule.endswith("/"):
        return path.startswith(rule)
    return fnmatch.fnmatchcase(path, rule) if any(ch in rule for ch in "*?[") else path == rule


def deploy_excluded(paths: list[str], rules_text: str) -> list[str]:
    "The paths the deploy repository leaves out: matched by a drop rule and by no keep rule."
    drops, keeps = _exclude_rules(rules_text)
    return [p for p in paths
            if any(_rule_matches(p, r) for r in drops) and not any(_rule_matches(p, r) for r in keeps)]


def _git_index(args: list[str], *, repo: Path, env: dict[str, str], stdin: str | bytes | None = None, text: bool = True):
    try:
        done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=text, input=stdin,
                              timeout=GIT_TIMEOUT_SECONDS, env=env)
    except subprocess.TimeoutExpired as exc:
        raise ModuleError(f"git {args[0]} did not finish in {GIT_TIMEOUT_SECONDS}s") from exc
    if done.returncode != 0:
        err = done.stderr if text else done.stderr.decode("utf-8", "replace")
        raise ModuleError(f"git {args[0]} failed ({done.returncode}): {err.strip()[:300]}")
    return done.stdout


def _blobs(repo: Path, rows: list[tuple[str, str, str]], env: dict[str, str]) -> dict[str, bytes]:
    "The content of each regular file in ``rows`` (mode, blob id, path), read in one git process."
    wanted = [(sha, path) for mode, sha, path in rows if mode in ("100644", "100755")]
    raw = _git_index(["cat-file", "--batch"], repo=repo, env=env, stdin="".join(f"{sha}\n" for sha, _ in wanted).encode(), text=False)
    out: dict[str, bytes] = {}
    at = 0
    for _sha, path in wanted:
        end = raw.index(b"\n", at)
        size = int(raw[at:end].split()[2])
        out[path] = raw[end + 1: end + 1 + size]
        at = end + 1 + size + 1
    return out


def _strip_comments():
    "The comment stripper, loaded only where a copy is published: it does not ship in the copy itself."
    here = str(Path(__file__).resolve().parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import strip_comments

    return strip_comments


def deploy_tree(*, repo: Path = REPO_ROOT, strip: bool = True) -> str:
    "The tree id the deploy repository gets: HEAD without the paths in deploy/deploy-exclude.txt, and (unless"
    rules = _git(["show", f"HEAD:{DEPLOY_EXCLUDE}"], cwd=repo, check=False)
    listing = _git(["ls-tree", "-r", "-z", "HEAD"], cwd=repo)
    rows: list[tuple[str, str, str]] = []
    for entry in filter(None, listing.split("\0")):
        meta, path = entry.split("\t", 1)
        mode, _kind, sha = meta.split()
        rows.append((mode, sha, path))
    gone = set(deploy_excluded([path for _, _, path in rows], rules))
    if not gone and not strip:
        return _git(["rev-parse", "HEAD^{tree}"], cwd=repo)
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(tmp) / "index")}
        _git_index(["read-tree", "HEAD"], repo=repo, env=env)
        if gone:
            _git_index(["update-index", "--force-remove", "-z", "--stdin"], repo=repo, env=env, stdin="\0".join(sorted(gone)) + "\0")
        if strip:
            strip_comments = _strip_comments()
            kept = [row for row in rows if row[2] not in gone]
            before = _blobs(repo, kept, env)
            try:
                after = strip_comments.strip_many(before)
                left = strip_comments.left_in(after)
            except strip_comments.StripError as exc:
                raise ModuleError(f"the deploy copy could not be stripped of comments: {exc}") from exc
            if left:
                worst = sorted(left.items(), key=lambda item: -item[1])[:5]
                raise ModuleError(f"{sum(left.values())} comment(s) left in {len(left)} file(s) of the deploy copy, such as "
                                  + ", ".join(f"{path} ({count})" for path, count in worst))
            changed = [path for path in before if after[path] != before[path]]
            if changed:
                staged = Path(tmp) / "blobs"
                staged.mkdir()
                for number, path in enumerate(changed):
                    (staged / str(number)).write_bytes(after[path])
                ids = _git_index(["hash-object", "-w", "--stdin-paths"], repo=repo, env=env,
                                 stdin="".join(f"{staged / str(number)}\n" for number in range(len(changed)))).split()
                modes = {path: mode for mode, _sha, path in kept}
                _git_index(["update-index", "--index-info"], repo=repo, env=env,
                           stdin="".join(f"{modes[path]} {sha}\t{path}\n" for path, sha in zip(changed, ids)))
        return _git_index(["write-tree"], repo=repo, env=env).strip()


def publish_deploy(url: str, *, repo: Path = REPO_ROOT, strip: bool = True) -> str:
    "Push this repository's tree at HEAD, less what deploy/deploy-exclude.txt drops, to the deploy repository"
    head = _git(["rev-parse", "HEAD"], cwd=repo)
    tree = deploy_tree(repo=repo, strip=strip)
    parent = ""
    if _git(["ls-remote", "--heads", url, DEPLOY_BRANCHES[0]], cwd=repo):
        _git(["fetch", "--quiet", "--no-tags", "--depth", "1", url, DEPLOY_BRANCHES[0]], cwd=repo)
        parent = _git(["rev-parse", "FETCH_HEAD"], cwd=repo)
        if _git(["rev-parse", f"{parent}^{{tree}}"], cwd=repo) == tree:
            return parent
    args = ["commit-tree", tree, "-m", f"CaseForge deploy\n\nSource: {head}"]
    if parent:
        args += ["-p", parent]
    try:
        done = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True, timeout=GIT_TIMEOUT_SECONDS,
                              env={**os.environ, **DEPLOY_IDENTITY})
    except subprocess.TimeoutExpired as exc:
        raise ModuleError(f"git commit-tree did not finish in {GIT_TIMEOUT_SECONDS}s") from exc
    if done.returncode != 0:
        raise ModuleError(f"git commit-tree failed ({done.returncode}): {done.stderr.strip()[:300]}")
    commit = done.stdout.strip()
    _git(["push", "--quiet", url, *[f"{commit}:refs/heads/{branch}" for branch in DEPLOY_BRANCHES]], cwd=repo)
    return commit


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--setup", metavar="NAME")
    mode.add_argument("--publish", metavar="NAME")
    mode.add_argument("--publish-deploy", metavar="URL")
    args = parser.parse_args(argv)
    try:
        if args.publish_deploy:
            print(f"deploy repository is at {publish_deploy(args.publish_deploy)[:12]}")
            return 0
        modules = load_manifest()
        if args.check:
            problems = check(modules)
            for line in problems:
                print(line)
            return 1 if problems else 0
        if args.apply:
            return apply(modules)
        name = args.setup or args.publish
        if name not in modules:
            raise ModuleError(f"no module named {name!r} in {MANIFEST.name}")
        if args.setup:
            setup(name, modules[name])
        else:
            print(f"module {name}: published and pinned at {publish(name, modules[name])[:12]}")
        return 0
    except ModuleError as exc:
        print(f"module_sync: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
