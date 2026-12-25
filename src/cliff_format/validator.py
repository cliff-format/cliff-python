from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from .errors import CliffParseError
from .identifiers import (
    Correction,
    has_style_obligation,
    is_style_identifier,
    strip_line_terminator,
)
from .model import CliffDocument, Entry, Group, Header, ValidationIssue
from .parser import parse
from .vocabulary import (
    EMOTION_TAGS,
    GLOSSARY_TYPES,
    SPEECH_TYPES,
    STATUS_TAGS,
    TYPE_TAGS,
)

# Re-exported for compatibility: these sets were defined here before CLIFF 1.1
# moved them into `vocabulary`, and callers import them from the validator.
__all__ = [
    "EMOTION_TAGS",
    "GLOSSARY_TYPES",
    "SPEECH_TYPES",
    "STATUS_TAGS",
    "TYPE_TAGS",
    "ADVISORY_CATEGORIES",
    "check_rendered_width",
    "effective_context",
    "effective_emotion",
    "effective_max_width",
    "effective_type",
    "validate",
    "validate_document",
]

# A directory or file-name segment that plausibly is a BCP 47 tag: a 2-3 letter
# primary subtag optionally followed by letter/digit subtags. Word-like names
# such as "valid" or "quality" are deliberately not language tags. The
# two-letter case ("en") matters: a project may use a bare primary subtag
# directory.
LANGUAGE_DIR_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{1,8})*$")

#: Categories that are reported without making a document invalid.
ADVISORY_CATEGORIES = frozenset({"warning", "extension", "correction", "style"})

#: The recommended file-name shapes of `style/README.md`, used by `--style`.
STYLE_KEBAB_GROUP_RE = re.compile(r"^[a-z][a-z0-9-]*$")
STYLE_PASCAL_GROUP_RE = re.compile(r"^[A-Z][A-Za-z0-9]*$")


FORMATTER_TYPES = frozenset(
    {
        "number",
        "date",
        "time",
        "duration",
        "spellout",
        "ordinal",
        "compact",
        "skeleton",
        "currency",
        "percent",
    }
)
PLURAL_SELECTORS = frozenset({"zero", "one", "two", "few", "many", "other"})


def _looks_like_mf2(text: str) -> bool:
    return any(marker in text for marker in ("{{", ".match", ".input", ".local"))


def _find_matching_brace(text: str, open_index: int, end: int) -> int:
    depth = 0
    index = open_index
    while index < end:
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def _find_double_brace_close(text: str, start: int) -> int:
    index = start
    while index + 1 < len(text):
        if text[index] == "\\":
            index += 2
            continue
        if text[index] == "}" and text[index + 1] == "}":
            return index
        index += 1
    return -1


def _split_top_level(text: str, separator: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    index = 0
    while index < len(text):
        character = text[index]
        if character == "\\":
            index += 2
            continue
        if character == "{":
            depth += 1
        elif character == "}":
            depth -= 1
        elif character == separator and depth == 0:
            parts.append(text[start:index])
            start = index + 1
        index += 1
    parts.append(text[start:])
    return parts


def _validate_mf1_sequence(text: str, start: int, end: int, declared: bool = False) -> str | None:
    index = start
    while index < end:
        if text[index] == "\\":
            index += 2
            continue
        if text[index] != "{":
            index += 1
            continue
        close = _find_matching_brace(text, index, end)
        if close < 0:
            return "unclosed ICU placeholder"
        error = _validate_mf1_expression(text[index + 1 : close], declared)
        if error is not None:
            return error
        index = close + 1
    return None


def _validate_mf1_expression(content: str, declared: bool = False) -> str | None:
    if content.strip() == "":
        return "empty ICU placeholder"
    parts = _split_top_level(content, ",")
    if parts[0].strip() == "":
        return "ICU placeholder has no argument"
    argument = parts[0].strip()
    if declared and (re.search(r"[\s{}\[\]:$!#,|]", argument) or re.fullmatch("0[0-9]+", argument)):
        return "invalid ICU argument name"
    if len(parts) == 1:
        return None
    kind = parts[1].strip()
    if declared:
        kind = kind.lower()
    if kind == "":
        return "ICU placeholder has no type"
    if kind == "choice":
        if declared:
            for option in _split_top_level(",".join(parts[2:]), "|"):
                match = re.match(
                    r"\s*[+-]?(?:∞|(?:[0-9]+\.?[0-9]*|\.[0-9]+)(?:[eE][+-]?[0-9]+)?)\s*[#<≤]",
                    option,
                )
                if not match:
                    return "invalid choice branch"
                if error := _validate_mf1_sequence(option, match.end(), len(option), True):
                    return error
        return None
    if kind in ("plural", "selectordinal", "select"):
        if len(parts) < 3:
            return f"{kind} has no branches"
        return _validate_branches(",".join(parts[2:]), kind, declared)
    if kind not in FORMATTER_TYPES or (
        declared and kind not in {"number", "date", "time", "spellout", "ordinal", "duration"}
    ):
        return f"unknown ICU argument type '{kind}'"
    return None


def _validate_branches(text: str, kind: str, declared: bool = False) -> str | None:
    index = 0
    has_branch = False
    has_other = False
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        if text[index] == "{":
            return "ICU branch has no selector"
        selector_start = index
        while index < len(text) and not text[index].isspace() and text[index] != "{":
            index += 1
        selector = text[selector_start:index]
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text) or text[index] != "{":
            if selector.lower().startswith("offset:"):
                continue
            return "ICU branch has no body"
        close = _find_matching_brace(text, index, len(text))
        if close < 0:
            return "unclosed ICU branch"
        if not _valid_selector(selector, kind) and not (
            declared and re.fullmatch(r"[\w-]+|=[+-]?[0-9]+(?:\.[0-9]+)?", selector)
        ):
            return f"unknown {kind} selector '{selector}'"
        has_branch = True
        if selector == "other":
            has_other = True
        error = _validate_mf1_sequence(text, index + 1, close, declared)
        if error is not None:
            return error
        index = close + 1
    if not has_branch:
        return f"{kind} has no branches"
    if not has_other:
        return f"{kind} has no 'other' branch"
    return None


def _valid_selector(selector: str, kind: str) -> bool:
    if selector == "other":
        return True
    if kind in ("plural", "selectordinal"):
        if len(selector) > 1 and selector[0] == "=":
            return selector[1:].isdigit()
        return selector in PLURAL_SELECTORS
    return len(selector) > 0


def _validate_mf2(text: str) -> str | None:
    match = text.find(".match")
    if match < 0:
        return _validate_double_brace_patterns(text)
    index = match + len(".match")
    has_pattern = False
    has_fallback = False
    while index < len(text):
        open_index = text.find("{{", index)
        if open_index < 0:
            break
        has_pattern = True
        if "*" in text[index:open_index]:
            has_fallback = True
        close = _find_double_brace_close(text, open_index + 2)
        if close < 0:
            return "unclosed MF2 pattern"
        error = _validate_mf1_sequence(text, open_index + 2, close)
        if error is not None:
            return error
        index = close + 2
    if not has_pattern:
        return ".match has no pattern"
    if not has_fallback and "*" in text[index:]:
        has_fallback = True
    if not has_fallback:
        return ".match has no '*' fallback"
    return None


def _validate_double_brace_patterns(text: str) -> str | None:
    index = 0
    while index < len(text):
        open_index = text.find("{{", index)
        if open_index < 0:
            break
        close = _find_double_brace_close(text, open_index + 2)
        if close < 0:
            return "unclosed MF2 pattern"
        error = _validate_mf1_sequence(text, open_index + 2, close)
        if error is not None:
            return error
        index = close + 2
    return _validate_mf1_sequence(text, 0, len(text))


def _find_icu_error(text: str) -> str | None:
    if _looks_like_mf2(text):
        return _validate_mf2(text)
    return _validate_mf1_sequence(text, 0, len(text))


def _brace_balance(text: str, line: int) -> list[ValidationIssue]:
    if "{" not in text and "}" not in text:
        return []
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth < 0:
                return [
                    ValidationIssue(
                        line=line,
                        category="icu",
                        message="unmatched closing brace '}' inside string",
                        text=text,
                    )
                ]
        i += 1
    if depth != 0:
        return [
            ValidationIssue(
                line=line,
                category="icu",
                message=f"unbalanced ICU braces: {depth} unclosed '{{'",
                text=text,
            )
        ]
    error = _find_icu_error(text)
    if error is not None:
        return [
            ValidationIssue(
                line=line,
                category="icu",
                message=error,
                text=text,
            )
        ]
    return []


ZERO_WIDTH_CATEGORIES = frozenset({"Mn", "Mc", "Me", "Cf", "Zl", "Zp"})
WIDE_EAST_ASIAN_WIDTHS = frozenset({"W", "F"})
ZWJ = "\u200d"
VARIATION_SELECTOR_16 = "\ufe0f"


def _is_regional_indicator(codepoint: int) -> bool:
    return 0x1F1E6 <= codepoint <= 0x1F1FF


def _is_emoji_modifier(codepoint: int) -> bool:
    return 0x1F3FB <= codepoint <= 0x1F3FF


def _is_zero_width(codepoint: int) -> bool:
    return unicodedata.category(chr(codepoint)) in ZERO_WIDTH_CATEGORIES


def _is_emoji_presentation(codepoint: int, following: int) -> bool:
    """Whether the code point starts a glyph with emoji presentation."""
    if 0x1F000 <= codepoint <= 0x1FAFF:
        return True
    return following == 0xFE0F and unicodedata.category(chr(codepoint)) == "So"


def _display_cells(text: str) -> int:
    """Rendered display width of text in cells, per specification 15.

    East Asian Wide/Fullwidth and emoji count 2 cells, combining marks,
    variation selectors and other zero-width characters count 0, and an emoji
    ZWJ sequence counts as the single 2-cell glyph it renders as.
    """
    points = [ord(character) for character in text]
    total = 0
    index = 0
    while index < len(points):
        codepoint = points[index]
        following = points[index + 1] if index + 1 < len(points) else -1
        next2 = points[index + 2] if index + 2 < len(points) else -1

        if _is_regional_indicator(codepoint) and _is_regional_indicator(following):
            total += 2
            index += 2
            continue

        # A keycap sequence (digit/#/* + VS16 + U+20E3) renders as one emoji.
        if (
            (0x30 <= codepoint <= 0x39 or codepoint in (0x23, 0x2A))
            and following == 0xFE0F
            and next2 == 0x20E3
        ):
            total += 2
            index += 3
            continue

        if _is_emoji_modifier(codepoint) or _is_zero_width(codepoint):
            index += 1
            continue

        if _is_emoji_presentation(codepoint, following):
            total += 2
            index += 1
            while index < len(points):
                current = points[index]
                if current == 0xFE0F or _is_emoji_modifier(current):
                    index += 1
                    continue
                if current == 0x200D:
                    index += 2
                    continue
                break
            continue

        total += 2 if unicodedata.east_asian_width(chr(codepoint)) in WIDE_EAST_ASIAN_WIDTHS else 1
        index += 1
    return total


def _mf2_cells(text: str) -> int:
    match = text.find(".match")
    if match < 0:
        return _mf1_cells(text, 0, len(text), None)
    index = match + len(".match")
    maximum = 0
    while index < len(text):
        open_index = text.find("{{", index)
        if open_index < 0:
            break
        close = _find_double_brace_close(text, open_index + 2)
        if close < 0:
            break
        maximum = max(maximum, _mf1_cells(text, open_index + 2, close, None))
        index = close + 2
    return maximum if maximum > 0 else _mf1_cells(text, 0, len(text), None)


def _mf1_cells(text: str, start: int, end: int, plural_number: str | None) -> int:
    total = 0
    literal: list[str] = []
    index = start
    while index < end:
        character = text[index]
        if character == "\\":
            if index + 1 < end:
                literal.append(text[index + 1])
                index += 2
            else:
                literal.append(character)
                index += 1
            continue
        if character == "#" and plural_number is not None:
            literal.append(plural_number)
            index += 1
            continue
        if character != "{":
            literal.append(character)
            index += 1
            continue
        close = _find_matching_brace(text, index, end)
        if close < 0:
            literal.append(character)
            index += 1
            continue
        total += _display_cells("".join(literal))
        literal.clear()
        total += _mf1_expression(text[index + 1 : close], plural_number)
        index = close + 1
    total += _display_cells("".join(literal))
    return total


def _mf1_expression(content: str, plural_number: str | None) -> int:
    parts = _split_top_level(content, ",")
    if len(parts) < 2:
        return 1
    kind = parts[1].strip().lower()
    if kind not in ("plural", "selectordinal", "select", "choice"):
        return 1
    if len(parts) < 3:
        return 1
    widths = _branch_widths(",".join(parts[2:]), plural_number)
    return max(widths) if widths else 1


def _branch_widths(text: str, plural_number: str | None) -> list[int]:
    widths: list[int] = []
    index = 0
    while index < len(text):
        while index < len(text) and text[index].isspace():
            index += 1
        if index >= len(text):
            break
        if text[index] == "{":
            close = _find_matching_brace(text, index, len(text))
            if close < 0:
                break
            widths.append(_mf1_cells(text, index + 1, close, plural_number))
            index = close + 1
            continue
        selector_start = index
        while index < len(text) and not text[index].isspace() and text[index] != "{":
            index += 1
        selector = text[selector_start:index]
        while index < len(text) and text[index].isspace():
            index += 1
        if index < len(text) and text[index] == "{":
            close = _find_matching_brace(text, index, len(text))
            if close < 0:
                break
            widths.append(_mf1_cells(text, index + 1, close, plural_number))
            index = close + 1
        elif selector.lower().startswith("offset:"):
            continue
        else:
            break
    return widths


def _icu_max_cells(text: str) -> int:
    """The longest rendered variant of an ICU message, in display cells."""
    if "{" not in text:
        return _display_cells(text)
    if _looks_like_mf2(text):
        return _mf2_cells(text)
    return _mf1_cells(text, 0, len(text), None)


def effective_max_width(entry: Entry, group: Group) -> int | None:
    """Effective max-width: the entry value overrides the group value."""
    return entry.max_width if entry.max_width is not None else group.max_width


def effective_type(entry: Entry, group: Group) -> str | None:
    """Effective type: the entry value overrides the group value."""
    return entry.type if entry.type is not None else group.type


def effective_emotion(entry: Entry, group: Group) -> list[str]:
    """Effective emotion list.

    The entry value overrides the group value (lists never merge). When
    neither is present the default is derived from the effective type:
    speech types default to neutral, every other type to objective.
    """
    if entry.emotion:
        return list(entry.emotion)
    if group.emotion:
        return list(group.emotion)
    resolved = effective_type(entry, group)
    return ["neutral"] if resolved in SPEECH_TYPES else ["objective"]


def effective_context(entry: Entry, group: Group) -> str | None:
    """Effective context: the group value followed by the entry value.

    The two are joined with a single space when both exist, per
    specification 9. Returns None when neither carries context.
    """
    parts = [part for part in (group.context, entry.context) if part]
    return " ".join(parts) if parts else None


def _bad_tag(key: str, value: str, allowed: set[str] | frozenset[str]) -> str:
    return f"{key}: invalid tag '{value}'; allowed: {', '.join(sorted(allowed))}"


def _check_extensions(
    extensions: dict[str, str],
    line: int,
    scope: str,
) -> list[ValidationIssue]:
    """Warn about x- extension fields, as strict validators are required to."""
    return [
        ValidationIssue(
            line=line,
            category="extension",
            message=f"unknown {scope} extension field '{key}' is ignored",
            text=f"{key}: {extensions[key]}",
        )
        for key in sorted(extensions)
    ]


def _check_layout(document: CliffDocument) -> list[ValidationIssue]:
    """Check the file layout against the header, per specification 11.3.

    In CLIFF 1.1 the layout is a **recommendation**, so every finding here is a
    warning by default: a file keeps its identity in the header whether or not
    its name agrees. Callers that want the convention enforced pass
    ``check_layout=True`` to :func:`validate`, which promotes these findings to
    errors (the specification permits an explicit opt-in strict mode and
    requires the mode to be visible rather than accidental).

    Folder layout is ``<target-language>/<clan>.cliff`` and flat layout is
    ``<clan>.<target-language>.cliff``. A file matching neither shape is still
    valid and simply skips this check.
    """
    path = document.path
    header = document.header
    if path is None or not header.clan or not header.target_language:
        return []

    issues: list[ValidationIssue] = []
    stem = path.name[: -len(".cliff")] if path.name.endswith(".cliff") else path.stem
    parent = path.parent.name
    target = header.target_language.lower()

    if LANGUAGE_DIR_RE.match(parent):
        if parent.lower() != target:
            issues.append(
                ValidationIssue(
                    line=0,
                    category="layout",
                    message=(
                        f"folder layout mismatch: directory '{parent}' does not match "
                        f"target-language '{header.target_language}'"
                    ),
                    text=str(path),
                )
            )
        if stem != header.clan:
            issues.append(
                ValidationIssue(
                    line=0,
                    category="layout",
                    message=(
                        f"folder layout mismatch: file name '{stem}' does not match "
                        f"clan '{header.clan}'"
                    ),
                    text=str(path),
                )
            )
    clan, dot, language = stem.partition(".")
    if dot and LANGUAGE_DIR_RE.match(language):
        if clan != header.clan or language.lower() != target:
            issues.append(
                ValidationIssue(
                    line=0,
                    category="layout",
                    message=(
                        f"flat layout mismatch: '{stem}.cliff' does not match header "
                        f"clan '{header.clan}' and target-language "
                        f"'{header.target_language}'"
                    ),
                    text=str(path),
                )
            )
    return issues


def _check_style(document: CliffDocument) -> list[ValidationIssue]:
    """Report deviations from ``style/README.md`` as warnings.

    Style is informative (specification 10.1), so nothing here is an error. The
    check exists so a project can opt into enforcing its own convention without
    asking the format's grammar to enforce it for everyone.
    """
    issues: list[ValidationIssue] = []

    def note_identifier(line: int, kind: str, value: str, text: str = "") -> None:
        if not value or is_style_identifier(value) or not has_style_obligation(value):
            return
        issues.append(
            ValidationIssue(
                line=line,
                category="style",
                message=(
                    f"{kind} '{value}' is valid CLIFF but does not follow "
                    "style/README.md (recommended: kebab-case or PascalCase, not mixed)"
                ),
                text=text or value,
            )
        )

    note_identifier(0, "namespace", document.header.namespace)
    note_identifier(0, "clan", document.header.clan)
    for group in document.groups:
        for segment in group.path.split("."):
            note_identifier(group.line, "group segment", segment, f"[{group.path}]")
        for entry in group.entries:
            note_identifier(entry.line, "entry id", entry.id, f"<{entry.id}>")
    return issues


def _uses_equals_separator(line: str) -> bool:
    quote: str | None = None
    escaped = False
    for character in line:
        if quote is not None:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == quote:
                quote = None
            continue
        if character in ("'", '"'):
            quote = character
        elif character in (":", "="):
            return character == "="
    return False


def _check_terminator_style(document: CliffDocument, text: str) -> list[ValidationIssue]:
    """Report trailing ``,`` / ``;`` terminators as a style deviation.

    The terminator is legal CLIFF 1.1 syntax (specification 5.6) and means
    nothing, so a document that uses it is valid; the style guide recommends
    not writing it, and this check says so.
    """
    issues: list[ValidationIssue] = []
    for index, raw in enumerate(text.split("\n"), start=1):
        _, terminators, _ = strip_line_terminator(raw)
        if terminators:
            issues.append(
                ValidationIssue(
                    line=index,
                    category="style",
                    message=(
                        f"line ends with a '{terminators[-1]}' terminator; CLIFF 1.1 accepts "
                        "it but style/README.md recommends not writing it"
                    ),
                    text=raw.strip(),
                )
            )
        stripped = raw.strip()
        if stripped and stripped[0] not in "[<\"'#" and _uses_equals_separator(raw):
            issues.append(
                ValidationIssue(
                    line=index,
                    category="style",
                    message="line uses '=' as its field separator; style/README.md recommends ':'",
                    text=stripped,
                )
            )
    return issues


def _corrections_as_issues(corrections: list[Correction]) -> list[ValidationIssue]:
    return [
        ValidationIssue(
            line=correction.line,
            category="correction",
            message=correction.detail(),
            text=correction.before or correction.after,
        )
        for correction in corrections
    ]


def validate_document(
    document: CliffDocument,
    *,
    check_width: bool = False,
    check_layout: bool = False,
    style: bool = False,
) -> list[ValidationIssue]:
    """Validate a parsed CliffDocument and return every issue it has.

    ``check_layout`` promotes the layout recommendations of specification 11.3
    from warnings to errors. ``style`` adds ``style``-category warnings for
    identifier and terminator habits; it never turns one into an error.
    """
    from .revision import conflicts, language_tag, resolve

    modern = document.spec_version == "1.2"
    groups = {g.path: g for g in document.groups}
    issues: list[ValidationIssue] = []
    header = document.header
    if modern:
        issues.extend(conflicts(document))
        for name in (header.namespace, header.clan):
            if name and not re.fullmatch("[A-Za-z0-9_-]+", name):
                issues.append(ValidationIssue(0, "id", "invalid header identifier"))
        for group in document.groups:
            if any(not re.fullmatch("[A-Za-z0-9_-]+", part) for part in group.path.split(".")):
                issues.append(ValidationIssue(group.line, "id", "invalid group path"))
            for entry in group.entries:
                if not re.fullmatch("[A-Za-z0-9_-]+", entry.id):
                    issues.append(ValidationIssue(entry.line, "id", "invalid entry identifier"))
        for tag in (header.source_language, header.target_language):
            if tag and not language_tag(tag):
                issues.append(ValidationIssue(0, "semantic", f"invalid language tag {tag}"))
        scopes: list[Header | Group | Entry] = [
            header,
            *document.groups,
            *(e for _, e in document.entries()),
        ]
        for scope in scopes:
            line = getattr(scope, "line", 0)
            for key, operation in scope.operations.items():
                if operation == "assign":
                    continue
                if (
                    operation not in ("clear", "replace")
                    or key not in ("format", "type", "emotion", "context", "max-width")
                    or (scope is header and key != "format")
                ):
                    issues.append(ValidationIssue(line, "semantic", f"invalid operation for {key}"))
                    continue
                value = getattr(scope, key.replace("-", "_"))
                if (operation == "clear") != (value is None or value == []):
                    issues.append(ValidationIssue(line, "semantic", f"conflicting value for {key}"))
            if scope.format not in (None, "plain", "mf1", "mf2"):
                issues.append(ValidationIssue(line, "format.declaration", "invalid format"))
            if isinstance(scope, (Entry, Group)):
                if scope.operations.get("emotion") in ("assign", "replace") and not scope.emotion:
                    issues.append(ValidationIssue(line, "semantic", "empty emotion list"))
                if scope.max_width is not None and not 1 <= scope.max_width <= 2147483647:
                    issues.append(ValidationIssue(line, "semantic", "max-width out of range"))

    for key in ("namespace", "clan", "source_language", "target_language"):
        value = getattr(header, key)
        if not value:
            issues.append(
                ValidationIssue(
                    line=0,
                    category="semantic",
                    message=f"missing required header field '{key.replace('_', '-')}'",
                )
            )

    if header.variant not in ("standard", "glossary"):
        issues.append(
            ValidationIssue(
                line=0,
                category="vocabulary",
                message=_bad_tag("variant", header.variant, {"standard", "glossary"}),
            )
        )

    # Specification 13.1: a standard file must carry at least one entry.
    if (modern or header.variant == "standard") and not document.entries():
        issues.append(
            ValidationIssue(
                line=0,
                category="semantic",
                message="standard variant file has no entries",
            )
        )

    for issue in _check_layout(document):
        issues.append(
            ValidationIssue(
                line=issue.line,
                category="semantic" if check_layout else "warning",
                message=issue.message
                + ("" if check_layout else " (layout is a recommendation in CLIFF 1.1)"),
                text=issue.text,
            )
        )
    issues.extend(_check_extensions(header.extensions, 0, "header"))
    issues.extend(_corrections_as_issues(document.corrections))

    seen_paths: set[str] = set()
    first_entry: dict[str, tuple[int, str, str]] = {}
    seen_canonical: set[str] = set()

    for group in document.groups:
        if not modern and group.path in seen_paths:
            issues.append(
                ValidationIssue(
                    line=group.line,
                    category="id",
                    message=f"duplicate section path '[{group.path}]'",
                    text=f"[{group.path}]",
                )
            )
        seen_paths.add(group.path)

        if group.type is not None and group.type not in TYPE_TAGS:
            issues.append(
                ValidationIssue(
                    line=group.line,
                    category="vocabulary",
                    message=_bad_tag("type", group.type, TYPE_TAGS),
                    text=group.type,
                )
            )
        for emotion in group.emotion:
            if emotion not in EMOTION_TAGS:
                issues.append(
                    ValidationIssue(
                        line=group.line,
                        category="vocabulary",
                        message=_bad_tag("emotion", emotion, EMOTION_TAGS),
                        text=emotion,
                    )
                )
        if not modern and group.context is not None:
            issues.extend(_brace_balance(group.context, group.line))
        issues.extend(_check_extensions(group.extensions, group.line, "group"))

        for entry in group.entries:
            # Specification 10.2: report both conflicting entries and both
            # canonical IDs, and never let one silently win.
            canonical = document.canonical_id(group, entry)
            if not modern and entry.id in first_entry:
                first_line, first_canonical, first_source = first_entry[entry.id]
                issues.append(
                    ValidationIssue(
                        line=entry.line,
                        category="id",
                        message=(
                            f"duplicate entry id '{entry.id}': also declared on line "
                            f"{first_line} (source '{first_source}'); conflicting "
                            f"canonical IDs '{first_canonical}' and '{canonical}'; "
                            f"this line (source '{entry.source or ''}')"
                        ),
                        text=f"<{entry.id}>",
                    )
                )
            else:
                first_entry[entry.id] = (entry.line, canonical, entry.source or "")
            if not modern and canonical in seen_canonical:
                issues.append(
                    ValidationIssue(
                        line=entry.line,
                        category="id",
                        message=f"duplicate canonical id '{canonical}'",
                        text=f"<{entry.id}>",
                    )
                )
            seen_canonical.add(canonical)

            if entry.source is None:
                issues.append(
                    ValidationIssue(
                        line=entry.line,
                        category="semantic",
                        message=f"entry '{entry.id}' is missing required field 'source'",
                    )
                )
            if entry.status is None:
                issues.append(
                    ValidationIssue(
                        line=entry.line,
                        category="semantic",
                        message=f"entry '{entry.id}' is missing required field 'status'",
                    )
                )
            fields = resolve(document, group, entry, groups)
            resolved_type = fields["type"]
            if resolved_type is None:
                issues.append(
                    ValidationIssue(
                        line=entry.line,
                        category="semantic",
                        message=(
                            f"entry '{entry.id}' is missing required field 'type' "
                            "and the group has no type"
                        ),
                    )
                )
            elif resolved_type not in TYPE_TAGS:
                issues.append(
                    ValidationIssue(
                        line=entry.line,
                        category="vocabulary",
                        message=_bad_tag("type", resolved_type, TYPE_TAGS),
                        text=resolved_type,
                    )
                )

            for emotion in entry.emotion:
                if emotion not in EMOTION_TAGS:
                    issues.append(
                        ValidationIssue(
                            line=entry.line,
                            category="vocabulary",
                            message=_bad_tag("emotion", emotion, EMOTION_TAGS),
                            text=emotion,
                        )
                    )

            if entry.status is not None:
                if entry.status not in STATUS_TAGS:
                    issues.append(
                        ValidationIssue(
                            line=entry.line,
                            category="vocabulary",
                            message=_bad_tag("status", entry.status, STATUS_TAGS),
                            text=entry.status,
                        )
                    )
                if entry.status in ("translated", "reviewed", "final") and entry.target is None:
                    issues.append(
                        ValidationIssue(
                            line=entry.line,
                            category="semantic",
                            message=f"status '{entry.status}' requires a target field",
                        )
                    )
                if entry.status == "initial" and entry.target is not None:
                    issues.append(
                        ValidationIssue(
                            line=entry.line,
                            category="warning",
                            message="target is present but status is 'initial'",
                        )
                    )

            for key in ("source", "target", "context", "reviewer"):
                value = getattr(entry, key)
                if value is not None:
                    line = entry.field_lines.get(key, entry.line)
                    if not modern:
                        issues.extend(_brace_balance(value, line))
                    elif key in ("source", "target"):
                        error = message_error(fields["format"], value)
                        if error:
                            issues.append(
                                ValidationIssue(
                                    line, error, f"invalid {key} {fields['format']} message", value
                                )
                            )
            issues.extend(_check_extensions(entry.extensions, entry.line, "entry"))

            if check_width:
                max_width = fields["max-width"]
                if max_width is not None and entry.target is not None:
                    if modern and (fields["format"] != "plain" or "\t" in entry.target):
                        issues.append(
                            ValidationIssue(
                                entry.line,
                                "warning",
                                "width incomplete without renderer or tab policy",
                            )
                        )
                        continue
                    cells = (
                        max(_display_cells(row) for row in re.split(r"\r\n?|\n", entry.target))
                        if modern
                        else _icu_max_cells(entry.target)
                    )
                    if cells > max_width:
                        issues.append(
                            ValidationIssue(
                                line=entry.line,
                                category="warning",
                                message=(
                                    f"target display width {cells} cells exceeds "
                                    f"max-width {max_width}: '{entry.target}'"
                                ),
                                text=entry.target,
                            )
                        )

            if header.variant == "glossary":
                if resolved_type is not None and resolved_type not in GLOSSARY_TYPES:
                    issues.append(
                        ValidationIssue(
                            line=entry.line,
                            category="warning",
                            message=(
                                f"glossary type '{resolved_type}' is not term-level; "
                                f"term-level types are: {', '.join(sorted(GLOSSARY_TYPES))}"
                            ),
                            text=resolved_type,
                        )
                    )
                if entry.target is None:
                    issues.append(
                        ValidationIssue(
                            line=entry.line,
                            category="warning",
                            message="glossary entry is missing target",
                        )
                    )

    if style:
        issues.extend(_check_style(document))

    return issues


def validate(
    text: str,
    *,
    path: str | Path | None = None,
    check_width: bool = False,
    check_layout: bool = False,
    style: bool = False,
    tolerant: bool = False,
) -> list[ValidationIssue]:
    """Parse and validate CLIFF text, returning a list of issues.

    This function never raises for invalid CLIFF; malformed syntax is returned
    as a ``syntax`` issue instead.

    ``tolerant=True`` parses with the documented relaxations of specification
    Appendix C and reports every repair as a ``correction`` issue. ``check_layout``
    promotes layout recommendations to errors, and ``style`` adds style
    warnings. Neither turns a style deviation into an error.
    """
    try:
        document = parse(text, path=path, tolerant=tolerant, check_semantics=False)
    except CliffParseError as exc:
        return [
            ValidationIssue(
                line=exc.line,
                category=exc.category,
                message=exc.message,
                text=exc.text,
            )
        ]
    issues = validate_document(
        document,
        check_width=check_width,
        check_layout=check_layout,
        style=style,
    )
    if style:
        issues.extend(_check_terminator_style(document, text))
    return issues


def check_rendered_width(
    limit: int | None,
    outputs: list[str | None] | None,
    *,
    covered: bool = False,
    tab_size: int | None = None,
) -> tuple[str, int | None]:
    """Check rendered samples. None means no target, a missing sample means unknown output."""
    if limit is None or outputs is None:
        return "not-applicable", None
    if tab_size is not None and tab_size <= 0:
        raise ValueError("tab_size must be positive")
    widest = None
    complete = covered
    for output in outputs:
        if output is None or ("\t" in output and tab_size is None):
            complete = False
            continue
        for line in re.split(r"\r\n?|\n", output):
            cells = 0
            for index, part in enumerate(line.split("\t")):
                if index and tab_size:
                    cells += tab_size - cells % tab_size
                cells += _display_cells(part)
            widest = max(widest or 0, cells)
    if widest is not None and widest > limit:
        return "fail", widest
    return ("pass" if complete and widest is not None else "incomplete"), widest


# Tokenize each MF2 expression separately. Attribute names may repeat, option names may not.
_MF_NAME = r"(?:[^\W\d]|[^\x00-\x7f])[\w.\-\u0080-\U0010ffff]*"
_MF_ID = rf"{_MF_NAME}(?::{_MF_NAME})?"
_MF_LITERAL = rf"(?:{_MF_NAME}|-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[Ee][+-]?[0-9]+)?|\|[^|]*\|)"
_MF_VALUE = rf"(?:\${_MF_NAME}|{_MF_LITERAL})"
_MF_HEAD = re.compile(rf"(?:([#/:])({_MF_ID})|({_MF_VALUE})(?:\s+:({_MF_ID}))?)")
_MF_PROPERTY = re.compile(rf"\s+(@?)({_MF_ID})(?:\s*=\s*({_MF_VALUE}))?")


def _expression_error(expr: str) -> str | None:
    expr = expr.strip()
    head = _MF_HEAD.match(expr)
    if not head:
        return "message.syntax"
    pos = head.end()
    attributes = False
    options = set()
    while pos < len(expr):
        if head[1] == "#" and expr[pos:].strip() == "/":
            return None
        prop = _MF_PROPERTY.match(expr, pos)
        if not prop:
            return "message.syntax"
        if prop[1]:
            attributes = True
            if prop[3] and prop[3].startswith("$"):
                return "message.syntax"
        elif attributes or not prop[3] or not (head[1] or head[4]):
            return "message.syntax"
        elif prop[2] in options:
            return "message.model"
        else:
            options.add(prop[2])
        pos = prop.end()
    return None


def message_error(fmt: str, value: str) -> str | None:
    """Check the declared pattern without evaluating functions or number styles."""
    if fmt == "plain":
        return None
    if fmt == "mf1":
        # DOUBLE_OPTIONAL quotes begin before syntax characters only.
        pattern = re.sub(r"''|'(?=[{}#|])(?:''|[^'])*(?:'|$)", "q", value)
        try:
            error = _validate_mf1_sequence(pattern.replace("\\", "_"), 0, len(pattern), True)
        except RecursionError:
            return "incomplete"
        if error:
            return "message.model" if "argument type" in error else "message.syntax"
        return None
    pattern = re.sub(r"\\[\\{}|]", "_", value)
    if "\\" in pattern:
        return "message.syntax"
    depth = 0
    for ch in pattern:
        depth += (ch == "{") - (ch == "}")
        if depth < 0:
            return "message.syntax"
    if depth or re.search(r"\{\s*\}", pattern):
        return "message.syntax"
    if pattern.lstrip().startswith(".") and (
        "{{" not in pattern or not re.match(r"\s*\.(?:input|local|match)\s", pattern)
    ):
        return "message.syntax"
    norm = unicodedata.normalize("NFC", pattern)
    names = re.findall(r"\.(?:input\s*\{|local)\s*\$([\w-]+)", norm)
    if len(names) != len(set(names)):
        return "message.model"
    # Strip the outside pattern delimiters only for complex messages.
    expressions = norm
    if norm.lstrip().startswith((".", "{{")):
        if not norm.rstrip().endswith("}}"):
            return "message.syntax"
        expressions = norm.replace("{{", " ").replace("}}", " ")
    for expr in re.findall(r"\{([^{}]*)\}", expressions):
        if error := _expression_error(expr):
            return error
    if ".match" in norm and norm.lstrip().startswith("."):
        tail = norm.split(".match", 1)[1]
        selectors = re.match(r"(?:\s+\$[\w-]+)+", tail)
        if not selectors:
            return "message.syntax"
        args = selectors[0].split()
        if any(a[1:] not in names for a in args):
            return "message.model"
        keys = [
            tuple(k.split()) for k in re.findall(r"(?:^|\}\})([^{}]*)\{\{", tail[selectors.end() :])
        ]
        if (
            ("*",) * len(args) not in keys
            or len(keys) != len(set(keys))
            or any(len(k) != len(args) for k in keys)
        ):
            return "message.model"
    return None
