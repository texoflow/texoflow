# Changelog

What changes for people who use Texo Flow. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0, a new minor version may change the file format; it
will say so here.

## [Unreleased]

### Added

- `texo export` writes a workflow as an ordinary Python file that uses the OpenAI SDK and runs without Texo Flow. It
  first lists what such a file leaves out, such as run history and spending limits.
- `texo schema` prints the JSON Schema of workflows, agents, tests or `texo.toml`, so that editors can complete fields
  and mark mistakes. The guide shows how to use it in VS Code.
- `texo lint --json` prints what it found for programs: file, line, step, code, message and fix. It is JSON also when the
  project cannot be loaded.
- `texo doctor` asks the model servers on your computer whether they are running. For Ollama, it also says which models
  are not pulled, and warns when a loaded model has a context so short that longer prompts are cut. A server or model
  that is missing counts as a problem if a workflow or agent uses it.

### Fixed

- `texo lint` named the problems of an agent file again for each workflow, and counted them each time.

## [0.1.1] - 2026-12-28

Repairs only.

### Fixed

- Studio: a step you had moved could jump back for a moment right after saving. The saved file was right.
- A value such as `-_` or `0x_` in a file is reported as a mistake. It ended the program with a crash before. The
  message for a date that does not exist, such as `2026-13-01`, now names the line.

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
