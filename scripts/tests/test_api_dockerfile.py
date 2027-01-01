"""The production images ship no C compiler.

Every package in services/api/uv.lock and services/workers/uv.lock installs
from a wheel, so a compiler in an image only adds weight and a toolchain an
attacker could use. A compiler may sit in a build-only stage (one the
production stage does not descend from), never in a stage the production
image inherits, such as the API's `base`.

The production stage of a Dockerfile is its last stage (a plain
`docker build` produces it); its ancestors are followed through `FROM <stage>`
lines.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
DOCKERFILES = [
    REPO / "services/api/Dockerfile",
    REPO / "services/workers/Dockerfile",
    REPO / "services/workers/Dockerfile.base",
]
COMPILERS = {"gcc", "g++", "cpp", "clang", "build-essential", "make", "cc", "binutils"}
_FROM = re.compile(r"^FROM\s+(?:--\S+\s+)*(\S+)(?:\s+AS\s+(\S+))?\s*$", re.IGNORECASE)
_INSTALL = re.compile(r"\b(?:apt-get|apt|apk)\s+(?:install|add)\b(?P<rest>[^;&|]*)")


def _instructions(text: str) -> list[str]:
    """Dockerfile instructions with line continuations joined, comments dropped."""
    out: list[str] = []
    current = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not current and (not line or line.startswith("#")):
            continue
        if line.startswith("#"):
            continue
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        out.append(current + line)
        current = ""
    if current:
        out.append(current)
    return out


def stages(text: str) -> list[dict]:
    """[{name, parent, runs}] in file order; parent is the image or stage name."""
    result: list[dict] = []
    for instruction in _instructions(text):
        match = _FROM.match(instruction)
        if match:
            result.append(
                {"name": match.group(2) or str(len(result)), "parent": match.group(1), "runs": []}
            )
        elif instruction.upper().startswith("RUN ") and result:
            result[-1]["runs"].append(instruction[4:])
    return result


def production_chain(text: str) -> list[dict]:
    """The last stage and every stage it descends from."""
    all_stages = stages(text)
    by_name = {s["name"]: s for s in all_stages}
    chain = [all_stages[-1]]
    while chain[-1]["parent"] in by_name:
        chain.append(by_name[chain[-1]["parent"]])
    return chain


def installed_packages(run: str) -> set[str]:
    packages: set[str] = set()
    for match in _INSTALL.finditer(run):
        packages |= {word for word in match.group("rest").split() if not word.startswith("-")}
    return packages


def test_parser_follows_the_production_chain():
    text = (
        "FROM python:3.13-slim AS base\n"
        "RUN apt-get update && apt-get install -y \\\n    curl \\\n    && rm -rf /x\n"
        "FROM base AS build\nRUN apt-get install -y gcc\n"
        "FROM base AS runner\nRUN echo hi\n"
        "FROM runner AS production\n"
    )
    chain = production_chain(text)
    assert [s["name"] for s in chain] == ["production", "runner", "base"]
    assert installed_packages(chain[-1]["runs"][0]) == {"curl"}
    assert installed_packages("apk add --no-cache gcc musl-dev && echo ok") == {"gcc", "musl-dev"}


@pytest.mark.parametrize("dockerfile", DOCKERFILES, ids=lambda p: str(p.relative_to(REPO)))
def test_production_image_installs_no_compiler(dockerfile: Path):
    for stage in production_chain(dockerfile.read_text(encoding="utf-8")):
        for run in stage["runs"]:
            found = installed_packages(run) & COMPILERS
            assert not found, (
                f"{dockerfile.relative_to(REPO)} stage {stage['name']!r} installs {sorted(found)}, "
                "which the production image inherits; install build tools in a build-only stage"
            )
