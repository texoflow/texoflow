# Workflows

A workflow is a file with steps and the order they run in:

```yaml
# workflows/feedback.flow.yaml
version: 1
name: feedback
description: Sort customer feedback and draft an answer to complaints.
inputs:
  message: {type: string, trust: untrusted}
outputs:
  kind: {type: string, from: $sort.kind}
  reply: {type: string, from: $draft.text}
nodes:
  sort:
    type: llm
    model: fast
    prompt: Is this feedback praise, a complaint or a question?
    input: $inputs.message
    output_schema:
      kind: {enum: [praise, complaint, question]}
  choose:
    type: branch
    cases:
      - {when: $sort.kind == "complaint", goto: draft}
    default: done
  draft:
    type: llm
    model: smart
    prompt: Draft a short, honest reply to this complaint.
    input: $inputs.message
  done:
    type: transform
    set: {note: No reply needed}
edges:
  - [sort, choose]
  - [choose, draft]
  - [choose, done]
limits: {max_cost_usd: 0.05, timeout_s: 60}
```

```bash
texo lint feedback
texo run feedback -i message="My kit came without needles."
```

- **`inputs`** and **`outputs`** are typed. `trust: untrusted` says that somebody else wrote the text.
- **`nodes`** are the steps. A step reads values from earlier ones with `$step.field`.
- **`edges`** give the order. Steps that do not wait for each other run at the same time.
- A step that is not reached is skipped, and an output that depends on it has its `default:`, or is empty.
- **`limits`** cap the run. `max_cost_usd: 0` allows only models that cost nothing, such as those on your own computer.

`texo lint` finds mistakes before anything runs: a misspelled field, a value of the wrong type, a step
that nothing leads to, a secret that is not allowed.

## Kinds of step

| Step | What it does |
| --- | --- |
| `agent` | An agent does its task, with tools if it has any |
| `llm` | One model call, with typed answers if you want |
| `router` | Chooses one agent, by rules or by asking a model |
| `parallel`, `merge` | Starts several steps at once, and collects their results |
| `loop` | Repeats steps until a condition is true |
| `map` | Runs one step for each item of a list |
| `branch` | Goes one way or another |
| `transform` | Fills in a text or rearranges values |
| `tool` | Calls a Python function, or a tool of an [MCP server](mcp.md) |
| `http` | Calls a web API |
| `human_approval` | Waits for a person |
| `input`, `output` | The workflow's inputs and outputs, drawn as steps |

All fields are in the [file format reference](file-format.md#steps). Use plain steps where you can and
agents where you must: a `transform` gives the same result every time. The Studio shows how much of a
workflow is predictable.

## Several agents at once

```yaml
# workflows/contract.flow.yaml
version: 1
name: contract
inputs:
  contract: {type: string}
outputs:
  summary: {type: string, from: $sum_up.text}
nodes:
  start: {type: parallel, input: $inputs.contract}
  risks: {type: llm, model: smart, prompt: List the legal risks., input: $start}
  costs: {type: llm, model: smart, prompt: List the costs., input: $start}
  together: {type: merge}
  sum_up: {type: llm, model: smart, prompt: Sum up these findings., input: $together}
edges:
  - [start, risks]
  - [start, costs]
  - [risks, together]
  - [costs, together]
  - [together, sum_up]
```

## Write, check, write again

```yaml
# workflows/review.flow.yaml
version: 1
name: review
inputs:
  brief: {type: string}
outputs:
  text: {type: string, from: $rounds.write.text}
nodes:
  rounds:
    type: loop
    input: {brief: $inputs.brief}
    max_rounds: 3
    until: $check.good
    nodes:
      write:
        type: llm
        model: smart
        prompt: Write the text. Use the advice, if there is any.
        input: {brief: $loop.input.brief, advice: $loop.last.check.advice}
      check:
        type: llm
        model: smart
        prompt: Is the text good enough to publish? If not, say what to change.
        input: $write.text
        output_schema:
          good: {type: boolean}
          advice: {type: string}
    edges:
      - [write, check]
```

## One step for each item

```yaml
# workflows/titles.flow.yaml
version: 1
name: titles
inputs:
  articles: {type: array, items: {type: string}}
outputs:
  titles: {type: array, from: $each}
nodes:
  each:
    type: map
    over: $inputs.articles
    concurrency: 4
    node: {type: llm, model: fast, prompt: Give this article a title., input: $item}
```

The result is a list with one output for each item, here `[{text: ...}, {text: ...}]`.

```bash
texo run titles -i articles='["First text", "Second text"]'
```

## Calling a web API

```yaml
# workflows/publish.flow.yaml
version: 1
name: publish
inputs:
  title: {type: string}
nodes:
  ask: {type: human_approval, input: $inputs.title, message: Publish this title?}
  post:
    type: http
    method: POST
    url: https://api.example.com/posts
    auth: {secret: blog}
    body: {title: $ask.value}
edges:
  - [ask, post]
permissions:
  network: [api.example.com]
  secrets: [blog]
```

```bash
texo secrets set blog --host api.example.com
```

The address is fixed and never comes from a model. Redirects are not followed.

## Approvals

`human_approval` shows a value to a person and waits. In a terminal you are asked. In the Studio there
are two buttons. In your program, see [Texo Flow in your program](python.md#approvals).

On "no", the run ends as `rejected`. With `on_reject: continue` it goes on, and the next step can look at
`$ask.approved`. An approval cannot be inside a `loop` or a `map`.

## When something fails

```yaml
# workflows/sturdy.flow.yaml
version: 1
name: sturdy
inputs:
  text: {type: string}
outputs:
  summary: {type: string, from: $sum_up.text}
nodes:
  sum_up:
    type: llm
    model: smart
    prompt: Sum up this text.
    input: $inputs.text
    retry: {attempts: 3, backoff_s: 2}
    timeout_s: 30
    fallback_model: fast
```

- **`retry`** is for failures that may pass, such as a busy server.
- **`fallback_model`** is used when the first model keeps failing.
- An answer that ends at the model's length limit is an error when it is a tool call or has an
  `output_schema`. A plain text goes on as far as it came, and a warning says which step it was.
- Each finished step is saved in `.texo/runs.sqlite`. After a failure, `texo run` prints the command that
  goes on after the last one, so no finished step is paid for twice.
- A run cannot be resumed after its workflow, agents, prompts, tools or `texo.toml` changed. Start a new one.

For what a message means, see [When something does not work](troubleshooting.md).

## Past runs

```sh
texo runs list                    # the latest 20, or: texo runs list sturdy
texo runs show <run>              # its inputs, what each step did, its outputs
texo runs rm <run>                # delete one
texo runs rm --older-than 30d     # delete all that ended over 30 days ago; it asks first
```

`list` and `show` take `--json`. With it, `show` prints the results in full.

The runs are in `.texo/` in your project, with their inputs and results. The folder is kept out of Git. Delete it
to forget all of them. What a deleted run cost still counts for `max_cost_usd_per_day`, unless you delete the
whole folder.

## Prompts

A prompt is text, or a file such as `prompts/reply.md`. The input is added after it. To decide where
things go, use double braces with the names of the input's fields:

```yaml
prompt: "Write to {{ name }} about: {{ topic }}"
input: {name: $inputs.name, topic: $plan.topic}
```

Prompts and templates use a safe part of Jinja2, with loops and conditions but no way to run code.

## Tests

Record real answers once, and test with them for free from then on:

```bash
texo run feedback -i message="My kit came without needles." --record workflows/feedback.recording.json
```

```yaml
# workflows/feedback.test.yaml
version: 1
cases:
  - name: a complaint gets a reply
    inputs: {message: My kit came without needles.}
    expect:
      outputs:
        kind: complaint
        reply: {contains: needles}
```

```bash
texo test
```

A recording holds the model's answers in full, so read it before you commit it. When a prompt or the model
changes, record again: a test never quietly uses an old answer. A case in which no model is asked needs no
recording.

`texo test` refuses requests from `http` steps and `texo.fetch`, and reads no secrets. It does call your own
Python tools, so take care with one that sends or deletes something in another way.

### In GitHub Actions

Neither `texo lint` nor `texo test` needs a model or a key, so both can check every pull request:

```yaml
# .github/workflows/texo.yml
name: Texo Flow
on:
  push:
    branches: [main]
  pull_request:
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    timeout-minutes: 10
    steps:
      - uses: actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1
        with:
          persist-credentials: false
      - uses: astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951 # v10.4.2
      - run: uvx --from texoflow texo lint
      - run: uvx --from texoflow texo test
```

`uvx` downloads Texo Flow for one command. The actions are named by commit, because a tag can be moved to other
code later. If `texo.toml` is not at the top of the repository, add `working-directory: <its folder>` to the two
last steps. If your tools import other packages, name them too: `uvx --from texoflow --with pandas texo test`.

Real runs on a schedule need a key and more care: see [Runs in CI](ci.md).

## Help in your editor

`texo schema` prints the rules of the file format as a JSON Schema. With it, an editor completes field names
and marks mistakes while you type, and a coding agent knows what it may write. Save it in your project:

```bash
texo schema flow > flow.schema.json
```

In VS Code, install the YAML extension by Red Hat, and make this the first line of each workflow. The path
starts at the workflow's folder:

```yaml
# yaml-language-server: $schema=../flow.schema.json
version: 1
name: feedback
```

`texo schema agent` and `texo schema test` are for agents and tests, `texo schema project` is for
`texo.toml`. Print the file again after you update Texo Flow. Windows PowerShell 5.1 writes `>` in a form
that many programs cannot read. Use `texo schema flow | Set-Content -Encoding ascii flow.schema.json` there.

A schema knows the form of a file only. `texo lint` also checks whether the steps fit together. For a program,
such as an editor, a CI job or a coding agent, let it answer in JSON:

```bash
texo lint --json
```

```json
{
  "ok": false,
  "workflows": 1,
  "errors": 1,
  "warnings": 0,
  "diagnostics": [
    {
      "file": "/home/ada/shop/workflows/feedback.flow.yaml",
      "line": 25,
      "node": "draft",
      "severity": "error",
      "code": "unknown_model",
      "message": "Model 'smrt' is not defined.",
      "fix": "Add it under [models] in texo.toml, e.g. smrt = \"ollama:llama3.2\". Did you mean 'smart'?"
    }
  ]
}
```

`file`, `line` and `node` are `null` where they are not known. The answer is JSON also when the project
cannot be loaded, and the exit code is the same as without `--json`.
