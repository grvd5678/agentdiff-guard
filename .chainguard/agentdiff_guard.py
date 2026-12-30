#!/usr/bin/env python3
"""AgentDiff & Slopsquatting Guard for Chainguard Checks.

Self-contained (Python 3 standard library + git) so copying `.chainguard/`
into any repository works out of the box.

Modes:
  - hygiene:   Scans PR diff (added lines only) for silent type/lint/test
               bypasses, leftover AI stubs, and oversized PR blast radius.
  - slopsquat: Scans PR diff for newly added npm / PyPI dependencies and
               verifies they exist and are not newly registered (<14 days).
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional


@dataclass(frozen=True)
class Finding:
    file: str
    line: int
    rule: str
    message: str

    def format(self) -> str:
        loc = f"{self.file}:{self.line}" if self.line > 0 else self.file
        return f"{loc}: [{self.rule}] {self.message}"


# Patterns checked ONLY on newly added lines in the PR diff.
HYGIENE_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "BYPASS-TS-IGNORE",
        re.compile(r"@ts-(?:ignore|expect-error|nocheck)\b"),
        "TypeScript suppression added; fix the underlying type error instead of silencing it.",
    ),
    (
        "BYPASS-ESLINT",
        re.compile(r"\beslint-disable(?:-next-line|-line)?\b"),
        "ESLint suppression added; resolve the lint rule instead of disabling it.",
    ),
    (
        "BYPASS-PYTHON-LINT",
        re.compile(r"#\s*(?:type:\s*ignore|noqa)\b"),
        "Python type/lint suppression added; address the issue directly.",
    ),
    (
        "SKIPPED-TEST",
        re.compile(
            r"\b(?:it|test|describe|context)\.skip\s*\("
            r"|\b(?:xit|xtest|xdescribe)\s*\("
            r"|@(?:pytest\.mark\.skip|unittest\.skip)\b"
        ),
        "Skipped test introduced; do not bypass failing tests in PRs.",
    ),
    (
        "AI-STUB-TODO",
        re.compile(r"(?://|#|\*)\s*(?:TODO|FIXME|XXX|HACK)\b"),
        "Leftover TODO/FIXME marker introduced; finish implementation or link a tracked issue.",
    ),
    (
        "AI-STUB-NOT-IMPL",
        re.compile(
            r"\bNotImplementedError\b|throw\s+new\s+Error\s*\(\s*['\"`]not\s+implemented",
            re.IGNORECASE,
        ),
        "Unimplemented stub introduced in PR.",
    ),
]

# Skip scanning the guard itself or test fixtures for intentional pattern examples.
IGNORED_PATH_PREFIXES = (".chainguard/", "tests/", "test/")

NPM_SECTIONS = {
    "dependencies",
    "devDependencies",
    "peerDependencies",
    "optionalDependencies",
}

REQ_LINE_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:[=<>!~\[;].*)?$")
PYPROJECT_DEP_RE = re.compile(
    r"""^\s*["']([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]+\])?(?:\s*[=<>!~;@].*)?["']\s*,?\s*$"""
)
HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def run_git(args: list[str], cwd: Optional[Path] = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def resolve_diff_base(cwd: Optional[Path] = None) -> Optional[str]:
    """Find the best base commit/ref to diff HEAD against."""
    candidates: list[str] = []
    for env_key in ("CHAINGUARD_BASE_REVISION", "PR_BASE", "GITHUB_BASE_REF"):
        val = os.environ.get(env_key, "").strip()
        if val:
            candidates.append(val)
            if not val.startswith("origin/"):
                candidates.append(f"origin/{val}")

    for ref in candidates:
        res = run_git(["rev-parse", "--verify", "--quiet", ref], cwd=cwd)
        if res.returncode == 0:
            mb = run_git(["merge-base", "HEAD", ref], cwd=cwd)
            if mb.returncode == 0 and mb.stdout.strip():
                return mb.stdout.strip()
            return ref

    for default_ref in ("origin/main", "origin/master", "main", "master"):
        mb = run_git(["merge-base", "HEAD", default_ref], cwd=cwd)
        if mb.returncode == 0 and mb.stdout.strip():
            head = run_git(["rev-parse", "HEAD"], cwd=cwd).stdout.strip()
            if mb.stdout.strip() != head:
                return mb.stdout.strip()

    prev = run_git(["rev-parse", "--verify", "--quiet", "HEAD~1"], cwd=cwd)
    if prev.returncode == 0:
        return "HEAD~1"
    return None


def get_changed_files(base: str, cwd: Optional[Path] = None) -> list[str]:
    res = run_git(["diff", "--name-only", "--diff-filter=ACMR", f"{base}..HEAD"], cwd=cwd)
    if res.returncode != 0:
        return []
    return [line.strip() for line in res.stdout.splitlines() if line.strip()]


def parse_added_lines(diff_text: str) -> list[tuple[str, int, str]]:
    """Parse unified git diff output into (file_path, new_line_num, line_content)."""
    added: list[tuple[str, int, str]] = []
    current_file: Optional[str] = None
    new_line = 0

    for raw in diff_text.splitlines():
        if raw.startswith("+++ b/"):
            current_file = raw[6:].strip()
            continue
        if raw.startswith("+++ /dev/null"):
            current_file = None
            continue
        if raw.startswith("@@ "):
            m = HUNK_RE.match(raw)
            if m:
                new_line = int(m.group(1))
            continue
        if current_file is None:
            continue
        if raw.startswith("+") and not raw.startswith("+++"):
            added.append((current_file, new_line, raw[1:]))
            new_line += 1
        elif not raw.startswith("-"):
            new_line += 1

    return added


def is_ignored_path(path: str) -> bool:
    norm = path.replace("\\", "/")
    return norm.startswith(IGNORED_PATH_PREFIXES)


def scan_hygiene(
    added_lines: Iterable[tuple[str, int, str]],
    changed_files: list[str],
    max_changed_files: int = 25,
) -> list[Finding]:
    findings: list[Finding] = []

    non_ignored_files = [f for f in changed_files if not is_ignored_path(f)]
    if max_changed_files > 0 and len(non_ignored_files) > max_changed_files:
        findings.append(
            Finding(
                file=".",
                line=0,
                rule="BLAST-RADIUS",
                message=(
                    f"PR modifies {len(non_ignored_files)} files "
                    f"(limit: {max_changed_files}). Split large agent changes into smaller PRs."
                ),
            )
        )

    for file_path, line_no, text in added_lines:
        if is_ignored_path(file_path):
            continue
        for rule_id, pattern, msg in HYGIENE_RULES:
            if pattern.search(text):
                findings.append(Finding(file=file_path, line=line_no, rule=rule_id, message=msg))

    return findings


def extract_added_npm_packages(
    base_content: Optional[str], head_content: str
) -> list[tuple[str, int]]:
    """Return (package_name, approx_line) for npm dependencies added in head_content."""
    try:
        head_json = json.loads(head_content)
    except json.JSONDecodeError:
        return []

    base_pkgs: set[str] = set()
    if base_content:
        try:
            base_json = json.loads(base_content)
            for sec in NPM_SECTIONS:
                deps = base_json.get(sec)
                if isinstance(deps, dict):
                    base_pkgs.update(deps.keys())
        except json.JSONDecodeError:
            pass

    added_pkgs: list[str] = []
    seen: set[str] = set()
    for sec in NPM_SECTIONS:
        deps = head_json.get(sec)
        if isinstance(deps, dict):
            for pkg in deps.keys():
                if pkg not in base_pkgs and pkg not in seen:
                    seen.add(pkg)
                    added_pkgs.append(pkg)

    lines = head_content.splitlines()
    results: list[tuple[str, int]] = []
    for pkg in added_pkgs:
        line_no = 1
        needle = f'"{pkg}"'
        for idx, line in enumerate(lines, start=1):
            if needle in line:
                line_no = idx
                break
        results.append((pkg, line_no))
    return results


def extract_added_pypi_packages(
    added_lines: Iterable[tuple[str, int, str]],
) -> list[tuple[str, int, str]]:
    """Extract (file, line, package_name) from added lines in requirements/pyproject files."""
    results: list[tuple[str, int, str]] = []
    for file_path, line_no, text in added_lines:
        name = Path(file_path).name
        stripped = text.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("-"):
            continue
        if name.startswith("requirements") and name.endswith(".txt"):
            m = REQ_LINE_RE.match(stripped)
            if m:
                results.append((file_path, line_no, m.group(1)))
        elif name == "pyproject.toml":
            m = PYPROJECT_DEP_RE.match(stripped)
            if m:
                results.append((file_path, line_no, m.group(1)))
    return results


def fetch_json(url: str, timeout: int = 8) -> tuple[int, Optional[dict]]:
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "agentdiff-guard/1.0 (Chainguard Checks)"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
            return resp.status, data
    except urllib.error.HTTPError as e:
        return e.code, None
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
        return 0, None


def parse_iso_utc(ts: str) -> Optional[dt.datetime]:
    if not ts:
        return None
    try:
        norm = ts.replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(norm)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        return parsed.astimezone(dt.timezone.utc)
    except ValueError:
        return None


def check_npm_package(
    pkg: str,
    file_path: str,
    line_no: int,
    min_age_days: int,
    fetcher=fetch_json,
    now: Optional[dt.datetime] = None,
) -> Optional[Finding]:
    encoded = urllib.parse.quote(pkg, safe="@/")
    status, data = fetcher(f"https://registry.npmjs.org/{encoded}")
    if status == 404:
        return Finding(
            file=file_path,
            line=line_no,
            rule="SLOPSQUAT-NOT-FOUND",
            message=f"npm package '{pkg}' does not exist on registry.npmjs.org (possible AI hallucination).",
        )
    if status != 200 or not isinstance(data, dict):
        return None

    created_str = (data.get("time") or {}).get("created")
    created_dt = parse_iso_utc(created_str) if isinstance(created_str, str) else None
    if created_dt is not None and min_age_days > 0:
        ref_now = now or dt.datetime.now(dt.timezone.utc)
        age_days = (ref_now - created_dt).days
        if age_days < min_age_days:
            return Finding(
                file=file_path,
                line=line_no,
                rule="SLOPSQUAT-NEW-PKG",
                message=(
                    f"npm package '{pkg}' was created only {age_days} day(s) ago "
                    f"(minimum: {min_age_days}); verify it is not a slopsquatted package."
                ),
            )
    return None


def check_pypi_package(
    pkg: str,
    file_path: str,
    line_no: int,
    min_age_days: int,
    fetcher=fetch_json,
    now: Optional[dt.datetime] = None,
) -> Optional[Finding]:
    encoded = urllib.parse.quote(pkg, safe="")
    status, data = fetcher(f"https://pypi.org/pypi/{encoded}/json")
    if status == 404:
        return Finding(
            file=file_path,
            line=line_no,
            rule="SLOPSQUAT-NOT-FOUND",
            message=f"PyPI package '{pkg}' does not exist on pypi.org (possible AI hallucination).",
        )
    if status != 200 or not isinstance(data, dict):
        return None

    releases = data.get("releases") or {}
    earliest: Optional[dt.datetime] = None
    if isinstance(releases, dict):
        for files in releases.values():
            if not isinstance(files, list):
                continue
            for item in files:
                if not isinstance(item, dict):
                    continue
                ts = parse_iso_utc(item.get("upload_time_iso_8601", ""))
                if ts and (earliest is None or ts < earliest):
                    earliest = ts

    if earliest is not None and min_age_days > 0:
        ref_now = now or dt.datetime.now(dt.timezone.utc)
        age_days = (ref_now - earliest).days
        if age_days < min_age_days:
            return Finding(
                file=file_path,
                line=line_no,
                rule="SLOPSQUAT-NEW-PKG",
                message=(
                    f"PyPI package '{pkg}' was first uploaded only {age_days} day(s) ago "
                    f"(minimum: {min_age_days}); verify it is not a slopsquatted package."
                ),
            )
    return None


def run_hygiene_mode(base: str, cwd: Optional[Path] = None) -> int:
    changed_files = get_changed_files(base, cwd=cwd)
    if not changed_files:
        print("agentdiff-hygiene: no changed files in PR; passing quietly.")
        return 0

    diff_res = run_git(["diff", "--unified=0", f"{base}..HEAD"], cwd=cwd)
    if diff_res.returncode != 0:
        print("agentdiff-hygiene: unable to compute git diff; passing quietly.")
        return 0

    added_lines = parse_added_lines(diff_res.stdout)
    max_files = int(os.environ.get("MAX_CHANGED_FILES", "25"))
    findings = scan_hygiene(added_lines, changed_files, max_changed_files=max_files)

    if not findings:
        print(f"agentdiff-hygiene: checked {len(changed_files)} file(s), 0 issues found.")
        return 0

    print(f"agentdiff-hygiene: found {len(findings)} issue(s):")
    for f in findings:
        print(f"  {f.format()}")
    return 1


def run_slopsquat_mode(base: str, cwd: Optional[Path] = None) -> int:
    changed_files = get_changed_files(base, cwd=cwd)
    if not changed_files:
        print("agentdiff-slopsquat: no changed files in PR; passing quietly.")
        return 0

    min_age_days = int(os.environ.get("MIN_PACKAGE_AGE_DAYS", "14"))
    findings: list[Finding] = []
    checked_count = 0

    for rel_path in changed_files:
        if Path(rel_path).name == "package.json":
            head_path = (cwd or Path(".")) / rel_path
            if not head_path.is_file():
                continue
            head_content = head_path.read_text(encoding="utf-8", errors="replace")
            base_res = run_git(["show", f"{base}:{rel_path}"], cwd=cwd)
            base_content = base_res.stdout if base_res.returncode == 0 else None
            for pkg, line_no in extract_added_npm_packages(base_content, head_content):
                checked_count += 1
                finding = check_npm_package(pkg, rel_path, line_no, min_age_days=min_age_days)
                if finding:
                    findings.append(finding)

    dep_files = [
        f
        for f in changed_files
        if (Path(f).name.startswith("requirements") and Path(f).name.endswith(".txt"))
        or Path(f).name == "pyproject.toml"
    ]
    if dep_files:
        diff_res = run_git(["diff", "--unified=0", f"{base}..HEAD", "--", *dep_files], cwd=cwd)
        if diff_res.returncode == 0:
            added_lines = parse_added_lines(diff_res.stdout)
            for file_path, line_no, pkg in extract_added_pypi_packages(added_lines):
                checked_count += 1
                finding = check_pypi_package(pkg, file_path, line_no, min_age_days=min_age_days)
                if finding:
                    findings.append(finding)

    if checked_count == 0:
        print("agentdiff-slopsquat: no new npm or PyPI dependencies added; passing quietly.")
        return 0

    if not findings:
        print(f"agentdiff-slopsquat: verified {checked_count} new package(s); all look legitimate.")
        return 0

    print(f"agentdiff-slopsquat: flagged {len(findings)} package(s):")
    for f in findings:
        print(f"  {f.format()}")
    return 1


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[1] not in ("hygiene", "slopsquat"):
        print("Usage: agentdiff_guard.py <hygiene|slopsquat>", file=sys.stderr)
        return 2

    mode = argv[1]
    base = resolve_diff_base()
    if not base:
        print(f"agentdiff-{mode}: no diff base available (initial commit); passing quietly.")
        return 0

    if mode == "hygiene":
        return run_hygiene_mode(base)
    return run_slopsquat_mode(base)


if __name__ == "__main__":
    sys.exit(main(sys.argv))
