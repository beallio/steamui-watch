#!/usr/bin/env python3
"""Build and validate the compact Decky CSS classes feed from stable.json and beta.json."""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TypedDict, TypeIs

SCHEMA_VERSION = 1
MAX_MANIFEST_BYTES = 64 * 1024
MAX_CANDIDATES_PER_KEY = 6

# Matches valid single CSS class identifiers (rejects leading hyphen + digit like "-1abc").
CSS_IDENTIFIER_RE = re.compile(r"^-?[A-Za-z_][A-Za-z0-9_-]*$")
UID_RE = re.compile(r"^[A-Za-z0-9_-]+$")
WEBPACK_DUMP_RE = re.compile(r"^(\d+)\.(stable|beta)\.json$")


class ManifestVersions(TypedDict):
    stable: str
    beta: str


class Manifest(TypedDict):
    schema: int
    revision: int
    versions: ManifestVersions
    classes: dict[str, list[str]]


def is_valid_css_identifier(value: object) -> TypeIs[str]:
    return isinstance(value, str) and bool(CSS_IDENTIFIER_RE.fullmatch(value))


def _is_strict_int(value: object) -> TypeIs[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def load_keys(path: Path) -> list[str]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"{path}: keys file must be a non-empty JSON array")
    keys: list[str] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, str) or not UID_RE.fullmatch(item):
            raise ValueError(f"{path}: invalid canonical UID {item!r}")
        if item in seen:
            raise ValueError(f"{path}: duplicate canonical UID {item!r}")
        seen.add(item)
        keys.append(item)
    return keys


def _latest_dump_versions(mappings_dir: Path) -> tuple[str, str]:
    webpack_dir = mappings_dir / "webpack"
    latest: dict[str, int] = {}
    if webpack_dir.is_dir():
        for entry in webpack_dir.iterdir():
            match = WEBPACK_DUMP_RE.fullmatch(entry.name)
            if not match:
                continue
            version = int(match.group(1))
            branch = match.group(2)
            if version > latest.get(branch, -1):
                latest[branch] = version
    stable = str(latest["stable"]) if "stable" in latest else ""
    beta = str(latest["beta"]) if "beta" in latest else ""
    if not stable or not beta:
        raise ValueError(
            f"{mappings_dir}: missing latest webpack stable/beta dump versions "
            f"(stable={stable!r}, beta={beta!r})"
        )
    return stable, beta


def _latest_target(mapping: Mapping[str, object], uid: str) -> str | None:
    entries = mapping.get(uid)
    if not isinstance(entries, list) or not entries:
        return None
    latest = entries[-1]
    return latest if is_valid_css_identifier(latest) else None


def validate_manifest(data: object, *, raw_bytes: int | None = None) -> Manifest:
    if raw_bytes is not None and raw_bytes > MAX_MANIFEST_BYTES:
        raise ValueError(f"manifest exceeds {MAX_MANIFEST_BYTES} bytes ({raw_bytes})")
    if not isinstance(data, dict):
        raise ValueError("manifest root must be a JSON object")
    schema = data.get("schema")
    if not _is_strict_int(schema) or schema != SCHEMA_VERSION:
        raise ValueError(f"unsupported manifest schema: {schema!r}")
    revision = data.get("revision")
    if not _is_strict_int(revision) or revision <= 0:
        raise ValueError(f"manifest revision must be a positive integer: {revision!r}")
    versions = data.get("versions")
    if not isinstance(versions, dict):
        raise ValueError("manifest versions must be a JSON object")
    stable_ver = versions.get("stable")
    beta_ver = versions.get("beta")
    if not isinstance(stable_ver, str) or not stable_ver.strip():
        raise ValueError("manifest versions.stable must be a non-empty string")
    if not isinstance(beta_ver, str) or not beta_ver.strip():
        raise ValueError("manifest versions.beta must be a non-empty string")
    classes = data.get("classes")
    if not isinstance(classes, dict) or not classes:
        raise ValueError("manifest classes must be a non-empty JSON object")

    validated_classes: dict[str, list[str]] = {}
    for uid, candidates in classes.items():
        if not isinstance(uid, str) or not UID_RE.fullmatch(uid):
            raise ValueError(f"invalid UID in manifest classes: {uid!r}")
        if not isinstance(candidates, list) or not candidates:
            raise ValueError(f"manifest classes[{uid!r}] must be a non-empty list")
        if len(candidates) > MAX_CANDIDATES_PER_KEY:
            raise ValueError(
                f"manifest classes[{uid!r}] exceeds {MAX_CANDIDATES_PER_KEY} candidates"
            )
        seen: set[str] = set()
        clean: list[str] = []
        for candidate in candidates:
            if not is_valid_css_identifier(candidate):
                raise ValueError(f"invalid CSS class identifier {candidate!r} for {uid!r}")
            if candidate in seen:
                raise ValueError(f"duplicate CSS class identifier {candidate!r} for {uid!r}")
            seen.add(candidate)
            clean.append(candidate)
        validated_classes[uid] = clean

    encoded = json.dumps(data, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_MANIFEST_BYTES:
        raise ValueError(f"manifest exceeds {MAX_MANIFEST_BYTES} bytes ({len(encoded)})")

    return {
        "schema": SCHEMA_VERSION,
        "revision": revision,
        "versions": {"stable": stable_ver, "beta": beta_ver},
        "classes": validated_classes,
    }


def build_manifest(
    mappings_dir: Path,
    keys: Sequence[str],
    *,
    previous: Mapping[str, object] | None = None,
    now: int | None = None,
) -> Manifest:
    stable_path = mappings_dir / "stable.json"
    beta_path = mappings_dir / "beta.json"
    stable_map = json.loads(stable_path.read_text(encoding="utf-8"))
    beta_map = json.loads(beta_path.read_text(encoding="utf-8"))
    if not isinstance(stable_map, dict) or not isinstance(beta_map, dict):
        raise ValueError("stable.json and beta.json must be JSON objects")

    stable_ver, beta_ver = _latest_dump_versions(mappings_dir)
    prev_validated = validate_manifest(previous) if previous is not None else None
    prev_classes: dict[str, list[str]] = (
        prev_validated["classes"] if prev_validated is not None else {}
    )
    prev_revision = prev_validated["revision"] if prev_validated is not None else 0

    classes: dict[str, list[str]] = {}
    for uid in keys:
        merged: list[str] = []
        for candidate in (
            _latest_target(beta_map, uid),
            _latest_target(stable_map, uid),
            *prev_classes.get(uid, ()),
        ):
            if candidate is None or candidate in merged:
                continue
            merged.append(candidate)
            if len(merged) >= MAX_CANDIDATES_PER_KEY:
                break
        if merged:
            classes[uid] = merged

    if not classes:
        raise ValueError("no allowlisted CSS class UIDs resolved from stable.json/beta.json")

    if prev_validated is not None and classes == prev_classes:
        revision = prev_revision
    else:
        timestamp = int(time.time()) if now is None else int(now)
        version_floor = max(int(stable_ver), int(beta_ver))
        revision = max(prev_revision + 1, timestamp, version_floor)

    manifest: Manifest = {
        "schema": SCHEMA_VERSION,
        "revision": revision,
        "versions": {"stable": stable_ver, "beta": beta_ver},
        "classes": classes,
    }
    return validate_manifest(manifest)


def validate_file(path: Path) -> Manifest:
    raw = path.read_bytes()
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError(f"{path}: exceeds {MAX_MANIFEST_BYTES} bytes ({len(raw)})")
    return validate_manifest(json.loads(raw.decode("utf-8")), raw_bytes=len(raw))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Generate or validate the Decky CSS classes Pages feed."
    )
    parser.add_argument("mappings_dir", nargs="?", type=Path, help="Path to mapping-data checkout")
    parser.add_argument("--output", type=Path, help="Output path for decky-css-classes.json")
    parser.add_argument(
        "--keys",
        type=Path,
        default=Path(__file__).resolve().with_name("decky_css_classes_keys.json"),
        help="Path to allowlisted canonical UID JSON array",
    )
    parser.add_argument(
        "--previous",
        type=Path,
        help="Optional previously published decky-css-classes.json to merge history from",
    )
    parser.add_argument(
        "--validate",
        type=Path,
        help="Validate an existing decky-css-classes.json file and exit",
    )
    args = parser.parse_args(argv)

    if args.validate is not None:
        validate_file(args.validate)
        return 0

    if args.mappings_dir is None or args.output is None:
        parser.error("mappings_dir and --output are required unless --validate is given")

    keys = load_keys(args.keys)
    previous = validate_file(args.previous) if args.previous is not None else None
    manifest = build_manifest(args.mappings_dir, keys, previous=previous)
    encoded = json.dumps(manifest, indent=2) + "\n"
    if len(encoded.encode("utf-8")) > MAX_MANIFEST_BYTES:
        encoded = json.dumps(manifest, separators=(",", ":")) + "\n"
    if len(encoded.encode("utf-8")) > MAX_MANIFEST_BYTES:
        raise ValueError(f"serialized manifest exceeds {MAX_MANIFEST_BYTES} bytes")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(encoded, encoding="utf-8")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"decky_css_classes: {exc}", file=sys.stderr)
        raise SystemExit(1)
