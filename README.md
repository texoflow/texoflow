<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/texoflow/texoflow/main/guide/images/logo-dark.svg">
    <img src="https://raw.githubusercontent.com/texoflow/texoflow/main/guide/images/logo-light.svg" alt="Texo Flow" height="64">
  </picture>
</h1>

Texo Flow is a Python library for building AI agents and joining them into workflows, on a canvas or
in code. A workflow is a text file in your own project. Your program loads it and runs it: no server,
no account, and your API keys stay in your computer's keychain. Every workflow says what it may reach,
and is checked for security problems before it runs.

![An example workflow in the Studio. Two researchers and a writer have finished, and the run waits for a person to approve the text.](https://raw.githubusercontent.com/texoflow/texoflow/main/guide/images/approval-light.png)

> **Status:** early. The file format may still change before 1.0; the
> [changelog](https://github.com/texoflow/texoflow/blob/main/CHANGELOG.md) will say so.

## Five minutes, no API key

You need Python 3.11 or newer, and a
[virtual environment](https://github.com/texoflow/texoflow/blob/main/guide/getting-started.md#install) is a
good idea.

```bash
pip install "texoflow[studio,openai]"
texo init my-project --template support_triage
cd my-project
texo run --demo
```

The demo sorts a customer's ticket, hands it to the right agent and stops before the reply goes out,
because a person has to approve it. The model answers come from a recording, so it costs nothing:

```text
paused  support_triage  run c809c77fc4784a0fb1d3a52b0e6f7d91  $0.0000  0.0 s
Waiting for a person at 'approve': Send this reply to the customer?
It would pass on:
  | Hi Priya, thank you for letting us know, and sorry about the double charge on INV-2041. ...
```

Run in a terminal, it asks you. Now look at what `texo init` made:

```text
texo.toml                                 which models to use, and spending limits
.gitignore                                keeps the run history out of Git
agents/billing_agent.agent.yaml           an agent: a task, a model, what it returns
agents/tech_agent.agent.yaml
prompts/classify.md                       a prompt the workflow uses
workflows/support_triage.flow.yaml        the workflow
workflows/support_triage.test.yaml        its tests
workflows/support_triage.recording.json   the model answers for the tests
```

Check it, test it and open it on the canvas:

```bash
texo lint
texo test
texo studio
```

To use a real model on your computer, install [Ollama](https://ollama.com), run `ollama pull llama3.2`, and
then:

```bash
texo run support_triage -i ticket="The export button does nothing."
```

Ollama speaks OpenAI's API, which is why the `openai` extra is in the first command.
[Getting started](https://github.com/texoflow/texoflow/blob/main/guide/getting-started.md) shows how to
use OpenAI, Anthropic or Gemini instead. Ollama and Gemini have been tried with real models. OpenAI and
Anthropic have so far been tested only against imitated servers. If something does not work with them,
please [tell us](https://github.com/texoflow/texoflow/issues).

## A workflow is a file

This one drafts a reply and waits for a person before it is used:

```yaml
# workflows/reply.flow.yaml
version: 1
name: reply
inputs:
  message: {type: string, trust: untrusted}   # somebody else wrote it
outputs:
  reply: {type: string, from: $ask.value}
nodes:
  draft: {type: llm, model: fast, prompt: Draft a short reply to this customer., input: $inputs.message}
  ask: {type: human_approval, input: $draft.text, message: Send this reply?}
edges:
  - [draft, ask]
```

The `nodes` are the steps, and the `edges` their order. `$draft.text` is the text that the step `draft`
returned. `fast` is your own name for a model, set in `texo.toml`. Other kinds of step call agents, Python
functions, tools of MCP servers and web APIs, or branch, loop and run side by side. They are all in
[Workflows](https://github.com/texoflow/texoflow/blob/main/guide/workflows.md).

## In code

Your program loads the file and runs it. This is the workflow from the demo:

```python
from texoflow import load

flow = load("workflows/support_triage.flow.yaml")
result = flow.run(ticket="I was charged twice this month")

if result.status == "paused":
    request = result.pending[0]
    print(request.message, request.value)
    result = flow.resume(result.run_id, approved=True, seal=request.seal)

result.raise_for_status()  # if a step failed: what went wrong, and how to fix it
print(result.outputs["reply"])
```

Agents work on their own too:

```python
from texoflow import Agent

reviewer = Agent(
    name="Reviewer",
    description="Checks drafts for factual errors.",
    task="List each claim the text gives no source for.",
    model="smart",
)
print(reviewer.run("Our kits outsell every other brand.").output)
reviewer.save("agents/reviewer.agent.yaml")  # now it is in the Studio's library
```

## In the Studio

`texo studio` opens the editor in your browser. Only your computer can reach it, and it loads nothing
from the internet. Drag agents onto the canvas, join them, run the workflow and watch each step. The
Studio edits the same files as you do: it keeps your comments, and a change is a small diff in Git.

![The same workflow in the dark theme, while the writer is working.](https://raw.githubusercontent.com/texoflow/texoflow/main/guide/images/running-dark.png)

## How it fits together

Everything you make is a text file in your project. The engine checks the files and runs them, in the same
way from the Studio, the command line or your own program. Run history and keys stay on your computer.

[![How Texo Flow is built. The Studio, the command line and your Python app work on text files in your project. The engine reads and checks them, then runs the steps. Safety rules guard every step, and model providers and websites are reached through two checked doors.](https://raw.githubusercontent.com/texoflow/texoflow/main/texoflow-architecture.png)](https://github.com/texoflow/texoflow/blob/main/texoflow-architecture.svg)

[How Texo Flow is built](https://github.com/texoflow/texoflow/blob/main/guide/architecture.md) goes through each part.

## What it does for safety

- **Nothing is allowed until it is written down.** Hosts, files and secrets that a workflow does not
  list are blocked when it runs, and the attempt is logged.
- **The dangerous mix is refused.** An agent that reads text from strangers, sees private data and can
  send things out can be talked into leaking them. Texo Flow finds that path and refuses to load it.
- **People approve exact values.** The approval shows everything, hidden characters included, and
  counts for that value only.
- **No project starts a program by itself.** An MCP server runs only after you have looked at its command,
  files and tools, and a change to them asks again.
- **Keys stay in the keychain.** They are never in a file, are masked in logs and results, and are sent
  only to the server they belong to.
- **Spending has a limit**, for each run and each day, checked before every model call.

These lower the risk. They do not make a model trustworthy, and Texo Flow is not a sandbox: your own
Python tools can do whatever Python can. The
[security page](https://github.com/texoflow/texoflow/blob/main/guide/security.md) says what is and is
not covered.

## When to use something else

- **Live voice agents.** Texo Flow works step by step, not in real time.
- **Very large data pipelines on many machines.** Use Temporal or Airflow.
- **Agents that run for days and need a rich memory.** LangGraph is stronger there.
- **Projects without Python.** There is no JavaScript version.

## Guide

The guide describes the newest code. What the
[changelog](https://github.com/texoflow/texoflow/blob/main/CHANGELOG.md) lists above your version comes with a later one.

- [Getting started](https://github.com/texoflow/texoflow/blob/main/guide/getting-started.md)
- [Agents](https://github.com/texoflow/texoflow/blob/main/guide/agents.md)
- [Workflows](https://github.com/texoflow/texoflow/blob/main/guide/workflows.md)
- [The Studio](https://github.com/texoflow/texoflow/blob/main/guide/studio.md)
- [Tools from MCP servers](https://github.com/texoflow/texoflow/blob/main/guide/mcp.md)
- [Skills](https://github.com/texoflow/texoflow/blob/main/guide/skills.md)
- [Texo Flow in your program](https://github.com/texoflow/texoflow/blob/main/guide/python.md)
- [Runs in CI](https://github.com/texoflow/texoflow/blob/main/guide/ci.md)
- [Export to Python](https://github.com/texoflow/texoflow/blob/main/guide/export.md)
- [Coming from Prompt flow](https://github.com/texoflow/texoflow/blob/main/guide/from-prompt-flow.md)
- [Security](https://github.com/texoflow/texoflow/blob/main/guide/security.md)
- [When something does not work](https://github.com/texoflow/texoflow/blob/main/guide/troubleshooting.md)
- [Command line reference](https://github.com/texoflow/texoflow/blob/main/guide/cli.md)
- [File format reference](https://github.com/texoflow/texoflow/blob/main/guide/file-format.md)

## Taking part

[CONTRIBUTING.md](https://github.com/texoflow/texoflow/blob/main/CONTRIBUTING.md) explains how to set
up the project. Please report security problems
[privately](https://github.com/texoflow/texoflow/blob/main/SECURITY.md).

Licensed under [Apache-2.0](https://github.com/texoflow/texoflow/blob/main/LICENSE).
