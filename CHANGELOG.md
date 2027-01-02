# Changelog

What changes for people who use Texo Flow. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, a new minor version may change the file format; it
will say so here.

## [Unreleased]

Nothing yet.

## [0.3.0rc1] - 2027-01-02

A trial of 0.3.0, on TestPyPI only.

### Added

- Agents and tool steps can use the tools of MCP servers: programs on your computer, or services at an address. You name
  each tool in `texo.toml`. A server starts only after you have looked at it with `texo mcp trust`, and a change to it
  asks again. Install it with `pip install "texoflow[mcp]"`, and read [the guide page](guide/mcp.md).
- Agents can have [skills](guide/skills.md): folders of written instructions in the open Agent Skills format, which the
  model loads when its work calls for them. Nothing in a skill is ever run.
- The Studio lists the tools of a project in its library, with where each one comes from and what it may do. A tool can be
  added as a step from there. Workflows that need a server you have not trusted show a warning.
- OpenAI's strongest models, such as `gpt-6.3-astra` and `gpt-6.2-sol`, can use tools.
- New pages in the guide: [runs in CI](guide/ci.md) and [coming from Prompt flow](guide/from-prompt-flow.md).

### Changed

- OpenAI's own models are asked through its Responses API. `gpt-6-luna` and `gpt-6-sol` now think between their tool
  calls, which gives better answers and costs somewhat more. `api = "chat_completions"` on the provider in `texo.toml`
  goes back. Other servers, such as Ollama and Groq, are asked as before.
- An answer of an OpenAI model that thinks ends at 32,000 tokens unless the step sets `max_tokens`. The same number
  is set aside before the call, so a cost limit holds.
- Agents with tools on Anthropic's own service read the conversation from its cache, which makes long ones cheaper.
- A model call that never answered, for example because of a time limit, counts against your limits by the time it took.
  Before, it always counted as a short answer, although a model that thinks can have written a long one.

## [0.2.1] - 2027-01-02

**Cost limits count more exactly.** Nothing in your files has to change.

### Added

- `texo lint` and the Studio warn when a workflow uses a model that its vendor shuts down, with the day and the model
  to use instead. OpenAI ends `gpt-4o`, `gpt-4o-mini`, `gpt-4.1` and `gpt-4.1-mini` on 14 January 2027.
- A run says so when a model server on your computer seems to have read only the end of a long prompt, as Ollama does
  when its context is too short.

### Fixed

- Costs now include what providers ask for keeping a prompt in their cache: 1.25 times the input price. OpenAI asks for
  it from GPT-5.6 on, and Google from 12 January 2027 with Gemini 4. Before, a call could cost up to a quarter more for
  its input than was counted against your limits. Input that is read from the cache now counts at its lower price.
- The estimate that is set aside before a call includes the reasoning that is sent back to the model.
- When Anthropic reports that a tool call does not fit the tool's schema, the call is not run. A step with `retry`
  asks again. The same holds for exported files.

## [0.2.0] - 2026-12-30

**Look at your workflows with `texo lint`.** Two mistakes that were ignored before now stop a workflow from loading:
an output's `default:` that does not fit its type, and an input that a tool does not take.

### Added

- `texo export` writes a workflow as an ordinary Python file that runs without Texo Flow. The file uses the
  OpenAI, Anthropic or Google Gen AI SDK. The command first lists what such a file leaves out, such as run
  history and spending limits.
- `texo schema` prints the JSON Schema of workflows, agents, tests or `texo.toml`, so that editors can complete fields
  and mark mistakes. The guide shows how to use it in VS Code.
- `texo lint --json` prints what it found for programs: file, line, step, code, message and fix. It is JSON also when the
  project cannot be loaded.
- `texo runs` lists the saved runs of a project, shows what each step of a run did, and deletes runs that are no longer
  needed, by id or by age (`texo runs rm --older-than 30d`).
- `texo doctor` asks the model servers on your computer whether they are running. For Ollama, it also says which models
  are not pulled, and warns when a loaded model has a context so short that longer prompts are cut. A server or model
  that is missing counts as a problem if a workflow or agent uses it.
- A step that went on although something was not right, for example with an answer that was cut off, now says so in the
  Studio, in `texo runs show` and to `on_event`. Before, there was only a line in the terminal.
- `Agent(...)` in Python takes `permissions=`, as agent files do.
- Guide: a page for [when something does not work](guide/troubleshooting.md), and checks in GitHub Actions.

### Changed

- Workflows with many steps, or in projects with a long history, run faster. In a test with 2,000 saved runs, 20 model
  calls spent 4.4 seconds on the history before, and 0.08 now.
- A cost limit of 0 means "spend no money": models that cost nothing, such as those on your own computer, may be used,
  and others are refused before they are asked. Before, 0 stopped every model.
- The `default:` of a workflow output is used when the step that it comes from was left out. It had no effect before. A
  default that does not fit the output's type is a mistake now.
- `texo lint` warns when the `max_bytes` of an `http` step is more than the result of a step can hold.
- The Studio answers faster in projects with many files: it reads a file again only when its text has changed.
- The next steps that `texo init` prints begin with `cd`, name the inputs a workflow needs, and mention `texo studio`.
- `texo lint` reports an input that a tool does not take, such as a misspelled one, as a mistake. It warns when a step's
  address is on a host that `permissions.network` does not allow; a run would refuse it.
- An agent file with a mistake is reported once. Before, every step that uses the agent was reported too.
- `texo lint` warns when an agent may use a tool whose arguments are not described in `texo.toml`. The model has to guess
  them, and may call the tool with none. A tool that takes none says so with `input_schema = {}`.
- `texo runs rm` deletes nothing if one of the ids does not exist.
- `texo doctor` says when a secret that a step uses is not allowed for that step's host, with the command that allows it.

### Fixed

- In the Studio, the keyboard focus stays in place, or moves on to what comes next, after buttons such as Run, Approve,
  Continue and Cancel. It went back to the top of the page.
- `texo run -i mode=1` gives the number 1 if the input can be one of `[auto, 1]`. It gave the text "1".
- Part of an answer that a provider's safety filter let through is still used, but with a warning.
- A model server that sends `null` as the arguments of a tool that takes none no longer ends the step.
- A run with a step that takes more than 10 minutes, or that waits that long for an answer in the terminal, no longer
  looks like one whose program has crashed.
- `{{ note }}` in a template with `input: $ask` is empty when the person wrote no note, as `$ask.note` is. It was an error.
  The same goes for a step that a branch left out, in the input from a merge.
- A step in a `map` can read an outer step that is called `node`.
- A tool that had started in one step could keep a failed tool in another step from being tried again.
- Removing or changing a step in the Studio could delete the comment above the next step in the file, and a new last step
  could end up below a comment that belongs to what follows. Comments stay with what they stand above.
- The comment above an item of a list no longer gets lost when the item has another one beside it.
- The Studio does not overwrite a file that another program saves in the same moment.
- When an item of a `map` failed, the step could be tried again while a tool of another item was still at work. It waits
  for that tool now.
- A server that answers with something else than a model's answer, such as a web page, gives an error that says to
  check the `base_url`. Gemini's answer to a wrong key says that the key was refused.
- `texo doctor` could call a model server on your own computer absent although it was running.
- `texo --demo` refuses options that it would ignore, and a file that cannot be read or written gives a plain message.
- An address with a port above 65535 gives an error that says so.
- A step that a branch left out reads as empty through a `merge` step too, as `$merge.step.text`. It ended the run before.

### Security

- A key that a step gave as its result before the run first used that key as a secret is masked in the run history too,
  as soon as the run ends.
- A project's own tools always run from their `.py` files, the text that you can read and that Texo Flow checks for
  changes. Python prefers a compiled file next to them, and a project from somebody else could bring one with other code.
  This holds for the modules they import from the project too, and for exported files.
- `texo runs show --json` masks keys also where a letter such as `é` stands next to them, and the errors of steps are
  masked once more at the end of a run.
- Values that are replaced in the run history are overwritten in the file. They could be left in its unused parts.

## [0.2.0rc1] - 2026-12-28

A trial of 0.2.0, on TestPyPI only.

## [0.1.1] - 2026-12-27

Repairs only. Workflow files need no change. If one has `.` in its file permissions, look at it: `.` allowed
nothing before, and now allows the whole project folder.

### Fixed in workflows

- A value such as `-_` or `0x_` in a file is reported as a mistake. It ended the program with a crash before. The
  message for a date that does not exist, such as `2026-13-01`, now names the line.
- `{{ order.items }}` in a prompt or template is the field `items`. It was Python's own method of that name, and
  the model got text like `<built-in method items ...>`; the same with `values`, `keys`, `copy`, `get`, `pop`
  and `update`. An input field called `input` can be read too.
- An answer that was cut off at the model's length limit no longer passes for a whole one. Half a tool call is
  not run; before, a tool could write an empty file. Cut-off JSON gives an error that says so. A cut-off text
  goes on as before, with a warning.
- An answer that Gemini or OpenAI's content filter held back is an error. The step ended with an empty text and
  counted as done.
- `query:` on an `http` step is added to a query that the `url` already has. It took its place before, so
  `?api-version=2` was not sent; the same for `params=` in a tool's `texo.fetch`.
- JSON that starts with a byte order mark, as some Windows servers send it, is read. So are tool arguments that
  a model server sends as an object and not as text.
- On Windows, `write_file` and `texo.write_text` doubled the blank lines of a text that already had Windows line
  ends.
- The time a person takes to answer an approval in the terminal, or in an `approve=` function, no longer counts
  for the workflow's `timeout_s`. A run could fail right after a "yes" that took longer than the limit.
- A `default:` in the `input_schema` of a tool, or of an agent in a workflow, is used when the field is left out.
  Before, the tool failed for a missing argument, and the agent never saw it. A default that does not fit its
  own type is a mistake.
- A `tool` step without `input:` runs when the tool needs nothing, and `texo lint` names what is missing when it
  does. Before, it always failed.
- A workflow with `checkpoints=False` that runs in several threads at once could fail with "dictionary changed
  size during iteration", and two threads could both continue the same run.
- `$ask.note` of an approval is empty when the person wrote no note. It ended the run before.
- A `default:` of `.nan` or `.inf` on an input is reported as a mistake. It ended the program with a crash.
- Playing back a recording costs nothing. It was charged like a real call and used up the limit for the day. And
  `record=` also records providers given by name, with `providers={...}`.
- File permissions may start with `./`, and `.` is the whole project folder, like `**`. They were accepted and then
  allowed nothing. Keys, run history and code stay closed as before.
- An input that held a stored key stayed readable in the run history on this computer when the key was first used
  later in the run. It is masked now, as everywhere else.
- The run history of a router no longer shows "None" as the reason when the model gave none.

### Fixed in the Studio

- A step you had moved could jump back for a moment right after saving. The saved file was right.
- Unticking the last tool of an agent step left the step with all of its agent's tools. It now has none,
  as `tools: []` says in the file. A button gives the step its agent's tools again.
- "Save to library" could open the half-written agent of another step with the same name, in another
  workflow or already removed, and then put that agent into this step. Each step's form is now its own.
- A new workflow file, or a template you had added, could take the place of the open workflow. The open
  one now stays open until you choose another.
- A text such as `3 ideas for a title`, `[draft] A title` or `"42"` as the input of a step counted as
  broken JSON. Opening the step was enough to block Run and Save. It stays the text it is.
- An input without a type that starts with a text, such as `greeting: {default: hello}`, was filled in
  without its quotes, so Run was refused.
- A run that waited for an approval in an older version of the workflow came back at every reload, in
  front of newer runs, though no answer could continue it. It now shows only while nothing has run since.
- When two files had the same `name:`, a run of the second one could not be approved or continued.
- Notices about unsaved changes go away once the changes are saved, the cost of a trial or a draft is
  written as an amount such as `$0.0005`, a workflow without inputs or outputs says "None yet", and a step named
  `node` keeps its name.

### Fixed in the commands

- `texo lint` no longer refuses four things that work: a field of an object that declares none, such as
  `$ask.headers.etag`; an `enum` that mixes texts, numbers or `null`; a part of an enum's value, as in
  `"bill" in $sort.kind`; and `$item` in the `until` of a loop inside a `map`.
- `texo doctor` with a file instead of a folder said "no API keys found" without reading it; it is refused now.
  With a folder of a project it reads that folder. It read the whole project before, up to its limit.
- `texo run -i level=2` works for an input whose type follows from `enum`, `items` or `properties`; it was
  refused as text before. `--input-file` reads files written by Windows PowerShell.
- `texo run` prints the whole id of a run. The short one it printed was refused by `--resume`.
- `texo test` runs cases in which no model is asked without a recording; they could never pass before.
  With the name of a workflow it also finds test files that name the workflow in `flow:`.
- `texo init` says so when a file is in the way of a folder. A template no longer breaks a `texo.toml` with
  `tools = {}` in it, and adds its tools to one saved by Windows PowerShell.
- `texo lint` lists and counts a mistake in an agent once, not once for every workflow. `texo agents new con`
  says that Windows keeps this name for a device.

## [0.1.0] - 2026-12-26

The first version.

### Added

- Workflows as YAML files, with fourteen kinds of step: agents, model calls, routers, tools, web APIs,
  branches, loops, parallel steps, approvals and more.
- Agents as files, with tools, typed answers, limits, and other agents to hand work to.
- `load()`, `run()`, `resume()` and `Agent` for Python programs, with async forms.
- The `texo` command: `init`, `run`, `lint`, `test`, `studio`, `doctor`, `agents`, `secrets`, `templates`.
- The Studio, a visual editor in the browser, with a canvas, an outline and a light and a dark theme.
- OpenAI, Anthropic, Gemini, and any server that speaks OpenAI's API, such as Ollama. OpenAI and Anthropic
  have been tested only against imitated servers, not yet with real models.
- Permissions for hosts, files and secrets, checked at every call.
- A check that refuses workflows where untrusted text, private data and a way out meet.
- Approvals that count for one exact value.
- API keys in the operating system's keychain, each sent only to the servers it was stored for.
- Spending limits for each run and each day.
- Saved runs that go on after the last finished step.
- Tests on recorded answers, without a model.
- Six templates, each with a demo that needs no API key.

## [0.1.0rc1] - 2026-12-24

A trial of 0.1.0, on TestPyPI only.

[Unreleased]: https://github.com/texoflow/texoflow/compare/v0.3.0rc1...main
[0.3.0rc1]: https://github.com/texoflow/texoflow/releases/tag/v0.3.0rc1
[0.2.1]: https://github.com/texoflow/texoflow/releases/tag/v0.2.1
[0.2.0]: https://github.com/texoflow/texoflow/releases/tag/v0.2.0
[0.2.0rc1]: https://github.com/texoflow/texoflow/releases/tag/v0.2.0rc1
[0.1.1]: https://github.com/texoflow/texoflow/releases/tag/v0.1.1
[0.1.0]: https://github.com/texoflow/texoflow/releases/tag/v0.1.0
[0.1.0rc1]: https://github.com/texoflow/texoflow/releases/tag/v0.1.0rc1
