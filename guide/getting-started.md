# Getting started

## Install

You need Python 3.11 or newer.

```bash
pip install "texoflow[studio,openai]"
```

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

`texo init` never overwrites a file, so it is safe in a folder you already use. `texo templates` lists
the starters, and `texo init --wizard` picks one for you after three questions.

## Run it without a model

```bash
texo run --demo support_triage
```

The answers come from a recording. The run stops at the approval step and asks you, because a run never
approves itself. When there is nobody to ask, for example in a script, it ends as `paused` with exit
code 3.

## Run it on your computer

The project uses [Ollama](https://ollama.com) until you change it. Install it, then:

```bash
ollama pull llama3.2
texo run support_triage -i ticket="The export button does nothing."
```

If the run pauses and you were not asked, it prints the command that answers it.

If something does not work, ask:

```bash
texo doctor
```

It says whether Ollama is running, whether the models in `texo.toml` are pulled, and how much text a loaded
model can see. Ollama often gives a model a context of 4,096 tokens, which is a few pages, and cuts longer
prompts without an error. To raise it, set `OLLAMA_CONTEXT_LENGTH`, for example to 16384, and start Ollama
again. The model then needs more memory.

## Use a hosted model

Three places have to agree. This example is for OpenAI; the other two work the same way. So far, OpenAI
and Anthropic have been tested only against imitated servers, not yet with real models.

1. Store the key. You type it at a hidden prompt, and it goes into your computer's keychain.

   ```bash
   texo secrets set openai
   ```

2. Tell `texo.toml` about the provider and the model:

   ```toml
   # texo.toml
   [providers.openai]
   kind = "openai_compat"
   api_key = "secret:openai"

   [models]
   fast = "openai:gpt-6-luna"
   smart = "openai:gpt-6-luna"
   ```

3. Allow the secret in each workflow that uses the model:

   ```yaml
   permissions:
     secrets: [openai]
   ```

`secret:openai` is the name of the key, not the key. A key typed into a workflow by mistake is refused.
`texo doctor` checks all of this, and looks for keys left in the project's files.

Workflows and agents use the names on the left, `fast` and `smart`. To change the model everywhere,
change one line in `texo.toml`.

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

`texo init` has written a `[models]` and a `[limits]` section already. Change those: a section can appear
only once.

The limit is checked before each model call, using a price table that comes with Texo Flow. A call that
broke off may still be billed, so it counts with an estimate. A model the table does not know is counted at
the highest price in it. You can give your own:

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
