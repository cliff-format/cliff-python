"""CLIFF 1.2 declarations, identity batches and canonical output."""

from __future__ import annotations

import re
from typing import Any

from .errors import CliffParseError, CliffValidationError
from .identifiers import Correction
from .model import CliffDocument, Entry, Group, Header, ValidationIssue
from .serializer import _quote_string as quote

HEADER = (
    "namespace clan source-language target-language version variant "
    "format title info standard dependency"
).split()
GROUP = "format context type emotion max-width".split()
ENTRY = "format source target type emotion status context max-width reference reviewer".split()
SECTION = re.compile(r"\[([A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*)\]")
MARKER = re.compile(r"<([A-Za-z0-9_-]+)>")
FIELD = re.compile(r"([A-Za-z0-9_-]+)[ \t]*(::|:|=)[ \t]*(.*)")
NAME = re.compile(r"[A-Za-z0-9_-]+")
Scope = Header | Group | Entry


def body(raw: str) -> str:
    t = raw.strip(" \t")
    if t.startswith("#"):
        return ""
    return t[:-1].rstrip(" \t") if t.endswith((",", ";")) else t


def first_line(lines: list[str]) -> str:
    return next((t for raw in lines if (t := body(raw))), "")


def legacy_names(doc: CliffDocument) -> None:
    names = [doc.header.namespace, doc.header.clan]
    for g in doc.groups:
        names.extend(g.path.split("."))
        names.extend(e.id for e in g.entries)
    for name in names:
        if name and not re.fullmatch("[a-z][a-z0-9-]*", name):
            raise CliffParseError(f"invalid CLIFF 1.0 name {name}", category="id")


def inspect_identity(text: str, *, complete: bool = True) -> dict[str, Any]:
    """Collect occurrences without publishing conflicts for partial input."""
    from .parser import _normalize_lines

    doc = CliffDocument(spec_version="1.2")
    seen: set[str] = set()
    known = True
    count = 0
    group = None
    for n, raw in enumerate(_normalize_lines(text), 1):
        t = body(raw)
        if m := SECTION.fullmatch(t):
            group = Group(m[1], n, marker=raw)
            doc.groups.append(group)
        elif m := MARKER.fullmatch(t):
            count += 1
            if group is None:
                known = False
            else:
                group.entries.append(Entry(m[1], n, marker=raw))
        elif group is None and (m := FIELD.fullmatch(t)) and m[1] in ("namespace", "clan"):
            setattr(
                doc.header,
                m[1],
                m[3] if m[1] not in seen and m[2] != "::" and NAME.fullmatch(m[3]) else "",
            )
            seen.add(m[1])
    known = known and bool(doc.header.namespace and doc.header.clan)
    return dict(
        occurrences=count,
        coverage="complete" if complete and known else "incomplete",
        batches=[[i.conflict for i in conflicts(doc)]] if complete else [],
    )


def conflicts(doc: CliffDocument) -> list[ValidationIssue]:
    index: dict[tuple[str, str], list[dict[str, Any]]] = {}

    def add(code: str, key: str, obj: Group | Entry, fallback: str) -> None:
        raw = obj.marker or fallback
        index.setdefault((code, key), []).append(
            dict(line=obj.line, column=1 + len(raw) - len(raw.lstrip(" \t")), text=raw)
        )

    for group in doc.groups:
        add("group.duplicate", group.path, group, f"[{group.path}]")
        if doc.header.namespace and doc.header.clan:
            for entry in group.entries:
                add("id.duplicate", doc.canonical_id(group, entry), entry, f"<{entry.id}>")
    return [
        ValidationIssue(
            p[0]["line"], code, f"{key}: {p}", p[0]["text"], dict(code=code, key=key, positions=p)
        )
        for (code, key), p in index.items()
        if len(p) > 1
    ]


def resolve(
    doc: CliffDocument, group: Group, entry: Entry, groups: dict[str, Group] | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = dict.fromkeys(GROUP)
    scopes: list[Scope] = []
    if doc.spec_version == "1.2":
        scopes.append(doc.header)
        if groups is None:
            groups = {g.path: g for g in doc.groups}
        scopes.extend(
            groups[group.path[: m.start()]]
            for m in re.finditer(r"\.", group.path)
            if group.path[: m.start()] in groups
        )
    scopes.extend((group, entry))
    for scope in scopes:
        for key in GROUP:
            value = getattr(scope, key.replace("-", "_"), None)
            op = scope.operations.get(key)
            if op == "clear":
                result[key] = None
            elif value is not None and value != []:
                if key == "context" and op != "replace" and result[key] is not None:
                    parts = [result[key], value]
                    value = " ".join(filter(None, parts))
                result[key] = value
    if doc.spec_version != "1.2":
        result["context"] = result["context"] or None
    if doc.spec_version == "1.2":
        result["format"] = result["format"] or "plain"
    if not result["emotion"]:
        result["emotion"] = [
            "neutral" if result["type"] in ("dialogue", "monologue", "idiom") else "objective"
        ]
    result.update(source=entry.source, target=entry.target, status=entry.status)
    return result


def extension(value: str) -> str:
    from .parser import _parse_adjacent_strings, _split_list_items, _unquote_exactly

    if value.startswith(("'", '"')):
        return quote(_parse_adjacent_strings(value))
    if value.startswith("[") and value.endswith("]"):
        items = []
        for part in _split_list_items(value[1:-1].strip()) if value[1:-1].strip() else []:
            part = part.strip(" \t")
            items.append(part if NAME.fullmatch(part) else quote(_unquote_exactly(part)))
        return "[" + ", ".join(items) + "]"
    if not NAME.fullmatch(value):
        raise CliffParseError("invalid extension value")
    return value


def read_document(
    doc: CliffDocument, lines: list[str], entries: int, depth: int, items: int, length: int
) -> None:
    from .parser import LIST_KEYS, STRING_KEYS, _check_group_segments, _located, _parse_value

    doc.spec_version = "1.2"
    scope: Scope = doc.header
    group = None
    last = ""
    count = 0
    started = False
    for n, raw in enumerate(lines, 1):
        t = body(raw)
        if not t:
            last = ""
            continue
        with _located(n, raw):
            if not started:
                if t != "CLIFF 1.2":
                    doc.corrections.append(
                        Correction(n, "version", "fixed version", t, "CLIFF 1.2")
                    )
                started = True
                continue
            if m := SECTION.fullmatch(t):
                _check_group_segments(m[1], n, depth)
                group = Group(m[1], n, marker=raw)
                doc.groups.append(group)
                scope = group
                last = ""
                continue
            if m := MARKER.fullmatch(t):
                count += 1
                if not group or count > entries:
                    raise CliffParseError("entry outside group or entry limit exceeded")
                scope = Entry(m[1], n, marker=raw)
                group.entries.append(scope)
                last = ""
                continue
            m = FIELD.fullmatch(t)
            if m:
                key, op, v = m.groups()
                allowed = (
                    HEADER
                    if isinstance(scope, Header)
                    else GROUP
                    if isinstance(scope, Group)
                    else ENTRY
                )
                if key not in allowed and not key.startswith("x-"):
                    raise CliffParseError(f"unknown field {key}")
                if key in scope.operations or (op == "::" and key not in GROUP):
                    raise CliffParseError(f"duplicate field or invalid operator for {key}")
                scope.operations[key] = "assign" if op != "::" else "replace" if v else "clear"
                if isinstance(scope, Entry):
                    scope.field_lines[key] = n
                last = ""
                if not v:
                    if op != "::":
                        raise CliffParseError("missing value")
                    continue
            else:
                if not last or t[0] not in "'\"[":
                    raise CliffParseError("invalid field or orphan continuation")
                key, v = last, t
            if re.search(r"[\x7f-\x9f\ud800-\udfff]", v):
                raise CliffParseError("invalid literal character")
            attr = key.replace("-", "_")
            if key.startswith("x-"):
                raw_value = extension(v)
                if last:
                    prev = scope.extensions[key]
                    if prev.startswith("[") and raw_value.startswith("["):
                        raw_value = (
                            "[" + ", ".join(filter(None, [prev[1:-1], raw_value[1:-1]])) + "]"
                        )
                    elif prev.startswith('"') and raw_value.startswith('"'):
                        raw_value = prev[:-1] + raw_value[1:]
                    else:
                        raise CliffParseError("incompatible extension continuation")
                if len(raw_value) > length:
                    raise CliffParseError("extension exceeds configured limit")
                if raw_value.startswith("["):
                    from .parser import _split_list_items

                    if len(_split_list_items(raw_value[1:-1])) > items:
                        raise CliffParseError("extension exceeds list limit")
                scope.extensions[key] = raw_value
                last = key
                continue
            if key == "format":
                if v not in ("plain", "mf1", "mf2"):
                    raise CliffParseError("invalid format", category="format.declaration")
                scope.format = v
                continue
            if key == "max-width":
                v = v.lstrip("0")
                if not re.fullmatch("[0-9]{1,10}", v) or int(v) > 2147483647:
                    raise CliffParseError("invalid max-width")
            elif key not in STRING_KEYS | LIST_KEYS and not NAME.fullmatch(v):
                raise CliffParseError(f"invalid bare value for {key}")
            value = (
                [] if key == "emotion" and re.fullmatch(r"\[[ \t]*\]", v) else _parse_value(v, key)
            )
            if last:
                value = getattr(scope, attr) + value
            if (isinstance(value, str) and len(value) > length) or (
                isinstance(value, list) and len(value) > items
            ):
                raise CliffParseError("merged value exceeds configured limit")
            setattr(scope, attr, value)
            last = key if key in STRING_KEYS | LIST_KEYS else ""
    index = {g.path: g for g in doc.groups}
    for g, e in doc.entries():
        if len(resolve(doc, g, e, index)["context"] or "") > length:
            raise CliffParseError("expanded context exceeds limit", line=e.line)


def canonical(doc: CliffDocument) -> str:
    from .parser import LIST_KEYS, STRING_KEYS, parse
    from .validator import ADVISORY_CATEGORIES, validate_document

    issues = [i for i in validate_document(doc) if i.category not in ADVISORY_CATEGORIES]
    if issues:
        raise CliffValidationError(issues)
    rows = ["CLIFF 1.2"]

    def emit(scope: Scope, keys: list[str]) -> None:
        for key in keys:
            value = getattr(scope, key.replace("-", "_"))
            op = scope.operations.get(key)
            if op == "clear":
                if value is not None and value != []:
                    raise CliffParseError(f"clear conflicts with {key} value")
                rows.append(key + "::")
                continue
            if (
                value is None
                or (value == [] and not op)
                or (key == "variant" and value == "standard")
            ):
                if op and value is None and key in GROUP:
                    raise CliffParseError(f"missing value for {key}")
                continue
            if key in STRING_KEYS:
                value = quote(value)
            elif key in LIST_KEYS:
                value = "[" + ", ".join(value if key == "emotion" else map(quote, value)) + "]"
            rows.append(key + (":: " if op == "replace" else ": ") + str(value))
        for key in sorted(scope.extensions):
            rows.append(key + ": " + extension(scope.extensions[key]))

    emit(doc.header, HEADER)
    for g in doc.groups:
        rows.extend(["", f"[{g.path}]"])
        emit(g, GROUP)
        for e in g.entries:
            rows.extend(["", f"<{e.id}>"])
            emit(e, ENTRY)
    output = "\n".join(rows) + "\n"
    parse(output)
    return output


def language_tag(tag: str) -> bool:
    """Validate BCP 47 syntax and registered subtags without changing spelling."""
    from . import _registry as registry

    tag = tag.lower()
    if tag in registry.GRANDFATHERED or tag in registry.REDUNDANT:
        return True
    if not re.fullmatch("[a-z0-9]{1,8}(?:-[a-z0-9]{1,8})*", tag):
        return False
    parts = tag.split("-")
    if parts[0] == "x":
        return len(parts) > 1
    if parts[0] not in registry.LANGUAGE:
        return False
    i = 1
    if i < len(parts) and "-".join(parts[:2]) in registry.EXTLANG:
        i += 1
    for allowed in (registry.SCRIPT, registry.REGION):
        if i < len(parts) and parts[i] in allowed:
            i += 1
    used = set()
    while i < len(parts) and parts[i] in registry.VARIANT:
        if parts[i] in used:
            return False
        used.add(parts[i])
        i += 1
    while i < len(parts):
        key = parts[i]
        if key == "x":
            return i + 1 < len(parts)
        if key not in ("t", "u") or key in used:
            return False
        used.add(key)
        i += 1
        if i == len(parts) or len(parts[i]) < 2:
            return False
        while i < len(parts) and len(parts[i]) > 1:
            i += 1
    return True
