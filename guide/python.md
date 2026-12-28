# Texo Flow in your program

```python
from texoflow import load

flow = load("workflows/feedback.flow.yaml")
result = flow.run(message="My kit came without needles.")
result.raise_for_status()
print(result.outputs["reply"], result.cost_usd)
```

The examples here use `feedback.flow.yaml` and `publish.flow.yaml` from [Workflows](workflows.md).

`load` reads and checks the workflow, and raises an error that lists every problem. Do it once, when your
program starts, and call `run` as often as you like. A relative path starts at the folder your program was
started in. To be independent of that, build the path from `Path(__file__).parent`.

If your workflow has an input called `inputs` or `approve`, pass all of them as one mapping:
`flow.run({"inputs": ...})`.

`run` does not raise when a step fails. Look at `result.status`, or call `raise_for_status()`:

| `status` | Meaning |
| --- | --- |
| `completed` | `result.outputs` has the values |
| `paused` | A person has to approve; see `result.pending` |
| `rejected` | A person said no |
| `failed` | `result.error` says why, and how to fix it |

`result.nodes` has the output, the cost and the time of each step.

## In a web app

Use `arun` in async code. This is also the form for a notebook, where you write
`result = await flow.arun(...)`.

```python
from fastapi import FastAPI
from texoflow import load

app = FastAPI()
flow = load("workflows/feedback.flow.yaml")


@app.post("/feedback")
async def feedback(message: str) -> dict:
    result = await flow.arun(message=message)
    if result.status != "completed":
        return {"error": "Please try again later."}
    return result.outputs
```

`arun` and `aresume` are the async forms of `run` and `resume`. Do not show `result.error` to your
visitors: it is written for you.

The run history is a file, and each step is written to it before the run goes on. While another program
holds that file, your event loop waits too. For many runs at once, pass your own `store=`, or use
`checkpoints=False`, which keeps the last 500 runs in memory.

## Approvals

A run that needs approval is saved and ends as `paused`. The answer can come later, and from another
process:

```python
from texoflow import load

flow = load("workflows/publish.flow.yaml")

paused = flow.run(title="Needles for everyone")
run_id = paused.run_id  # keep this

# Later, show the person what waits:
(request,) = flow.waiting(run_id)
print(request.message, request.value, request.seal)

# And pass on the answer, with the seal of the value they saw:
result = flow.resume(run_id, approved=True, seal=request.seal)
```

The seal makes sure that the answer is for exactly that value. Send it along with your form, and check
that the person is allowed to answer: Texo Flow does not know your users.

If the person is there while the run is, pass a function instead:

```python
from texoflow import load


def ask(request):
    return input(f"{request.message} {request.value!r} [y/N] ") == "y"


flow = load("workflows/publish.flow.yaml", approve=ask)
```

`ask` may be `async`. If it is not, as here, nothing else in the run goes on while it waits, but the
`timeout_s` of a step that works at the same time does.

Only `True` approves. The time it takes does not count for the workflow's `timeout_s`, unless other steps work
in the meantime.

## Follow a run

```python
from texoflow import load

flow = load(
    "workflows/feedback.flow.yaml",
    on_event=lambda event: print(event.kind, event.node),
)
```

`flow.history()` lists the last runs. Refused attempts and warnings go to Python's `logging`, under the name
`texoflow`. A warning, for example that an answer was cut off, is also an event of the kind `warning`, with the
text in `event.data["message"]`, and stays in `result.nodes["<step>"].meta["warnings"]`.

## An agent without a workflow

```python
from texoflow import Agent

reviewer = Agent(
    name="Reviewer",
    description="Checks drafts for factual errors.",
    task="List each claim the text gives no source for.",
    model="smart",
)
result = reviewer.run("Our kits outsell every other brand.")
print(result.output, result.cost_usd)
```

`run` raises an error if the agent fails. `await reviewer.arun(...)` is the async form. The other settings
have the same names as in an [agent file](agents.md). `Agent.load("agents/reviewer.agent.yaml")` reads one,
and `reviewer.save("agents/reviewer.agent.yaml")` writes one: its settings replace those in the file, and
the file's comments stay.

## Secrets on a server

A server often has no keychain. Give the values yourself, from wherever your secrets are kept:

```python
from texoflow import load

from myapp.settings import read_secret  # yours

flow = load("workflows/publish.flow.yaml", secrets=read_secret)
```

`secrets` takes a function from a name to a value, or a mapping. For CI there is a simpler way: with
`TEXO_ALLOW_ENV_SECRETS=1`, a secret named `openai` is read from `TEXO_SECRET_OPENAI`, or from a line with
that name in the project's `.env` file. Without it, `.env` is never read.

Secrets from the keychain go only to the hosts they were stored for. Secrets you pass in are not tied to
hosts, so check who can change your workflow files.

## Tools from your program

```python
from texoflow import load

flow = load("workflows/ticket.flow.yaml", tools={"find_customer": lambda email: {"name": "Ada"}})
```

The tool still needs its table in `texo.toml`, with its labels.

A step's `timeout_s` cannot stop a tool that is an ordinary function: Python has no way to end it. The run
goes on or fails without it, and does not call it a second time. An `async` tool is stopped.

## Tests

`FakeProvider` answers in place of a model:

```python
from texoflow import load
from texoflow.providers import FakeProvider


def test_a_complaint_gets_a_reply():
    provider = FakeProvider([{"kind": "complaint"}, "We are sorry. Needles are on their way."])
    flow = load("workflows/feedback.flow.yaml", provider=provider, checkpoints=False)
    result = flow.run(message="My kit came without needles.")
    assert "Needles" in result.outputs["reply"]
```

It gives the answers in the order you list them, and keeps what it was asked in `provider.calls`.
`checkpoints=False` keeps the run out of `.texo/`. `texo test` does the same
[with recorded answers](workflows.md#tests).

## What else `load` takes

| Argument | What it is for |
| --- | --- |
| `project` | The folder with `texo.toml`, if the workflow is not inside it |
| `provider`, `providers` | Your own model provider for everything, or by its name in `texo.toml` |
| `tools`, `secrets` | See above |
| `approve`, `on_event` | See above |
| `store`, `checkpoints` | Where runs are kept |
| `record` | A file to record the model's answers in |
| `provider_http_client`, `http_transport` | Your own connections, for tests or a proxy |

## Providers and connections

Calls of a provider that you pass are priced like the one it stands for in `texo.toml`. If your provider knows what
a call cost, or that it is free, let it set `cost_usd` in its `ChatResponse`.

Texo Flow does not use `HTTPS_PROXY` and similar settings, so that nothing in the environment can redirect
your requests. If you need a proxy, pass your own client as described below.

Texo Flow opens and closes connections to model providers itself. Two cases need care:

- **You pass a provider** with `load(provider=...)`. It serves any number of runs. If it has an
  `aclose()` method, call `await provider.aclose()` once, when your program ends.
- **You pass an HTTP client** with `provider_http_client=...`. It is yours to close, and it works on one
  event loop. Use `arun` from that loop, and not `run`, which starts a new loop each time.
