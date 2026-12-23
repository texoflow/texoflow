# Texo Flow in your program

```python
from texoflow import load

flow = load("workflows/feedback.flow.yaml")
result = flow.run(message="My kit came without needles.")
result.raise_for_status()
print(result.outputs["reply"], result.cost_usd)
```

`load` reads and checks the workflow, and raises an error that lists every problem. Do it once, when your
program starts, and call `run` as often as you like.

`run` does not raise when a step fails. Look at `result.status`, or call `raise_for_status()`:

| `status` | Meaning |
| --- | --- |
| `completed` | `result.outputs` has the values |
| `paused` | A person has to approve; see `result.pending` |
| `rejected` | A person said no |
| `failed` | `result.error` says why, and how to fix it |

`result.nodes` has the output, the cost and the time of each step.

## In a web app

Use `arun` in async code:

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

Only `True` approves.

## Follow a run

```python
from texoflow import load

flow = load(
    "workflows/feedback.flow.yaml",
    on_event=lambda event: print(event.kind, event.node),
)
```

`flow.history()` lists the last runs.

## Secrets on a server

A server often has no keychain. Give the values yourself, from wherever your secrets are kept:

```python
from texoflow import load

from myapp.settings import read_secret  # yours

flow = load("workflows/publish.flow.yaml", secrets=read_secret)
```

`secrets` takes a function from a name to a value, or a mapping. For CI there is a simpler way: with
`TEXO_ALLOW_ENV_SECRETS=1`, a secret named `openai` is read from `TEXO_SECRET_OPENAI`.

Secrets from the keychain go only to the hosts they were stored for. Secrets you pass in are not tied to
hosts, so check who can change your workflow files.

## Tools from your program

```python
from texoflow import load

flow = load("workflows/ticket.flow.yaml", tools={"find_customer": lambda email: {"name": "Ada"}})
```

The tool still needs its table in `texo.toml`, with its labels.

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

## Providers and connections

Texo Flow opens and closes connections to model providers itself. Two cases need care:

- **You pass a provider** with `load(provider=...)`. It serves any number of runs. If it has an
  `aclose()` method, call `await provider.aclose()` once, when your program ends.
- **You pass an HTTP client** with `provider_http_client=...`. It is yours to close, and it works on one
  event loop. Use `arun` from that loop, and not `run`, which starts a new loop each time.
