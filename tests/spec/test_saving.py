"""Saving a file that somebody wrote by hand: same meaning, same comments, same rights."""

from __future__ import annotations

import os
import random
from pathlib import Path
from typing import Any

import pytest

from texoflow import Agent
from texoflow.spec.fields import FieldSpec
from texoflow.spec.yamlio import (
    Document,
    canonical_tree,
    dump_tree,
    load_flow,
    merge_into,
    parse_yaml,
    read_text,
    to_plain,
)

FLOW = """\
version: 1
name: t
nodes:
  a: {type: transform, set: {}}
  b: {type: transform, set: {}}  # b
  c: {type: transform, set: {}}
  d:
    type: branch
    cases:
      # why x
      - when: 1 == 1
        goto: b
      # why y
      - when: 1 == 2  # never
        goto: c
    default: c
edges:
  - [a, d]  # to the choice
  # both ways
  - [d, b]
  - [d, c]  # or here
"""


def edited(text: str, change: Any) -> tuple[str, dict[str, Any]]:
    tree = parse_yaml(text)
    data = to_plain(tree)
    change(data)
    merge_into(tree, data)
    return dump_tree(tree), data


def add_edge(data: dict[str, Any]) -> None:
    data["edges"].append(["a", "b"])


def change_case(data: dict[str, Any]) -> None:
    data["nodes"]["d"]["cases"][1]["goto"] = "b"


@pytest.mark.parametrize("change", [add_edge, change_case])
def test_an_edit_in_a_list_keeps_its_comments(change: Any) -> None:
    text, data = edited(FLOW, change)
    assert to_plain(parse_yaml(text)) == data
    for comment in ("# why x", "# why y", "# never", "# to the choice", "# both ways", "# or here"):
        assert comment in text


def test_items_removed_or_moved_leave_a_file_that_says_what_it_should() -> None:
    chance = random.Random(1)  # noqa: S311 - not for security
    for _ in range(300):

        def shuffle(data: dict[str, Any]) -> None:
            edges = data["edges"]
            edges += [["a", chance.choice("bcd")] for _ in range(chance.randrange(3))]
            chance.shuffle(edges)
            del edges[: chance.randrange(len(edges) + 1)]
            if chance.random() < 0.5:
                data["nodes"]["d"]["cases"].reverse()

        text, data = edited(FLOW, shuffle)
        assert to_plain(parse_yaml(text)) == data


def test_text_of_any_kind_reads_back() -> None:
    chance = random.Random(2)  # noqa: S311 - not for security
    signs = "?!&*#-:,[]{}|>%@`'\"\\ ab1~=<\t"
    for _ in range(3_000):
        text = "".join(chance.choice(signs) for _ in range(chance.randrange(1, 6)))
        data = {"set": {"a": text, "xs": [text]}, "text": text}
        assert to_plain(parse_yaml(dump_tree(canonical_tree(data)))) == data


def test_true_is_not_one(tmp_path: Path) -> None:
    text, _ = edited("a: {b: 1}\n", lambda data: data["a"].update(b=True))
    assert "true" in text


def test_an_unchanged_file_stays_as_it_is(tmp_path: Path) -> None:
    path = tmp_path / "t.flow.yaml"
    path.write_text(FLOW, encoding="utf-8", newline="\n")
    load_flow(path).save()
    assert path.read_text(encoding="utf-8") == FLOW


def test_an_agent_saved_unchanged_gets_no_defaults(tmp_path: Path) -> None:
    text = "version: 1\nid: a\nname: A\ndescription: d\ntask: t\nmodel: fast  # cheap\n"
    path = tmp_path / "a.agent.yaml"
    path.write_text(text, encoding="utf-8", newline="\n")
    Agent.load(path).save()
    assert path.read_text(encoding="utf-8") == text


def test_a_merge_that_goes_wrong_costs_comments_and_not_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "t.flow.yaml"
    path.write_text(FLOW, encoding="utf-8", newline="\n")
    doc = load_flow(path)
    monkeypatch.setattr("texoflow.spec.yamlio.merge_into", lambda tree, data: tree.clear())
    doc.save()
    assert load_flow(path).model == doc.model


def test_enums_keep_their_type_when_saved() -> None:
    assert FieldSpec(enum=[1.0, 2.5]).kind == "number"
    assert FieldSpec(enum=[1, 2.5]).kind == "number"  # as the line above is written to a file
    assert FieldSpec(enum=[1, 2]).kind == "integer"


@pytest.mark.skipif(os.name == "nt", reason="Windows has no file modes")
def test_a_saved_file_keeps_its_mode(tmp_path: Path) -> None:
    path = tmp_path / "t.flow.yaml"
    path.write_text(FLOW, encoding="utf-8")
    path.chmod(0o640)
    doc: Document[Any] = load_flow(path)
    doc.save()
    assert path.stat().st_mode & 0o777 == 0o640


def test_a_folder_instead_of_a_file_is_a_plain_error(tmp_path: Path) -> None:
    with pytest.raises(Exception, match=r"could not be read|larger|not valid") as caught:
        read_text(tmp_path)
    assert type(caught.value).__name__ == "SpecError"


@pytest.mark.parametrize("name", ["step\n", "s\r\n"])
def test_a_line_break_does_not_hide_in_a_name(name: str) -> None:
    from texoflow.spec.common import check_identifier, check_secret_name

    with pytest.raises(ValueError, match="must start"):
        check_identifier(name)
    with pytest.raises(ValueError, match="invalid"):
        check_secret_name(name)
