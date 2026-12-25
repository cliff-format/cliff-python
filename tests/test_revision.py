"""CLIFF 1.2 editing and delivery checks."""

import pytest

import cliff_format as sdk

SAMPLE = """CLIFF 1.2
namespace: demo
clan: ui
source-language: en
target-language: fr
[ui.shop]
<ok>
source: "Hi {name}"
target: ""
status: translated
[ui]
type: label
"""


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_edit_native_version(version):
    text = (
        SAMPLE.split("[ui]\n")[0]
        .replace("1.2", version)
        .replace("<ok>", "<ok>\ntype: label")
        .replace('target: ""', 'target: "{$name}"')
    )
    doc = sdk.parse(text)
    group, entry = doc.entries()[0]
    entry.source = "Hello {name}"
    edited = sdk.parse(sdk.serialize(doc))
    assert edited.spec_version == version
    assert edited.entries()[0][1].target == "{$name}"
    if version == "1.0":
        entry.id = "SAVE_1"
    else:
        doc.groups.append(sdk.Group(path="ui.other", line=0, entries=[entry]))
    with pytest.raises(sdk.CliffError):
        sdk.serialize(doc)


def test_edit_rebinds_ancestors_and_preserves_empty_strings():
    doc = sdk.parse(SAMPLE)
    group, entry = doc.entries()[0]
    assert doc.resolve(group, entry)["format"] == "plain"
    assert sdk.parse(sdk.serialize(doc)).entries()[0][1].target == ""
    doc.groups[1].format = "mf1"
    assert doc.resolve(group, entry)["format"] == "mf1"
    entry.operations["format"] = "clear"
    entry.target = None
    entry.status = "initial"
    edited = sdk.parse(sdk.serialize(doc))
    assert edited.resolve(*edited.entries()[0])["format"] == "plain"
    assert edited.entries()[0][1].target is None


def test_rendered_samples():
    check = sdk.check_rendered_width
    assert check(16, ["👩‍💻 🇨🇳 👍🏽 1️⃣ ♥︎ ♥️"], covered=True) == ("pass", 16)
    assert check(2, ["A\r\n中"], covered=True) == ("pass", 2)
    assert check(4, [""], covered=True) == ("pass", 0)
    assert check(4, None) == ("not-applicable", None)
    assert check(4, ["A\tB"], covered=True) == ("incomplete", None)
    assert check(5, ["A\tB"], covered=True, tab_size=4) == ("pass", 5)
    assert check(4, ["Hi A"]) == ("incomplete", 4)
    assert check(4, ["Hi A", "Hi Ada", None]) == ("fail", 6)


def test_extended_values():
    doc = sdk.parse(SAMPLE + "x-title: 'a'\n'b'\nx-list: [ 'x', 001, ]\n[other,]\n")
    assert 'x-list: ["x", 001, other]\nx-title: "ab"\n' in sdk.serialize(doc)


@pytest.mark.parametrize(
    "fmt,pattern,valid",
    [
        ("mf1", "{n,choice,0#none|1#{x,foo}}", False),
        ("mf1", "{n,choice,0#none|1#{x,NUMBER}}", True),
        ("mf2", "{$x :number bad=}", False),
        ("mf2", "{$x :number @a=one @a=two}", True),
    ],
)
def test_nested_messages(fmt, pattern, valid):
    doc = sdk.parse(SAMPLE)
    entry = doc.entries()[0][1]
    entry.format = fmt
    entry.source = pattern
    errors = [i for i in sdk.validate_document(doc) if i.category not in sdk.ADVISORY_CATEGORIES]
    assert bool(errors) != valid
