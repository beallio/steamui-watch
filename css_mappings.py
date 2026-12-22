"""Dump Steam Deck UI CSS class modules into a mappings checkout and build the CSS Loader lists.

Reads Valve's Steam Deck client manifests, downloads the matching steamui bundle,
writes webpack/<version>.<stable|beta>.json and webpack-literals/<version>.<stable|beta>.json
(class names Steam's own CSS uses as written) and runs the upstream mapping scripts.
"""

import argparse
import gzip
import hashlib
import io
import json
import re
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

import vite_css

CDN = "https://client-update.steamstatic.com"
# Valve client branch -> CSSLoader-Mappings file suffix.
BRANCHES = {"stable": "stable", "publicbeta": "beta"}
PIPELINE = ("webpack_id_mappings.py", "classname_mappings.py", "backport_classname_mappings.py")
FINGERPRINT_DIR = "css-fingerprints"
# Reviewed old->new class pairs that no matcher rule can recover, keyed by Vite client version.
REVIEWED_PAIRS = Path(__file__).with_name("reviewed_class_pairs.json")
# Upstream dumps hold 500+ modules; far fewer means the bundle format changed under the parser.
MIN_MODULES = 400

_STR = r'"(?:[^"\\]|\\.)*"'
_ENTRY = rf'\s*({_STR}|[A-Za-z_$][\w$]*)\s*:\s*({_STR})\s*'
# Minified `123:(e=>{e.exports={a:"b"}})` and Prettier `123: (e) => {\n e.exports = { a: "b" };`.
_MODULE = re.compile(
    rf'(?<![\w$.])(\d+)\s*:\s*\(?\s*\(?\s*([\w$]+)\s*\)?\s*=>\s*\{{\s*\2\.exports\s*=\s*'
    rf'\{{((?:{_ENTRY},)*(?:{_ENTRY})?)\s*\}}'
)
_ENTRY_RE = re.compile(_ENTRY)
_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|(.))", re.S)
_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": ""}
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_CSS_PRELUDE = re.compile(r"([^{}]+)\{")
_CSS_CLASS = re.compile(r"\.(-?[_a-zA-Z][\w-]*)")


def _js_string(literal):
    """Decode a double-quoted JS string literal; minifiers emit \\xHH, which JSON rejects."""
    decoded = _ESCAPE.sub(
        lambda m: chr(int(m[1] or m[2] or m[3], 16)) if m[4] is None else _SIMPLE_ESCAPES.get(m[4], m[4]),
        literal[1:-1],
    )
    # Join \uD83D\uDE00-style surrogate pairs into one character.
    return decoded.encode("utf-16", "surrogatepass").decode("utf-16")


def extract_class_modules(sources):
    """Return {webpack module id: {property: class}} like @decky/ui classModuleMap."""
    modules = {}
    for src in sources:
        for match in _MODULE.finditer(src):
            entries = {
                (_js_string(key) if key.startswith('"') else key): _js_string(value)
                for key, value in _ENTRY_RE.findall(match.group(3))
            }
            # Same exclusions as @decky/ui class-mapper.js.
            if not entries or (len(entries) == 1 and "version" in entries):
                continue
            if len(entries) > 1000 and "AboutSettings" in entries:
                continue
            modules[match.group(1)] = entries
    return modules


def literal_classes(css_sources, modules, *, exclude_vite_hashes=False):
    """Return the class names Steam's CSS selectors use as written, not through an exported module class."""
    exported = {value for module in modules.values() for value in module.values()}
    used = {
        name
        for src in css_sources
        for prelude in _CSS_PRELUDE.findall(_CSS_COMMENT.sub("", src))
        for name in _CSS_CLASS.findall(prelude)
    }
    plain = used - exported
    if exclude_vite_hashes:
        plain = {name for name in plain if not vite_css.is_vite_hash(name)}
    return sorted(plain)


def _get(url):
    request = urllib.request.Request(url, headers={"User-Agent": "steamui-watch"})
    with urllib.request.urlopen(request, timeout=300) as response:
        return response.read()


def fetch_manifest(branch):
    """Return (client version, steamui_websrc_all fields) for a Steam Deck client branch."""
    manifest = _get(f"{CDN}/steam_client_steamdeck_{branch}_steamrt64").decode()
    version = re.search(r'"version"\s+"(\d+)"', manifest)
    block = re.search(r'"steamui_websrc_all"\s*\{([^}]*)\}', manifest)
    if not version or not block:
        raise SystemExit(f"{branch}: manifest has no version or steamui_websrc_all entry")
    fields = dict(re.findall(r'"(\w+)"\s+"([^"]*)"', block.group(1)))
    if "file" not in fields or "sha2" not in fields:
        raise SystemExit(f"{branch}: steamui_websrc_all entry has no file or sha2")
    return version.group(1), fields


def download_bundle(fields):
    """Return {file name: text} for the JS and CSS files of the verified steamui bundle."""
    data = _get(f"{CDN}/{fields['file']}")
    if hashlib.sha256(data).hexdigest() != fields["sha2"].lower():
        raise SystemExit(f"{fields['file']}: SHA-256 does not match the manifest")
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        return {n: bundle.read(n).decode("utf-8", "replace") for n in bundle.namelist() if n.endswith((".js", ".css"))}


def download_sources(fields):
    return [text for name, text in download_bundle(fields).items() if name.endswith(".js")]


def _read_mapping_output(path):
    try:
        mappings = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as error:
        raise SystemExit(f"{path.name}: cannot read valid mapping JSON: {error}") from error
    if not isinstance(mappings, dict) or not mappings:
        raise SystemExit(f"{path.name}: expected a nonempty JSON object")
    return mappings


def _validate_mapping_output(path):
    for module_id, history in _read_mapping_output(path).items():
        if not isinstance(history, list) or not history or any(not isinstance(name, str) for name in history):
            raise SystemExit(f"{path.name}: history for {module_id!r} must be a nonempty list of strings")


def validate_mapping_history(path):
    """Check both generated and retained CSS Loader 2.2 histories before publication."""
    history = _read_mapping_output(path)
    versions = history.get("versions")
    if not isinstance(versions, dict) or not versions:
        raise SystemExit(f"{path.name}: expected a nonempty versions object")
    for version, branches in versions.items():
        if not isinstance(branches, list) or not branches or any(b not in BRANCHES.values() for b in branches):
            raise SystemExit(f"{path.name}: expected stable or beta branches for version {version!r}")
    modules = history.get("module_mappings")
    if not isinstance(modules, dict) or not modules:
        raise SystemExit(f"{path.name}: expected a nonempty module_mappings object")
    for module_id, module in modules.items():
        if not (isinstance(module, dict) and "name" in module and isinstance(module["name"], str | None)
                and isinstance(module.get("ids"), dict) and isinstance(module.get("classname_mappings"), dict)
                and isinstance(module.get("ignore_webpack_keys"), list)):
            raise SystemExit(f"{path.name}: invalid mapping history for module {module_id!r}")


def _emit_mapping_history(repo):
    output = repo / "mappings.json"
    output.unlink(missing_ok=True)  # A successful run must produce a new file.
    try:
        if not (repo / "emit_mappings.py").is_file():
            raise FileNotFoundError("emit_mappings.py is missing")
        print("running emit_mappings.py", flush=True)
        subprocess.run([sys.executable, "emit_mappings.py"], cwd=repo, check=True)
        validate_mapping_history(output)
    except (OSError, subprocess.CalledProcessError, SystemExit) as error:
        output.unlink(missing_ok=True)
        print(f"warning: skipping mappings.json; keeping stable.json and beta.json: {error}", file=sys.stderr)


def validate_matches(repo):
    """Reject module matches the upstream pipeline would mishandle, e.g. bad hand edits.

    A match must map a module of the old version onto a module that is new in the new version,
    and each new module at most once: a target that already existed has its own history, and
    merging two histories crashes the pipeline ("Chain ... already exists").
    A source ID that is reused for a different module must also be listed as new; otherwise
    moving its history discards the surviving module's identity.
    """
    dumps = {p.name.split(".")[0]: p for p in (repo / "webpack").glob("*.json")}
    loaded = {}

    def modules(version, path):
        if version not in dumps:
            raise SystemExit(f"{path.name}: no webpack dump for version {version}")
        if version not in loaded:
            loaded[version] = json.loads(dumps[version].read_text(encoding="utf-8"))
        return loaded[version]

    for path in sorted((repo / "webpack-mappings").glob("*to*.json")):
        old_version, new_version = path.stem.split("to")
        old, new = modules(old_version, path), modules(new_version, path)
        doc = json.loads(path.read_text(encoding="utf-8"))
        listed_new = {entry["new"] for entry in doc["new"]}
        targets = set()
        for module_id, entry in doc["mapped"].items():
            target = entry["new"]
            match = f"{path.name}: {module_id}->{target}"
            if module_id not in old:
                raise SystemExit(f"{match}: module {module_id} is not in version {old_version}")
            if module_id in new and module_id not in listed_new:
                raise SystemExit(f"{match}: module {module_id} still exists in {new_version}; record a reused ID as new or keep its history")
            if target not in new:
                raise SystemExit(f"{match}: module {target} is not in version {new_version}")
            if target in old:
                raise SystemExit(f"{match}: module {target} already existed in {old_version} and has its own history")
            if target in listed_new or target in targets:
                raise SystemExit(f"{match}: module {target} is used twice (remove it from the \"new\" list)")
            targets.add(target)



def _rolling_fingerprint(path):
    try:
        return vite_css.load_fingerprint(path)
    except (OSError, ValueError):
        return None


def _reviewed_marker(reviewed, version):
    entries = reviewed.get(version)
    if not entries:
        return ""
    return hashlib.sha256(json.dumps(entries, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _load_reviewed_ownership(repo):
    path = repo / FINGERPRINT_DIR / "reviewed-applied.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read reviewed ownership {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"reviewed ownership {path}: expected an object")
    return data


def _save_reviewed_ownership(repo, ownership):
    path = repo / FINGERPRINT_DIR / "reviewed-applied.json"
    if ownership:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ownership, sort_keys=True), encoding="utf-8")
    elif path.is_file():
        path.unlink()


def _load_reviewed_pairs(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SystemExit(f"cannot read reviewed pairs {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise SystemExit(f"reviewed pairs {path}: expected an object keyed by client version")
    for version, modules in data.items():
        if not isinstance(version, str) or not isinstance(modules, dict):
            raise SystemExit(f"reviewed pairs {path}: invalid version entry {version!r}")
        for mid, props in modules.items():
            if not isinstance(mid, str) or not isinstance(props, dict):
                raise SystemExit(f"reviewed pairs {path}: invalid module entry {mid!r} in {version}")
            for prop, pair in props.items():
                if not (isinstance(prop, str) and isinstance(pair, dict)
                        and isinstance(pair.get("old"), str) and isinstance(pair.get("new"), str)):
                    raise SystemExit(f"reviewed pairs {path}: invalid pair {version} {mid}.{prop}")
    return data


def _fingerprint_matches(path, version, webpack, reviewed_marker=""):
    fp = _rolling_fingerprint(path)
    return fp is not None and fp.get("version") == version and (
        fp.get("bundler") != "vite" or not webpack
        or (fp.get("webpack_version") == webpack["version"] and "block_matches" in fp
            and fp.get("reviewed_pairs", "") == reviewed_marker)
    )


def _build_webpack_fingerprint(css_files, modules, version):
    all_classes, all_keyframes = vite_css.css_symbols(css_files)
    mappable = {v for mod in modules.values() for v in mod.values() if vite_css.is_mappable_value(v)}
    return vite_css.build_css_fingerprint(
        css_files, mappable & all_classes, mappable & all_keyframes, version=version, bundler="webpack"
    )


def _build_vite_fingerprint(css_files, version):
    all_classes, all_keyframes = vite_css.css_symbols(css_files)
    target_classes = {c for c in all_classes if vite_css.is_vite_hash(c)}
    target_keyframes = {k for k in all_keyframes if vite_css.is_vite_hash(k)}
    return vite_css.build_css_fingerprint(
        css_files, target_classes, target_keyframes, version=version, bundler="vite"
    )


def _webpack_reference(repo):
    """Keep the last pre-migration fingerprint even after both rolling snapshots have become Vite."""
    archive = repo / FINGERPRINT_DIR / "webpack.json.gz"
    if archive.is_file():
        return vite_css.load_fingerprint(archive)

    candidates = []
    for suffix in BRANCHES.values():
        path = Path(FINGERPRINT_DIR) / f"{suffix}.json.gz"
        fp = _rolling_fingerprint(repo / path)
        if fp is None:
            continue
        if fp["bundler"] != "webpack" and (repo / ".git").exists():
            # One-time bootstrap for checkouts where the rolling file already replaced Webpack.
            revisions = subprocess.check_output(
                ["git", "log", "--format=%H", "--diff-filter=AM", "--", str(path)], cwd=repo, text=True
            )
            for rev in revisions.splitlines():
                raw = subprocess.check_output(["git", "show", f"{rev}:{path}"], cwd=repo)
                fp = json.loads(gzip.decompress(raw))
                if fp["bundler"] == "webpack":
                    break
        if fp["bundler"] == "webpack":
            candidates.append(fp)
    if not candidates:
        return None
    fp = max(candidates, key=lambda item: int(item["version"]))
    vite_css.save_fingerprint(archive, fp)
    return fp


def _dump_path(repo, version, suffix):
    path = repo / "webpack" / f"{version}.{suffix}.json"
    if path.is_file():
        return path
    other = "beta" if suffix == "stable" else "stable"
    return repo / "webpack" / f"{version}.{other}.json"


def _select_reference(repo, suffix):
    """Return (modules, fingerprint, dump_path) for the best retained reference to match against."""
    fp_dir = repo / FINGERPRINT_DIR
    other = "beta" if suffix == "stable" else "stable"
    candidates = []
    for priority_branch, fp_suffix in ((0, suffix), (1, other)):
        fp_path = fp_dir / f"{fp_suffix}.json.gz"
        if not fp_path.is_file():
            continue
        fp = vite_css.load_fingerprint(fp_path)
        fp_version = fp.get("version")
        if not isinstance(fp_version, str):
            continue
        dump_path = _dump_path(repo, fp_version, fp_suffix)
        if not dump_path.is_file():
            continue
        # Prefer Vite -> Vite (identity pass + identical LightningCSS minification) over Webpack -> Vite.
        bundler_rank = 0 if fp.get("bundler") == "vite" else 1
        candidates.append((bundler_rank, priority_branch, dump_path, fp))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    _, _, dump_path, fp = candidates[0]
    return json.loads(dump_path.read_text(encoding="utf-8")), fp, dump_path


def _vite_js_modules(js_sources, fingerprint):
    symbols = {c for _, _, names in fingerprint["rules"] for c in names} | set(fingerprint["keyframes"])
    return vite_css.extract_vite_js_modules(js_sources, symbols)


def _record_restored_modules(repo, version, suffix, restored, present=None):
    """A cached transition won't discover restored modules, and must not keep withdrawn ones."""
    previous = max((int(p.name.split(".")[0]) for p in (repo / "webpack").glob(f"*.{suffix}.json")
                    if int(p.name.split(".")[0]) < int(version)), default=None)
    if previous is None:
        return
    path = repo / "webpack-mappings" / f"{previous}to{version}.json"
    if not path.is_file():
        return  # The pipeline will generate this transition from the repaired dump.
    raw = path.read_text(encoding="utf-8")
    doc = json.loads(raw)
    if present is not None:
        doc["new"] = [entry for entry in doc["new"] if entry["new"] in present]
        doc["mapped"] = {key: entry for key, entry in doc["mapped"].items()
                         if entry["new"] in present}
    base = json.loads(_dump_path(repo, previous, suffix).read_text(encoding="utf-8"))
    target = restored if present is None else restored & present
    missing = target - base.keys() - {entry["new"] for entry in doc["new"]}
    missing.difference_update(entry["new"] for entry in doc["mapped"].values())
    if missing:
        doc["new"].extend({"new": mid, "possible_mappings": {}} for mid in sorted(missing))
    result = json.dumps(doc)
    if result != raw:
        path.write_text(result, encoding="utf-8")


def _reconcile_outgoing_transitions(repo, version, present, removed=()):
    """Drop cached matches whose source module vanished and preserve surviving target history.

    A module restored to the source continues under its own ID, so it is no longer new in the target."""
    for path in sorted((repo / "webpack-mappings").glob("*to*.json")):
        old_version, new_version = path.stem.split("to")
        if old_version != version:
            continue
        raw = path.read_text(encoding="utf-8")
        doc = json.loads(raw)
        mapped = {key: entry for key, entry in doc["mapped"].items() if key in present}
        mapped_targets = [entry["new"] for key, entry in doc["mapped"].items() if key not in present]
        new = [entry for entry in doc["new"] if entry["new"] not in present or entry["new"] in mapped]
        listed = {entry["new"] for entry in new} | {entry["new"] for entry in mapped.values()}
        additions = [target for target in mapped_targets if target not in listed]
        if removed:
            successor_ids = set()
            for dump in (repo / "webpack").glob(f"{new_version}.*.json"):
                successor_ids.update(json.loads(dump.read_text(encoding="utf-8")).keys())
            for mid in sorted(set(removed) - present):
                if mid in successor_ids and mid not in listed and mid not in additions:
                    additions.append(mid)
        if len(mapped) == len(doc["mapped"]) and len(new) == len(doc["new"]) and not additions:
            continue
        doc["mapped"] = mapped
        doc["new"] = new
        listed.update(additions)
        for target in additions:
            doc["new"].append({"new": target, "possible_mappings": {}})
        path.write_text(json.dumps(doc), encoding="utf-8")


def _reconcile_reviewed_dump(repo, dump_path, version, suffix, modules, old_modules,
                             new_fingerprint, reviewed_all, ownership,
                             fallback_previous=None):
    """Make a retained dump match reviewed_class_pairs and persist dump, transitions and ownership."""
    key = f"{version}.{suffix}"
    previous = ownership.get(key)
    if previous is None:
        previous = fallback_previous if fallback_previous is not None else {}
    before = json.dumps(modules, sort_keys=True)
    before_set = set(modules)
    reverted = vite_css.revert_reviewed_pairs(modules, previous)
    before_apply = set(modules)
    applied, active, skipped = vite_css.apply_reviewed_pairs(
        modules, old_modules, reviewed_all.get(version, {}), new_fingerprint
    )
    added = set(modules) - before_apply
    changed = json.dumps(modules, sort_keys=True) != before
    if changed:
        present = set(modules)
        _reconcile_outgoing_transitions(repo, version, present, before_set - present)
        _record_restored_modules(repo, version, suffix, added, present=present)
        dump_path.write_text(json.dumps(modules), encoding="utf-8")
    if active:
        ownership[key] = active
    else:
        ownership.pop(key, None)
    return applied, reverted, skipped, changed


def _reconcile_reference_dump(repo, dump_path, ref_modules, ref_fp, webpack, reviewed_all,
                              ownership):
    """Apply reviewed pairs to a reference dump and persist the repaired dump and transition."""
    ref_version = ref_fp.get("version")
    if not webpack or ref_fp.get("bundler") != "vite" or not isinstance(ref_version, str):
        return [], []
    ref_suffix = dump_path.stem.split(".")[-1]
    key = f"{ref_version}.{ref_suffix}"
    ref_reviewed = reviewed_all.get(ref_version, {})
    previous = ownership.get(key, ref_fp.get("reviewed_applied", {}))
    if not ref_reviewed and not previous:
        return [], []
    old_path = _dump_path(repo, webpack["version"], "stable")
    old_modules = json.loads(old_path.read_text(encoding="utf-8"))
    applied, _, skipped, _ = _reconcile_reviewed_dump(
        repo, dump_path, ref_version, ref_suffix, ref_modules, old_modules, ref_fp,
        reviewed_all, ownership, fallback_previous=ref_fp.get("reviewed_applied", {})
    )
    return applied, skipped


def _backfill_vite(old, modules, webpack, fingerprint, js_modules):
    fallback, stats = vite_css.match_vite_modules(old, webpack, fingerprint, js_modules)
    claimed = {v for mod in modules.values() for v in mod.values()}
    added = 0
    restored = set()
    for mid, mod in fallback.items():
        if mid not in old:
            continue
        current = modules.get(mid)
        for key, value in mod.items():
            if (current is not None and key in current) or value in claimed or not vite_css.is_vite_hash(value):
                continue
            if current is None:
                restored.add(mid)
                current = modules[mid] = {}
            current[key] = value
            claimed.add(value)
            added += 1
    print(f"Webpack {webpack['version']}: matched {stats['matched_symbols']}/{stats['total_old_symbols']} "
          f"symbols, recovered {added} missing exports")
    return added, restored


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("mappings_repo", type=Path,
                        help="checkout of this repository's mapping-data branch (DeckThemes/CSSLoader-Mappings format)")
    parser.add_argument("--branch", choices=BRANCHES, action="append", help="Valve branch (default: both)")
    parser.add_argument("--force", action="store_true", help="rewrite dumps that already exist")
    parser.add_argument("--no-pipeline", action="store_true", help="only write the webpack dumps")
    args = parser.parse_args(argv)

    webpack_dir = args.mappings_repo / "webpack"
    literals_dir = args.mappings_repo / "webpack-literals"
    fingerprints_dir = args.mappings_repo / FINGERPRINT_DIR
    if not webpack_dir.is_dir() or not all((args.mappings_repo / s).is_file() for s in PIPELINE):
        parser.error(f"{args.mappings_repo} is not a CSSLoader-Mappings checkout")

    webpack = _webpack_reference(args.mappings_repo)
    reviewed_all = _load_reviewed_pairs(REVIEWED_PAIRS)
    ownership = _load_reviewed_ownership(args.mappings_repo)
    for branch in args.branch or BRANCHES:
        version, fields = fetch_manifest(branch)
        suffix = BRANCHES[branch]
        branch_key = f"{version}.{suffix}"
        name = f"{version}.{suffix}.json"
        target, literals = webpack_dir / name, literals_dir / name
        fp_path = fingerprints_dir / f"{suffix}.json.gz"
        previous_fp = _rolling_fingerprint(fp_path)
        reviewed_marker = _reviewed_marker(reviewed_all, version)
        previous_reviewed = ownership.get(branch_key)
        if previous_reviewed is None:
            if (previous_fp and previous_fp.get("version") == version and webpack
                    and previous_fp.get("webpack_version") == webpack["version"]):
                previous_reviewed = previous_fp.get("reviewed_applied", {})
            else:
                previous_reviewed = {}
        write_dump = not target.exists() or args.force
        if not write_dump and literals.exists() and _fingerprint_matches(
                fp_path, version, webpack, reviewed_marker):
            print(f"{branch}: {name} exists, skipping")
            continue
        files = download_bundle(fields)
        js_sources = [text for n, text in files.items() if n.endswith(".js")]
        css_files = {n: text for n, text in files.items() if n.endswith(".css")}
        is_vite = False
        shared_reuse = False
        other_suffix = None
        fingerprint = None
        js_mods = None
        webpack_modules = None

        if not write_dump:
            # Retained bindings take precedence over anything recovered from the older snapshot.
            modules = json.loads(target.read_text(encoding="utf-8"))
            is_vite = vite_css.is_vite_bundle(js_sources)
        else:
            modules = extract_class_modules(js_sources)
            if len(modules) < MIN_MODULES and vite_css.is_vite_bundle(js_sources):
                is_vite = True
                other_suffix = "beta" if suffix == "stable" else "stable"
                other_dump = webpack_dir / f"{version}.{other_suffix}.json"
                if other_dump.is_file() and not args.force:
                    modules = json.loads(other_dump.read_text(encoding="utf-8"))
                    shared_reuse = True
                    print(f"{branch}: reused shared Vite dump from {other_dump.name} ({len(modules)} class modules)")
                else:
                    ref = _select_reference(args.mappings_repo, suffix)
                    if ref is None:
                        raise SystemExit(
                            f"{branch}: Vite/Rolldown bundle needs a retained CSS fingerprint to match against"
                        )
                    ref_modules, ref_fp, ref_dump_path = ref
                    if webpack and ref_fp.get("bundler") == "vite":
                        ref_applied, ref_skipped = _reconcile_reference_dump(
                            args.mappings_repo, ref_dump_path, ref_modules, ref_fp, webpack,
                            reviewed_all, ownership
                        )
                        for mid, key, before, after in ref_applied:
                            print(f"{branch}: applied reference reviewed pair {mid}.{key}: "
                                  f"{before or '-'} -> {after}")
                        for mid, key, reason in ref_skipped:
                            print(f"{branch}: skipped reference reviewed pair {mid}.{key}: {reason}")
                    if webpack and ref_fp["version"] == webpack["version"]:
                        webpack_modules = ref_modules
                    fingerprint = _build_vite_fingerprint(css_files, version)
                    js_mods = _vite_js_modules(js_sources, fingerprint)
                    modules, stats = vite_css.match_vite_modules(ref_modules, ref_fp, fingerprint, js_mods)
                    print(
                        f"{branch}: matched Vite bundle against {ref_fp['version']} "
                        f"({stats['matched_symbols']}/{stats['total_old_symbols']} symbols, "
                        f"{stats['js_anchored']} JS anchors, {stats['new_js_modules']} new JS modules)"
                    )

        if fingerprint is None:
            fingerprint = (
                _build_vite_fingerprint(css_files, version)
                if is_vite
                else _build_webpack_fingerprint(css_files, modules, version)
            )
        if is_vite and webpack:
            restored = set()
            removed_modules = set()
            loaded_old_reference = webpack_modules is None
            if loaded_old_reference:
                path = _dump_path(args.mappings_repo, webpack["version"], "stable")
                webpack_modules = json.loads(path.read_text(encoding="utf-8"))
            if shared_reuse:
                source_key = f"{version}.{other_suffix}"
                source_path = webpack_dir / f"{version}.{other_suffix}.json"
                other_fp = _rolling_fingerprint(fingerprints_dir / f"{other_suffix}.json.gz")
                fallback = {}
                if (other_fp and other_fp.get("version") == version
                        and other_fp.get("webpack_version") == webpack["version"]):
                    fallback = other_fp.get("reviewed_applied", {})
                applied, reverted, skipped, _ = _reconcile_reviewed_dump(
                    args.mappings_repo, source_path, version, other_suffix, modules,
                    webpack_modules, fingerprint, reviewed_all, ownership,
                    fallback_previous=fallback,
                )
                for mid, key, value in reverted:
                    print(f"{branch}: reverted shared reviewed pair {mid}.{key}: {value} -> -")
                for mid, key, before, after in applied:
                    print(f"{branch}: applied shared reviewed pair {mid}.{key}: {before or '-'} -> {after}")
                for mid, key, reason in skipped:
                    print(f"{branch}: skipped reviewed pair {mid}.{key}: {reason}")
                active = ownership.get(source_key, {})
                if active:
                    ownership[branch_key] = active
                else:
                    ownership.pop(branch_key, None)
                fingerprint["js_run_matches"] = (
                    other_fp.get("js_run_matches", 0)
                    if other_fp and other_fp.get("version") == version else 0
                )
                fingerprint["block_matches"] = (
                    other_fp.get("block_matches", 0)
                    if other_fp and other_fp.get("version") == version else 0
                )
                fingerprint["reviewed_applied"] = active
                fingerprint["reviewed_pairs"] = reviewed_marker
                fingerprint["webpack_version"] = webpack["version"]
                restored = set(modules)
                _record_restored_modules(args.mappings_repo, version, suffix, restored,
                                         present=set(modules))
                print(f"{branch}: reused shared Vite dump with {len(active)} reviewed modules")
            else:
                before_revert = set(modules)
                reverted = vite_css.revert_reviewed_pairs(modules, previous_reviewed)
                for mid, key, value in reverted:
                    print(f"{branch}: reverted reviewed pair {mid}.{key}: {value} -> -")
                if reverted:
                    write_dump = True
                if loaded_old_reference:
                    if js_mods is None:
                        js_mods = _vite_js_modules(js_sources, fingerprint)
                    added, backfilled = _backfill_vite(
                        webpack_modules, modules, webpack, fingerprint, js_mods
                    )
                    restored.update(backfilled)
                    if added:
                        write_dump = True
                # Free misowned slots first so the order and block passes can refill them.
                corrections = vite_css.correct_block_ownership(modules, fingerprint)
                for mid, key, before, after in corrections:
                    print(f"{branch}: corrected {mid}.{key}: {before or '-'} -> {after or '-'}")
                # Rolling Vite dumps append recovered keys, so only Webpack has the original order.
                pairs = vite_css.match_vite_export_runs(webpack_modules, webpack, modules, fingerprint, js_sources)
                for (mid, key), value in pairs.items():
                    if mid not in modules:
                        restored.add(mid)
                        modules[mid] = {}
                    modules[mid][key] = value
                blocks = vite_css.match_css_block_gaps(webpack_modules, webpack, modules, fingerprint)
                for (mid, key), value in blocks.items():
                    if mid not in modules:
                        restored.add(mid)
                        modules[mid] = {}
                    modules[mid][key] = value
                before_review = set(modules)
                reviewed, active, skipped = vite_css.apply_reviewed_pairs(
                    modules, webpack_modules, reviewed_all.get(version, {}), fingerprint
                )
                for mid, key, before, after in reviewed:
                    print(f"{branch}: applied reviewed pair {mid}.{key}: {before or '-'} -> {after}")
                for mid, key, reason in skipped:
                    print(f"{branch}: skipped reviewed pair {mid}.{key}: {reason}")
                restored.update(set(modules) - before_review)
                removed_modules = before_revert - set(modules)
                if restored or reverted:
                    _record_restored_modules(args.mappings_repo, version, suffix, restored,
                                             present=set(modules))
                companion_suffix = "beta" if suffix == "stable" else "stable"
                companion_path = webpack_dir / f"{version}.{companion_suffix}.json"
                if companion_path.is_file():
                    companion = json.loads(companion_path.read_text(encoding="utf-8"))
                    c_applied, c_reverted, c_skipped, _ = _reconcile_reviewed_dump(
                        args.mappings_repo, companion_path, version, companion_suffix, companion,
                        webpack_modules, fingerprint, reviewed_all, ownership,
                    )
                    for mid, key, value in c_reverted:
                        print(f"{branch}: reverted companion reviewed pair {mid}.{key}: {value} -> -")
                    for mid, key, before, after in c_applied:
                        print(f"{branch}: applied companion reviewed pair {mid}.{key}: "
                              f"{before or '-'} -> {after}")
                    for mid, key, reason in c_skipped:
                        print(f"{branch}: skipped companion reviewed pair {mid}.{key}: {reason}")
                if pairs or blocks or corrections or reviewed or reverted:
                    write_dump = True
                print(f"{branch}: recovered {len(pairs)} missing exports from JS binding order, "
                      f"{len(blocks)} from CSS blocks, {len(corrections)} ownership corrections, "
                      f"{len(reviewed)} reviewed pairs, reverted {len(reverted)}")
                if active:
                    ownership[branch_key] = active
                else:
                    ownership.pop(branch_key, None)
                fingerprint["js_run_matches"] = len(pairs)
                fingerprint["block_matches"] = len(blocks)
                fingerprint["reviewed_applied"] = active
                fingerprint["reviewed_pairs"] = reviewed_marker
                fingerprint["webpack_version"] = webpack["version"]
            _reconcile_outgoing_transitions(args.mappings_repo, version, set(modules), removed_modules)
        elif not is_vite and (not webpack or int(version) > int(webpack["version"])):
            webpack = fingerprint
            vite_css.save_fingerprint(fingerprints_dir / "webpack.json.gz", webpack)

        if write_dump:
            if len(modules) < MIN_MODULES:
                raise SystemExit(f"{branch}: only {len(modules)} class modules found; parser needs an update")
            target.write_text(json.dumps(modules), encoding="utf-8")
            print(f"{branch}: wrote {target.name} ({len(modules)} class modules)")
        vite_css.save_fingerprint(fp_path, fingerprint)
        print(f"{branch}: wrote {FINGERPRINT_DIR}/{fp_path.name} ({len(fingerprint['rules'])} rules)")

        plain = literal_classes(css_files.values(), modules, exclude_vite_hashes=is_vite)
        literals_dir.mkdir(exist_ok=True)
        literals.write_text(json.dumps(plain), encoding="utf-8")
        print(f"{branch}: wrote webpack-literals/{name} ({len(plain)} plain class names)")
        if is_vite and webpack:
            _save_reviewed_ownership(args.mappings_repo, ownership)

    # Run even when every dump existed: a failed or --no-pipeline earlier run must still be retryable.
    if not args.no_pipeline:
        validate_matches(args.mappings_repo)
        for script in PIPELINE:
            print(f"running {script}", flush=True)
            subprocess.run([sys.executable, script], cwd=args.mappings_repo, check=True)
        for branch in BRANCHES.values():
            _validate_mapping_output(args.mappings_repo / f"{branch}.json")
        _emit_mapping_history(args.mappings_repo)
    return 0


if __name__ == "__main__":
    sys.exit(main())
