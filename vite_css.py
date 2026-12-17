"""Match CSS class modules across Vite/Rolldown SteamUI bundles using hashed CSS fingerprints and JS anchors.

Valve's Vite/Rolldown builds tree-shake ~85% of CSS module property names out of JavaScript,
replacing `styles.Foo` with minified variables or bare 12-character trailing-dash class hashes.
This module matches those classes back to the previous retained dump using:
1. Surviving Rolldown CSS module objects / namespace exports in JS (exact anchors).
2. Identity matching for unchanged Vite class hashes on Vite -> Vite updates.
3. Irreversible SHA-256 fingerprints of normalized CSS rules and @keyframes (zero raw CSS saved).
4. Iterative selector co-occurrence and module-neighborhood Jaccard propagation.
5. Ordered rule runs bounded by already matched selectors.
6. Hoisted JS bindings in the original Webpack export order.
"""

from __future__ import annotations

import colorsys
import gzip
import hashlib
import json
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from itertools import pairwise
from pathlib import Path
from typing import Any

FINGERPRINT_SCHEMA = 1

_VITE_HASH = re.compile(r"^_?[A-Za-z0-9_-]{11}-$")
_CSS_COLOR = re.compile(r"^#[0-9a-fA-F]{3,8}$")
_CSS_UNIT = re.compile(r"^-?(?:\d+\.?\d*|\.\d+)(?:px|em|rem|%|vw|vh|vmin|vmax|s|ms|deg|fr)?$")
_JSX_PROP_KEYS = frozenset({"className", "children", "style", "onClick", "onChange", "ref"})
_CSSTRANSITION_KEYS = frozenset({
    "appear", "appearActive", "appearDone",
    "enter", "enterActive", "enterDone",
    "exit", "exitActive", "exitDone",
    "base", "enterStart", "enterEnd", "exitStart", "exitEnd",
})
_CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
_CSS_CLASS = re.compile(r"\.(-?[_a-zA-Z][\w-]*)")
_CSS_RULE = re.compile(r"([^{}@;]+)\{([^{}]*)\}")
_KEYFRAMES_BLOCK = re.compile(r"@keyframes\s+(-?[_a-zA-Z][\w-]*)\s*\{((?:[^{}]*\{[^{}]*\})*[^{}]*)\}")

_RGBA = re.compile(r"rgba?\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*(?:,\s*([0-9.]+)\s*)?\)")
_HSLA = re.compile(r"hsla?\(\s*([0-9.]+)\s*,\s*([0-9.]+)%\s*,\s*([0-9.]+)%\s*(?:,\s*([0-9.]+)\s*)?\)")
_MS = re.compile(r"(?<![.\d])(\d+)ms\b")
_ZERO_UNIT = re.compile(r"(?<![.\d])0(?:px|em|rem|%|vw|vh|deg|s|ms)\b")
_LEADING_ZERO = re.compile(r"\b0\.(\d+)")
_HEX6_SHORT = re.compile(r"#([0-9a-f])\1([0-9a-f])\2([0-9a-f])\3\b")
_HEX8_SHORT = re.compile(r"#([0-9a-f])\1([0-9a-f])\2([0-9a-f])\3([0-9a-f])\4\b")
_PUNCT_SPACE = re.compile(r"\s*([,()/*+])\s*")
_WHITESPACE = re.compile(r"\s+")
_PSEUDO_COLON = re.compile(r"::(before|after|first-line|first-letter)\b")
_COMBINATOR_SPACE = re.compile(r"\s*([>+~])\s*")
_TRANSITION_EASE = re.compile(r"\bease\b")
_INLINE_INSET = re.compile(r"(^|;)\s*inset-inline-(start|end)\s*:")

_ESCAPE = re.compile(r"\\(?:x([0-9a-fA-F]{2})|u\{([0-9a-fA-F]+)\}|u([0-9a-fA-F]{4})|(.))", re.S)
_SIMPLE_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "b": "\b", "f": "\f", "v": "\v", "0": "\0", "\n": ""}

_STR_LIT = r'(?:`(?:[^`\\$]|\\.)*`|"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')'
_KEY_PAT = r'(?:[A-Za-z_$][\w$]*|"(?:[^"\\]|\\.)*"|\'(?:[^\'\\]|\\.)*\')'
_VAL_PAT = rf'(?:{_STR_LIT}|[A-Za-z_$][\w$]*)'
_VAR_BIND = re.compile(rf'(?<![\w$.])([A-Za-z_$][\w$]*)\s*=\s*({_STR_LIT})(?=[,;)\s]|$)')
_VAR_DECL = re.compile(r"(?:^|[;{}])\s*(?:var|let|const)\s+")
_VAR_SEP = re.compile(r"\s*([,;]|$)\s*")
# Skip simple initializers between runs, but stop at syntax we cannot delimit safely.
_VAR_OTHER = re.compile(r"[A-Za-z_$][\w$]*\s*(?:=\s*[\w$.!+-]+(?:\((?:[\w$., !-]|\(\))*\))?)?\s*,\s*")
_OBJ_ENTRY = rf'\s*({_KEY_PAT})\s*:\s*({_VAL_PAT})\s*'
_OBJ_LIT = re.compile(rf'\{{((?:{_OBJ_ENTRY},)*(?:{_OBJ_ENTRY})?)\}}')
_OBJ_ENTRY_RE = re.compile(_OBJ_ENTRY)
_NS_ENTRY = rf'\s*({_KEY_PAT})\s*:\s*\(\)\s*=>\s*({_VAL_PAT})\s*'
_NS_CALL = re.compile(rf'(?<![\w$.])[A-Za-z_$][\w$]*\(\{{((?:{_NS_ENTRY},)*(?:{_NS_ENTRY})?)\}}\)')
_NS_ENTRY_RE = re.compile(_NS_ENTRY)


def is_vite_bundle(js_sources: Iterable[str]) -> bool:
    """Return True when the JS files are a Vite/Rolldown ESM bundle rather than Webpack."""
    has_vite = False
    for src in js_sources:
        if "webpackChunk" in src:
            return False
        if "__vite__mapDeps" in src or "rolldown.rs/" in src:
            has_vite = True
    return has_vite


def is_vite_hash(name: str) -> bool:
    """Return True for Vite/LightningCSS 12-13 char trailing-dash scoped class hashes."""
    return _VITE_HASH.match(name) is not None


def is_mappable_value(value: str) -> bool:
    """Mirror upstream classname_mappings.py filter_single: skip empty, numeric-leading, or spaced constants."""
    return len(value) > 0 and not value[0].isnumeric() and " " not in value


def _is_css_module_value(value: str) -> bool:
    """Return True for Vite hashed classes or CSS constants (colors, units, multi-word values), never JSX props."""
    if is_vite_hash(value):
        return True
    if not value:
        return False
    return not is_mappable_value(value) or _CSS_COLOR.match(value) is not None or _CSS_UNIT.match(value) is not None


def _is_css_module_object(entries: Mapping[str, str]) -> bool:
    if len(entries) < 2 or (_JSX_PROP_KEYS & entries.keys()):
        return False
    return all(_is_css_module_value(v) for v in entries.values())


def _decode_js_string(literal: str) -> str:
    """Decode a single-, double-, or backtick-quoted JS string literal without interpolations."""
    decoded = _ESCAPE.sub(
        lambda m: chr(int(m[1] or m[2] or m[3], 16)) if m[4] is None else _SIMPLE_ESCAPES.get(m[4], m[4]),
        literal[1:-1],
    )
    return decoded.encode("utf-16", "surrogatepass").decode("utf-16")


def extract_vite_js_modules(js_sources: Iterable[str], hashed_symbols: set[str]) -> list[dict[str, str]]:
    """Extract surviving Rolldown CSS module objects and namespace exports containing hashed symbols."""
    modules: list[dict[str, str]] = []
    seen: set[frozenset[tuple[str, str]]] = set()

    def record(entries: dict[str, str]) -> None:
        sig = frozenset(entries.items())
        if sig not in seen:
            seen.add(sig)
            modules.append(entries)

    for src in js_sources:
        bindings = {m.group(1): _decode_js_string(m.group(2)) for m in _VAR_BIND.finditer(src)}

        for match in _OBJ_LIT.finditer(src):
            body = match.group(1)
            if not body.strip():
                continue
            entries: dict[str, str] = {}
            ok = True
            has_hashed = False
            for key, value in _OBJ_ENTRY_RE.findall(body):
                key_name = _decode_js_string(key) if key[0] in "\"'" else key
                if value[0] in "`\"'":
                    val_str = _decode_js_string(value)
                elif value in bindings:
                    val_str = bindings[value]
                else:
                    ok = False
                    break
                if val_str in hashed_symbols:
                    has_hashed = True
                entries[key_name] = val_str
            if ok and has_hashed and _is_css_module_object(entries):
                record(entries)

        for match in _NS_CALL.finditer(src):
            body = match.group(1)
            if not body.strip():
                continue
            entries = {}
            has_hashed = False
            for key, value in _NS_ENTRY_RE.findall(body):
                key_name = _decode_js_string(key) if key[0] in "\"'" else key
                if key_name == "default":
                    continue
                if value[0] in "`\"'":
                    val_str = _decode_js_string(value)
                elif value in bindings:
                    val_str = bindings[value]
                else:
                    continue
                if val_str in hashed_symbols:
                    has_hashed = True
                entries[key_name] = val_str
            if has_hashed and _is_css_module_object(entries):
                record(entries)

    return modules


_JS_IDENT = re.compile(r"[A-Za-z_$][\w$]*")
_JS_CLOSE = {"(": ")", "[": "]", "{": "}"}
_JS_SPECIAL = re.compile(r"""[()\[\]{},;'"`/]""")
# Inside brackets, commas and semicolons cannot end the declarator.
_JS_SPECIAL_NESTED = re.compile(r"""[()\[\]{}'"`/]""")
_JS_TEMPLATE_SPECIAL = re.compile(r"[\\`$]")
_JS_STRING_SPECIAL = {
    "'": re.compile(r"[\\'\n\r\u2028\u2029]"),
    '"': re.compile(r'[\\"\n\r\u2028\u2029]'),
}
_JS_REGEX_SPECIAL = re.compile(r"[\\/\[\]\n\r\u2028\u2029]")
_JS_REGEX_KEYWORDS = frozenset({
    "return", "throw", "case", "delete", "void", "typeof", "instanceof",
    "in", "new", "do", "else", "yield", "await",
})
_JS_REGEX_MAX = 8192  # Longer regex literals stop the scan safely.


def _skip_js_string(src: str, pos: int) -> int | None:
    """Return the position after a quoted string literal, or None if unterminated."""
    quote = src[pos]
    special = _JS_STRING_SPECIAL[quote]
    n = len(src)
    i = pos + 1
    while i < n:
        match = special.search(src, i)
        if not match:
            return None
        i = match.start()
        c = src[i]
        if c == "\\":
            i += 2
        elif c == quote:
            return i + 1
        else:
            return None
    return None


def _skip_js_regex(src: str, pos: int) -> int | None:
    """Return the position after a regex literal and its flags, or None if unclear."""
    limit = min(len(src), pos + _JS_REGEX_MAX)
    i = pos + 1
    in_class = False
    while i < limit:
        match = _JS_REGEX_SPECIAL.search(src, i, limit)
        if not match:
            return None
        i = match.start()
        c = src[i]
        if c == "\\":
            i += 2
        elif c in "\n\r\u2028\u2029":
            return None
        elif c == "[":
            in_class = True
            i += 1
        elif c == "]" and in_class:
            in_class = False
            i += 1
        elif c == "/":
            if in_class:
                i += 1
            else:
                i += 1
                n = len(src)
                while i < n and src[i].isalpha():
                    i += 1
                return i
        else:
            i += 1
    return None


def _regex_ok_after(src: str, start: int, end: int, previous: bool) -> bool:
    """Return whether a regex literal may follow the non-special code in src[start:end]."""
    j = end - 1
    while j >= start and src[j].isspace():
        j -= 1
    if j < start:
        return previous
    c = src[j]
    if c.isalnum() or c in "_$":
        k = j
        while k > start and (src[k - 1].isalnum() or src[k - 1] in "_$"):
            k -= 1
        word = src[k:j + 1]
        if word[0].isdigit() or word not in _JS_REGEX_KEYWORDS:
            return False
        j = k - 1
        while j >= start and src[j].isspace():
            j -= 1
        return j < start or src[j] != "."
    if c in "+-":
        return not (j > start and src[j - 1] == c)
    if c == ".":
        return j - 2 >= start and src[j - 1] == "." and src[j - 2] == "."
    return c not in ")]}\"'`"


def _skip_js_expression(src: str, pos: int) -> int | None:
    """Return the position after the next top-level comma, or None at an unsafe stop."""
    n = len(src)
    stack: list[str] = []
    regex_ok = True
    i = pos
    while i < n:
        if stack and stack[-1] == "`":
            match = _JS_TEMPLATE_SPECIAL.search(src, i)
            if not match:
                return None
            i = match.start()
            c = src[i]
            if c == "\\":
                i += 2
            elif c == "`":
                stack.pop()
                i += 1
                regex_ok = False
            elif i + 1 < n and src[i + 1] == "{":
                stack.append("${")
                i += 2
                regex_ok = True
            else:
                i += 1
            continue
        match = (_JS_SPECIAL_NESTED if stack else _JS_SPECIAL).search(src, i)
        if not match:
            return None
        j = match.start()
        if j > i and src[j] == "/":
            regex_ok = _regex_ok_after(src, i, j, regex_ok)
        i = j
        c = src[i]
        if c == "/":
            if src.startswith("//", i):
                newline = src.find("\n", i + 2)
                if newline == -1:
                    return None
                i = newline + 1
            elif src.startswith("/*", i):
                end = src.find("*/", i + 2)
                if end == -1:
                    return None
                i = end + 2
            elif regex_ok:
                end = _skip_js_regex(src, i)
                if end is None:
                    return None
                i = end
                regex_ok = False
            else:
                i += 1
                regex_ok = True
        elif c in "\"'":
            end = _skip_js_string(src, i)
            if end is None:
                return None
            i = end
            regex_ok = False
        elif c == "`":
            stack.append("`")
            i += 1
            regex_ok = False
        elif c in _JS_CLOSE:
            stack.append(_JS_CLOSE[c])
            i += 1
            regex_ok = True
        elif c in ")]}":
            if not stack:
                return None
            top = stack[-1]
            if top == c or (c == "}" and top == "${"):
                stack.pop()
                i += 1
                regex_ok = False
            else:
                return None
        elif c == ",":
            if not stack:
                return i + 1
            i += 1
            regex_ok = True
        else:
            if not stack:
                return None
            i += 1
            regex_ok = True
    return None


def _skip_initializer(src: str, pos: int) -> int | None:
    """Return the position after one complex declarator's comma, or None to stop."""
    name = _JS_IDENT.match(src, pos)
    if not name:
        return None
    i = name.end()
    n = len(src)
    while i < n and src[i].isspace():
        i += 1
    if i >= n:
        return None
    if src[i] == ",":
        i += 1
    elif src[i] == "=" and not src.startswith(("==", "=>"), i):
        end = _skip_js_expression(src, i + 1)
        if end is None:
            return None
        i = end
    else:
        return None
    while i < n and src[i].isspace():
        i += 1
    return i


_EXPORT_BIND = re.compile(rf'([A-Za-z_$][\w$]*)\s*=\s*({_STR_LIT})\s*([,;]|$)\s*')


def _export_runs(js_sources: Iterable[str]) -> Iterable[tuple[list[str], bool, bool]]:
    """Yield adjacent literal bindings and whether each end is a declaration boundary."""
    for src in js_sources:
        for decl in _VAR_DECL.finditer(src):
            pos = decl.end()
            values: list[str] = []
            at_start = True
            while True:
                binding = _EXPORT_BIND.match(src, pos)
                if binding:
                    values.append(_decode_js_string(binding[2]))
                    pos = binding.end()
                    if binding[3] == ",":
                        continue
                    yield values, at_start, True
                    break
                if values:
                    yield values, at_start, False
                    values = []
                other = _VAR_OTHER.match(src, pos)
                next_pos = other.end() if other else _skip_initializer(src, pos)
                if next_pos is None:
                    break
                pos = next_pos
                at_start = False


def css_symbols(css_files: Mapping[str, str]) -> tuple[set[str], set[str]]:
    """Return (selector class names, @keyframes names) present across CSS files."""
    classes: set[str] = set()
    keyframes: set[str] = set()
    for src in css_files.values():
        clean = _CSS_COMMENT.sub("", src)
        for km in _KEYFRAMES_BLOCK.finditer(clean):
            keyframes.add(km.group(1))
        for match in _CSS_RULE.finditer(_KEYFRAMES_BLOCK.sub("", clean)):
            for name in _CSS_CLASS.findall(match.group(1)):
                classes.add(name)
    return classes, keyframes


def _rgb_a_to_hex(r: int, g: int, b: int, a: float | None) -> str:
    if a is None or a >= 1.0:
        h = f"#{r:02x}{g:02x}{b:02x}"
        return f"#{h[1]}{h[3]}{h[5]}" if (h[1] == h[2] and h[3] == h[4] and h[5] == h[6]) else h
    ai = round(a * 255)
    h = f"#{r:02x}{g:02x}{b:02x}{ai:02x}"
    return (
        f"#{h[1]}{h[3]}{h[5]}{h[7]}"
        if (h[1] == h[2] and h[3] == h[4] and h[5] == h[6] and h[7] == h[8])
        else h
    )


def _rgba_sub(match: re.Match[str]) -> str:
    return _rgb_a_to_hex(
        int(match[1]),
        int(match[2]),
        int(match[3]),
        float(match[4]) if match[4] is not None else None,
    )


def _hsla_sub(match: re.Match[str]) -> str:
    r, g, b = colorsys.hls_to_rgb(float(match[1]) / 360.0, float(match[3]) / 100.0, float(match[2]) / 100.0)
    return _rgb_a_to_hex(
        round(r * 255),
        round(g * 255),
        round(b * 255),
        float(match[4]) if match[4] is not None else None,
    )


def _norm_ms(match: re.Match[str]) -> str:
    ms = int(match[1])
    if ms >= 100:
        seconds = f"{ms / 1000:g}"
        return (seconds[1:] if seconds.startswith("0.") else seconds) + "s"
    return match[0]


def _norm_value(value: str) -> str:
    v = value.strip().lower()
    v = _RGBA.sub(_rgba_sub, v)
    v = _HSLA.sub(_hsla_sub, v)
    v = _MS.sub(_norm_ms, v)
    v = _ZERO_UNIT.sub("0", v)
    v = _LEADING_ZERO.sub(r".\1", v)
    v = _HEX6_SHORT.sub(r"#\1\2\3", v)
    v = _HEX8_SHORT.sub(r"#\1\2\3\4", v)
    v = v.replace("radial-gradient(ellipse ", "radial-gradient(")
    v = v.replace("transparent", "#0000")
    v = _PUNCT_SPACE.sub(r"\1", v)
    v = _WHITESPACE.sub(" ", v)
    return v.replace('"', "").replace("'", "")


def _norm_decls(body: str, keyframe_names: set[str]) -> tuple[tuple[str, str], ...]:
    decls: dict[str, str] = {}
    for part in body.split(";"):
        part = part.strip()
        if ":" not in part:
            continue
        key, raw_val = part.split(":", 1)
        key = key.strip().lower()
        if key in ("animation", "animation-name"):
            raw_val = "".join("<KF>" if tok in keyframe_names else tok for tok in re.split(r"(\s+|,)", raw_val.strip()))
        val = _norm_value(raw_val)
        if key == "transition":
            val = _WHITESPACE.sub(" ", _TRANSITION_EASE.sub("", val)).strip()
        decls[key] = val

    for prefix in ("margin", "padding", "border"):
        left, right = f"{prefix}-left", f"{prefix}-right"
        if prefix == "border":
            if left in decls:
                decls["border-inline-start"] = decls.pop(left)
            if right in decls:
                decls["border-inline-end"] = decls.pop(right)
        else:
            if left in decls and right in decls:
                decls[f"{prefix}-inline"] = decls[left] if decls[left] == decls[right] else f"{decls[left]} {decls[right]}"
                del decls[left]
                del decls[right]
            elif left in decls:
                decls[f"{prefix}-inline-start"] = decls.pop(left)
            elif right in decls:
                decls[f"{prefix}-inline-end"] = decls.pop(right)
            top, bottom = f"{prefix}-top", f"{prefix}-bottom"
            if top in decls and bottom in decls:
                decls[f"{prefix}-block"] = decls[top] if decls[top] == decls[bottom] else f"{decls[top]} {decls[bottom]}"
                del decls[top]
                del decls[bottom]
            elif top in decls:
                decls[f"{prefix}-block-start"] = decls.pop(top)
            elif bottom in decls:
                decls[f"{prefix}-block-end"] = decls.pop(bottom)

    if all(side in decls for side in ("top", "right", "bottom", "left")):
        vals = (decls.pop("top"), decls.pop("right"), decls.pop("bottom"), decls.pop("left"))
        decls["inset"] = vals[0] if len(set(vals)) == 1 else " ".join(vals)
    if decls.get("font-weight") == "normal":
        decls["font-weight"] = "400"
    elif decls.get("font-weight") == "bold":
        decls["font-weight"] = "700"
    return tuple(sorted(decls.items()))


def _hash16(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def build_css_fingerprint(
    css_files: Mapping[str, str],
    target_classes: set[str],
    target_keyframes: set[str],
    *,
    version: str,
    bundler: str,
) -> dict[str, Any]:
    """Build an irreversible hashed CSS rule/keyframe fingerprint (stores zero raw CSS text)."""
    rules: list[list[Any]] = []
    keyframes: dict[str, str] = {}
    physical: dict[str, str] = {}
    splits: list[list[Any]] = []
    for filename in sorted(css_files):
        clean = _CSS_COMMENT.sub("", css_files[filename])
        for km in _KEYFRAMES_BLOCK.finditer(clean):
            kf_name, kf_body = km.group(1), km.group(2)
            if kf_name not in target_keyframes:
                continue
            stops = []
            for sm in _CSS_RULE.finditer(kf_body):
                stop_sel = _WHITESPACE.sub(" ", sm.group(1).strip().lower()).replace("from", "0%").replace("to", "100%")
                stops.append((stop_sel, _norm_decls(sm.group(2), target_keyframes)))
            keyframes[kf_name] = _hash16(json.dumps(sorted(stops), separators=(",", ":")))

        clean_no_kf = _KEYFRAMES_BLOCK.sub("", clean)
        previous = None
        for match in _CSS_RULE.finditer(clean_no_kf):
            sel_group = match.group(1).strip()
            decls = _norm_decls(match.group(2), target_keyframes)
            if not decls:
                previous = None
                continue
            decl_str = ";".join(f"{k}:{v}" for k, v in decls)
            keys_str = ",".join(k for k, _ in decls)
            # Keep the original hashes: a logical inset can also be present in the reference.
            physical_str = None
            if bundler == "vite" and "inset-inline-" in match[2]:
                body = _INLINE_INSET.sub(lambda m: m[1] + ("left:" if m[2] == "start" else "right:"), match[2])
                physical_str = ";".join(f"{k}:{v}" for k, v in _norm_decls(body, target_keyframes))
            for sel in sel_group.split(","):
                sel = sel.strip()
                found = [name for name in _CSS_CLASS.findall(sel) if name in target_classes]
                if not found:
                    previous = None
                    continue
                tmpl = _CSS_CLASS.sub(lambda m: ".#" if m.group(1) in target_classes else m.group(0), sel)
                tmpl = _PSEUDO_COLON.sub(r":\1", tmpl)
                tmpl = _COMBINATOR_SPACE.sub(r"\1", tmpl)
                tmpl = _WHITESPACE.sub(" ", tmpl)
                fh = _hash16(f"{tmpl}|{decl_str}")
                if physical_str is not None:
                    physical[fh] = _hash16(f"{tmpl}|{physical_str}")
                if bundler == "vite" and len(found) > 1:
                    # One declaration can move to a new sibling of an otherwise unchanged child.
                    if previous is not None:
                        prev_tmpl, prev_found, prev_decls = previous
                        if (tmpl == prev_tmpl and found[:-1] == prev_found[:-1] and found[-1] != prev_found[-1]
                                and min(len(decls), len(prev_decls)) == 1 and max(len(decls), len(prev_decls)) >= 3):
                            keys = {k for k, _ in decls} | {k for k, _ in prev_decls}
                            if len(keys) == len(decls) + len(prev_decls):
                                main = len(rules) - 1 if len(decls) == 1 else len(rules)
                                splits.append([main, _hash16(f"{tmpl}|{','.join(sorted(keys))}")])
                    previous = tmpl, found, decls
                else:
                    previous = None
                rules.append([fh, _hash16(f"{tmpl}|{keys_str}"), found])
    return {
        "schema": FINGERPRINT_SCHEMA,
        "version": version,
        "bundler": bundler,
        "rules": rules,
        "keyframes": keyframes,
        "physical": physical,
        "splits": splits,
    }


def save_fingerprint(path: Path, fingerprint: dict[str, Any]) -> None:
    """Write a deterministic gzipped JSON fingerprint (mtime=0 avoids spurious Git diffs)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(fingerprint, separators=(",", ":"), sort_keys=True).encode("utf-8")
    with path.open("wb") as raw, gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz:
        gz.write(payload)


def load_fingerprint(path: Path) -> dict[str, Any]:
    """Read a gzipped JSON CSS fingerprint."""
    with gzip.open(path, "rt", encoding="utf-8") as gz:
        return json.load(gz)


def _index_rules(
    rules: list[list[Any]],
) -> tuple[
    dict[str, list[tuple[int, int, str, str, int, list[str]]]],
    dict[str, list[tuple[int, list[str]]]],
    dict[str, list[tuple[int, list[str]]]],
]:
    per_cls: dict[str, list[tuple[int, int, str, str, int, list[str]]]] = defaultdict(list)
    by_fh: dict[str, list[tuple[int, list[str]]]] = defaultdict(list)
    by_lh: dict[str, list[tuple[int, list[str]]]] = defaultdict(list)
    for idx, (fh, lh, found) in enumerate(rules):
        by_fh[fh].append((idx, found))
        by_lh[lh].append((idx, found))
        n = len(found)
        for pos, cls_name in enumerate(found):
            per_cls[cls_name].append((pos, n, fh, lh, idx, found))
    return per_cls, by_fh, by_lh


def _match_rule_runs(
    old_rules, new_fingerprint, o_cls, n_cls, o_lh, n_lh, matched: dict[str, str], used: set[str],
) -> None:
    """Fill holes only when the two sides agree on the whole run and every use of the class."""
    new_rules = new_fingerprint["rules"]
    physical = new_fingerprint.get("physical", {})

    def anchors():
        for i, (_, lh, names) in enumerate(old_rules):
            if not all(c in matched for c in names):
                continue
            expected = [matched[c] for c in names]
            positions = [j for j, found in n_lh.get(lh, ()) if found == expected]
            if len(positions) == 1 and sum(found == names for _, found in o_lh[lh]) == 1:
                yield i, positions[0]

    votes: dict[str, list[tuple[str, bool, bool]]] = defaultdict(list)
    for (a, b), (end, stop) in pairwise(anchors()):
        if end - a != stop - b or end == a + 1:
            continue
        exact_bounds = old_rules[a][0] == new_rules[b][0] and old_rules[end][0] == new_rules[stop][0]
        run = []
        for i in range(a + 1, end):
            fh, lh, old = old_rules[i]
            nf, nl, new = new_rules[b + i - a]
            if len(old) != len(new) or any(
                matched[x] != y if x in matched else y in used for x, y in zip(old, new)
            ):
                break
            exact = fh == nf or fh == physical.get(nf)
            for x, y in zip(old, new):
                if x not in matched:
                    run.append((x, y, exact or (lh == nl and exact_bounds), exact or lh == nl))
        else:
            for x, y, supported, same_keys in run:
                votes[x].append((y, supported, same_keys))

    claims = Counter(y for evidence in votes.values() for y, _, _ in evidence)
    for x, evidence in votes.items():
        y = evidence[0][0]
        if (y not in used and len(o_cls[x]) == len(evidence) == len(n_cls[y]) == claims[y]
                and all(candidate == y for candidate, _, _ in evidence)
                and any(supported for _, supported, _ in evidence)
                and sum(not same_keys for _, _, same_keys in evidence) <= 1):
            matched[x] = y
            used.add(y)

    # A split adds a rule, so it cannot pass the equal-length run check above.
    splits = new_fingerprint.get("splits", [])
    counts = Counter(lh for _, lh in splits)
    for idx, lh in splits:
        if counts[lh] != 1 or lh in n_lh or len(o_lh.get(lh, ())) != 1:
            continue
        old = o_lh[lh][0][1]
        new = new_rules[idx][2]
        x, y = old[-1], new[-1]
        if (x not in matched and y not in used and len(o_cls[x]) == len(n_cls[y]) == 1
                and [matched.get(c) for c in old[:-1]] == new[:-1]):
            matched[x] = y
            used.add(y)


_MAX_GAP_RULES = 40


def _old_rule_signature(rule: list[Any], matched: Mapping[str, str]) -> tuple[str, tuple[str, ...]]:
    _, lh, names = rule
    return lh, tuple(matched.get(name, "*") for name in names)


def _new_rule_signature(rule: list[Any], used: set[str]) -> tuple[str, tuple[str, ...]]:
    _, lh, names = rule
    return lh, tuple("*" if is_vite_hash(name) and name not in used else name for name in names)


def _narrow_old_templates(
    rules: list[list[Any]], matched: Mapping[str, str],
) -> dict[tuple[str, int, int, tuple[str, ...]], list[tuple[int, str]]]:
    templates: dict[tuple[str, int, int, tuple[str, ...]], list[tuple[int, str]]] = defaultdict(list)
    for idx, (_, lh, names) in enumerate(rules):
        if len(names) < 2:
            continue
        unmapped = [name for name in names if name not in matched]
        if len(unmapped) != 1 or names.count(unmapped[0]) != 1:
            continue
        x = unmapped[0]
        p = names.index(x)
        others = tuple(matched[names[q]] for q in range(len(names)) if q != p)
        templates[(lh, len(names), p, others)].append((idx, x))
    return templates


def _narrow_new_templates(
    rules: list[list[Any]], used: set[str], mapped_values: set[str],
) -> dict[tuple[str, int, int, tuple[str, ...]], list[tuple[int, str]]]:
    templates: dict[tuple[str, int, int, tuple[str, ...]], list[tuple[int, str]]] = defaultdict(list)
    for idx, (_, lh, names) in enumerate(rules):
        if len(names) < 2:
            continue
        free = [name for name in names if is_vite_hash(name) and name not in used]
        if len(free) != 1 or names.count(free[0]) != 1:
            continue
        y = free[0]
        p = names.index(y)
        others = tuple(names[q] for q in range(len(names)) if q != p)
        if all(name in mapped_values for name in others):
            templates[(lh, len(names), p, others)].append((idx, y))
    return templates


def match_css_block_gaps(
    old_modules: Mapping[str, Mapping[str, str]],
    old_fingerprint: Mapping[str, Any],
    modules: Mapping[str, Mapping[str, str]],
    new_fingerprint: Mapping[str, Any],
) -> dict[tuple[str, str], str]:
    """Fill missing exports from uniquely aligned CSS rule blocks between matched anchors."""
    old_rules: list[list[Any]] = old_fingerprint["rules"]
    new_rules: list[list[Any]] = new_fingerprint["rules"]
    matched: dict[str, str] = {}
    for mid, old_mod in old_modules.items():
        cur_mod = modules.get(mid)
        if not cur_mod:
            continue
        for prop, old_val in old_mod.items():
            new_val = cur_mod.get(prop)
            if new_val is not None and is_vite_hash(new_val):
                matched[old_val] = new_val
    used = {v for mod in modules.values() for v in mod.values() if is_vite_hash(v)} | set(matched.values())

    o_cls, _, o_lh = _index_rules(old_rules)
    n_cls, _, n_lh = _index_rules(new_rules)
    old_templates = _narrow_old_templates(old_rules, matched)
    new_templates = _narrow_new_templates(new_rules, used, set(matched.values()))

    anchors = []
    for i, (_, lh, names) in enumerate(old_rules):
        if not all(c in matched for c in names):
            continue
        expected = [matched[c] for c in names]
        positions = [j for j, found in n_lh.get(lh, ()) if found == expected]
        if len(positions) == 1 and sum(found == names for _, found in o_lh[lh]) == 1:
            anchors.append((i, positions[0]))

    old_sigs = [_old_rule_signature(rule, matched) for rule in old_rules]
    new_sigs = [_new_rule_signature(rule, used) for rule in new_rules]

    proposals: dict[str, set[str]] = defaultdict(set)
    pending_narrow: dict[str, tuple[str, tuple[str, int, int, tuple[str, ...]]]] = {}

    for (a, b), (end, stop) in pairwise(anchors):
        if end - a - 1 > _MAX_GAP_RULES or stop - b - 1 > _MAX_GAP_RULES:
            continue
        if end <= a + 1 or stop <= b + 1:
            continue
        o_idx = list(range(a + 1, end))
        n_idx = list(range(b + 1, stop))
        o_sigs = [old_sigs[i] for i in o_idx]
        n_sigs = [new_sigs[j] for j in n_idx]
        n_len, m_len = len(o_idx), len(n_idx)
        o_counts = Counter(o_sigs)
        n_counts = Counter(n_sigs)

        pref = [[0] * (m_len + 1) for _ in range(n_len + 1)]
        for i in range(1, n_len + 1):
            for j in range(1, m_len + 1):
                if o_sigs[i - 1] == n_sigs[j - 1]:
                    pref[i][j] = max(pref[i - 1][j], pref[i][j - 1], pref[i - 1][j - 1] + 1)
                else:
                    pref[i][j] = max(pref[i - 1][j], pref[i][j - 1])
        suff = [[0] * (m_len + 1) for _ in range(n_len + 1)]
        for i in range(n_len - 1, -1, -1):
            for j in range(m_len - 1, -1, -1):
                if o_sigs[i] == n_sigs[j]:
                    suff[i][j] = max(suff[i + 1][j], suff[i][j + 1], suff[i + 1][j + 1] + 1)
                else:
                    suff[i][j] = max(suff[i + 1][j], suff[i][j + 1])
        best = pref[n_len][m_len]
        if best == 0:
            continue

        block_rules: dict[str, set[int]] = defaultdict(set)
        for oi in o_idx:
            for name in old_rules[oi][2]:
                if name not in matched:
                    block_rules[name].add(oi)
        local_bad: set[str] = set()
        local_proposals: dict[str, set[str]] = defaultdict(set)
        local_rules: dict[str, set[int]] = defaultdict(set)
        local_exact: set[str] = set()
        local_dup: set[str] = set()
        local_narrow: dict[str, tuple[tuple[str, int, int, tuple[str, ...]], str]] = {}

        for i, oi in enumerate(o_idx):
            names = old_rules[oi][2]
            unmapped = {name for name in names if name not in matched}
            if not unmapped:
                continue
            partners = [
                j for j in range(m_len)
                if o_sigs[i] == n_sigs[j] and pref[i][j] + 1 + suff[i + 1][j + 1] == best
            ]
            can_skip = max(pref[i][j] + suff[i + 1][j] for j in range(m_len + 1)) == best
            if can_skip or len(partners) != 1:
                local_bad |= unmapped
                continue
            nj = n_idx[partners[0]]
            new_names = new_rules[nj][2]
            duplicate = o_counts[o_sigs[i]] > 1 and n_counts.get(o_sigs[i], 0) > 1
            narrow_key = None
            if len(unmapped) == 1:
                x0 = next(iter(unmapped))
                if names.count(x0) == 1:
                    p = names.index(x0)
                    key = (old_rules[oi][1], len(names), p,
                           tuple(matched[names[q]] for q in range(len(names)) if q != p))
                    if any(idx == nj for idx, _ in new_templates.get(key, ())):
                        narrow_key = key
            if duplicate:
                if narrow_key is None:
                    local_bad |= unmapped
                    continue
                local_dup |= unmapped
            for x in unmapped:
                positions = [p for p, name in enumerate(names) if name == x]
                ys = {new_names[p] for p in positions}
                if len(ys) != 1:
                    local_bad.add(x)
                    continue
                y = next(iter(ys))
                local_proposals[x].add(y)
                local_rules[x].add(oi)
                if narrow_key is not None and x == next(iter(unmapped)) and narrow_key[2] in positions:
                    local_narrow[x] = (narrow_key, y)
                if old_rules[oi][0] == new_rules[nj][0] and not duplicate:
                    local_exact.add(x)

        for x, ys in local_proposals.items():
            if x in local_bad or len(ys) != 1:
                continue
            y = next(iter(ys))
            if (y in used
                    or local_rules[x] != block_rules.get(x, set())
                    or len(o_cls.get(x, ())) != len(n_cls.get(y, ()))):
                continue
            narrow = local_narrow.get(x)
            narrow_ok = (
                narrow is not None
                and narrow[1] == y
                and len(local_rules[x]) == 1
                and len(o_cls.get(x, ())) == 1
                and len(n_cls.get(y, ())) == 1
            )
            if x in local_dup:
                if narrow_ok:
                    pending_narrow[x] = (y, narrow[0])
                continue
            if narrow_ok and not (x in local_exact or len(local_rules[x]) >= 2):
                pending_narrow[x] = (y, narrow[0])
                continue
            if not (x in local_exact or len(local_rules[x]) >= 2 or narrow_ok):
                continue
            proposals[x].add(y)

    claimed_old = {x for x, ys in proposals.items() if len(ys) == 1} | set(pending_narrow)
    claimed_new = (
        {next(iter(ys)) for ys in proposals.values() if len(ys) == 1}
        | {y for y, _ in pending_narrow.values()}
    )
    for x, (y, key) in pending_narrow.items():
        old_free = [c for _, c in old_templates.get(key, ()) if c not in matched and c not in claimed_old]
        new_free = [c for _, c in new_templates.get(key, ()) if c not in used and c not in claimed_new]
        if not old_free and not new_free:
            proposals[x].add(y)

    fills: dict[str, str] = {}
    for x, ys in proposals.items():
        if len(ys) == 1:
            fills[x] = next(iter(ys))
    claims = Counter(fills.values())
    result: dict[tuple[str, str], str] = {}
    for mid, old_mod in old_modules.items():
        cur_mod = modules.get(mid) or {}
        for prop, old_val in old_mod.items():
            current = cur_mod.get(prop)
            if current is not None and is_vite_hash(current):
                continue
            y = fills.get(old_val)
            if y is not None and claims[y] == 1:
                result[(mid, prop)] = y
    return result


def match_vite_modules(
    old_modules: Mapping[str, Mapping[str, str]],
    old_fingerprint: Mapping[str, Any],
    new_fingerprint: Mapping[str, Any],
    new_js_modules: list[dict[str, str]],
) -> tuple[dict[str, dict[str, str]], dict[str, int]]:
    """Reconstruct {module_id: {prop: new_hash}} for a Vite bundle against a previous dump + fingerprint."""
    old_rules: list[list[Any]] = old_fingerprint["rules"]
    new_rules: list[list[Any]] = new_fingerprint["rules"]
    old_kfs: dict[str, str] = old_fingerprint["keyframes"]
    new_kfs: dict[str, str] = new_fingerprint["keyframes"]

    old_syms = {c for _, _, found in old_rules for c in found} | set(old_kfs)
    new_syms = {c for _, _, found in new_rules for c in found} | set(new_kfs)

    matched: dict[str, str] = {}
    used: set[str] = set()

    # Stage 1: Exact JS anchors from surviving Rolldown CSS module objects (>= 5 keys, > 0.85 unique overlap).
    matched_js_indices: set[int] = set()
    for smod in old_modules.values():
        skeys = set(smod)
        if len(skeys) < 5:
            continue
        scored = [
            (len(skeys & set(bm)) / max(len(skeys), len(bm)), idx, bm)
            for idx, bm in enumerate(new_js_modules)
            if len(skeys & set(bm)) / max(len(skeys), len(bm)) > 0.85
        ]
        if len(scored) == 1:
            _, idx, bm = scored[0]
            matched_js_indices.add(idx)
            for key in skeys & set(bm):
                sv, bv = smod[key], bm[key]
                if is_mappable_value(sv) and (bv in new_syms or is_vite_hash(bv)):
                    if sv not in matched and bv not in used:
                        matched[sv] = bv
                        used.add(bv)
    js_anchored = len(matched)

    # Stage 2: Identity pass for unchanged class/keyframe hashes (Vite -> Vite updates).
    for sym in sorted(old_syms & new_syms):
        if sym not in matched and sym not in used:
            matched[sym] = sym
            used.add(sym)

    # Stage 3: Exact unique @keyframes matches.
    old_kf_by_h: dict[str, list[str]] = defaultdict(list)
    for kf, digest in old_kfs.items():
        if kf not in matched:
            old_kf_by_h[digest].append(kf)
    new_kf_by_h: dict[str, list[str]] = defaultdict(list)
    for kf, digest in new_kfs.items():
        if kf not in used:
            new_kf_by_h[digest].append(kf)
    for digest, oks in old_kf_by_h.items():
        nks = new_kf_by_h.get(digest, [])
        if len(oks) == 1 and len(nks) == 1:
            matched[oks[0]] = nks[0]
            used.add(nks[0])

    o_cls, _, o_lh = _index_rules(old_rules)
    n_cls, n_fh, n_lh = _index_rules(new_rules)

    # Stage 4: Exact unique full-signature selector matches.
    o_full: dict[tuple[tuple[tuple[int, int, str], int], ...], list[str]] = defaultdict(list)
    for cls_name, entries in o_cls.items():
        if cls_name not in matched:
            sig = tuple(sorted(Counter((p, n, fh) for p, n, fh, _, _, _ in entries).items()))
            o_full[sig].append(cls_name)
    n_full: dict[tuple[tuple[tuple[int, int, str], int], ...], list[str]] = defaultdict(list)
    for cls_name, entries in n_cls.items():
        if cls_name not in used:
            sig = tuple(sorted(Counter((p, n, fh) for p, n, fh, _, _, _ in entries).items()))
            n_full[sig].append(cls_name)
    for sig, olist in o_full.items():
        nlist = n_full.get(sig, [])
        if len(olist) == 1 and len(nlist) == 1:
            matched[olist[0]] = nlist[0]
            used.add(nlist[0])

    # Stage 5: Iterative co-occurrence propagation through multi-class selectors.
    def propagate(use_loose: bool) -> int:
        total_added = 0
        for _ in range(10):
            votes: dict[str, Counter[str]] = defaultdict(Counter)
            for fh, lh, o_found in old_rules:
                if len(o_found) < 2:
                    continue
                if not any(c in matched for c in o_found) or all(c in matched for c in o_found):
                    continue
                agreeing = [
                    nf
                    for _, nf in n_fh.get(fh, [])
                    if len(nf) == len(o_found)
                    and all(matched[oc] == nc for oc, nc in zip(o_found, nf) if oc in matched)
                ]
                if not agreeing and use_loose:
                    agreeing = [
                        nf
                        for _, nf in n_lh.get(lh, [])
                        if len(nf) == len(o_found)
                        and all(matched[oc] == nc for oc, nc in zip(o_found, nf) if oc in matched)
                    ]
                if len(agreeing) == 1:
                    for oc, nc in zip(o_found, agreeing[0]):
                        if oc not in matched and nc not in used:
                            votes[oc][nc] += 1
            proposed = {oc: next(iter(cnt)) for oc, cnt in votes.items() if len(cnt) == 1}
            claims: dict[str, list[str]] = defaultdict(list)
            for oc, nc in proposed.items():
                claims[nc].append(oc)
            added = 0
            for oc, nc in proposed.items():
                if len(claims[nc]) == 1 and nc not in used:
                    matched[oc] = nc
                    used.add(nc)
                    added += 1
            total_added += added
            if added == 0:
                break
        return total_added

    propagate(use_loose=False)

    # Stage 6: Module-neighborhood + Jaccard matching (exact hashes first, then strict keys-only hashes).
    n_pos = {c: sorted(e[4] for e in es) for c, es in n_cls.items()}
    o_fset = {c: Counter((p, n, fh) for p, n, fh, _, _, _ in es) for c, es in o_cls.items()}
    n_fset = {c: Counter((p, n, fh) for p, n, fh, _, _, _ in es) for c, es in n_cls.items()}
    o_lset = {c: Counter((p, n, lh) for p, n, _, lh, _, _ in es) for c, es in o_cls.items()}
    n_lset = {c: Counter((p, n, lh) for p, n, _, lh, _, _ in es) for c, es in n_cls.items()}

    n_by_f: dict[tuple[int, int, str], set[str]] = defaultdict(set)
    n_by_l: dict[tuple[int, int, str], set[str]] = defaultdict(set)
    for c, es in n_cls.items():
        for p, n, fh, lh, _, _ in es:
            n_by_f[(p, n, fh)].add(c)
            n_by_l[(p, n, lh)].add(c)

    cls_to_mids: dict[str, list[str]] = defaultdict(list)
    for mid, smod in old_modules.items():
        for val in smod.values():
            if val in o_cls:
                cls_to_mids[val].append(mid)

    for stage in ("exact", "loose"):
        for _ in range(4):
            mod_ranges: dict[str, tuple[int, int]] = {}
            for mid, smod in old_modules.items():
                pts = [p for v in smod.values() if v in matched and matched[v] in n_pos for p in n_pos[matched[v]]]
                if pts:
                    mod_ranges[mid] = (min(pts) - 250, max(pts) + 250)

            proposals: list[tuple[float, int, str, str]] = []
            for oc in o_cls:
                if oc in matched:
                    continue
                ranges = [mod_ranges[mid] for mid in cls_to_mids[oc] if mid in mod_ranges]
                if stage == "loose" and not ranges:
                    continue
                oset = o_fset[oc] if stage == "exact" else o_lset[oc]
                n_idx = n_by_f if stage == "exact" else n_by_l
                nset_map = n_fset if stage == "exact" else n_lset
                cands: set[str] = set()
                for key in oset:
                    cands |= n_idx.get(key, set())
                cands -= used
                if not cands:
                    continue
                otot = sum(oset.values())
                scored: list[tuple[float, bool, int, str]] = []
                for nc in cands:
                    in_range = any(lo <= p <= hi for lo, hi in ranges for p in n_pos[nc]) if ranges else False
                    if stage == "loose" and not in_range:
                        continue
                    nset = nset_map[nc]
                    inter = sum((oset & nset).values())
                    jacc = inter / (otot + sum(nset.values()) - inter)
                    scored.append((jacc, in_range, inter, nc))
                if not scored:
                    continue
                scored.sort(key=lambda x: (x[1], x[0], x[2]) if x[0] >= 0.5 else (False, x[0], x[2]), reverse=True)
                best_jacc, best_in, best_inter, best_nc = scored[0]
                second_jacc = scored[1][0] if len(scored) > 1 else 0.0
                second_in = scored[1][1] if len(scored) > 1 else False
                if stage == "exact":
                    if (best_in and best_jacc >= 0.5 and (not second_in or best_jacc > second_jacc + 0.05)) or (
                        best_jacc >= 0.65 and best_jacc > second_jacc + 0.15
                    ):
                        proposals.append((best_jacc, best_inter, oc, best_nc))
                else:
                    if best_jacc >= 0.8 and (not second_in or best_jacc > second_jacc + 0.15):
                        proposals.append((best_jacc, best_inter, oc, best_nc))

            proposals.sort(reverse=True)
            added = 0
            for _, _, oc, nc in proposals:
                if oc not in matched and nc not in used:
                    matched[oc] = nc
                    used.add(nc)
                    added += 1
            added += propagate(use_loose=(stage == "loose"))
            if added == 0:
                break

    if not old_syms <= matched.keys():
        _match_rule_runs(old_rules, new_fingerprint, o_cls, n_cls, o_lh, n_lh, matched, used)

    # Reconstruct retained module IDs with matched hashes and preserved non-class constants.
    reconstructed: dict[str, dict[str, str]] = {}
    for mid, smod in old_modules.items():
        new_mod: dict[str, str] = {}
        has_matched = False
        for key, val in smod.items():
            if val in matched:
                new_mod[key] = matched[val]
                has_matched = True
            elif not is_mappable_value(val):
                new_mod[key] = val
        if has_matched:
            reconstructed[mid] = new_mod

    # Include brand-new JS-extracted CSS modules under deterministic synthetic IDs.
    old_key_sets = [set(smod) for smod in old_modules.values()]
    added_js_modules = 0
    for idx, bm in enumerate(new_js_modules):
        if idx in matched_js_indices or len(bm) < 3 or not _is_css_module_object(bm):
            continue
        bkeys = set(bm)
        if bkeys <= _CSSTRANSITION_KEYS:
            continue
        hashes = [v for v in bm.values() if is_vite_hash(v)]
        if not hashes or any(v in used for v in hashes):
            continue
        if any(len(bkeys & okeys) / max(len(bkeys), len(okeys)) > 0.5 for okeys in old_key_sets if okeys):
            continue
        synth_id = "vite_" + hashlib.sha256(json.dumps(sorted(bkeys), separators=(",", ":")).encode("utf-8")).hexdigest()[:10]
        if synth_id not in reconstructed:
            reconstructed[synth_id] = dict(bm)
            added_js_modules += 1

    stats = {
        "js_anchored": js_anchored,
        "matched_symbols": len(matched),
        "total_old_symbols": len(old_syms),
        "reconstructed_modules": len(reconstructed),
        "new_js_modules": added_js_modules,
    }
    return reconstructed, stats


def match_vite_export_runs(
    old_modules: Mapping[str, Mapping[str, str]],
    old_fingerprint: Mapping[str, Any],
    modules: Mapping[str, Mapping[str, str]],
    new_fingerprint: Mapping[str, Any],
    js_sources: Iterable[str],
) -> dict[tuple[str, str], str]:
    """Fill gaps in Webpack export order after both the rolling and fallback matches."""
    def selector_roles(fingerprint):
        # Equal slot counts can hide a removal plus an insertion. Require at least
        # one shared position in a selector with the same number of scoped classes.
        roles: dict[str, set[tuple[int, int]]] = defaultdict(set)
        for _, _, names in fingerprint["rules"]:
            for i, name in enumerate(names):
                roles[name].add((i, len(names)))
        return roles

    old_roles = selector_roles(old_fingerprint)
    new_roles = selector_roles(new_fingerprint)
    keyframe_only = old_fingerprint["keyframes"].keys() - old_roles.keys()
    used = {v for mod in modules.values() for v in mod.values()}
    counts = Counter(v for mod in old_modules.values() for v in mod.values())
    constants = {x for x in counts if x not in old_roles and _is_css_module_value(x)}
    runs = list(_export_runs(js_sources))
    positions: dict[str, tuple[int, int] | None] = {}
    for r, (values, _, _) in enumerate(runs):
        for j, value in enumerate(values):
            positions[value] = None if value in positions else (r, j)

    proposals = {}
    for mid, old in old_modules.items():
        current = modules.get(mid, {})
        if current.keys() >= old.keys():
            continue
        entries = [(key, x) for key, x in old.items() if x not in keyframe_only]
        anchors = []
        for i, (key, x) in enumerate(entries):
            # Shared breakpoints can occur just once in JS, in an unrelated module.
            if counts[x] != 1:
                continue
            if x in old_roles:
                pos = positions.get(current[key]) if key in current else None
            elif x in constants:
                pos = positions.get(x)
            else:
                continue
            if pos is not None:
                anchors.append((i, *pos))
        if len(anchors) < 2 or any(r != s or j >= k for (_, r, j), (_, s, k) in pairwise(anchors)):
            continue

        r = anchors[0][1]
        values, at_start, at_end = runs[r]
        if at_start:
            anchors.insert(0, (-1, r, -1))
        if at_end:
            anchors.append((len(entries), r, len(values)))
        for (a, _, b), (end, _, stop) in pairwise(anchors):
            if end == a + 1 or stop == b + 1:
                continue
            # Skip inlined matches and absent constants. A shared constant in the
            # run must still line up, even though it cannot identify the run.
            gap = [
                (key, x) for key, x in entries[a + 1:end]
                if (x in constants and x in values) or (x not in constants and key not in current)
            ]
            if len(gap) != stop - b - 1:
                continue
            pairs = {}
            for j, (key, x) in enumerate(gap, b + 1):
                y = values[j]
                if x in constants:
                    if x != y:
                        break
                elif (counts[x] != 1 or y in used or positions[y] is None or not is_vite_hash(y)
                      or x not in old_roles or old_roles[x].isdisjoint(new_roles.get(y, ()))):
                    break
                else:
                    pairs[mid, key] = y
            else:
                proposals.update(pairs)

    # A single statement can include exports from more than one module.
    claims = Counter(proposals.values())
    return {key: value for key, value in proposals.items() if claims[value] == 1}


def _ownership_votes(modules, new_fingerprint):
    index = {}
    ambiguous = set()
    for mid, props in modules.items():
        for value in props.values():
            if not is_vite_hash(value):
                continue
            if value in index and index[value] != mid:
                ambiguous.add(value)
            else:
                index[value] = mid
    for value in ambiguous:
        index.pop(value, None)
    votes = defaultdict(Counter)
    rules = new_fingerprint["rules"]
    mapped_rules = []
    ancestors = defaultdict(list)
    positions = defaultdict(list)
    for pos, (_, _, names) in enumerate(rules):
        mapped = [(name, index[name]) for name in names if name in index]
        mapped_rules.append(mapped)
        earlier = set()
        seen = set()
        for name, owner in mapped:
            if name not in seen:
                seen.add(name)
                ancestors[name].append(set(earlier))
                positions[name].append(pos)
            earlier.add(owner)

    # Same-rule siblings.
    for _, _, names in rules:
        for h in set(names):
            if h not in index:
                continue
            for other in names:
                if other != h and other in index:
                    votes[h][index[other]] += 1

    # A hash whose every rule has an ancestor owned by another module votes for it.
    for h, earlier_sets in ancestors.items():
        if not earlier_sets or not all(earlier_sets):
            continue
        common = set(earlier_sets[0])
        for earlier in earlier_sets[1:]:
            common &= earlier
        common.discard(index[h])
        if len(common) == 1:
            votes[h][next(iter(common))] += 10

    # Rules just before and after the hash get votes when the same module brackets them.
    window = 5
    for h, hits in positions.items():
        hit_set = set(hits)
        for pos in hits:
            left = Counter()
            for j in range(max(0, pos - window), pos):
                if j in hit_set:
                    continue
                for name, owner in mapped_rules[j]:
                    left[owner] += 1
            right = Counter()
            for j in range(pos + 1, min(len(rules), pos + window + 1)):
                if j in hit_set:
                    continue
                for name, owner in mapped_rules[j]:
                    right[owner] += 1
            for owner, count in left.items():
                if owner in right:
                    votes[h][owner] += count + right[owner]
    return votes


def _misowned_bindings(modules, votes, min_votes, share):
    bad = []
    for mid in sorted(modules):
        for prop in sorted(modules[mid]):
            h = modules[mid][prop]
            if not is_vite_hash(h):
                continue
            counts = votes.get(h)
            if not counts:
                continue
            total = sum(counts.values())
            if total < min_votes:
                continue
            own = counts.get(mid, 0)
            other, other_votes = max(
                ((n, c) for n, c in counts.items() if n != mid),
                key=lambda item: item[1],
                default=(None, 0),
            )
            if (other is not None and other_votes >= share * total
                    and own <= (1 - share) * total):
                bad.append((mid, prop, h, other))
    return bad


def correct_block_ownership(modules, new_fingerprint, min_votes=10, share=0.9):
    """Swap or move misowned CSS hashes to the module that owns their CSS block siblings."""
    changes = []
    for _ in range(5):
        votes = _ownership_votes(modules, new_fingerprint)
        misowned = _misowned_bindings(modules, votes, min_votes, share)
        if not misowned:
            break
        mis = {(mid, prop): (h, other) for mid, prop, h, other in misowned}
        occurrences = Counter(v for props in modules.values() for v in props.values())
        corrections = []
        handled = set()
        for mid, prop, h, other in misowned:
            if (mid, prop) in handled:
                continue
            reverse = mis.get((other, prop))
            if reverse is not None:
                h2, back = reverse
                if back == mid and h2 != h and occurrences[h] == 1 and occurrences[h2] == 1:
                    handled.add((mid, prop))
                    handled.add((other, prop))
                    corrections.append((
                        [(mid, prop, h, h2), (other, prop, h2, h)],
                        {h, h2},
                        {(mid, prop), (other, prop)},
                    ))
                continue
            target = modules.get(other)
            if target is not None and occurrences[h] == 1:
                old = target.get(prop)
                if old is None or not is_vite_hash(old):
                    handled.add((mid, prop))
                    corrections.append((
                        [(mid, prop, h, None), (other, prop, old or "", h)],
                        {h},
                        {(mid, prop), (other, prop)},
                    ))
        hash_claims = Counter(x for _, hashes, _ in corrections for x in hashes)
        slot_claims = Counter(s for _, _, slots in corrections for s in slots)
        applied = []
        for records, hashes, slots in corrections:
            if any(hash_claims[x] > 1 for x in hashes):
                continue
            if any(slot_claims[s] > 1 for s in slots):
                continue
            for mid, prop, old, new in records:
                if new is None:
                    modules[mid].pop(prop, None)
                else:
                    modules.setdefault(mid, {})[prop] = new
            applied.extend(records)
        if not applied:
            break
        changes.extend(applied)
    return changes


def apply_reviewed_pairs(modules, old_modules, entries, new_fingerprint):
    """Apply reviewed {old, new} pairs; return (applied records, active mapping, skipped reasons)."""
    css_classes = {c for _, _, names in new_fingerprint["rules"] for c in names}
    used = {value: (mid, prop) for mid, props in modules.items() for prop, value in props.items()}
    applied = []
    active = {}
    skipped = []
    claims = Counter(pair["new"] for props in entries.values() for pair in props.values())
    for mid in sorted(entries):
        props = entries[mid]
        for prop in sorted(props):
            pair = props[prop]
            new = pair["new"]
            if old_modules.get(mid, {}).get(prop) != pair["old"]:
                skipped.append((mid, prop, "old value differs"))
                continue
            if claims[new] > 1:
                skipped.append((mid, prop, "duplicate reviewed claim"))
                continue
            if not is_vite_hash(new) or new not in css_classes:
                skipped.append((mid, prop, "new hash not in CSS"))
                continue
            owner = used.get(new)
            if owner is not None and owner != (mid, prop):
                skipped.append((mid, prop, "new hash already used"))
                continue
            current = modules.get(mid, {})
            before = current.get(prop)
            if before is not None and before != new:
                skipped.append((mid, prop, "slot already assigned"))
                continue
            if before == new:
                continue
            modules.setdefault(mid, {})[prop] = new
            used[new] = (mid, prop)
            applied.append((mid, prop, before, new))
            active.setdefault(mid, {})[prop] = new
    return applied, active, skipped


def revert_reviewed_pairs(modules, previous):
    """Remove values applied by an earlier reviewed file so a new file can reconcile the dump."""
    removed = []
    for mid, props in previous.items():
        current = modules.get(mid)
        if not current:
            continue
        for prop, value in props.items():
            if current.get(prop) == value:
                del current[prop]
                removed.append((mid, prop, value))
        if not current:
            modules.pop(mid, None)
    return removed
