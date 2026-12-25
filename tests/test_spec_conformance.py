"""Regression tests for the normative rules of CLIFF 1.0."""

from __future__ import annotations

from pathlib import Path

import pytest

from cliff_format import (
    Entry,
    Group,
    effective_context,
    effective_emotion,
    effective_max_width,
    effective_type,
    parse,
    parse_tolerant,
    serialize,
    validate,
)
from cliff_format.errors import CliffParseError
from cliff_format.validator import _display_cells

HEADER = (
    "CLIFF 1.0\n"
    "namespace: demo\n"
    "clan: settings\n"
    "source-language: en-US\n"
    "target-language: zh-CN\n"
)


def document(*body: str) -> str:
    return HEADER + "\n[video]\ntype: label\n\n<resolution>\n" + "".join(body)


def test_icu_plural_without_other_is_an_icu_error() -> None:
    text = document('source: "S"\ntarget: "{count, plural, one {x}}"\nstatus: final\n')
    issues = validate(text)
    assert any(issue.category == "icu" for issue in issues)


@pytest.mark.parametrize("field", ["source", "target"])
def test_stray_brace_is_reported_on_the_text_field(field: str) -> None:
    text = document('source: "source"\ncontext: "help"\ntarget: "target"\nstatus: final\n')
    text = text.replace(f'"{field}"', r'"literal \\blur3} text"')
    expected = next(
        i for i, line in enumerate(text.splitlines(), 1) if line.startswith(field + ":")
    )
    for tolerant in (False, True):
        issues = validate(text, tolerant=tolerant)
        assert [(i.line, i.category) for i in issues] == [(expected, "icu")]


def test_balanced_continuation_is_validated_as_a_whole() -> None:
    text = document('source: "before {name"\n    "} after"\nstatus: initial\n')
    assert not validate(text)


def test_width_evaluates_the_longest_plural_variant() -> None:
    text = document(
        'source: "S"\ntarget: "{count, plural, one {one} other {many many items}}"\nstatus: final\n'
    ).replace("type: label", "type: label\nmax-width: 10")
    issues = validate(text, check_width=True)
    assert any("15 cells" in issue.message for issue in issues)


def test_display_width_handles_flags_skin_tones_and_keycaps() -> None:
    assert _display_cells("🇨🇳") == 2
    assert _display_cells("👍🏽") == 2
    assert _display_cells("1️⃣") == 2


def test_tolerant_normalizes_an_empty_section_path() -> None:
    text = HEADER + '\n[]\ntype: label\n\n<A>\nsource: "S"\nstatus: initial\n'
    parsed, corrections = parse_tolerant(text)
    assert parsed.groups[0].path == "group"
    assert any(correction.category == "name-normalized" for correction in corrections)


def test_equals_separator_is_a_style_warning() -> None:
    text = document('source = "S"\nstatus: initial\ntarget: "T"\n')
    issues = validate(text, style=True)
    assert any(issue.category == "style" and "field separator" in issue.message for issue in issues)


def test_both_layout_candidates_are_reported() -> None:
    text = document('source: "R"\nstatus: initial\ntarget: "T"\n').replace(
        "target-language: zh-CN", "target-language: ja-JP"
    )
    issues = validate(text, path=Path("ja-JP/settings.zh-CN.cliff"))
    messages = [issue.message for issue in issues if issue.category == "warning"]
    assert any("folder layout mismatch" in message for message in messages)
    assert any("flat layout mismatch" in message for message in messages)


def test_unpaired_surrogate_is_rejected() -> None:
    with pytest.raises(CliffParseError, match="surrogate"):
        parse(HEADER + '\n[video]\ntype: label\n\n<a>\nsource: "A\ud800B"\nstatus: initial\n')


def test_resource_limits_cover_entries_lists_groups_and_bytes() -> None:
    two_entries = HEADER + (
        '\n[video]\ntype: label\n\n<a>\nsource: "A"\nstatus: initial\n'
        '\n<b>\nsource: "B"\nstatus: initial\n'
    )
    with pytest.raises(CliffParseError, match="entries"):
        parse(two_entries, max_entries=1)

    two_references = document('source: "A"\nstatus: initial\nreference: ["a", "b"]\n')
    with pytest.raises(CliffParseError, match="items"):
        parse(two_references, max_list_items=1)

    nested_group = HEADER + '\n[a.b]\ntype: label\n\n<a>\nsource: "A"\nstatus: initial\n'
    with pytest.raises(CliffParseError, match="segments"):
        parse(nested_group, max_group_segments=1)

    with pytest.raises(CliffParseError, match="bytes"):
        parse(HEADER, max_bytes=8)

    long_string = document('source: "abcdefgh"\nstatus: initial\n')
    with pytest.raises(CliffParseError, match="characters"):
        parse(long_string, max_string_length=4)

    continued = document('source: "abcd"\n  "efgh"\nstatus: initial\n')
    with pytest.raises(CliffParseError, match="characters"):
        parse(continued, max_string_length=6)


def test_tolerant_collision_can_be_rejected() -> None:
    text = HEADER + (
        '\n[video]\ntype: label\n\n<a>\nsource: "A"\nstatus: initial\n'
        '\n<a>\nsource: "B"\nstatus: initial\n'
    )
    with pytest.raises(CliffParseError, match="duplicate"):
        parse(text, tolerant=True, on_id_collision="error")


def test_strict_rejects_whitespace_inside_section_brackets() -> None:
    text = HEADER + '\n[ video ]\ntype: label\n\n<a>\nsource: "A"\nstatus: initial\n'
    with pytest.raises(CliffParseError):
        parse(text)
    parsed, corrections = parse_tolerant(text)
    assert parsed.groups[0].path == "video"
    assert any(correction.category == "name-normalized" for correction in corrections)


def errors_of(text: str, **kwargs: object) -> list[str]:
    issues = validate(text, **kwargs)  # type: ignore[arg-type]
    return [i.message for i in issues if i.category not in ("warning", "extension")]


# Specification 6.1 - list-typed fields are always lists


@pytest.mark.parametrize(
    "field",
    ["emotion: neutral\n", 'reference: "src/ui.cpp:12"\n'],
)
def test_list_fields_reject_bare_scalars(field: str) -> None:
    text = document('source: "Resolution"\nstatus: initial\n', field)
    with pytest.raises(CliffParseError, match="list-typed field"):
        parse(text)


def test_list_fields_accept_single_item_lists() -> None:
    text = document(
        'source: "Resolution"\nstatus: initial\n',
        "emotion: [neutral]\n",
        'reference: ["src/ui.cpp:12"]\n',
    )
    entry = parse(text).groups[0].entries[0]
    assert entry.emotion == ["neutral"]
    assert entry.reference == ["src/ui.cpp:12"]


def test_list_items_may_contain_apostrophes() -> None:
    """A single quote inside a double-quoted item must not split the list."""
    text = document(
        'source: "Resolution"\nstatus: initial\n',
        'reference: ["it\'s/here.cpp:1", "b.cpp:2"]\n',
    )
    assert parse(text).groups[0].entries[0].reference == ["it's/here.cpp:1", "b.cpp:2"]


def test_lists_never_nest() -> None:
    text = document('source: "R"\nstatus: initial\nreference: [["a"]]\n')
    with pytest.raises(CliffParseError, match="nested lists"):
        parse(text)


# Specification 6.1 - tags are unquoted names


def test_quoted_tag_is_rejected() -> None:
    with pytest.raises(CliffParseError, match="unquoted"):
        parse(document('source: "R"\nstatus: "initial"\n'))


# Specification 6.1 - continuation lines


def test_adjacent_string_continuation_concatenates_verbatim() -> None:
    text = (
        HEADER
        + 'info: "one "\n      "two"\n'
        + '\n[video]\ntype: label\n\n<a>\nsource: "S"\nstatus: initial\n'
    )
    assert parse(text).header.info == "one two"


def test_bare_list_continuation_extends_the_list() -> None:
    text = (
        HEADER
        + 'dependency: ["a.cliff"]\n            ["b.md", "c.md"]\n'
        + '\n[video]\ntype: label\n\n<a>\nsource: "S"\nstatus: initial\n'
    )
    assert parse(text).header.dependency == ["a.cliff", "b.md", "c.md"]


def test_blank_line_ends_a_continuation() -> None:
    text = HEADER + '\n[video]\ntype: label\n\n<a>\nsource: "S"\n\n"orphan"\n'
    with pytest.raises(CliffParseError, match="key"):
        parse(text)


# Specification 5 - tolerant lexical rules


def test_tolerant_input_is_accepted() -> None:
    """BOM, CRLF, equals separators, single quotes and stray whitespace."""
    text = (
        "\ufeffCLIFF 1.0\r\n"
        "namespace = demo\r\n"
        "  clan:settings\r\n"
        "source-language: en-US\r\n"
        "target-language: zh-CN\r\n"
        "\r\n"
        "# a developer note\r\n"
        "[video]\r\n"
        "type: label\r\n"
        "\r\n"
        "<resolution>\r\n"
        "source: 'Resolution'\r\n"
        'target: "分辨率"\r\n'
        "status: final\r\n"
    )
    entry = parse(text).groups[0].entries[0]
    assert entry.source == "Resolution"
    assert entry.status == "final"


def test_bare_carriage_return_is_rejected() -> None:
    with pytest.raises(CliffParseError, match="bare CR"):
        parse("CLIFF 1.0\rnamespace: demo\n")


# Specification 9 - group inheritance


def test_effective_values_follow_the_inheritance_rules() -> None:
    group = Group(path="video", context="Video screen.", type="label", max_width=12)
    entry = Entry(id="a", context="Toggle label.", max_width=8)
    assert effective_context(entry, group) == "Video screen. Toggle label."
    assert effective_type(entry, group) == "label"
    assert effective_max_width(entry, group) == 8
    assert effective_emotion(entry, group) == ["objective"]


def test_emotion_defaults_depend_on_the_effective_type() -> None:
    speech = Group(path="d", type="dialogue")
    assert effective_emotion(Entry(id="a"), speech) == ["neutral"]
    assert effective_emotion(Entry(id="a", type="label"), speech) == ["objective"]
    assert effective_emotion(Entry(id="a", emotion=["playful"]), speech) == ["playful"]


# Specification 10.2 - duplicate identifiers


def test_duplicate_entry_id_reports_both_occurrences() -> None:
    text = document(
        'source: "R"\nstatus: initial\n',
        '\n<resolution>\nsource: "R2"\nstatus: initial\n',
    )
    messages = errors_of(text)
    assert any("duplicate entry id" in m and "also declared on line" in m for m in messages)
    assert any("demo.settings.video.resolution" in m for m in messages)


# Specification 11 - the layout is a recommendation, reported as a warning


def test_flat_layout_mismatch_is_a_warning_by_default() -> None:
    """CLIFF 1.1 §11.3: the header identifies the file, not its name."""
    text = document('source: "R"\nstatus: initial\n')
    assert errors_of(text, path=Path("settings.zh-CN.cliff")) == []
    issues = validate(text, path=Path("other.zh-CN.cliff"))
    warnings = [
        i for i in issues if i.category == "warning" and "flat layout mismatch" in i.message
    ]
    assert len(warnings) == 1
    assert not [i for i in issues if i.category not in ("warning", "extension", "style")]


def test_flat_layout_mismatch_is_an_error_when_layout_is_enforced() -> None:
    text = document('source: "R"\nstatus: initial\n')
    assert errors_of(text, path=Path("settings.zh-CN.cliff"), check_layout=True) == []
    assert any(
        "flat layout mismatch" in m
        for m in errors_of(text, path=Path("other.zh-CN.cliff"), check_layout=True)
    )


def test_folder_layout_mismatch_is_a_warning_by_default() -> None:
    text = document('source: "R"\nstatus: initial\n')
    assert errors_of(text, path=Path("zh-CN/settings.cliff")) == []
    issues = validate(text, path=Path("ja-JP/settings.cliff"))
    assert [i.message for i in issues if i.category == "warning" and "folder layout" in i.message]
    assert not [i for i in issues if i.category not in ("warning", "extension", "style")]


def test_folder_layout_mismatch_is_an_error_when_layout_is_enforced() -> None:
    text = document('source: "R"\nstatus: initial\n')
    assert any(
        "folder layout mismatch" in m
        for m in errors_of(text, path=Path("ja-JP/settings.cliff"), check_layout=True)
    )


def test_two_letter_language_directories_are_recognized() -> None:
    """A bare primary subtag ("en") is a language folder, not a word."""
    text = document('source: "R"\nstatus: initial\n')
    # zh-CN is the declared target language, so this folder is consistent.
    assert errors_of(text, path=Path("zh-CN/settings.cliff"), check_layout=True) == []
    # A two-letter folder is recognized as a language folder, so a mismatch in
    # it is reported; a word-like folder would simply skip the check.
    mismatch = errors_of(text, path=Path("en/settings.cliff"), check_layout=True)
    assert any("directory 'en' does not match target-language" in m for m in mismatch)
    assert errors_of(text, path=Path("fixtures/settings.cliff"), check_layout=True) == []


def test_word_like_directories_are_not_language_tags() -> None:
    """A generated file in a plain directory simply skips the layout check."""
    text = document('source: "R"\nstatus: initial\n')
    assert errors_of(text, path=Path("fixtures/corpus.cliff")) == []


# Specification 15 - display width


@pytest.mark.parametrize(
    ("text", "cells"),
    [
        ("OK", 2),
        ("分辨率", 6),
        ("OK 分辨率", 9),
        ("cafe\u0301", 4),
        ("A\ufe0f", 1),
        ("\u2764\ufe0f", 2),
        ("\U0001f642", 2),
        ("\U0001f469\u200d\U0001f4bb", 2),
        ("\u0915\u093f", 1),
        ("\u200b", 0),
    ],
)
def test_display_cells(text: str, cells: int) -> None:
    assert _display_cells(text) == cells


def test_max_width_is_checked_against_the_rendered_target() -> None:
    text = document('source: "Resolution"\ntarget: "分辨率显示设置"\nstatus: final\nmax-width: 6\n')
    warnings = [i.message for i in validate(text, check_width=True) if i.category == "warning"]
    assert any("exceeds max-width" in m for m in warnings)
    assert not [i for i in validate(text) if i.category == "warning"]


# Specification 13 / 20 - variants and extensions


def test_standard_variant_without_entries_is_an_error() -> None:
    text = HEADER + "\n[video]\ntype: label\n"
    errors = [i.message for i in validate(text) if i.category == "semantic"]
    assert "standard variant file has no entries" in errors


def test_extension_fields_warn_and_round_trip_verbatim() -> None:
    text = (
        HEADER
        + 'x-note: "hello"\n'
        + '\n[video]\ntype: label\n\n<a>\nsource: "S"\nstatus: initial\nx-flag: 5\n'
    )
    issues = validate(text)
    assert [i.category for i in issues if i.category == "extension"] == ["extension"] * 2
    assert errors_of(text) == []
    assert serialize(parse(text)) == text


def test_unknown_non_extension_key_is_an_error() -> None:
    with pytest.raises(CliffParseError, match="unknown header key"):
        parse(HEADER + 'nickname: "x"\n')

# Specification 14 - ICU payloads


def test_icu_payloads_survive_a_round_trip() -> None:
    icu = "{count, plural, =0 {No messages} other {# messages}}"
    text = document(f'source: "{icu}"\nstatus: initial\n')
    parsed = parse(text)
    assert parsed.groups[0].entries[0].source == icu
    assert icu in serialize(parsed)


def test_unbalanced_icu_braces_are_reported() -> None:
    text = document('source: "{count, plural, other {# messages}"\nstatus: initial\n')
    assert any("brace" in m for m in errors_of(text))


# Diagnostics always locate the problem


@pytest.mark.parametrize(
    "body",
    [
        'source: "unterminated\nstatus: initial\n',
        'source: "bad\\q"\nstatus: initial\n',
        "source: [1]\nstatus: initial\n",
    ],
)
def test_value_errors_carry_a_line_number_and_the_offending_text(body: str) -> None:
    text = document(body)
    with pytest.raises(CliffParseError) as excinfo:
        parse(text)
    assert excinfo.value.line > 0
    assert excinfo.value.text
    assert excinfo.value.category


def test_validate_never_raises_and_reports_syntax_errors_as_issues() -> None:
    issues = validate(document('source: "unterminated\nstatus: initial\n'))
    assert issues
    assert issues[0].line > 0
    assert issues[0].category == "syntax"
