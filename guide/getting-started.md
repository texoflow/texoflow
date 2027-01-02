# Getting started

## Install

You need Python 3.11 or newer. Install into a virtual environment, a folder that keeps the packages of one
project apart from the others:

```bash
python -m venv .venv
source .venv/bin/activate
pip install "texoflow[studio,openai]"
```

On Windows, the second line is `.venv\Scripts\activate`. Do that line again in each new terminal.

If you only want the `texo` command, [uv](https://docs.astral.sh/uv/) can install it by itself:
`uv tool install "texoflow[studio,openai]"`. Your own programs cannot import `texoflow` then.

The part in brackets is optional. Take what you need:

| Extra | For |
| --- | --- |
| `studio` | The visual editor, `texo studio` |
| `openai` | OpenAI, and every server that speaks its API: Ollama, Groq, vLLM and others |
| `anthropic` | Claude |
| `gemini` | Gemini |

## Make a project

```bash
texo init my-project --template support_triage
cd my-project
```

Now `workflows/support_triage.flow.yaml` holds the workflow, `agents/` its two agents and `texo.toml` the
settings. `texo init` never overwrites a file, so it is safe in a folder you already use. `texo templates` lists
the starters, and `texo init --wizard` picks one for you after three questions.

## Run it without a model

```bash
texo run --demo support_triage
```

The answers come from a recording. The run stops at the approval step and asks you, because a run never
approves itself. When there is nobody to ask, for example in a script, it ends as `paused` with exit
code 3.

These need no model either:

```bash
texo lint
texo test
texo studio
```

`texo lint` looks for mistakes and security problems. `texo test` runs the workflow's
[tests](workflows.md#tests). `texo studio` opens [the Studio](studio.md) in your browser, until you press
Ctrl+C.

## Run it on your computer

The project uses [Ollama](https://ollama.com) until you change it. Install it, then:

```bash
ollama pull llama3.2
texo run support_triage -i ticket="The export button does nothing."
```

If the run pauses and you were not asked, it prints the command that answers it. If Ollama is not running,
you see this:

```text
failed  support_triage  run 21e3c496bc0648f0a7d15be2c9f3a604  $0.0000  6.7 s
error: node 'classify': ollama could not be reached.
  Fix: Check that the model server on this computer is running (for Ollama: start the Ollama app or run 'ollama serve') and that base_url in texo.toml matches it.
```

`node 'classify'` is the step named `classify`. In messages, in the files and in the output of `--json`, a
step is called a node. For other messages, see [When something does not work](troubleshooting.md).

If something does not work, ask:

```bash
texo doctor
```

It says whether Ollama is running, whether the models in `texo.toml` are pulled, and how much text a loaded
model can see. Ollama often gives a model a context of 4,096 tokens, which is a few pages, and cuts longer
prompts without an error. To raise it, set `OLLAMA_CONTEXT_LENGTH`, for example to 16384, and start Ollama
again. The model then needs more memory.

## Use a hosted model

Three places have to agree: the stored key, `texo.toml` and the workflow. This example is for OpenAI.

1. Store the key. You type it at a hidden prompt, and it goes into your computer's keychain.

   ```bash
   texo secrets set openai
   ```

2. Tell `texo.toml` about the provider and the model. `texo init` has written the provider already, behind a
   `#`. Change the `[models]` section that is there, because a section can appear only once.

   ```toml
   # texo.toml
   [providers.openai]
   kind = "openai_compat"
   api_key = "secret:openai"

   [models]
   fast = "openai:gpt-6-luna"
   smart = "openai:gpt-6-luna"
   ```

3. Allow the secret in each workflow that uses the model, at the end of the file:

   ```yaml
   permissions:
     secrets: [openai]
   ```

For Anthropic, install `texoflow[anthropic]`, use the name `anthropic` in steps 1 and 3, and write this in
step 2:

```toml
# texo.toml
[providers.anthropic]
kind = "anthropic"
api_key = "secret:anthropic"

[models]
fast = "anthropic:claude-haiku-5-5"
smart = "anthropic:claude-sonnet-5-6"
```

For Gemini, install `texoflow[gemini]`, use the name `gemini`, and write this:

```toml
# texo.toml
[providers.gemini]
kind = "gemini"
api_key = "secret:gemini"

[models]
fast = "gemini:gemini-3.5-flash-lite"
smart = "gemini:gemini-3.8-flash"
```

So far, OpenAI and Anthropic have been tested only against imitated servers, not yet with real models.

`secret:openai` is the name of the key, not the key. A key typed into a workflow by mistake is refused.
`texo doctor` checks all of this, and looks for keys left in the project's files.

Workflows and agents use the names on the left, `fast` and `smart`. To change the model everywhere,
change one line in `texo.toml`. A recording belongs to the model that gave the answers, so `texo test` fails
until you [record again](workflows.md#tests).

### OpenAI's two APIs

OpenAI's own models are asked through its Responses API, because its strongest models use tools only there.
Nothing is stored at OpenAI: every request says `store: false`. While such a model uses tools it also thinks
between the calls, which gives better answers and costs somewhat more. An answer may have up to 32,000 tokens,
thinking included; `max_tokens` on a step or an agent sets a lower limit.

To go back to the older API, add a line to the provider:

```toml
# texo.toml
[providers.openai]
kind = "openai_compat"
api_key = "secret:openai"
api = "chat_completions"
```

Every other server is asked through Chat Completions, the API that Ollama, Groq and the rest speak.

### Other servers

`openai_compat` works with any server that speaks OpenAI's API. Give its address, and allow the key to
be sent there:

```toml
# texo.toml
[providers.groq]
kind = "openai_compat"
base_url = "https://api.groq.com/openai/v1"
api_key = "secret:groq"

[models]
fast = "groq:llama-3.3-70b-versatile"
```

```bash
texo secrets set groq --host api.groq.com
```

Without `--host`, the key is not sent. This way a changed `texo.toml` cannot send your key to somebody
else's server.

## Set a spending limit

```toml
# texo.toml
[limits]
max_cost_usd_per_run = 0.50
max_cost_usd_per_day = 5.00
```

`texo init` has written a `[limits]` section already. Change that one.

The limit is checked before each model call, using a price table that comes with Texo Flow. A call that
broke off may still be billed, so it counts with an estimate. A model the table does not know is counted at
the highest price in it. Providers keep the beginning of a prompt for some minutes: reading it again costs
less, and keeping it costs more with some models. Both are counted. You can give your own prices:

```toml
# texo.toml
[prices."groq:llama-3.3-70b-versatile"]
input = 0.59
output = 0.79
```

## Next

- [Agents](agents.md)
- [Workflows](workflows.md)
- [The Studio](studio.md)
- [When something does not work](troubleshooting.md)
