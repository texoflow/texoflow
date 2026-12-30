# Export to Python

This needs Texo Flow 0.2.0 or later. `texo --version` says which one you have.

`texo export` writes a workflow as one ordinary Python file. The file uses your provider's own SDK and runs
without Texo Flow. It is yours: read it, change it, put it in another program.

```bash
texo export support_triage
```

The command first lists what the file leaves out, and asks before it writes. In a script, accept the list
with `--accept-losses`. In the Studio, press "Export as Python".

| `--to` | The workflow's models come from providers with |
| --- | --- |
| `openai` | `kind = "openai_compat"`: OpenAI, Ollama, Groq, vLLM and others |
| `anthropic` | `kind = "anthropic"` |
| `gemini` | `kind = "gemini"` |

Without `--to`, it is the one that fits the workflow's models. One file uses one SDK, so a workflow with models of two
kinds cannot be exported. A `fallback_model` of another kind is left out, and the list says so.

## What you get

This is the workflow of the `review_loop` template. A writer and a critic take turns, three times at most:

```python
async def run(*, brief: str) -> dict[str, Any]:
    """Draft a text, then revise it until the critic approves (three rounds at most)."""
    brief = of_type(brief, "string", "The input 'brief'")
    async with open_models() as models, asyncio.timeout(300):

        async def review_rounds() -> dict[str, Any]:
            """At most 3 rounds, until $draft_critic.approved."""
            last: dict[str, Any] = {"draft_writer": None, "draft_critic": None}
            for round_number in range(1, 4):
                draft_writer = await run_agent(
                    models,
                    DRAFT_WRITER,
                    {"brief": brief, "feedback": get(last["draft_critic"], "feedback")},
                )
                draft_critic = await run_agent(
                    models,
                    DRAFT_CRITIC,
                    {"brief": brief, "draft": draft_writer["draft"]},
                )
                last = {"draft_writer": draft_writer, "draft_critic": draft_critic}
                if draft_critic["approved"]:
                    break
            return {"rounds": round_number, **last}

        review = await review_rounds()
        return {"text": review["draft_writer"]["draft"], "rounds": review["rounds"]}
```

Above it stand the prompts and agents, below it the functions it uses, such as `run_agent`. Only what the
workflow needs is in the file.

Texo Flow never reads the file back. When the workflow changes, export it again: `--force` replaces a file
that an export wrote, with everything you changed in it. Other files are never replaced.

## Run it

The top of each file says what to install, which keys to set and how to start it:

```bash
pip install "openai>=3.74,<4"
python review_loop_openai.py --brief "A short text about knitting."
```

If the workflow uses tools of your own, keep the file in the project folder: it imports your functions.

In a program, call `run` with the workflow's inputs. An input whose name the file needs itself, such as `models`
or `json`, has a number there: `models_2`. On the command line it keeps its name.

```python
import asyncio

from review_loop_openai import run

outputs = asyncio.run(run(brief="A short text about knitting."))
```

A `human_approval` step asks in the terminal. In a program, give your own function. It gets the step's
message and the value, and only `True` is a yes:

```python
from support_triage_openai import run


async def ask_the_team(message, value):
    return await send_to_our_chat(message, value)  # your own code


async def answer(ticket):
    return await run(ticket=ticket, approver=ask_the_team)
```

## Keys

A file never contains a key. It reads keys from environment variables:

- `OPENAI_API_KEY`, `ANTHROPIC_API_KEY` or `GEMINI_API_KEY` for the provider itself.
- `TEXO_SECRET_` and the secret's name for every other server.

Each server has a variable of its own, and the top of the file names the server beside it. Set a key only if
you know that server.

## What it leaves out

The command lists everything that applies to your workflow. These are the most important:

- **Nothing is saved.** A run that breaks off starts again from the beginning.
- **Costs are not counted,** and there is no spending limit. Set one in your provider's settings.
- **Nobody checks your changes.** Texo Flow refuses a workflow that mixes untrusted text, private data and a way
  out. It does not look at the file again.
- **An approval cannot wait** until tomorrow, or be answered in the Studio.
- **Limits of the whole workflow are not applied,** except its time limit: `max_steps` and `max_delegations`
  count for each agent only.
- **Keys are not masked.** If a server sends a key back in its answer, it stands in the outputs.
- **Your own files are less protected.** A changed tool is used as it is, and a tool that writes files may also
  replace a prompt.
- **Private addresses are not checked.** The file reaches only the hosts the workflow lists, but does not
  notice when such a name leads into your own network.

Everything else works as in Texo Flow: retries, time limits, steps that run at the same time, the form of an
answer, the hosts and folders that ready-made tools may use, and the marks around untrusted text.

## When it is refused

An export is refused when the file would do something else than the workflow:

- a step uses a model that the SDK does not reach;
- a tool's function takes `texo` as a parameter, is not written in your project, or is in a module that Python
  cannot import by name, such as `lambda.py`;
- an `http` step calls a host that is not in `permissions.network`.

Each reason comes with a way to solve it.

## How it is tested

Workflows run in Texo Flow and as exported files against the same imitated server. The requests and the results
have to be equal, for each SDK. Five exported workflows, one with an approval and one with a tool, have also
run with a real Gemini model. No exported file has been tried with a real model of OpenAI or Anthropic yet.
