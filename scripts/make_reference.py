"""Write guide/cli.md and guide/file-format.md from the code: python scripts/make_reference.py

The types, defaults and limits come from the file models (their JSON Schema) and the commands from
the command line itself. Only the one-line explanations are written here; a test fails when a field
has none, or when the pages are not up to date.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import typer.main

from texoflow.cli import app
from texoflow.project import ProjectConfig
from texoflow.spec import AgentSpec, FlowSpec
from texoflow.spec.nodes import NODE_CLASSES, NodeBase
from texoflow.spec.tests import FlowTests

GUIDE = Path(__file__).parents[1] / "guide"
NOTE = (
    "<!-- Written by scripts/make_reference.py. Change the code or that script, not this page. -->"
)
ANY = "value"

ABOUT = {
    # workflow
    "FlowSpec.version": "The file format version.",
    "FlowSpec.name": "The workflow's name. Use the same name for the file.",
    "FlowSpec.description": "One sentence about what it does.",
    "FlowSpec.inputs": "What `run()` takes, by name.",
    "FlowSpec.outputs": "What a run returns, by name.",
    "FlowSpec.nodes": "The steps, by id.",
    "FlowSpec.edges": "Pairs of step ids: the second runs after the first.",
    "FlowSpec.limits": "Caps on a whole run.",
    "FlowSpec.permissions": "What the steps may reach.",
    "FlowSpec.accept_risk": "`trifecta: <reason>` turns that error into a warning.",
    # steps
    "NodeBase.type": "The kind of step.",
    "NodeBase.description": "A note for people; the Studio shows it.",
    "NodeBase.retry": "Try again after a failure that may pass.",
    "NodeBase.timeout_s": "Stop the step after this many seconds.",
    "AgentNode.agent": "An agent's id, or a whole agent written here.",
    "AgentNode.input": "What the agent gets.",
    "AgentNode.task": "Replaces the agent's task in this step only.",
    "AgentNode.tools": "A shorter list than the agent's own tools.",
    "AgentNode.limits": "Tighter limits than the agent's own.",
    "AgentNode.fallback_model": "The model to use if the first one fails.",
    "RouterNode.agents": "The agents to choose from.",
    "RouterNode.input": "What the chosen agent gets.",
    "RouterNode.model": "The model that chooses when no rule fits (default: the alias `fast`).",
    "RouterNode.rules": "Conditions tried in order, before any model is asked.",
    "RouterNode.default": "The agent to use when no rule fits, instead of asking a model.",
    "RouterRule.when": "A condition.",
    "RouterRule.agent": "The agent to use when it is true.",
    "ParallelNode.input": "A value to pass on, read as `$<this step>`.",
    "MergeNode.mode": "`object` gives `{step id: output}`, `list` a list in edge order.",
    "LoopNode.input": "Values the steps inside read as `$loop.input.<field>`.",
    "LoopNode.max_rounds": "The most rounds to run.",
    "LoopNode.until": "A condition checked after each round; the loop ends when it is true.",
    "LoopNode.nodes": "The steps of one round.",
    "LoopNode.edges": "Their order.",
    "LlmNode.model": "A model alias from `texo.toml`.",
    "LlmNode.prompt": "The prompt, or a file such as `prompts/classify.md`.",
    "LlmNode.system": "A system prompt, or a file.",
    "LlmNode.input": "Added after the prompt, or used by `{{ name }}` in it.",
    "LlmNode.output_schema": "The fields the answer must have. Without it the output is `{text}`.",
    "LlmNode.temperature": "Left out for models that do not take it.",
    "LlmNode.fallback_model": "The model to use if the first one fails.",
    "ToolNode.tool": "A tool from `texo.toml`.",
    "ToolNode.input": "The arguments, by name.",
    "HttpNode.method": "The request method.",
    "HttpNode.url": "A fixed address, starting with `https://`.",
    "HttpNode.query": "Query parameters, by name.",
    "HttpNode.headers": "Fixed headers. Keys and tokens are refused here; use `auth`.",
    "HttpNode.body": "Sent as JSON.",
    "HttpNode.auth": "Sends a stored secret with the request.",
    "HttpNode.response": "Read the answer as JSON or as text.",
    "HttpNode.max_bytes": "The largest answer to accept. A step's result holds 10,000,000 at most.",
    "HttpAuth.secret": "The secret's name.",
    "HttpAuth.scheme": "`bearer` sends `Bearer <secret>`, `header` the secret alone.",
    "HttpAuth.header": "The header to send it in.",
    "BranchNode.cases": "Tried in order; the first true one wins.",
    "BranchNode.default": "The step to go to when none is true.",
    "BranchCase.when": "A condition.",
    "BranchCase.goto": "The step to go to. It needs an edge from this step.",
    "MapNode.over": "A reference to a list.",
    "MapNode.node": "The step to run for each item, which it reads as `$item`.",
    "MapNode.concurrency": "How many run at the same time.",
    "MapNode.max_items": "A longer list is an error.",
    "TransformNode.input": "Values for the template.",
    "TransformNode.template": "Text with `{{ name }}`; the output is `{text}`.",
    "TransformNode.set": "Named values, which are the output.",
    "HumanApprovalNode.input": "The value the person sees and approves.",
    "HumanApprovalNode.message": "The question to ask.",
    "HumanApprovalNode.on_reject": "`stop` ends the run. `continue` passes on `approved: false`.",
    "OutputNode.values": "Workflow outputs, by name.",
    # shared
    "FieldSpec.type": "Taken from `enum`, `items` or `properties` when left out.",
    "FieldSpec.description": "Shown to people, and to models that fill the field in.",
    "FieldSpec.enum": "The only values allowed.",
    "FieldSpec.items": "For arrays: the type of each item.",
    "FieldSpec.properties": "For objects: the fields.",
    "FieldSpec.required": "Whether it must be there.",
    "FieldSpec.default": "The value when it is left out (for an output: when its step was).",
    "FieldSpec.trust": "`untrusted` for content written by somebody else.",
    "FieldSpec.sensitivity": "`private` for data that must not leak.",
    "OutputSpec.from": "The reference that gives the output its value.",
    "Limits.max_steps": "Model calls. An agent has 8 unless it says otherwise.",
    "Limits.max_cost_usd": "Spending in US dollars. 0 allows only models that cost nothing.",
    "Limits.timeout_s": "Seconds. The time a person takes to answer an approval does not count.",
    "Limits.max_delegations": "Hand-offs from one agent to another. An agent has 4 "
    "unless it says otherwise, and they go at most 3 agents deep.",
    "Permissions.network": "Hosts, such as `api.example.com` or `*.example.com`.",
    "Permissions.private_network": "Let those hosts be private or local addresses.",
    "Permissions.files": "Files in the project.",
    "Permissions.secrets": "Names of stored secrets, the model provider's included.",
    "FilePermissions.read": "Paths or patterns such as `data` or `notes/*.md`.",
    "FilePermissions.write": "The same; writing allows reading too.",
    "Retry.attempts": "How many times to try in all.",
    "Retry.backoff_s": "Seconds before the second try; it doubles each time.",
    # agent
    "AgentSpec.version": "The file format version.",
    "AgentSpec.id": "The same as the file name: `agents/<id>.agent.yaml`.",
    "AgentBody.name": "The name people see.",
    "AgentBody.description": "What the agent is good at. Routers read it to choose an agent.",
    "AgentBody.task": "The job it does each time.",
    "AgentBody.instructions": "The system prompt, or a file such as `prompts/researcher.md`.",
    "AgentBody.model": "A model alias from `texo.toml`.",
    "AgentBody.tools": "The only tools it may use.",
    "AgentBody.delegates": "Other agents it may hand work to.",
    "AgentBody.skills": "Folders in `.agents/skills/` with instructions that it loads when its "
    "work calls for them.",
    "AgentBody.input_schema": "The fields it needs. Without it, it takes any input.",
    "AgentBody.output_schema": "The fields it answers with. Without it the output is `{text}`.",
    "AgentBody.limits": "Caps on one use of the agent.",
    "AgentBody.permissions": "What it may reach. The workflow has to allow it too.",
    "AgentBody.color": "Its colour in the Studio.",
    "AgentBody.icon": "Its icon in the Studio. Without one, the Studio picks one that fits.",
    # tests
    "FlowTests.version": "The file format version.",
    "FlowTests.flow": "The workflow to test. Without it, the one the file is named after.",
    "FlowTests.tools": "What a tool gives back in these tests, by its name, instead of being "
    "called. Tools of MCP servers need one: tests start no servers.",
    "FlowTests.recording": "A file next to this one. Without it, `<flow>.recording.json`.",
    "FlowTests.cases": "The cases, run one by one.",
    "TestCase.name": "What the case shows.",
    "TestCase.inputs": "The workflow's inputs.",
    "TestCase.approve": "Answers every approval. Left out, the run stays paused.",
    "TestCase.expect": "What must come out.",
    "Expect.status": "How the run must end.",
    "Expect.outputs": "Exact values, or `{contains: some text}`.",
    "Expect.error_contains": "Text that must be in the error.",
    # texo.toml
    "ProjectConfig.project": "About the project.",
    "ProjectConfig.providers": "Where models run, by a name you choose.",
    "ProjectConfig.models": "Your names for models, each as `provider:model`.",
    "ProjectConfig.tools": "Python functions that agents and steps may call.",
    "ProjectConfig.mcp": "MCP servers whose tools the project uses.",
    "ProjectConfig.limits": "Spending caps for the whole project.",
    "ProjectConfig.prices": "Your own prices, by `provider:model`.",
    "ProjectInfo.name": "The project's name.",
    "ProviderConfig.kind": "`openai_compat` is OpenAI, and every server that speaks its API.",
    "ProviderConfig.base_url": "The server. Left out, the vendor's own.",
    "ProviderConfig.api": "Which of its two APIs OpenAI is asked through. Left out, `responses`. "
    "Only for OpenAI itself.",
    "ProviderConfig.api_key": "`secret:<name>`, never the key itself.",
    "ProviderConfig.timeout_s": "Seconds to wait for an answer.",
    "ToolConfig.function": "`module:function`, such as `tools:search` in `tools.py`.",
    "ToolConfig.mcp": "`server:tool`, for a tool of an MCP server. Instead of `function`.",
    "ToolConfig.description": "What it does. Models read it. For the tool of a server, the "
    "server's own unless you write one.",
    "ToolConfig.input_schema": "Its arguments; `{}` if it takes none. Without it, any are passed "
    "on, and a model has to guess them.",
    "ToolConfig.output_schema": "The fields it returns; checked at run time.",
    "ToolConfig.output_trust": "`untrusted` if it returns web, email or file content.",
    "ToolConfig.reads_private": "It reads private data or a secret.",
    "ToolConfig.outbound": "It can send data out.",
    "ToolConfig.installed": "Allow a function of an installed package.",
    "McpConfig.command": "The program and its arguments. `{project}` is the project's folder, "
    "`{python}` the Python that runs Texo Flow. Either this or `url`.",
    "McpConfig.url": "The address of a service, for servers that are not on this computer.",
    "McpConfig.env": "Variables for the program. `secret:<name>` for keys.",
    "McpConfig.token": "`secret:<name>`, sent to `url` as a bearer token.",
    "McpConfig.token_header": "The header for the token, if the service wants another one.",
    "McpConfig.timeout_s": "Seconds one call may take.",
    "McpConfig.data": "Files and folders of the project that the program reads or changes, and "
    "never runs, as `{project}/...`. Changes in them do not ask for trust again.",
    "ProjectLimits.max_cost_usd_per_run": "Spending of one run, in US dollars; 0 as above.",
    "ProjectLimits.max_cost_usd_per_day": "Spending since midnight, all runs together; 0 as above.",
    "PriceConfig.input": "US dollars for a million input tokens.",
    "PriceConfig.output": "US dollars for a million output tokens.",
}

STEP_OUTPUT = {
    "agent": "`{text}`, or the fields of the agent's `output_schema`.",
    "router": "What the chosen agent returns.",
    "parallel": "Its `input`.",
    "merge": "The outputs of the steps before it.",
    "loop": "The outputs of the last round by step id, and `rounds`.",
    "llm": "`{text}`, or the fields of `output_schema`.",
    "tool": "What the function returns.",
    "http": "`{status, headers, body}`.",
    "branch": "`{goto}`: the id of the step it chose.",
    "map": "A list with the output for each item, in order.",
    "transform": "`{text}` with `template`, the named values with `set`.",
    "human_approval": "`{approved, value}`, and `note` if the person wrote one. Without one, "
    "`$step.note` is empty.",
    "input": "The workflow's inputs.",
    "output": "The values it sets.",
}


def _kind(schema: dict[str, Any]) -> str:  # noqa: PLR0911 - one return per kind of type
    """A field's type in a few words, with links to the tables for its parts."""
    options = [o for o in schema.get("anyOf", []) if o.get("type") != "null"]
    if options:
        return " or ".join(dict.fromkeys(_kind(o) for o in options))
    if "$ref" in schema:
        name = schema["$ref"].rsplit("/", 1)[-1]
        return LINKS.get(name, ANY)
    if "const" in schema:
        return f"`{schema['const']}`"
    if "enum" in schema:
        return ", ".join(f"`{v}`" for v in schema["enum"])
    if "oneOf" in schema:
        return "[step](#steps)"
    kind = schema.get("type")
    if kind == "array" and "anyOf" in schema.get("items", {}):
        return "list of values"
    if kind == "array":
        if "prefixItems" in schema:
            return "pair of ids"
        return f"list of {_kind(schema['items'])}" if schema.get("items") else "list"
    if kind == "object":
        inner = schema.get("additionalProperties") or next(
            iter(schema.get("patternProperties", {}).values()), None
        )
        return f"{_kind(inner)} by name" if isinstance(inner, dict) else "values by name"
    words = {"string": "text", "boolean": "true or false", "integer": "whole number"}
    return words.get(str(kind), str(kind) if kind else ANY)


def _limits(schema: dict[str, Any]) -> str:
    """Bounds such as "1 to 50"."""
    for part in (schema, *schema.get("anyOf", [])):
        low = part.get("minimum", part.get("exclusiveMinimum"))
        high = part.get("maximum")
        if low is None and high is None:
            continue
        if high is None:
            return f"{low:,g} or more"
        above = "above " if "exclusiveMinimum" in part else ""
        return f"{above}{low:,g} to {high:,.0f}" if high >= 1e6 else f"{above}{low:g} to {high:,g}"
    return ""


LINKS = {
    "FieldSpec": "[field](#fields)",
    "OutputSpec": "[output](#fields)",
    "Limits": "[limits](#limits)",
    "Permissions": "[permissions](#permissions)",
    "FilePermissions": "[file permissions](#permissions)",
    "Retry": "[retry](#retry)",
    "AgentBody": "[agent](#agent-file)",
    "HttpAuth": "[auth](#http)",
    "RouterRule": "[rule](#router)",
    "BranchCase": "[case](#branch)",
    "TestCase": "[case](#test-file)",
    "Expect": "[expect](#test-file)",
    "ProjectInfo": "[project](#texotoml)",
    "ProviderConfig": "[provider](#texotoml)",
    "ToolConfig": "[tool](#texotoml)",
    "McpConfig": "[server](#texotoml)",
    "ProjectLimits": "[limits](#texotoml)",
    "PriceConfig": "[price](#texotoml)",
}


FIRST = ("version", "id")


def _about(model: type[Any], name: str) -> str:
    """The explanation of a field, from the model or the one it extends."""
    for owner in model.__mro__:
        text = ABOUT.get(f"{owner.__name__}.{name}")
        if text:
            return text
    raise SystemExit(f"scripts/make_reference.py: write an explanation for {model.__name__}.{name}")


def table(model: type[Any], *, leave_out: tuple[str, ...] = ()) -> str:
    schema = model.model_json_schema(by_alias=True)
    if "$ref" in schema:  # a model that can hold itself, such as a loop
        schema = schema["$defs"][schema["$ref"].rsplit("/", 1)[-1]]
    required = schema.get("required", [])
    rows = ["| Field | Type | Default | What it is |", "| --- | --- | --- | --- |"]
    fields = schema["properties"]
    for name in sorted(fields, key=lambda n: FIRST.index(n) if n in FIRST else len(FIRST)):
        field = fields[name]
        if name in leave_out:
            continue
        kind, limits = _kind(field), _limits(field)
        default = field.get("default")
        if name in required:
            shown = "required"
        elif default is None or default in ({}, [], "") or "$ref" in field:
            shown = ""
        else:
            shown = f"`{json.dumps(default)}`".replace('"', "")
        rows.append(
            f"| `{name}` | {kind}{f', {limits}' if limits else ''} | {shown} "
            f"| {_about(model, name)} |"
        )
    return "\n".join(rows)


def _part(model: type[Any], name: str) -> type[Any]:
    """A model used by another one, by its class name."""
    import importlib  # noqa: PLC0415

    module = importlib.import_module(model.__module__)
    found: type[Any] = getattr(module, name)
    return found


def file_format() -> str:
    from texoflow.spec.common import FilePermissions, Limits, Permissions, Retry  # noqa: PLC0415
    from texoflow.spec.fields import FieldSpec, OutputSpec  # noqa: PLC0415

    out = [
        NOTE,
        "# File format reference",
        "Four kinds of file make a project. All are text, and an unknown field is an error, so a "
        "typing mistake is never silently ignored.",
        "| File | What it holds |\n| --- | --- |\n"
        "| `workflows/<name>.flow.yaml` | [A workflow](#workflow-file) |\n"
        "| `agents/<id>.agent.yaml` | [An agent](#agent-file) |\n"
        "| `workflows/<name>.test.yaml` | [Tests for a workflow](#test-file) |\n"
        "| `texo.toml` | [Models, tools and limits of the project](#texotoml) |",
        "The Studio also keeps `workflows/<name>.layout.json`, which only says where steps are "
        "drawn.",
        "YAML files may be 256 KiB long and nest 64 levels deep. Anchors, aliases, merge keys and "
        "tags are refused. Ids start with a letter and use letters, digits and `_`.",
        "## Workflow file",
        table(FlowSpec),
        "## Steps",
        "Every step has a `type`, and these fields if you want them:",
        table(NodeBase),
    ]
    for kind, model in NODE_CLASSES.items():
        doc = " ".join((model.__doc__ or "").split()).replace("``", "`")
        out += [f"### {kind}", f"{doc}\n\nOutput: {STEP_OUTPUT[kind]}"]
        own = [n for n in model.model_fields if n not in {*NodeBase.model_fields, "type"}]
        if own:
            out.append(table(model, leave_out=(*NodeBase.model_fields, "type")))
        for extra in {"router": ["RouterRule"], "http": ["HttpAuth"], "branch": ["BranchCase"]}.get(
            kind, []
        ):
            out += [f"Each {LINKS[extra].split(']')[0][1:]}:", table(_part(model, extra))]
    out += [
        "## References",
        "A value that starts with `$` is read from somewhere else when the step runs. Write `$$` "
        "for text that starts with a dollar sign.",
        "| Reference | Value |\n| --- | --- |\n"
        "| `$inputs.ticket` | An input of the workflow |\n"
        "| `$classify` | Everything the step `classify` returned |\n"
        "| `$classify.category` | One field of it. `$search.results.0` is the first of a list |\n"
        "| `$item` | Inside `map`: the item at hand |\n"
        "| `$loop.round`, `$loop.input.<field>` | Inside `loop`: the round, counted from 1, and "
        "the loop's input |\n"
        "| `$loop.last.<step>.<field>` | Inside `loop`: the round before (empty in the first) |",
        "A step can only read from steps that run before it.",
        "## Conditions",
        "`when` and `until` take a small, safe expression language: `==`, `!=`, `<`, `<=`, `>`, "
        "`>=`, `in`, `not in`, `and`, `or`, `not`, references, text in quotes, numbers, `true`, "
        "`false`, `null` and lists. There are no function calls.",
        '```yaml\nwhen: $classify.category in ["billing", "refund"] and not $classify.urgent\n```',
        "## Fields",
        "Inputs, outputs and schemas describe their values with these. `{type: string}` is enough "
        "for most.",
        table(FieldSpec),
        "An output of a workflow has one field more:",
        table(OutputSpec, leave_out=tuple(FieldSpec.model_fields)),
        "## Limits",
        "A smaller number is always stricter, and the strictest limit that applies wins.",
        table(Limits),
        "## Permissions",
        "Anything not listed is blocked when the step runs.",
        table(Permissions),
        table(FilePermissions),
        "## Retry",
        table(Retry),
        "## Agent file",
        table(AgentSpec),
        "## Test file",
        table(FlowTests),
        "Each case:",
        table(_part(FlowTests, "TestCase")),
        "What a case expects:",
        table(_part(FlowTests, "Expect")),
        "## texo.toml",
        table(ProjectConfig),
    ]
    for title, name in (
        ("`[project]`", "ProjectInfo"),
        ("`[providers.<name>]`", "ProviderConfig"),
        ("`[tools.<name>]`", "ToolConfig"),
        ("`[mcp.<name>]`", "McpConfig"),
        ("`[limits]`", "ProjectLimits"),
        ('`[prices."<provider>:<model>"]`', "PriceConfig"),
    ):
        out += [f"### {title}", table(_part(ProjectConfig, name))]
    return "\n\n".join(out) + "\n"


def _commands(group: Any, name: str) -> Iterator[tuple[str, Any]]:
    for key, command in group.commands.items():
        if hasattr(command, "commands"):
            yield from _commands(command, f"{name} {key}")
        else:
            yield f"{name} {key}", command


RUN_JSON = """With `--json`, the command prints one object with these fields:

| Field | |
| --- | --- |
| `run_id` | The id for `--resume`. |
| `status` | `completed`, `paused`, `rejected` or `failed`. |
| `outputs` | The outputs by name. Empty unless the run is completed. |
| `cost_usd` | What the whole run has cost, with the parts before a `--resume`. |
| `duration_s` | How long this command worked on it, in seconds. |
| `error` | What went wrong and how to fix it, or `null`. |
| `pending` | The approvals it waits for: `node` (the step), `message`, `value` and `seal`. |

An answer without `--seal` answers nothing: `error` says so, and `outputs`, `cost_usd` and
`duration_s` are left out. A run that cannot start, for example because an input is missing, prints
no JSON. The message is on the error output, and the exit code is 1."""


def cli() -> str:
    root: Any = typer.main.get_command(app)
    out = [
        NOTE,
        "# Command line reference",
        "Commands look for `texo.toml` in the current folder and the folders above it. "
        "`texo --version` shows the version, and `--help` works on every command.",
        "| Exit code | Meaning |\n| --- | --- |\n| 0 | Done |\n"
        "| 1 | It failed, was rejected, or found problems |\n| 2 | The command was typed wrong |\n"
        "| 3 | The run is paused and waits for an approval |",
        "Output is plain text when it is piped or when `NO_COLOR` is set.",
    ]
    for name, command in _commands(root, "texo"):
        arguments = [p for p in command.params if p.param_type_name == "argument"]
        options = [p for p in command.params if p.param_type_name == "option"]
        shown = " ".join(
            f"<{a.name}>" if a.required else f"[{a.name}{'...' if a.nargs == -1 else ''}]"
            for a in arguments
        )
        usage = " ".join(filter(None, [name, shown, "[options]" if options else ""]))
        help_text = " ".join((command.help or "").split())
        out += [f"## {name}", help_text, f"```\n{usage}\n```"]
        rows = [(f"`{a.name}`", a.help or "") for a in arguments]
        rows += [
            (", ".join(f"`{o}`" for o in (*p.opts, *p.secondary_opts)), p.help or "")
            for p in options
        ]
        if rows:
            body = "\n".join(f"| {left} | {' '.join(right.split())} |" for left, right in rows)
            out.append(f"| | |\n| --- | --- |\n{body}")
        if name == "texo run":
            out.append(RUN_JSON)
    return "\n\n".join(out) + "\n"


PAGES = {"cli.md": cli, "file-format.md": file_format}


def main() -> None:
    GUIDE.mkdir(exist_ok=True)
    for name, page in PAGES.items():
        (GUIDE / name).write_text(page(), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
