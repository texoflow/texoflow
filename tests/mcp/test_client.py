"""Tools of a real server, called from workflows and agents."""

from __future__ import annotations

import logging
import time

import pytest

from texoflow import Agent, load
from texoflow.errors import CompileError, OutcomeUnknown, RunError, ToolUnusable
from texoflow.mcp import client as mcp_client
from texoflow.mcp.results import checked_arguments
from texoflow.providers.base import ChatResponse, ToolCall
from texoflow.providers.fake import FakeProvider

STEP = """\
version: 1
name: notes
inputs: {{name: {{type: string}}}}
{more}
nodes:
  read:
    type: tool
    tool: read_note
    input: {{name: $inputs.name}}
    {node}
outputs:
  text: {{type: string, from: $read.text}}
  data: {{from: $read.data}}
"""


def flow(notes, more="", node="", **options):
    path = notes.root / "notes.flow.yaml"
    path.write_text(STEP.format(more=more, node=node), encoding="utf-8")
    return load(path, project=notes.project(), **options)


def test_a_step_calls_the_tool(notes):
    notes.trust()
    result = flow(notes).run(name="a").raise_for_status()
    assert result.outputs == {"text": "Note a: buy milk.", "data": None}
    assert notes.log() == ["start", "call a", "end"]


@pytest.mark.parametrize(
    ("name", "words", "calls"),
    [
        ("error", "answered with an error: The disk is full.", 2),
        ("refuse", "was refused by its server: MCPError: No such[U+202E] note: TOP.", 2),
        ("half", "answered with text that cannot be read", 1),
        ("huge", "sent more than 1,000,000 characters", 1),
        ("die", "may have taken effect", 1),
        ("hang", "no answer within 1 s. It may have taken effect", 1),
    ],
)
def test_what_is_tried_again(notes, name, words, calls):
    """An answer that says "failed" may be tried again. A call without an end never is."""
    notes.write(server="timeout_s = 1")
    notes.trust()
    result = flow(notes, node="retry: {attempts: 2}").run(name=name)
    assert result.status == "failed"
    assert words in (result.error or "")
    assert notes.log().count(f"call {name}") == calls


def test_a_step_that_runs_out_of_time_is_not_tried_again(notes):
    notes.trust()
    flow(notes, node="retry: {attempts: 3}").run(name="warm up")
    started = time.perf_counter()
    result = flow(notes, node="timeout_s: 3\n    retry: {attempts: 3}").run(name="hang")
    assert "took longer than 3 s" in (result.error or "")
    assert notes.log().count("call hang") == 1
    assert time.perf_counter() - started < 15  # the server does not keep the run waiting


def test_everything_but_text_is_named(notes):
    notes.trust()
    outputs = flow(notes).run(name="mixed").raise_for_status().outputs
    assert outputs["text"] == (
        "Note mixed: buy milk.\n[image left out]\n[link to file:///a.txt]\ninside"
    )
    assert outputs["data"] == {"lines": 1}


def test_a_server_cannot_ask_the_person(notes):
    notes.trust()
    flow(notes).run(name="ask")
    assert "answer refused" in notes.log()


@pytest.mark.parametrize(
    ("mode", "words"),
    [
        ("changed", "has another description than the one in mcp.lock"),
        ("gone", "is no longer offered"),
        ("twice", "offers two tools named 'read_note'"),
        ("endless", "its list does not end"),
        ("broken", "It wrote: starting with None\nNo module named 'notes'"),
    ],
)
def test_servers_that_are_not_used(notes, mode, words):
    notes.write(mode)
    notes.trust()
    result = flow(notes, node="retry: {attempts: 2}").run(name="a")
    assert words in (result.error or "")
    assert not [line for line in notes.log() if line.startswith("call")]
    # Only a start that failed may be worth a second try.
    assert notes.log().count("start") == (2 if mode == "broken" else 1)


def test_a_server_that_does_not_come_up(notes, monkeypatch):
    monkeypatch.setattr(mcp_client, "START_LIMIT_S", 1.0)
    notes.write("silent")
    notes.trust()
    assert "it was not ready after 1 s" in (flow(notes).run(name="a").error or "")


def test_secrets_reach_only_the_server(notes, caplog):
    caplog.set_level(logging.DEBUG)
    notes.write(server='env = { LOG = "warn", NOTES_KEY = "secret:notes" }')
    notes.trust()
    secrets = {"notes": "s3cret-value-of-the-notes"}
    more = "permissions: {secrets: [notes]}"
    result = flow(notes, more, secrets=secrets).run(name="env").raise_for_status()
    data = result.outputs["data"]
    assert data["LOG"] == "warn"
    assert "s3cret" not in str(data)  # the server had it and sent it back: masked
    assert data["NOTES_KEY"]
    assert str(notes.root) not in data["PATH"]
    assert sorted(data["here"]) == ["cache", "package.json"]
    assert not [r for r in caplog.records if r.name.startswith(("mcp", "client"))]
    assert "s3cret" not in caplog.text


def test_a_secret_must_be_declared_and_be_no_model_key(notes):
    """Lint refuses a workflow like that. An agent on its own is stopped at the call."""
    secrets = {"notes": "s3cret-value-of-the-notes"}
    key = 'env = { NOTES_KEY = "secret:notes" }'
    notes.write(server=key)
    with pytest.raises(CompileError, match="not declared"):
        flow(notes)
    notes.write(server=key, extra=PROVIDER, tool="outbound = false")
    notes.trust()
    reader, _ = agent(notes, [call("a"), "Done."], secrets=secrets)
    assert "not declared" in reader.run("go").tool_calls[0]["blocked"]
    allowed = {"permissions": {"secrets": ["notes"]}, "secrets": secrets}
    reader, _ = agent(notes, [call("a"), "Done."], **allowed)
    assert reader.run("go").tool_calls[0]["ok"]
    of_a_model = '\n[providers.other]\nkind = "anthropic"\napi_key = "secret:notes"'
    notes.write(server=key, extra=PROVIDER + of_a_model, tool="outbound = false")
    notes.trust()
    with pytest.raises(CompileError, match="a model provider's key"):
        flow(notes, "permissions: {secrets: [notes]}")
    reader, _ = agent(notes, [call("a"), "Done."], **allowed)
    assert "a model provider's key" in reader.run("go").tool_calls[0]["blocked"]
    assert notes.log() == ["start", "call a", "end"]


@pytest.mark.parametrize(
    ("given", "words"),
    [({}, "needs 'name'"), ({"name": "a", "nmae": "b"}, "not take 'nmae'"), ("text", "named")],
)
def test_arguments(notes, given, words):
    """Lint finds these too, where it can; a value that is made in the run is checked here."""
    notes.trust()
    definition = notes.project().definition("read_note")
    with pytest.raises(RunError, match=words):
        checked_arguments("read_note", definition, given, None)
    assert checked_arguments("read_note", definition, {"name": "a", "lines": None}, None) == {
        "name": "a"
    }


# ---------------------------------------------------------------- trust


def test_nothing_starts_without_trust(notes):
    result = flow(notes).run(name="a")
    assert "is not trusted on this computer, so it was not started" in (result.error or "")
    assert "texo mcp trust notes" in (result.error or "")
    assert result.nodes == {}  # the run ended before its first step
    assert notes.log() == []


def test_a_change_after_trust_asks_again(notes):
    notes.trust()
    notes.script.write_text(notes.script.read_text("utf-8") + "\n# new\n", encoding="utf-8")
    error = flow(notes).run(name="a").error or ""
    assert "changed since you trusted it: the file {project}/servers/server.py differs" in error
    assert notes.log() == []


def test_a_change_while_the_workflow_is_loaded(notes):
    notes.trust()
    loaded = flow(notes)
    notes.script.write_text(notes.script.read_text("utf-8") + "\n# new\n", encoding="utf-8")
    notes.trust()  # even trusted: this run was not loaded with it
    assert "changed after this workflow was loaded" in (loaded.run(name="a").error or "")
    assert notes.log() == []


# ---------------------------------------------------------------- agents


def agent(notes, script, **options):
    provider = FakeProvider(script)
    made = Agent(
        name="Reader",
        description="Reads notes.",
        task="Read notes.",
        model="openai:x",
        tools=["read_note"],
        project=notes.project(),
        provider=provider,
        **options,
    )
    return made, provider


PROVIDER = '[providers.openai]\nkind = "openai_compat"\nbase_url = "http://127.0.0.1:9"'


def call(name):
    wanted = ToolCall(id="1", name="read_note", arguments={"name": name})
    return ChatResponse(tool_calls=(wanted,), stop_reason="tool_calls")


def test_an_agent_reads_what_the_server_answers(notes):
    notes.write(extra=PROVIDER, tool="outbound = false\nreads_private = false")
    notes.trust()
    reader, provider = agent(notes, [call("a"), call("error"), call("refuse"), "Done."])
    result = reader.run("go")
    assert result.output == {"text": "Done."}
    assert result.untrusted
    assert notes.log() == ["start", "call a", "call error", "call refuse", "end"]
    tool = provider.calls[0].tools[0]
    assert tool.description == "Read one of the notes."
    assert tool.parameters["required"] == ["name"]
    answers = [m.content for m in provider.calls[-1].messages if m.role == "tool"]
    assert "buy milk" in answers[0]
    assert "The disk is full." in answers[1]
    assert all("<untrusted" in answer for answer in answers[:2])
    assert "TOP" not in answers[2]  # a refusal reaches the model in our words only
    assert [c["ok"] for c in result.tool_calls] == [True, False, False]


@pytest.mark.parametrize(("name", "words"), [("die", "may have taken effect"), ("hang", "within")])
def test_an_agent_stops_when_the_end_of_a_call_is_not_known(notes, name, words):
    notes.write(extra=PROVIDER, server="timeout_s = 1", tool="outbound = false")
    notes.trust()
    reader, provider = agent(notes, [call(name), "I will try again."])
    with pytest.raises(OutcomeUnknown, match=words):
        reader.run("go")
    assert len(provider.calls) == 1


def test_an_agent_is_not_asked_without_trust(notes):
    notes.write(extra=PROVIDER)
    reader, provider = agent(notes, ["Never said."])
    with pytest.raises(ToolUnusable, match="not trusted on this computer"):
        reader.run("go")
    assert provider.calls == []


def test_a_function_stands_in_for_a_server(notes):
    """Tests of an app need no server and no trust."""
    result = flow(notes, tools={"read_note": lambda name: {"text": name, "data": 1}}).run(name="x")
    assert result.raise_for_status().outputs == {"text": "x", "data": 1}
    assert notes.log() == []


def test_one_server_for_a_whole_run(notes):
    notes.trust()
    path = notes.root / "map.flow.yaml"
    path.write_text(
        "version: 1\nname: many\ninputs: {names: {type: array, items: {type: string}}}\n"
        "nodes:\n  each:\n    type: map\n    over: $inputs.names\n    concurrency: 5\n"
        "    node: {type: tool, tool: read_note, input: {name: $item}}\n"
        "outputs: {all: {from: $each}}\n",
        encoding="utf-8",
    )
    result = load(path, project=notes.project()).run(names=list("abcdefgh")).raise_for_status()
    assert "Note h: buy milk." in str(result.outputs)
    assert (notes.log().count("start"), notes.log().count("end")) == (1, 1)
    assert len([line for line in notes.log() if line.startswith("call")]) == 8
