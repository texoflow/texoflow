"""What each ``texo`` command does. ``texoflow.cli`` only parses options and calls these.

Every function returns the process exit code: 0 ok, 1 problems found or the run failed,
3 the run is paused waiting for a person.
"""

from __future__ import annotations

import json
import re
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING, Any

from texoflow.cli import output as out
from texoflow.cli.output import escape, framed
from texoflow.errors import SpecError, TexoError
from texoflow.project import Project
from texoflow.security.redact import redact
from texoflow.spec.yamlio import AGENT_SUFFIX, FLOW_SUFFIX

if TYPE_CHECKING:
    from texoflow.errors import Diagnostic
    from texoflow.providers.base import ChatRequest, ChatResponse
    from texoflow.runtime.context import ApprovalRequest
    from texoflow.spec.fields import FieldSpec
    from texoflow.spec.schema import SchemaKind
    from texoflow.workflow import RunResult

EXIT_OK, EXIT_PROBLEMS, EXIT_PAUSED = 0, 1, 3
SEAL_SHOWN = 16
STUDIO_PACKAGES = frozenset({"starlette", "uvicorn", "watchfiles", "anyio"})
Approver = Callable[["ApprovalRequest"], bool]


# ---------------------------------------------------------------------- shared helpers


def find_project(start: Path | None = None) -> Project:
    return Project.find(start or Path.cwd())


def flow_files(project: Project) -> list[Path]:
    folder = project.root / "workflows"
    return sorted(folder.glob(f"*{FLOW_SUFFIX}")) if folder.is_dir() else []


def resolve_flow(name: str, project: Project | None = None) -> Path:
    """A flow by name (``support_triage``) or by path (``workflows/x.flow.yaml``)."""
    if name.endswith(FLOW_SUFFIX) or "/" in name or "\\" in name:
        path = Path(name)
        if not path.is_file():
            raise TexoError(f"There is no file '{name}'.", "Check the path.", code="no_flow")
        return path
    project = project or find_project()
    path = project.root / "workflows" / f"{name}{FLOW_SUFFIX}"
    if not path.is_file():
        known = [p.name.removesuffix(FLOW_SUFFIX) for p in flow_files(project)]
        hint = f"Workflows here: {', '.join(known)}." if known else "There are no workflows yet."
        raise TexoError(
            f"There is no workflow named '{name}' in {project.root.name}/workflows.",
            f"{hint} Create one with 'texo init --template <name>' or in the Studio.",
            code="no_flow",
        )
    return path


def parse_inputs(
    pairs: Sequence[str], fields: dict[str, FieldSpec], input_file: Path | None = None
) -> dict[str, Any]:
    """``-i name=value`` pairs: text for string inputs, JSON for every other type."""
    values: dict[str, Any] = {}
    if input_file is not None:
        try:
            # Bytes, so that json tells UTF-8 and UTF-16 apart: Windows PowerShell writes both.
            loaded = json.loads(input_file.read_bytes())
        except (OSError, ValueError, RecursionError) as exc:
            raise TexoError(
                f"Could not read inputs from '{input_file}': {exc}.",
                'The file must hold one JSON object, like {"ticket": "..."}.',
                code="bad_input",
            ) from None
        if not isinstance(loaded, dict):
            raise TexoError(
                f"'{input_file}' does not hold a JSON object.",
                'Write it like {"ticket": "..."}.',
                code="bad_input",
            )
        values.update(loaded)
    for pair in pairs:
        name, sep, raw = pair.partition("=")
        name = name.strip()
        if not sep or not name:
            raise TexoError(
                f"'{pair}' is not name=value.",
                "Pass inputs like -i ticket='My invoice is wrong'.",
                code="bad_input",
            )
        spec = fields.get(name)
        kind = "string" if spec is None else spec.kind
        # An input that says nothing about its type takes the text as it is.
        if spec is None or kind == "string" or (kind == "any" and spec.type is None):
            values[name] = _choice(raw, spec.enum) if spec is not None and spec.enum else raw
            continue
        try:
            values[name] = json.loads(raw)
        except json.JSONDecodeError:
            raise TexoError(
                f"Input '{name}' has type {kind}, but '{raw[:40]}' is not valid JSON.",
                f"Write it as JSON, like -i {name}=10 or -i {name}='[1, 2]'.",
                code="bad_input",
            ) from None
    return values


def _choice(raw: str, choices: Sequence[Any]) -> Any:
    """The one of ``choices`` that ``raw`` stands for: 1 in ``[auto, 1]``, not the text "1"."""
    if raw not in choices:
        with suppress(ValueError, RecursionError):
            value = json.loads(raw)
            # In Python True == 1: the types have to be the same too.
            if any(value == choice and type(value) is type(choice) for choice in choices):
                return value
    return raw


def ask_in_terminal(request: ApprovalRequest) -> bool:
    import typer  # noqa: PLC0415

    out.say()
    out.status("approve?", "running", _one_line(request.message))
    out.say(f"[muted]node '{escape(request.node)}' would pass on:[/muted]")
    out.say(framed(_value_text(request.value)))
    return bool(typer.confirm("Approve", default=False))


def fixed_answer(approved: bool) -> Approver:
    """Answers every approval the same way, for ``--approve`` and ``--reject``."""

    def answer(request: ApprovalRequest) -> bool:
        word = "approved" if approved else "rejected"
        out.status(
            word,
            "ok" if approved else "error",
            f"'{escape(request.node)}' (from the command line)",
            stderr=True,  # stdout may be --json
        )
        return approved

    return answer


def approver(approve: bool | None) -> Approver | None:
    """--approve / --reject decide every approval; otherwise ask when a person is there."""
    if approve is not None:
        return fixed_answer(approve)
    if sys.stdin.isatty() and sys.stdout.isatty():
        return ask_in_terminal
    return None


def plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def _value_text(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, indent=2)


def _one_line(message: str) -> str:
    """A message from the workflow file, which must not look like several lines of ours."""
    return escape(" ".join(message.split()))


def _show_waiting(flow: str, pending: Sequence[ApprovalRequest], hint: str | None = None) -> None:
    """What each approval would let through, and the command that answers for exactly that."""
    for request in pending:
        out.say(f"Waiting for a person at '{escape(request.node)}': {_one_line(request.message)}")
        out.say("[muted]It would pass on:[/muted]")
        out.say(framed(_value_text(request.value)))
        if hint is None:
            command = (
                f"texo run {_argument(flow)} --resume {request.run_id} --approve "
                f"--seal {request.seal[:SEAL_SHOWN]}"
            )
            out.say(f"[muted]Answer with: {escape(command)} (or --reject)[/muted]")
    if hint is not None:
        out.say(f"[muted]{escape(hint)}[/muted]")


def _argument(name: str, instead: str = "<name>") -> str:
    """``name`` as part of a command to copy, or ``instead`` if a shell could read more into it.

    Names come from files, which may be somebody else's, and shells differ in how they quote.
    """
    if name.startswith("-") or not re.fullmatch(r"[\w ./\\:-]+", name):
        return instead
    return f'"{name}"' if " " in name else name


def _pending_data(pending: Sequence[ApprovalRequest]) -> list[dict[str, Any]]:
    return [
        {"node": p.node, "message": p.message, "value": p.value, "seal": p.seal} for p in pending
    ]


def _print_json(data: dict[str, Any]) -> None:
    # ASCII-escaped: control codes in model output cannot reach the terminal.
    sys.stdout.write(json.dumps(data, ensure_ascii=True, indent=2, default=str) + "\n")


def report(result: RunResult, flow: str, *, as_json: bool, hint: str | None = None) -> int:
    """Show how a run ended. Returns the exit code."""
    if as_json:
        data = {
            "run_id": result.run_id,
            "status": result.status,
            "outputs": result.outputs,
            "cost_usd": result.cost_usd,
            "duration_s": result.duration_s,
            "error": result.error,
            "pending": _pending_data(result.pending),
        }
        _print_json(data)
    else:
        style = {"completed": "ok", "paused": "running"}.get(result.status, "error")
        out.status(
            result.status,
            style,
            f"{escape(flow)}  [muted]run {result.run_id}  "
            f"${result.cost_usd:.4f}  {result.duration_s:.1f} s[/muted]",
        )
        for name, value in result.outputs.items():
            out.say(f"[name]{escape(name)}[/name]: {escape(_value_text(value))}")
        if result.status == "paused":
            _show_waiting(flow, result.pending, hint)
        if result.error:
            out.say(escape(result.error), stderr=True)
        if result.status == "failed" and hint is None:
            command = f"texo run {_argument(flow)} --resume {result.run_id}"
            out.say(
                f"[muted]Finished steps are kept. Continue with: {escape(command)}[/muted]",
                stderr=True,
            )
    if result.status == "completed":
        return EXIT_OK
    return EXIT_PAUSED if result.status == "paused" else EXIT_PROBLEMS


# ---------------------------------------------------------------------- init / templates


def init(folder: Path, template_name: str | None) -> int:
    """``texo init``: a new project, with a template if one was named."""
    from texoflow.cli.scaffold import init_project, needed_inputs, template  # noqa: PLC0415

    written = init_project(folder, template_name)
    if written.created:
        out.status("created", "ok", ", ".join(escape(f) for f in written.created))
    if written.kept:
        out.status("kept", "muted", ", ".join(escape(f) for f in written.kept) + " (already there)")
    out.say()
    steps = []
    if folder.resolve() != Path.cwd().resolve():
        steps.append((f"cd {_argument(str(folder), '<folder>')}", "go to the project"))
    demo_name = f" {template_name}" if template_name else ""
    steps.append((f"texo run --demo{demo_name}", "try it on recorded answers: no key"))
    if template_name:
        given = "".join(f' -i {name}="..."' for name in needed_inputs(template_name))
        command = f"texo run {template(template_name).flow}{given}"
        steps.append((command, "run it on your own model (Ollama)"))
    steps.append(("texo lint", "check every workflow"))
    steps.append(("texo studio", "open the project in your browser"))
    width = max(len(command) for command, _ in steps) + 3
    out.say("Next:")
    for command, why in steps:
        out.say(f"  {escape(command.ljust(width))}[muted]{why}[/muted]")
    return EXIT_OK


def init_with_wizard(folder: Path, *, bare: bool, template_name: str) -> int:
    """Ask the offline wizard's questions, show its advice, and add the template if wanted."""
    import typer  # noqa: PLC0415

    from texoflow.advisor import QUESTIONS, recommend  # noqa: PLC0415
    from texoflow.cli.scaffold import DEFAULT_TEMPLATE, template  # noqa: PLC0415

    if bare or template_name != DEFAULT_TEMPLATE:
        raise TexoError(
            "--wizard chooses the template, so it cannot be combined with --bare or --template.",
            "Leave the other option out.",
            code="usage",
        )
    out.say("[muted]Three questions. Nothing is sent anywhere.[/muted]")
    answers: dict[str, str] = {}
    for question in QUESTIONS:
        out.say()
        out.say(escape(question.text))
        for number, option in enumerate(question.options, 1):
            out.say(f"  {number}  {escape(option.label)}")
        last = len(question.options)
        while question.id not in answers:
            written = typer.prompt(f"Choose 1 to {last}", type=str).strip()
            if written.isdecimal() and 1 <= int(written) <= last:
                answers[question.id] = question.options[int(written) - 1].value
            else:
                out.say(f"[error]Type a number from 1 to {last}.[/error]")
    advice = recommend(answers)
    info = template(advice.template)
    out.say()
    out.say(f"[accent]{escape(advice.pattern)}[/accent], with the template {escape(info.title)}")
    for line in advice.why:
        out.say(f"  {escape(line)}")
    out.say()
    if not typer.confirm(f"Add the template '{info.name}' to this project?", default=True):
        out.say("Nothing was written. See the others with: texo templates")
        return EXIT_OK
    code = init(folder, info.name)
    out.say()
    out.say("For your answers:")
    for line in advice.next:
        out.say(f"  {escape(line)}")
    return code


def list_templates() -> int:
    from texoflow.cli.scaffold import templates  # noqa: PLC0415

    out.table(["name", "description"], [[t.name, t.description] for t in templates().values()])
    out.say()
    out.say(
        "[muted]Use one with: texo init --template <name>, try it: texo run --demo <name>, "
        "or let three questions choose: texo init --wizard[/muted]"
    )
    return EXIT_OK


# ---------------------------------------------------------------------- run


def run(
    flow_name: str,
    *,
    inputs: Sequence[str],
    input_file: Path | None,
    approve: bool | None,
    resume: str | None,
    seal: str | None,
    note: str | None,
    record: Path | None,
    replay: Path | None,
    as_json: bool,
) -> int:
    """``texo run``: start a run, or go on with an earlier one (``--resume``)."""
    from texoflow.providers.fake import Replayer  # noqa: PLC0415
    from texoflow.workflow import load  # noqa: PLC0415

    path = resolve_flow(flow_name)
    flow = load(
        path,
        provider=Replayer(replay) if replay is not None else None,
        record=record,
    )
    # By path, it may be in another project, where its name alone would not be found.
    name = flow_name if flow_name.endswith(FLOW_SUFFIX) else path.name.removesuffix(FLOW_SUFFIX)
    # --approve/--reject answer only the approval the run waits at now; later ones are asked
    # in a terminal, or pause again.
    ask = approver(None)
    if resume is not None:
        if approve is not None and seal is None:
            waiting = flow.waiting(resume)
            if waiting:  # never answer for a value this person may not have seen
                said = "Nothing was answered: read the value first, then answer for it."
                if as_json:
                    data = {"run_id": resume, "status": "paused", "error": said}
                    _print_json({**data, "pending": _pending_data(waiting)})
                else:
                    out.status("paused", "running", said)
                    _show_waiting(name, waiting)
                return EXIT_PAUSED
        # An empty seal matches nothing, should an approval come up between the two looks.
        answered = None if approve is None else (seal or "")
        result = flow.resume(resume, approved=approve, seal=answered, note=note, approve=ask)
    else:
        result = flow.run(parse_inputs(inputs, flow.spec.inputs, input_file), approve=ask)
    return report(result, name, as_json=as_json)


def demo(template_name: str, *, inputs: Sequence[str], approve: bool | None, as_json: bool) -> int:
    """``texo demo``: a run with recorded answers, which needs no key and no project."""
    from texoflow.cli.scaffold import init_project, template  # noqa: PLC0415
    from texoflow.providers.fake import Replayer  # noqa: PLC0415
    from texoflow.workflow import load  # noqa: PLC0415

    info = template(template_name)
    with tempfile.TemporaryDirectory(prefix="texo-demo-") as tmp:
        root = Path(tmp) / info.name
        init_project(root, info.name)
        path = root / "workflows" / f"{info.flow}{FLOW_SUFFIX}"
        recording = root / "workflows" / f"{info.flow}.recording.json"
        flow = load(path, provider=Replayer(recording), checkpoints=False, secrets={})
        values = {**info.demo_inputs, **parse_inputs(inputs, flow.spec.inputs)}
        if not as_json:
            out.say(f"[accent]Demo[/accent]  {escape(info.title)}: {escape(info.description)}")
            out.say(
                "[muted]Model answers are replayed from a recording: no API key, no cost.[/muted]"
            )
            for key, value in values.items():
                out.say(f"[name]{escape(key)}[/name]: {escape(_value_text(value))}")
            out.say()
        result = flow.run(values, approve=approver(approve))
        hint = (
            "This demo stops here because a person must approve the reply. Run it in a "
            "terminal to answer, or add --approve or --reject."
        )
        return report(result, info.flow, as_json=as_json, hint=hint)


# ---------------------------------------------------------------------- lint


def lint(names: Sequence[str], *, as_json: bool = False) -> int:
    """``texo lint``: say what is wrong with the workflows, without running them."""
    project = find_project()
    paths = [resolve_flow(n, project) for n in names] if names else flow_files(project)
    # By their text, file included: every workflow reports the mistakes of the agents they share.
    found = list({d.render(): d for d in _problems(project, paths)}.values())
    errors, warnings = _count(found)
    if as_json:
        _print_problems(found, workflows=len(paths))
        return EXIT_PROBLEMS if errors else EXIT_OK
    for d in found:
        out.diagnostic(d)
    summary = ", ".join(
        [plural(len(paths), "workflow"), plural(errors, "error"), plural(warnings, "warning")]
    )
    if errors:
        out.status("failed", "error", summary)
        return EXIT_PROBLEMS
    out.status("ok", "ok", summary if paths else "no workflows yet (texo init --template hello)")
    return EXIT_OK


def lint_failed(error: TexoError) -> None:
    """``texo lint --json`` when it could not check at all: what is wrong, in the same form."""
    found = error.diagnostics if isinstance(error, SpecError) else [error.diagnostic]
    _print_problems(found, workflows=0)


def _problems(project: Project, paths: Sequence[Path]) -> Iterator[Diagnostic]:
    """Every problem in the project's agents and in these workflows."""
    from texoflow.compile import compile_document  # noqa: PLC0415
    from texoflow.spec.yamlio import load_flow  # noqa: PLC0415

    try:
        project.agents()
    except SpecError as exc:
        yield from exc.diagnostics
    for path in paths:
        try:
            yield from compile_document(load_flow(path), project).diagnostics
        except SpecError as exc:
            yield from exc.diagnostics


def _count(found: Sequence[Diagnostic]) -> tuple[int, int]:
    errors = sum(d.severity == "error" for d in found)
    return errors, len(found) - errors


def _print_problems(found: Sequence[Diagnostic], *, workflows: int) -> None:
    """What ``texo lint --json`` prints, whatever happened. Programs read it: keep the names."""
    errors, warnings = _count(found)
    problems = [
        {
            "file": None if d.file is None else redact(d.file.absolute().as_posix()),
            "line": d.line,
            "node": d.node,
            "severity": d.severity,
            "code": d.code,
            "message": d.message,
            "fix": d.fix,
        }
        for d in found
    ]
    _print_json(
        {
            "ok": not errors,
            "workflows": workflows,
            "errors": errors,
            "warnings": warnings,
            "diagnostics": problems,
        }
    )


# ---------------------------------------------------------------------- schema


def schema(kind: str) -> int:
    """``texo schema``: the JSON Schema of one kind of file."""
    from texoflow.spec.schema import json_schema  # noqa: PLC0415

    kinds: tuple[SchemaKind, ...] = ("flow", "agent", "test", "project")
    found = next((k for k in kinds if k == kind), None)
    if found is None:
        raise TexoError(
            f"There is no schema for '{kind}'.",
            "Use flow, agent, test, or project (which is texo.toml).",
            code="no_schema",
        )
    _print_json(json_schema(found))
    return EXIT_OK


# ---------------------------------------------------------------------- test


def test(names: Sequence[str]) -> int:
    """``texo test``: run the test files against recorded answers."""
    from texoflow.spec.tests import RECORDING_SUFFIX, TEST_SUFFIX  # noqa: PLC0415
    from texoflow.spec.yamlio import load_tests  # noqa: PLC0415

    project = find_project()
    folder = project.root / "workflows"
    files = sorted(folder.glob(f"*{TEST_SUFFIX}")) if folder.is_dir() else []
    if names:
        files, found = _tests_of(files, set(names))
        missing = set(names) - found
        if missing:  # a misspelled name in CI must not pass
            listed = ", ".join(f"'{name}'" for name in sorted(missing))
            raise TexoError(
                f"There are no tests for {listed}.",
                f"Check the spelling, or add workflows/<flow>{TEST_SUFFIX}.",
                code="no_tests",
            )
    if not files:
        out.status("ok", "muted", f"no tests found (add workflows/<flow>{TEST_SUFFIX})")
        return EXIT_OK
    passed = failed = 0
    for file in files:
        doc = load_tests(file)
        flow_name = doc.model.flow or file.name.removesuffix(TEST_SUFFIX)
        recording = file.parent / (doc.model.recording or f"{flow_name}{RECORDING_SUFFIX}")
        unrecorded = None if recording.is_file() else _Unrecorded(recording.name)
        for case in doc.model.cases:
            problems = _run_case(project, flow_name, unrecorded or recording, case, doc.model.tools)
            label = f"{escape(flow_name)} > {escape(case.name)}"
            if problems:
                failed += 1
                out.status("failed", "error", label)
                for problem in problems:
                    out.say(f"  {escape(problem)}")
            else:
                passed += 1
                out.status("ok", "ok", label)
        if unrecorded is not None and unrecorded.asked:
            out.status(
                "failed",
                "error",
                f"{escape(file.name)}: there is no recording {escape(recording.name)}",
            )
            out.say(
                f"[muted]  Fix: record one with: texo run {escape(_argument(flow_name))} --record "
                f"{escape(_argument(f'workflows/{recording.name}', '<file>'))}[/muted]"
            )
    summary = f"{passed} passed, {failed} failed"
    out.status("failed" if failed else "ok", "error" if failed else "ok", summary)
    return EXIT_PROBLEMS if failed else EXIT_OK


def _tests_of(files: Sequence[Path], wanted: set[str]) -> tuple[list[Path], set[str]]:
    """The test files with these names or of these workflows, and which of the names they are."""
    from texoflow.spec.tests import TEST_SUFFIX  # noqa: PLC0415
    from texoflow.spec.yamlio import load_tests  # noqa: PLC0415

    chosen: list[Path] = []
    found: set[str] = set()
    for file in files:
        called = {file.name.removesuffix(TEST_SUFFIX)} & wanted
        if not called:
            try:
                flow = load_tests(file).model.flow
                called = {flow} & wanted if flow is not None else set()
            except SpecError:
                out.status(
                    "note",
                    "warning",
                    f"{escape(file.name)} was left out: it has a mistake in it (see: texo test)",
                )
        if called:
            chosen.append(file)
            found |= called
    return chosen, found


class _Unrecorded:
    """Stands in for a recording that is not there: no harm until a step asks a model."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.asked = False

    async def complete(self, request: ChatRequest) -> ChatResponse:
        from texoflow.providers.base import ProviderError  # noqa: PLC0415

        self.asked = True
        raise ProviderError(
            f"There is no recording {self.name}.",
            "Make one with: texo run <flow> --record <file>",
        )


def _no_network() -> Any:
    import httpx  # noqa: PLC0415

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("texo test sends no real requests", request=request)

    return httpx.MockTransport(refuse)


def _tools_for_tests(project: Project, answers: dict[str, Any]) -> dict[str, Any]:
    """Functions that give the answers in the test file. Servers are never started for a test."""
    known = project.config.tools
    if unknown := sorted(set(answers) - set(known)):
        raise TexoError(
            f"The tests give an answer for the tool '{unknown[0]}', which is not registered.",
            f"Correct its name under tools. Known: {', '.join(known) or 'none'}.",
            code="unknown_tool",
        )

    def answer(name: str) -> Any:
        def tool(*unnamed: Any, **named: Any) -> Any:
            if name in answers:
                return answers[name]
            raise TexoError(
                f"Tests start no MCP servers, and the test file has no answer for '{name}'.",
                f"Add one: tools: {{{name}: {{text: ..., data: null}}}}",
                code="no_answer",
            )

        return tool

    return {name: answer(name) for name, tool in known.items() if name in answers or tool.mcp}


def _run_case(
    project: Project,
    flow_name: str,
    answers: Path | _Unrecorded,
    case: Any,
    tools: dict[str, Any],
) -> list[str]:
    """What is wrong with one test case; empty if it passed."""
    from texoflow.providers.fake import Replayer  # noqa: PLC0415
    from texoflow.spec.tests import matches  # noqa: PLC0415
    from texoflow.workflow import load  # noqa: PLC0415

    try:
        # Tests replay model answers and touch nothing real: no stored secrets, no requests.
        flow = load(
            resolve_flow(flow_name, project),
            project=project,
            provider=Replayer(answers) if isinstance(answers, Path) else answers,
            tools=_tools_for_tests(project, tools),
            checkpoints=False,
            secrets={},
            http_transport=_no_network(),
        )
        answer = None if case.approve is None else (lambda request: bool(case.approve))
        result = flow.run(case.inputs, approve=answer)
    except TexoError as exc:
        return [str(exc)]
    if isinstance(answers, _Unrecorded) and answers.asked:
        return [f"it asks a model, and there is no {answers.name}"]
    problems: list[str] = []
    expect = case.expect
    if result.status != expect.status:
        detail = f": {result.error}" if result.error else ""
        problems.append(f"status is {result.status}, expected {expect.status}{detail}")
    for name, wanted in expect.outputs.items():
        if name not in result.outputs:
            problems.append(f"output '{name}' is missing")
        elif not matches(wanted, result.outputs[name]):
            got = _value_text(result.outputs[name])
            problems.append(f"output '{name}' is {got[:200]!r}, expected {wanted!r}")
    if expect.error_contains and expect.error_contains not in (result.error or ""):
        problems.append(f"the error does not mention {expect.error_contains!r}")
    return problems


# ---------------------------------------------------------------------- studio


def studio(*, port: int | None, browser: bool) -> int:
    """``texo studio``: serve the Studio and open it in the browser."""
    import webbrowser  # noqa: PLC0415

    project = find_project()
    try:
        from texoflow.studio.server import serve  # noqa: PLC0415 - optional extra
    except ModuleNotFoundError as exc:
        if exc.name is None or exc.name.partition(".")[0] not in STUDIO_PACKAGES:
            raise
        raise TexoError(
            "The Studio needs packages that are not installed.",
            'Run: pip install "texoflow[studio]"',
            code="missing_extra",
        ) from None

    def announce(link: str) -> None:
        out.status("studio", "accent", f"{escape(project.config.project.name)} is open at")
        out.say(escape(link))
        out.say("[muted]The link works on this computer only, until you stop with Ctrl+C.[/muted]")

    def warn() -> None:
        out.status("warning", "warning", "The one-time link for your browser was opened twice.")
        out.say("If you did not do that, press Ctrl+C: another program may have opened the Studio.")

    opener = webbrowser.open if browser else None
    serve(project, port=port, announce=announce, open_browser=opener, warn=warn)
    out.status("stopped", "muted", "The Studio is closed.")
    return EXIT_OK


# ---------------------------------------------------------------------- agents


def agents_list() -> int:
    """``texo agents list``: the agents of the project."""
    project = find_project()
    rows = [
        [
            agent_id,
            d.model.name,
            d.model.model,
            ", ".join(d.model.tools) or "-",
            " ".join(d.model.description.split()),
        ]
        for agent_id, d in sorted(project.agents().items())
    ]
    if not rows:
        out.say("No agents yet. Create one with: texo agents new <id>")
        return EXIT_OK
    out.table(["id", "name", "model", "tools", "description"], rows)
    return EXIT_OK


def agents_new(agent_id: str, *, description: str, task: str, model: str) -> int:
    """``texo agents new``: write the file of a new agent."""
    from texoflow.agents.agent import Agent  # noqa: PLC0415
    from texoflow.spec.common import check_identifier  # noqa: PLC0415

    project = find_project()
    try:
        check_identifier(agent_id, "agent id")
    except ValueError as exc:
        raise TexoError(
            f"{exc}.", "Use a name like reviewer or billing_agent.", code="bad_id"
        ) from None
    path = project.root / "agents" / f"{agent_id}{AGENT_SUFFIX}"
    if project.resolve_path("agents") is None or path.is_symlink():
        raise TexoError(
            "agents/ links to a folder outside the project, so nothing was written.",
            "Replace the link with a normal folder.",
            code="path_outside",
        )
    if project.resolve_path(f"agents/{path.name}") is None:
        raise TexoError(
            f"Windows keeps the name '{agent_id}' for a device, so no file can have it.",
            f"Use another id, like {agent_id}_agent.",
            code="bad_id",
        )
    if path.exists():
        raise TexoError(
            f"agents/{path.name} already exists.",
            "Pick another id, or edit the file.",
            code="exists",
        )
    name = agent_id.replace("_", " ").strip().capitalize()
    Agent(name, description, task, model).save(path)
    out.status("created", "ok", f"agents/{escape(path.name)}")
    out.say(f'[muted]Try it: texo agents try {agent_id} "your input"[/muted]')
    return EXIT_OK


def agents_try(agent_id: str, text: str, *, replay: Path | None, record: Path | None) -> int:
    """``texo agents try``: give one input to an agent and show its answer."""
    from texoflow.agents.agent import Agent  # noqa: PLC0415
    from texoflow.providers.fake import Replayer  # noqa: PLC0415

    project = find_project()
    path = project.root / "agents" / f"{agent_id}{AGENT_SUFFIX}"
    if not path.is_file():
        known = ", ".join(sorted(project.agents())) or "none yet"
        raise TexoError(
            f"There is no agent '{agent_id}'.", f"Agents here: {known}.", code="no_agent"
        )
    agent = Agent.load(path, project=project)
    if replay is not None:
        agent.provider = Replayer(replay)
    elif record is not None:
        agent._record = record
    started = time.perf_counter()
    result = agent.run(text)
    out.status(
        "ok",
        "ok",
        f"{escape(agent.name)}  [muted]{result.steps} step{'s' if result.steps != 1 else ''}  "
        f"${result.cost_usd:.4f}  {time.perf_counter() - started:.1f} s[/muted]",
    )
    out.say(escape(_value_text(result.output)))
    return EXIT_OK


__all__ = [
    "EXIT_OK",
    "EXIT_PAUSED",
    "EXIT_PROBLEMS",
    "agents_list",
    "agents_new",
    "agents_try",
    "demo",
    "init",
    "lint",
    "lint_failed",
    "list_templates",
    "parse_inputs",
    "resolve_flow",
    "run",
    "schema",
    "studio",
    "test",
]
