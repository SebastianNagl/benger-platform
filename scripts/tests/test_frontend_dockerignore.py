"""services/frontend/.dockerignore keeps tests out of the image build context.

The release build hashes the frontend context into the image key
(`frontend:ctx-<sha256>`), so every file in the context that a test-only
commit can change (a Jest mock, a Jest or Stryker setting, a ratcheted
mutation floor, a Playwright config) triggers a full uncached `next build`
on the next release. The overlay frontends are copied into the same context
(benger-extended-frontend/, benger-rubric-frontend/,
benger-compliance-frontend/), so the patterns must cover them too.

The other direction matters as much: a pattern that is too wide drops a file
the build needs, and the image breaks. Both are checked here against the
tracked files of services/frontend plus a sample of overlay paths.

`excluded` follows moby/patternmatcher, which BuildKit uses: comments and
blank lines skipped, `*` and `?` within one path segment, `**` across
segments, a pattern matches a path or one of its parent directories, a
leading `!` re-includes, and the last matching pattern decides.
"""

from __future__ import annotations

import posixpath
import re
import subprocess
from fnmatch import fnmatchcase
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
FRONTEND = REPO / "services/frontend"
OVERLAY_DIRS = ("benger-extended-frontend", "benger-rubric-frontend", "benger-compliance-frontend")

# What counts as test code, independently of how .dockerignore spells it.
TEST_DIRS = {"__tests__", "__mocks__", "test-utils", "e2e"}
TEST_FILES = (
    "*.test.*",
    "*.spec.*",
    "jest.config*",
    "jest.setup*",
    "stryker.conf*",
    "mutation-floors.json",
    "playwright*.config.*",
    "mutation-gate.js",
    "enforce-jest-only.js",
    "run-e2e.sh",
    "smoke_manifest.txt",
)

# Files the image build reads (Dockerfile COPY lines, `next build`, its
# config files) and a sample of app and overlay sources.
NEEDED = [
    "package.json",
    "package-lock.json",
    "next.config.js",
    "tsconfig.json",
    "postcss.config.js",
    "tailwind.config.js",
    "types.d.ts",
    "docker-entrypoint.sh",
    "scripts/retain-static.js",
    "src/app/layout.tsx",
    "src/proxy.ts",
    "src/lib/extensions/overlays.js",
    "src/types/jest-dom.d.ts",
    ".env.example",
    "benger-extended-frontend/index.ts",
    "benger-extended-frontend/package.json",
    "benger-rubric-frontend/src/components/RubricPanel.tsx",
    "benger-compliance-frontend/src/lib/reports/fixture.ts",
]


def _compile(pattern: str) -> re.Pattern[str]:
    regex = ""
    i = 0
    while i < len(pattern):
        ch = pattern[i]
        if ch == "*":
            if pattern[i + 1 : i + 2] == "*":
                i += 2
                if pattern[i : i + 1] == "/":
                    i += 1
                    regex += "(?:.*/)?"
                else:
                    regex += ".*"
                continue
            regex += "[^/]*"
        elif ch == "?":
            regex += "[^/]"
        elif ch == "\\" and i + 1 < len(pattern):
            i += 1
            regex += re.escape(pattern[i])
        else:
            regex += re.escape(ch)
        i += 1
    return re.compile(f"^{regex}$")


def load_patterns(text: str) -> list[tuple[bool, re.Pattern[str]]]:
    patterns = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negate = line.startswith("!")
        if negate:
            line = line[1:].strip()
        line = posixpath.normpath(line).lstrip("/")
        patterns.append((negate, _compile(line)))
    return patterns


def excluded(path: str, patterns: list[tuple[bool, re.Pattern[str]]]) -> bool:
    parts = path.split("/")
    candidates = ["/".join(parts[: n + 1]) for n in range(len(parts))]
    result = False
    for negate, regex in patterns:
        if any(regex.match(candidate) for candidate in candidates):
            result = not negate
    return result


def is_test_file(path: str) -> bool:
    parts = path.split("/")
    if TEST_DIRS & set(parts[:-1]):
        return True
    return any(fnmatchcase(parts[-1], pattern) for pattern in TEST_FILES)


@pytest.fixture(scope="module")
def patterns():
    return load_patterns((FRONTEND / ".dockerignore").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def tracked() -> list[str]:
    out = subprocess.run(
        ["git", "-C", str(FRONTEND), "ls-files", "--", "."],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


def test_matcher_follows_buildkit_rules():
    pats = load_patterns("e2e\n**/__tests__\n*.md\n.env*\n!.env.example\n**/jest.config*.js\n")
    assert excluded("e2e/specs/login.spec.ts", pats)
    assert not excluded("src/e2e.ts", pats)
    assert excluded("src/a/__tests__/b.test.ts", pats)
    assert excluded("__tests__/x.ts", pats)
    assert excluded("README.md", pats)
    assert not excluded("docs/README.md", pats)
    assert excluded(".env.local", pats)
    assert not excluded(".env.example", pats)
    assert excluded("jest.config.stryker.js", pats)
    assert excluded("benger-rubric-frontend/jest.config.js", pats)


def test_tracked_files_were_found(tracked):
    assert "package.json" in tracked
    assert len(tracked) > 100


def test_no_test_file_reaches_the_context(tracked, patterns):
    test_files = [p for p in tracked if is_test_file(p)]
    assert test_files, "the test-file rule matched nothing; the check would pass vacuously"
    leaked = [p for p in test_files if not excluded(p, patterns)]
    assert not leaked, f"test files in the frontend build context: {leaked}"


@pytest.mark.parametrize("overlay", OVERLAY_DIRS)
def test_overlay_test_files_are_excluded(overlay, tracked, patterns):
    samples = [p for p in tracked if is_test_file(p)] + [
        "__mocks__/MilkdownEditor.tsx",
        "jest.config.js",
        "jest.config.stryker.js",
        "mutation-floors.json",
        "scripts/mutation-gate.js",
        "stryker.conf.json",
        "src/components/x/__tests__/panel.test.tsx",
    ]
    leaked = [f"{overlay}/{p}" for p in samples if not excluded(f"{overlay}/{p}", patterns)]
    assert not leaked, f"overlay test files in the frontend build context: {leaked}"


def test_build_inputs_stay_in_the_context(tracked, patterns):
    present = set(tracked)
    for path in NEEDED:
        if not path.startswith(OVERLAY_DIRS) and path != ".env.example":
            assert path in present, f"{path} is listed as a build input but is not tracked"
    dropped = [p for p in NEEDED if excluded(p, patterns)]
    assert not dropped, f".dockerignore drops files the build needs: {dropped}"


def test_app_sources_stay_in_the_context(tracked, patterns):
    dropped = [
        p
        for p in tracked
        if p.startswith(("src/", "public/")) and not is_test_file(p) and excluded(p, patterns)
    ]
    assert not dropped, f".dockerignore drops app sources: {dropped[:20]}"
