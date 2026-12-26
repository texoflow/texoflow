# Changelog

What changes for people who use Texo Flow. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, a new minor version may change the file format; it
will say so here.

## [Unreleased]

## [0.1.1] - 2026-12-28

Repairs only.

### Fixed

- Studio: a step you had moved could jump back for a moment right after saving. The saved file was right.
- A value such as `-_` or `0x_` in a file is reported as a mistake. It ended the program with a crash before. The
  message for a date that does not exist, such as `2026-13-01`, now names the line.
- Studio: unticking the last tool of an agent step left the step with all of its agent's tools. It now has none,
  as `tools: []` says in the file. A button gives the step its agent's tools again.
- Studio: "Save to library" could open the half-written agent of another step with the same name, in another
  workflow or already removed, and then put that agent into this step. Each step's form is now its own.
- Studio: a new workflow file, or a template you had added, could take the place of the open workflow. The open
  one now stays open until you choose another.
- Studio: a text such as `3 ideas for a title`, `[draft] A title` or `"42"` as the input of a step counted as
  broken JSON. Opening the step was enough to block Run and Save. It stays the text it is.
- Studio: an input without a type that starts with a text, such as `greeting: {default: hello}`, was filled in
  without its quotes, so Run was refused.
- Studio: a run that waited for an approval in an older version of the workflow came back at every reload, in
  front of newer runs, though no answer could continue it. It now shows only while nothing has run since.
- Studio: when two files had the same `name:`, a run of the second one could not be approved or continued.
- `texo doctor` with a file instead of a folder said "no API keys found" without reading it; it is refused now.
  With a folder of a project it reads that folder. It read the whole project before, up to its limit.
- `texo run -i level=2` works for an input whose type follows from `enum`, `items` or `properties`; it was
  refused as text before. `--input-file` reads files written by Windows PowerShell.
- `texo test` runs cases in which no model is asked without a recording; they could never pass before.
  With the name of a workflow it also finds test files that name the workflow in `flow:`.
- `texo init` says so when a file is in the way of a folder. A template no longer breaks a `texo.toml` with
  `tools = {}` in it, and adds its tools to one saved by Windows PowerShell.
- `texo lint` lists and counts a mistake in an agent once, not once for every workflow. `texo agents new con`
  says that Windows keeps this name for a device.
- Studio: notices about unsaved changes go away once the changes are saved, the cost of a trial or a draft is
  written as an amount such as `$0.0005`, a workflow without inputs or outputs says "None yet", and a step named
  `node` keeps its name.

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

[Unreleased]: https://github.com/texoflow/texoflow/compare/v0.1.1...main
[0.1.1]: https://github.com/texoflow/texoflow/releases/tag/v0.1.1
[0.1.0]: https://github.com/texoflow/texoflow/releases/tag/v0.1.0
[0.1.0rc1]: https://github.com/texoflow/texoflow/releases/tag/v0.1.0rc1
