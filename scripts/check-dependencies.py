#!/usr/bin/env python3
"""Check the runtime command dependencies declared by every skill.

Each skill package carries a ``meta.json`` file with its required
executables. ``check-format.py`` checks that every skill package has exactly one valid meta.json.

Usage: python scripts/check-dependencies.py [SKILL ...]
       python scripts/check-dependencies.py --quiet
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


EXECUTABLE_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
NAME_PATTERN = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
VERSION_PATTERN = re.compile(r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$")
SKILL_META_FILE = "meta.json"
METADATA_SCHEMA_VERSION = 1


class SkillMetadataError(ValueError):
    """Skill metadata is missing or invalid."""


@dataclass(frozen=True)
class SkillMetadata:
    """Version and runtime commands for one skill.

    Every command must exist. There are no alternative or optional commands.
    """

    version: str
    required: tuple[str, ...] = ()
    detail: str | None = None


def collect_skill_metadata(root: Path) -> tuple[dict[str, SkillMetadata], list[str]]:
    """Load every skill package's metadata and return all problems together."""
    skills_dir = root / "skills"
    if not skills_dir.is_dir():
        return {}, [f"skills directory not found: {skills_dir}"]

    registry: dict[str, SkillMetadata] = {}
    problems: list[str] = []
    seen: set[str] = set()
    for skill_file in sorted(skills_dir.rglob("SKILL.md")):
        if ".git" in skill_file.relative_to(skills_dir).parts:
            continue
        package = skill_file.parent
        name = package.name
        if name in seen:
            problems.append(f"duplicate skill name {name!r}")
            continue
        seen.add(name)
        spec, package_problems = parse_skill_metadata(package / SKILL_META_FILE, root)
        problems.extend(package_problems)
        if spec is not None:
            registry[name] = spec
    if not seen:
        problems.append(f"no skill packages found in {skills_dir}")
    return registry, problems


def parse_skill_metadata(
    metadata_path: Path, root: Path
) -> tuple[SkillMetadata | None, list[str]]:
    """Parse one meta.json and return its metadata or every problem found in it."""
    relative = metadata_path.relative_to(root).as_posix()
    if not metadata_path.is_file():
        return None, [f"{relative}: missing skill metadata"]
    try:
        document = json.loads(metadata_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return None, [f"{relative}: invalid JSON: {exc}"]
    if not isinstance(document, dict):
        return None, [f"{relative}: expected a JSON object"]

    problems: list[str] = []
    schema_version = document.get("schemaVersion")
    if type(schema_version) is not int or schema_version != METADATA_SCHEMA_VERSION:
        problems.append(f"{relative}: schemaVersion must be {METADATA_SCHEMA_VERSION}")
    unknown_keys = set(document) - {"schemaVersion", "version", "requires", "detail"}
    if unknown_keys:
        problems.append(
            f"{relative}: unknown field(s): {', '.join(sorted(unknown_keys))}"
        )
    for key in ("version", "requires"):
        if key not in document:
            problems.append(f"{relative}: missing {key}")
    version = document.get("version")
    if "version" in document and (
        not isinstance(version, str) or VERSION_PATTERN.fullmatch(version) is None
    ):
        problems.append(f"{relative}: version must be stable SemVer MAJOR.MINOR.PATCH")
    required = document.get("requires")
    if "requires" in document and (
        not isinstance(required, list)
        or not all(isinstance(command, str) for command in required)
    ):
        problems.append(f"{relative}: requires must be a string list")
    detail = document.get("detail")
    if detail is not None and not isinstance(detail, str):
        problems.append(f"{relative}: detail must be a string")
    if problems:
        return None, problems
    return SkillMetadata(version=version, required=tuple(required), detail=detail), []


def load_skill_metadata(root: Path) -> dict[str, SkillMetadata]:
    """Return the registry, raising one error that lists every problem."""
    registry, problems = collect_skill_metadata(root)
    if problems:
        raise SkillMetadataError("\n".join(problems))
    return registry


def validate_skill_metadata(registry: dict[str, SkillMetadata]) -> list[str]:
    """Return structural problems in loaded skill metadata."""
    problems: list[str] = []
    for name, spec in registry.items():
        if not NAME_PATTERN.fullmatch(name):
            problems.append(f"{name}: invalid skill name")
        if spec.required != tuple(sorted(spec.required)) or len(spec.required) != len(
            set(spec.required)
        ):
            problems.append(f"{name}: required commands must be unique and sorted")
        for command in spec.required:
            if not EXECUTABLE_PATTERN.fullmatch(command):
                problems.append(f"{name}: invalid executable name {command!r}")
        if spec.detail is not None:
            if not spec.detail or spec.detail != spec.detail.strip():
                problems.append(f"{name}: detail must be a non-empty trimmed string")
            if not spec.required:
                problems.append(
                    f"{name}: detail requires at least one required command"
                )
    return problems


def command_succeeds(path: str, args: tuple[str, ...]) -> bool:
    """Return whether an executable can run the required subcommand."""
    try:
        result = subprocess.run(
            [path, *args],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def command_candidates(command: str) -> tuple[tuple[str, tuple[str, ...]], ...]:
    """Return executable and argument candidates for a logical command."""
    if command == "python3":
        return (
            ("python3", ()),
            ("python", ()),
            ("py", ("-3",)),
        )
    return ((command, ()),)


def has_command(command: str) -> bool:
    """Return whether a command and its required capabilities are available."""
    if command == "start" and sys.platform.startswith("win"):
        return True
    for executable, prefix in command_candidates(command):
        path = shutil.which(executable)
        if path is None:
            continue
        if command == "swift":
            if command_succeeds(path, (*prefix, "format", "--help")):
                return True
            continue
        if command == "cargo":
            rustdoc = shutil.which("rustdoc")
            if (
                rustdoc
                and command_succeeds(path, (*prefix, "fmt", "--version"))
                and command_succeeds(path, (*prefix, "clippy", "--version"))
                and command_succeeds(rustdoc, ("--version",))
            ):
                return True
            continue
        if command == "python3":
            if command_succeeds(
                path,
                (
                    *prefix,
                    "-c",
                    "raise SystemExit(__import__('sys').version_info < (3, 10))",
                ),
            ):
                return True
            continue
        return True
    return False


def missing_commands(spec: SkillMetadata) -> list[str]:
    """Return required commands that are unavailable."""
    return [command for command in spec.required if not has_command(command)]


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check runtime commands declared in each skill's meta.json."
    )
    parser.add_argument(
        "skills",
        nargs="*",
        help="skill directory names to check; omit to check every registered skill",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="print only missing dependencies and the summary",
    )
    args = parser.parse_args()

    root = Path(__file__).resolve().parent.parent
    registry, problems = collect_skill_metadata(root)
    problems += validate_skill_metadata(registry)
    if problems:
        print("Dependency specification problems:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 2

    unknown = sorted(set(args.skills) - set(registry))
    if unknown:
        print(f"unknown skill(s): {', '.join(unknown)}", file=sys.stderr)
        return 2
    selected = args.skills or list(registry)

    print("Dependency check:")
    missing_required = 0
    failing_skills = 0
    for name in selected:
        spec = registry[name]
        missing = missing_commands(spec)
        if missing:
            failing_skills += 1
            missing_required += len(missing)
            print(f"  MISSING  {name}: {', '.join(missing)}")
        elif not args.quiet:
            if spec.required:
                print(f"  OK       {name}")
            else:
                print(f"  OK       {name}: no external commands")

    print(
        f"Summary: {len(selected)} skill(s) checked; {missing_required} missing required "
        f"command(s) in {failing_skills} skill(s)."
    )
    return 1 if missing_required else 0


if __name__ == "__main__":
    sys.exit(main())
