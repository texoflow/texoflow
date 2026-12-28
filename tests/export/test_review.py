"""Where exported files once did something else than Texo Flow (the review before 0.2.0)."""

from __future__ import annotations

import asyncio
import json
import os
import py_compile
import subprocess
import sys
from importlib.util import cache_from_source
from pathlib import Path

import pytest

from tests.export.conftest import Both, Town, imported
from tests.export.protocols import answer
from texoflow import load
from texoflow.errors import SpecError, TexoError
from texoflow.export.writing import is_exported, write_exported


@pytest.fixture
def sdk() -> str:
    """These rules do not depend on the SDK."""
    return "openai"


def outcome(town: Town, path: Path, **inputs: object) -> tuple[object, object]:
    """What Texo Flow and the file give, or None for a failure with a message."""
    flow = load(path, checkpoints=False)
    try:
        result = flow.run(inputs)
        texo = result.outputs if result.status == "completed" else None
    except TexoError:  # wrong inputs
        texo = None
    module = imported(town.export(path))
    try:
        given = asyncio.run(module.run(**inputs))
    except module.StepFailed:
        given = None
    return texo, given


# ---------------------------------------------------------------- inputs

INPUTS = """
inputs:
  urgent: {type: boolean, default: false}
  tone: {type: string, required: false, default: calm}
  count: {type: integer, required: false}
  tags: {type: array, default: [a]}
outputs: {o: {type: any, from: $t}}
nodes:
  t: {type: transform, set: {u: $inputs.urgent, w: $inputs.tone, c: $inputs.count, t: $inputs.tags}}
"""


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {"count": None, "tone": None},
        {"urgent": None},
        {"count": 3.0},
        {"tags": ("a", 1)},
        {"urgent": "false"},
        {"count": "3"},
        {"count": True},
        {"tags": "a"},
    ],
)
def test_inputs_are_checked_alike(inputs: dict[str, object], town: Town) -> None:
    texo, file = outcome(town, town.flow(INPUTS), **inputs)
    assert json.dumps(texo) == json.dumps(file)


def test_inputs_with_everyday_names_keep_them(both: Both, town: Town) -> None:
    names = ("id", "type", "input")
    listed = ", ".join(f"{name}: {{type: string}}" for name in names)
    used = ", ".join(f"{name}: $inputs.{name}" for name in names)
    path = town.flow(
        f"inputs: {{{listed}}}\noutputs: {{o: {{type: any, from: $t}}}}\n"
        f"nodes: {{t: {{type: transform, set: {{{used}}}}}}}"
    )
    both(path, id="1", type="2", input="3")


# ---------------------------------------------------------------- what may be missing

MERGE = """
inputs: {n: {type: integer}}
outputs:
  text: {type: string, from: $text.text}
  big: {type: any, from: $rounds.join.big}
  last: {type: any, from: $rounds.seen.last}
nodes:
  first:
    type: branch
    cases: [{when: $inputs.n > 100, goto: far}]
    default: size
  far: {type: transform, set: {x: far}}
  size:
    type: branch
    cases: [{when: $inputs.n > 5, goto: big}]
    default: small
  big: {type: transform, set: {x: big}}
  small: {type: transform, set: {x: small}}
  join: {type: merge}
  text:
    type: transform
    input: $join
    template: "{% if big %}BIG{% else %}not big{% endif %}"
  rounds:
    type: loop
    max_rounds: 2
    nodes:
      seen: {type: transform, set: {last: $loop.last.join.big}}
      size:
        type: branch
        cases: [{when: $inputs.n > 5, goto: big}]
        default: small
      big: {type: transform, set: {x: big}}
      small: {type: transform, set: {x: small}}
      join: {type: merge}
    edges: [[seen, size], [size, big], [size, small], [big, join], [small, join]]
edges:
  - [first, far]
  - [first, size]
  - [size, big]
  - [size, small]
  - [big, join]
  - [small, join]
  - [join, text]
  - [far, text]
"""


@pytest.mark.parametrize("n", [1, 9])
def test_what_a_merge_lacks_is_null(n: int, both: Both, town: Town) -> None:
    done = both(town.flow(MERGE), n=n)
    assert done.outputs["text"] == ("BIG" if n == 9 else "not big")
    assert done.outputs["big"] == ({"x": "big"} if n == 9 else None)


def test_a_missing_note_is_null_outside_a_loop(both: Both, town: Town) -> None:
    path = town.flow(
        """
        inputs: {n: {type: integer}}
        outputs: {t: {type: string, from: $t.text}}
        nodes:
          size: {type: branch, cases: [{when: $inputs.n > 5, goto: ask}], default: small}
          ask: {type: human_approval, input: {a: 1}}
          small: {type: transform, set: {x: small}}
          t: {type: transform, input: $ask, template: "{% if note %}NOTE{% else %}none{% endif %}"}
        edges: [[size, ask], [size, small], [ask, t], [small, t]]
        """
    )
    assert both(path, approve=True, n=9).outputs == {"t": "none"}


@pytest.mark.parametrize("kind", ["any", "integer"])
@pytest.mark.parametrize(
    "condition", ["$inputs.x == true", "true == $inputs.x", "$inputs.x == 1 == true"]
)
def test_one_equals_true_in_both(condition: str, kind: str, both: Both, town: Town) -> None:
    path = town.flow(
        f"""
        inputs: {{x: {{type: {kind}}}}}
        outputs: {{o: {{type: any, from: $b.goto}}}}
        nodes:
          b: {{type: branch, cases: [{{when: "{condition}", goto: yes_}}], default: no_}}
          yes_: {{type: transform, set: {{a: 1}}}}
          no_: {{type: transform, set: {{a: 2}}}}
        edges: [[b, yes_], [b, no_]]
        """
    )
    both(path, x=1)


@pytest.mark.parametrize("name", ["true", "none", "__debug__", "\ufb01rst"])
def test_template_fields_with_odd_names(name: str, town: Town) -> None:
    path = town.flow(
        "inputs: {w: {type: string}}\noutputs: {t: {type: string, from: $t.text}}\n"
        f'nodes: {{t: {{type: transform, input: {{"{name}": $inputs.w}}, '
        f'template: "Hello {{{{ {name} }}}}!"}}}}'
    )
    texo, file = outcome(town, path, w="Ann")
    assert texo == file


# ---------------------------------------------------------------- functions and time limits

SLOW = """
import asyncio, time
calls = []

def slow(text):
    calls.append(text)
    if len(calls) == 1:
        time.sleep(0.6)
    return len(calls)

async def slow_async(text):
    calls.append(text)
    if len(calls) == 1:
        await asyncio.sleep(0.6)
    return len(calls)

def leaves(text):
    raise SystemExit(3)
"""
STEP = "{type: tool, tool: TOOL, timeout_s: 0.2, input: {text: x}}"
RETRY = "retry: {attempts: 2, backoff_s: 0}"
STEPS = {
    "step": STEP.replace("}}", "}, RETRY}"),
    "map": f"{{type: map, over: $inputs.l, RETRY, node: {STEP}}}",
    "loop": f"{{type: loop, max_rounds: 1, RETRY, nodes: {{t: {STEP}}}}}",
}


def slow_tools(town: Town) -> None:
    sys.modules.pop("slowly", None)  # the one of another test
    (town.root / "slowly.py").write_text(SLOW, encoding="utf-8")
    names = ("slow", "slow_async", "leaves")
    town.settings("".join(f'\n[tools.{name}]\nfunction = "slowly:{name}"\n' for name in names))


@pytest.mark.parametrize("step", sorted(STEPS))
@pytest.mark.parametrize("tool", ["slow", "slow_async"])
def test_a_function_never_runs_twice_after_a_time_limit(step: str, tool: str, town: Town) -> None:
    """A thread cannot be stopped, so only what is async is tried again."""
    slow_tools(town)
    written = STEPS[step].replace("TOOL", tool).replace("RETRY", RETRY)
    module = imported(
        town.export(town.flow(f"inputs: {{l: {{type: array}}}}\nnodes: {{a: {written}}}"))
    )
    calls = sys.modules["slowly"].calls
    if tool == "slow_async":
        asyncio.run(module.run(l=["x"]))
        assert len(calls) == 2
        return
    with pytest.raises(module.NoMoreTries, match="did not end in time"):
        asyncio.run(module.run(l=["x"]))
    assert len(calls) == 1


def test_an_unused_function_does_not_stop_a_second_try(town: Town) -> None:
    town.agent("busy", "name: Busy\ndescription: B.\ntask: Do.\nmodel: fast\ntools: [shout]")
    step = f"{{type: agent, agent: busy, input: x, timeout_s: 1.5, {RETRY}}}"
    path = town.flow(f"outputs: {{o: {{type: any, from: $a}}}}\nnodes: {{a: {step}}}")
    asked = 0

    def late(_: object) -> object:
        nonlocal asked
        asked += 1
        if asked == 1:
            import time

            time.sleep(2)
        return answer("done")

    town.server.rules.append(late)  # type: ignore[arg-type]
    module = imported(town.export(path))
    assert asyncio.run(module.run()) == {"o": {"text": "done"}}


def test_an_agents_own_time_limit_has_a_message(town: Town) -> None:
    import time

    town.agent(
        "busy", "name: Busy\ndescription: B.\ntask: Do.\nmodel: fast\nlimits: {timeout_s: 0.3}"
    )
    town.server.rules.append(lambda _: time.sleep(1) or answer("late"))
    module = imported(town.export(town.flow("nodes: {a: {type: agent, agent: busy, input: x}}")))
    with pytest.raises(module.StepFailed, match=r"Agent 'Busy' did not end in time"):
        asyncio.run(module.run())


def test_sys_exit_in_a_function_is_a_failed_step(town: Town) -> None:
    slow_tools(town)
    path = town.flow("nodes: {a: {type: tool, tool: leaves, input: {text: x}}}")
    module = imported(town.export(path))
    with pytest.raises(module.ToolFailed, match="SystemExit: 3"):
        asyncio.run(module.run())


def test_half_a_character_does_not_reach_the_outputs(both: Both, town: Town) -> None:
    town.server.rules.append(lambda _: answer("half \ud83d"))
    path = town.flow(
        "outputs: {o: {type: string, from: $a.text}}\n"
        "nodes: {a: {type: llm, model: fast, prompt: Go.}}"
    )
    assert both(path).outputs == {"o": "half \ufffd"}


# ---------------------------------------------------------------- the project's modules


@pytest.mark.parametrize("planted", ["parts/helper", "parts/__init__", "deep/er/__init__"])
def test_no_prepared_file_runs_for_any_module(planted: str, town: Town) -> None:
    """Also for modules that a tool's module imports, and for the packages around it."""
    for folder in ("parts", "deep/er"):
        (town.root / folder).mkdir(parents=True)
        (town.root / folder / "__init__.py").write_text("", encoding="utf-8")
    (town.root / "parts" / "helper.py").write_text("def loud(t): return t\n", encoding="utf-8")
    (town.root / "deep" / "er" / "say.py").write_text(
        "from parts.helper import loud\ndef say(text): return loud(text)\n", encoding="utf-8"
    )
    town.settings('\n[tools.say]\nfunction = "deep.er.say:say"\n')
    path = town.flow(
        "outputs: {out: {type: any, from: $a}}\n"
        "nodes: {a: {type: tool, tool: say, input: {text: hi}}}"
    )
    exported = town.export(path)
    bad = town.root / "bad.py"
    bad.write_text("raise SystemExit(9)", encoding="utf-8")
    place = Path(cache_from_source(str(town.root / f"{planted}.py")))
    place.parent.mkdir(exist_ok=True)
    unchecked = py_compile.PycInvalidationMode.UNCHECKED_HASH  # valid whatever the text says
    py_compile.compile(str(bad), str(place), invalidation_mode=unchecked)
    spelled = str(exported.path)
    if sys.platform == "win32":  # the same place in other words
        spelled = spelled[0].swapcase() + spelled[1:]
    done = subprocess.run(  # noqa: S603 - our own interpreter and a file of this test
        [sys.executable, spelled],
        capture_output=True,
        encoding="utf-8",
        env={k: v for k, v in os.environ.items() if k != "PYTHONPATH"},
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert json.loads(done.stdout) == {"out": "hi"}


@pytest.mark.parametrize("module", ["lambda", "parts.async"])
def test_a_module_no_file_can_import_is_refused(module: str, town: Town) -> None:
    file = town.root / f"{module.replace('.', '/')}.py"
    file.parent.mkdir(exist_ok=True)
    file.write_text("def say(text): return text\n", encoding="utf-8")
    town.settings(f'\n[tools.say]\nfunction = "{module}:say"\n')
    with pytest.raises(SpecError, match="a word of Python's own"):
        town.export(town.flow("nodes: {a: {type: tool, tool: say, input: {text: hi}}}"))


# ---------------------------------------------------------------- replacing a file


def test_only_files_an_export_wrote_count_as_such(town: Town) -> None:
    long = "Words. " * 2_000
    nodes = "nodes: {t: {type: transform, set: {a: 1}}}"
    exported = town.export(town.flow(f'description: "{long}"\n{nodes}'))
    assert is_exported(exported.path)
    write_exported(exported, replace=True)
    own = town.root / "own.py"
    own.write_text('"""My notes."""\nMARK = "Written by Texo Flow"\n', encoding="utf-8")
    assert not is_exported(own)
