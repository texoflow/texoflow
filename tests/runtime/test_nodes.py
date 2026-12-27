"""One test (at least) per node type, run through the real executor with the fake provider."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.runtime.conftest import FlowFactory
from texoflow.providers import ChatRequest, FakeProvider


def test_input_output_and_transform_set(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          name: {type: string}
        outputs:
          greeting: {type: object}
        nodes:
          start: {type: input}
          shape:
            type: transform
            set: {who: $start.name, fixed: 3, literal: $$dollars}
          finish:
            type: output
            values: {greeting: $shape}
        edges:
          - [start, shape]
          - [shape, finish]
        """
    )
    result = flow.run(name="Ada").raise_for_status()
    assert result.outputs == {"greeting": {"who": "Ada", "fixed": 3, "literal": "$dollars"}}
    assert result.nodes["start"].output == {"name": "Ada"}


def test_transform_template_is_sandboxed(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          items: {type: array}
        outputs:
          text: {type: string, from: $fill.text}
        nodes:
          fill:
            type: transform
            input: {items: $inputs.items}
            template: "{{ items | length }} items: {{ items | join(', ') }}"
        """
    )
    assert flow.run(items=["a", "b"]).outputs == {"text": "2 items: a, b"}


@pytest.mark.parametrize("name", ["items", "values", "keys", "copy", "get", "pop", "update"])
def test_a_template_reads_a_field_before_pythons_method(make_flow: FlowFactory, name: str) -> None:
    fake = FakeProvider(["ok"])
    flow = make_flow(
        f"""
        nodes:
          order: {{type: transform, set: {{order: {{{name}: [a, b]}}}}}}
          each:
            type: transform
            input: $order
            template: "{{% for x in order.{name} %}}<{{{{ x }}}}>{{% endfor %}}"
          ask: {{type: llm, model: fast, input: $order, prompt: "Sum up: {{{{ order.{name} }}}}"}}
        edges: [[order, each], [order, ask]]
        """,
        provider=fake,
    )
    result = flow.run().raise_for_status()
    assert result.nodes["each"].output == {"text": "<a><b>"}
    assert fake.calls[0].messages[-1].content == "Sum up: ['a', 'b']"


def test_a_template_can_still_go_through_an_objects_fields(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          order: {type: transform, set: {order: {id: 7, open: true}}}
          list:
            type: transform
            input: $order
            template: "{% for name, value in order.items() %}{{ name }}={{ value }} {% endfor %}"
        edges: [[order, list]]
        """
    )
    assert flow.run().raise_for_status().nodes["list"].output == {"text": "id=7 open=True "}


def test_a_template_reads_a_field_called_input(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          own: {type: transform, input: {input: hello, name: x}, template: "{{ input }} {{ name }}"}
          all: {type: transform, input: {name: x}, template: "{{ input.name }}"}
          text: {type: transform, input: hello, template: "{{ input }}"}
        """
    )
    nodes = flow.run().raise_for_status().nodes
    assert [nodes[n].output for n in ("own", "all", "text")] == [
        {"text": "hello x"},
        {"text": "x"},
        {"text": "hello"},
    ]


def test_template_cannot_reach_python_internals(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          x: {type: string}
        outputs:
          text: {type: string, from: $fill.text}
        nodes:
          fill:
            type: transform
            input: {x: $inputs.x}
            template: "{{ x.__class__.__mro__[1].__subclasses__() }}"
        """
    )
    result = flow.run(x="a")
    assert result.status == "failed"
    assert "could not be filled in" in (result.error or "")


def test_llm_node_without_schema_gives_text(make_flow: FlowFactory) -> None:
    fake = FakeProvider(["A short answer."])
    flow = make_flow(
        """
        inputs:
          q: {type: string}
        outputs:
          answer: {type: string, from: $ask.text}
        nodes:
          ask: {type: llm, model: fast, prompt: "Answer briefly.", input: {q: $inputs.q}}
        """,
        provider=fake,
    )
    assert flow.run(q="Why?").outputs == {"answer": "A short answer."}
    request = fake.calls[0]
    assert request.model == "gpt-4.1-mini"  # the alias 'fast' resolved through texo.toml
    assert request.messages[-1].content.startswith("Answer briefly.\n\nInput:")
    assert '"q": "Why?"' in request.messages[-1].content


def test_llm_prompt_file_with_placeholders(make_flow: FlowFactory) -> None:
    fake = FakeProvider([{"category": "bug", "urgent": True}])
    flow = make_flow(
        """
        inputs:
          text: {type: string}
        outputs:
          category: {type: string, from: $classify.category}
        nodes:
          classify:
            type: llm
            model: fast
            prompt: "Ticket: {{ text }}"
            system: prompts/classify.md
            input: {text: $inputs.text}
            output_schema:
              category: {enum: [billing, bug, other]}
              urgent: {type: boolean}
        """,
        provider=fake,
    )
    assert flow.run(text="It crashes").outputs == {"category": "bug"}
    system, user = fake.calls[0].messages
    assert system.content.startswith("Classify the support ticket.")
    assert user.content == "Ticket: It crashes"
    assert fake.calls[0].output_schema is not None
    assert fake.calls[0].output_schema["properties"]["category"]["enum"] == [
        "billing",
        "bug",
        "other",
    ]


def test_tool_node_calls_an_injected_function(make_flow: FlowFactory) -> None:
    seen: list[str] = []

    def web_search(query: str) -> dict[str, Any]:
        seen.append(query)
        return {"results": [f"{query} one", f"{query} two"]}

    flow = make_flow(
        """
        inputs:
          q: {type: string}
        outputs:
          hits: {type: array, from: $search.results}
        nodes:
          search: {type: tool, tool: web_search, input: {query: $inputs.q}}
        """,
        tools={"web_search": web_search},
    )
    assert flow.run(q="texo").outputs == {"hits": ["texo one", "texo two"]}
    assert seen == ["texo"]


def test_tool_node_imports_its_function_from_the_project(
    make_flow: FlowFactory, project_copy: Path
) -> None:
    # There before the flow is loaded: code that appears or changes later is refused.
    (project_copy / "fixture_tools.py").write_text(
        "def web_search(query):\n    return {'results': [query.upper()]}\n", encoding="utf-8"
    )
    flow = make_flow(
        """
        outputs:
          hits: {type: array, from: $search.results}
        nodes:
          search: {type: tool, tool: web_search, input: {query: x}}
        """
    )
    assert flow.run().outputs == {"hits": ["X"]}


def test_tool_output_must_match_its_schema(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          search: {type: tool, tool: web_search, input: {query: x}}
        """,
        tools={"web_search": lambda query: {"results": "not a list"}},
    )
    result = flow.run()
    assert result.status == "failed"
    assert "does not match its output_schema" in (result.error or "")


def test_tool_result_must_be_plain_json(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        nodes:
          read: {type: tool, tool: read_url, input: {url: x}}
        """,
        tools={"read_url": lambda url: {"when": object()}},
    )
    result = flow.run()
    assert result.status == "failed"
    assert "not plain JSON" in (result.error or "")


def test_async_tools_are_awaited(make_flow: FlowFactory) -> None:
    async def read_url(url: str) -> dict[str, str]:
        return {"page": url}

    flow = make_flow(
        """
        outputs:
          page: {type: object, from: $read}
        nodes:
          read: {type: tool, tool: read_url, input: {url: https://a.example}}
        """,
        tools={"read_url": read_url},
    )
    assert flow.run().outputs == {"page": {"page": "https://a.example"}}


def test_branch_runs_one_target_and_skips_the_other(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          n: {type: integer}
        outputs:
          big: {type: object, from: $big}
          small: {type: object, from: $small}
        nodes:
          check:
            type: branch
            cases:
              - {when: $inputs.n > 10, goto: big}
            default: small
          big: {type: transform, set: {size: big}}
          small: {type: transform, set: {size: small}}
          after: {type: transform, set: done}
        edges:
          - [check, big]
          - [check, small]
          - [big, after]
          - [small, after]
        """
    )
    result = flow.run(n=50)
    assert result.outputs == {"big": {"size": "big"}, "small": None}
    assert {k: v.status for k, v in result.nodes.items()} == {
        "check": "completed",
        "big": "completed",
        "small": "skipped",
        "after": "completed",
    }
    assert flow.run(n=1).nodes["big"].status == "skipped"


def test_skipping_spreads_down_a_branch_that_was_not_taken(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          go: {type: boolean}
        nodes:
          check:
            type: branch
            cases: [{when: $inputs.go, goto: a}]
          a: {type: transform, set: 1}
          b: {type: transform, set: 2}
        edges:
          - [check, a]
          - [a, b]
        """
    )
    nodes = flow.run(go=False).nodes
    assert (nodes["a"].status, nodes["b"].status) == ("skipped", "skipped")


def test_parallel_and_merge(make_flow: FlowFactory) -> None:
    def answer(request: ChatRequest) -> str:
        return "seen: " + request.messages[-1].content.rsplit('"focus": "', 1)[1].split('"')[0]

    flow = make_flow(
        """
        inputs:
          doc: {type: string}
        outputs:
          all: {type: object, from: $combine}
          listed: {type: array, from: $as_list}
        nodes:
          fan: {type: parallel, input: $inputs.doc}
          a: {type: llm, model: fast, prompt: Review., input: {text: $fan, focus: legal}}
          b: {type: llm, model: fast, prompt: Review., input: {text: $fan, focus: money}}
          combine: {type: merge}
          as_list: {type: merge, mode: list}
        edges:
          - [fan, a]
          - [fan, b]
          - [a, combine]
          - [b, combine]
          - [a, as_list]
          - [b, as_list]
        """,
        provider=FakeProvider(answer),
    )
    outputs = flow.run(doc="contract").outputs
    assert outputs["all"] == {"a": {"text": "seen: legal"}, "b": {"text": "seen: money"}}
    assert outputs["listed"] == [{"text": "seen: legal"}, {"text": "seen: money"}]


MERGED = """
inputs: {go: {type: string}}
outputs:
  a: {type: any, from: $m.a.text}
  b: {type: any, from: $m.b.text}
  m: {type: any, from: $m}
nodes:
  pick: {type: branch, cases: [{when: $inputs.go == "a", goto: a}], default: b}
  a: {type: transform, input: {x: 1}, template: A}
  b: {type: transform, input: {x: 1}, template: B}
  m: {type: merge}
  ok: {type: human_approval, input: $m}
  last: {type: transform, set: {b: $m.b.text, a: $m.a}}
edges: [[pick, a], [pick, b], [a, m], [b, m], [m, ok], [ok, last]]
"""


def test_a_skipped_step_is_null_through_a_merge(make_flow: FlowFactory) -> None:
    """As it is when it is read directly, also after the run was paused and saved."""
    flow = make_flow(MERGED)
    paused = flow.run(go="a")
    assert paused.pending
    done = flow.resume(paused.run_id, approved=True)
    assert done.outputs == {"a": "A", "b": None, "m": {"a": {"text": "A"}}}
    assert done.nodes["last"].output == {"b": None, "a": {"text": "A"}}
    assert done.nodes["m"].output == {"a": {"text": "A"}}


def test_merge_leaves_out_skipped_branches(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        outputs:
          all: {type: object, from: $join}
        nodes:
          pick:
            type: branch
            cases: [{when: "true", goto: a}]
            default: b
          a: {type: transform, set: A}
          b: {type: transform, set: B}
          join: {type: merge}
        edges:
          - [pick, a]
          - [pick, b]
          - [a, join]
          - [b, join]
        """
    )
    assert flow.run().outputs == {"all": {"a": "A"}}


def test_map_runs_the_step_for_each_item_in_order(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          words: {type: array, items: {type: string}}
        outputs:
          shouted: {type: array, from: $each}
        nodes:
          each:
            type: map
            over: $inputs.words
            concurrency: 2
            node: {type: transform, input: {w: $item}, template: "{{ w | upper }}!"}
        """
    )
    result = flow.run(words=["a", "b", "c"])
    assert result.outputs == {"shouted": [{"text": "A!"}, {"text": "B!"}, {"text": "C!"}]}
    assert result.nodes["each"].meta == {"items": 3}


def test_map_refuses_too_many_items(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          words: {type: array}
        nodes:
          each:
            type: map
            over: $inputs.words
            max_items: 2
            node: {type: transform, set: $item}
        """
    )
    result = flow.run(words=[1, 2, 3])
    assert result.status == "failed"
    assert "max_items is 2" in (result.error or "")


def test_loop_stops_when_until_is_true(make_flow: FlowFactory) -> None:
    replies = iter(
        [
            {"draft": "v1"},
            {"approved": False, "feedback": "add sources"},
            {"draft": "v2"},
            {"approved": True, "feedback": ""},
        ]
    )
    fake = FakeProvider(lambda request: next(replies))
    flow = make_flow(
        """
        inputs:
          topic: {type: string}
        outputs:
          draft: {type: string, from: $review.writer.draft}
          rounds: {type: integer, from: $review.rounds}
        nodes:
          review:
            type: loop
            input: {notes: $inputs.topic}
            max_rounds: 3
            until: $critic.approved
            nodes:
              writer:
                type: agent
                agent: writer
                input: {notes: $loop.input.notes, feedback: $loop.last.critic.feedback}
              critic:
                type: agent
                agent: critic
                input: {draft: $writer.draft}
            edges:
              - [writer, critic]
        """,
        provider=fake,
    )
    result = flow.run(topic="tea")
    assert result.outputs == {"draft": "v2", "rounds": 2}
    assert result.nodes["review"].meta == {"rounds": 2, "stopped": "until"}
    first_writer, second_writer = fake.calls[0], fake.calls[2]
    assert '"feedback": null' in first_writer.messages[-1].content
    assert '"feedback": "add sources"' in second_writer.messages[-1].content


def test_loop_stops_at_max_rounds(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        outputs:
          last: {type: integer, from: $count.n.n}
        nodes:
          count:
            type: loop
            max_rounds: 4
            nodes:
              n: {type: transform, set: {n: $loop.round}}
        """
    )
    result = flow.run()
    assert result.nodes["count"].output == {"rounds": 4, "n": {"n": 4}}
    assert result.nodes["count"].meta["stopped"] == "max_rounds"


def test_agent_node_returns_its_output_schema(make_flow: FlowFactory) -> None:
    fake = FakeProvider([{"answer": "Yes.", "sources": ["a", "b", "c"]}])
    flow = make_flow(
        """
        inputs:
          q: {type: string}
        outputs:
          answer: {type: string, from: $research.answer}
        nodes:
          research: {type: agent, agent: researcher, input: {question: $inputs.q}}
        """,
        provider=fake,
    )
    result = flow.run(q="Is it?")
    assert result.outputs == {"answer": "Yes."}
    system = fake.calls[0].messages[0].content
    assert system.startswith("You find and summarise reliable sources.")
    assert "Your task: Answer the question with 3-5 cited sources." in system
    assert [t.name for t in fake.calls[0].tools] == ["web_search", "read_url"]
    assert result.nodes["research"].meta["steps"] == 1


def test_outputs_and_events_are_plain_json(make_flow: FlowFactory) -> None:
    events: list[Any] = []
    flow = make_flow(
        """
        nodes:
          a: {type: transform, set: [1, 2]}
        """,
        on_event=events.append,
    )
    result = flow.run()
    json.dumps(result.nodes["a"].output)
    kinds = [e.kind for e in events]
    assert kinds == ["run_started", "node_started", "node_finished", "run_finished"]


def test_a_broken_event_listener_does_not_break_the_run(make_flow: FlowFactory) -> None:
    def listener(event: Any) -> None:
        raise RuntimeError("listener bug")

    flow = make_flow("nodes:\n  a: {type: transform, set: 1}\n", on_event=listener)
    assert flow.run().status == "completed"


@pytest.mark.parametrize(
    ("text", "code_word"),
    [
        ("$inputs.n.missing", "no field 'missing'"),
        ("$inputs.n.5", "cannot read '5'"),
    ],
)
def test_bad_references_at_run_time_fail_clearly(
    make_flow: FlowFactory, text: str, code_word: str
) -> None:
    flow = make_flow(
        f"""
        inputs:
          n: {{type: any}}
        nodes:
          a: {{type: transform, set: {text}}}
        """
    )
    payload: Any = {"x": 1} if "missing" in text else 3
    result = flow.run(n=payload)
    assert result.status == "failed"
    assert code_word in (result.error or "")


def test_a_failing_map_item_fails_the_map_with_its_own_error(make_flow: FlowFactory) -> None:
    flow = make_flow(
        """
        inputs:
          urls: {type: array}
        nodes:
          each:
            type: map
            over: $inputs.urls
            node: {type: tool, tool: read_url, input: {url: $item}}
        """,
        tools={"read_url": _read_or_fail},
    )
    result = flow.run(urls=["ok", "bad", "ok"])
    assert result.status == "failed"
    assert "Tool 'read_url' failed: ValueError: cannot read bad" in (result.error or "")


def _read_or_fail(url: str) -> dict[str, str]:
    if url == "bad":
        raise ValueError(f"cannot read {url}")
    return {"page": url}
