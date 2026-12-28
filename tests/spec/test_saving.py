"""Saving a file that somebody wrote by hand: same meaning, same comments, same rights."""

from __future__ import annotations

import os
import random
from collections.abc import Callable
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


ENDS = {
    "plain": "    k: 1\n",
    "beside": "    k: 1  # own\n",
    "flow": "    k: [1]  # own\n",
    "literal": "    k: |\n      text\n      more\n",
    "folded": "    k: >-\n      text\n",
    "list": "    k:\n    - 1\n    - 2\n",
    "deep": "    k:\n      - a: 1\n        b: 2\n",
    "empty": "    k:\n",
    "inside": "    k: 1\n    # own\n",
}


def comments(text: str) -> list[str]:
    return [f"#{line.partition('#')[2]}" for line in text.splitlines() if "#" in line]


@pytest.mark.parametrize("gap", ["", "\n"], ids=["close", "apart"])
@pytest.mark.parametrize("end", ENDS)
def test_a_comment_stays_with_the_step_below_it(end: str, gap: str) -> None:
    """The parser keeps it with the last value of the step above, which may go or change."""
    one, two = ENDS[end].replace("own", "in a"), ENDS[end].replace("own", "in b")
    text = (
        f"nodes:\n  # a\n  a:\n{one}{gap}  # b\n  # b too\n  b:\n{two}{gap}"
        "# the edges\nedges: [1]\n"
    )

    def after(change: Callable[[dict[str, Any]], object]) -> str:
        tree = parse_yaml(text)
        data = to_plain(tree)
        change(data["nodes"])
        merge_into(tree, data)
        saved = dump_tree(tree)
        assert to_plain(parse_yaml(saved)) == data
        assert "# the edges\nedges: [1]\n" in saved
        return saved

    in_a, in_b = comments(one), comments(two)
    without_a = after(lambda steps: steps.pop("a"))
    assert comments(without_a) == ["# a", "# b", "# b too", *in_b, "# the edges"]
    assert "  # b\n  # b too\n  b:\n" in without_a
    # The comment above a step that goes may stay: rather one too many than one too few.
    without_b = comments(after(lambda steps: steps.pop("b")))
    assert [c for c in without_b if not c.startswith("# b")] == ["# a", *in_a, "# the edges"]
    every = ["# a", *in_a, "# b", "# b too", *in_b, "# the edges"]
    assert comments(after(lambda steps: steps.update(c={"k": 1}))) == every
    changed = after(lambda steps: steps["a"].update(k={"x": "new"}))
    assert [c for c in comments(changed) if c != "# in a"] == [c for c in every if c != "# in a"]


def test_a_comment_at_the_end_of_the_file_stays_there() -> None:
    end = "\n# the end\n# really\n"
    text = f"# the start\nnodes:\n  a:\n    k: 1\n  b:\n    k: 2\n{end}"

    def change(data: dict[str, Any]) -> None:
        data["nodes"].pop("b", None)

    def add(data: dict[str, Any]) -> None:
        data["nodes"]["c"] = {"k": [3]}

    def add_a_key(data: dict[str, Any]) -> None:
        data["edges"] = [["a", "c"]]

    for edit in (change, add, add_a_key):  # one after the other
        text, data = edited(text, edit)
        assert to_plain(parse_yaml(text)) == data
        assert text.startswith("# the start\n")
        assert text.endswith(end)
        assert text.count("#") == 3


def test_a_comment_stays_with_the_item_below_it() -> None:
    text = (
        "cases:\n  # one\n  - when: a\n    goto: x\n  # two\n  - when: b\n    goto: y\n"
        "  # three\n  - when: c\n    goto: z\n# after\nlast: 1\n"
    )

    def after(change: Callable[[list[Any]], object]) -> str:
        tree = parse_yaml(text)
        data = to_plain(tree)
        change(data["cases"])
        merge_into(tree, data)
        saved = dump_tree(tree)
        assert to_plain(parse_yaml(saved)) == data
        assert "# after\nlast: 1\n" in saved
        return saved

    assert "  # two\n  - when: b\n" in after(lambda cases: cases.pop(0))
    assert "  # three\n  - when: c\n" in after(lambda cases: cases.pop(1))
    assert "  # three\n  - when: c\n" in after(lambda cases: cases.__delitem__(slice(0, 2)))
    assert "    goto: z\n  - {when: d}\n" in after(lambda cases: cases.append({"when": "d"}))
    assert "  # two\n  - when: b\n" in after(lambda cases: cases.__setitem__(0, "other"))


@pytest.mark.parametrize("value", [[], {}, "text", None, [1, 2], {"k": 1}])
@pytest.mark.parametrize("block", ["  - a: 1\n", "  a: 1\n", "  - 1\n  - 2\n"])
@pytest.mark.parametrize("beside", ["", "  # beside"])
def test_a_block_that_goes_leaves_its_comments(value: Any, block: str, beside: str) -> None:
    """Without a block below it, a comment between a key and its value is not valid YAML."""
    text = f"first: 1\ncases:{beside}\n  # inside\n{block}# after\nlast: 1\n"
    saved, data = edited(text, lambda data: data.update(cases=value))
    assert to_plain(parse_yaml(saved)) == data
    assert comments(saved) == [*comments(beside), "# inside", "# after"]
    assert "# after\nlast: 1\n" in saved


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


@pytest.mark.parametrize(
    "text",
    [
        "e:\n  - [a, b]\n  # KEEP\n  - [b, c]  # beside\nl: 1\n",
        "e:\n  - [a, b]  # x\n  # KEEP\n  - [b, c]  # beside\n  - [c, d]\nl: 1\n",
        "e:\n  - {when: a, agent: b}\n  # KEEP\n  - {when: c, agent: d}  # beside\nl: 1\n",
        "e:\n  # KEEP\n  - [b, c]  # beside\n  - [c, d]\n",
        "e:\n  - x: 1\n  # KEEP\n  - [b, c]  # beside\nl: 1\n",
    ],
)
def test_a_comment_above_and_one_beside_an_item(text: str) -> None:
    saved = dump_tree(parse_yaml(text))
    assert "# KEEP" in saved
    assert to_plain(parse_yaml(saved)) == to_plain(parse_yaml(text))


EDGES = "edges:\n  - [a, b]\n  - [b, c]\n# KEEP\nlimits: {max_cost_usd: 1}\n"


@pytest.mark.parametrize(
    "change",
    [
        lambda data: data["edges"].pop(),
        lambda data: data["edges"].pop(0),
        lambda data: data["edges"].append(["a", "c"]),
        lambda data: data["edges"].__setitem__(1, ["a", "c"]),
        lambda data: data.pop("edges"),
        lambda data: data.__setitem__("edges", []),
    ],
)
def test_a_comment_below_the_edges_belongs_to_what_follows(change: Any) -> None:
    saved, data = edited(EDGES, change)
    assert "# KEEP\nlimits:" in saved
    assert to_plain(parse_yaml(saved)) == data


def test_a_key_that_is_a_number_keeps_its_place_and_comments() -> None:
    text = "input:\n  # code 1 is special\n  1: one  # beside\n  z: old\n"
    tree = parse_yaml(text)
    merge_into(tree, {"input": {"1": "one", "z": "new"}})  # JSON only has text as keys
    assert dump_tree(tree) == text.replace("old", "new")
