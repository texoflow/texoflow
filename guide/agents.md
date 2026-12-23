# Agents

An agent is a worker with one task. You describe it once, in a file or in the Studio, and use it in as
many workflows as you like.

```bash
texo agents new researcher
```

makes `agents/researcher.agent.yaml`. Filled in, it could look like this:

```yaml
# agents/researcher.agent.yaml
version: 1
id: researcher
name: Researcher
description: Finds and sums up reliable sources on a question.
task: Answer the question with three to five sources.
instructions: >-
  Prefer official pages to blogs. If the sources disagree, say so.
model: smart
tools: [search]
output_schema:
  answer: {type: string}
  sources: {type: array, items: {type: string}}
limits: {max_steps: 8, max_cost_usd: 0.10}
permissions:
  network: [api.search.example.com]
```

- **`description`** says what the agent is good at. A router reads it to choose between agents.
- **`task`** is the job itself. **`instructions`** is how to do it: text, or the name of a file such as
  `prompts/researcher.md`.
- **`output_schema`** lists the fields of the answer. If the model gets them wrong it is asked once more,
  and then the step fails. Without a schema, the output is `text`.
- **`limits`** ends the work when it takes too many model calls or too much money.
- **`permissions`** is what the agent may reach. The workflow that uses it has to allow the same.

Every field is in the [file format reference](file-format.md#agent-file).

## Try it

```bash
texo agents try researcher "Who invented the zip fastener?"
```

The Studio has the same under "Try it".

## Tools

A tool is a Python function in your project. Put it in a file, for example `tools.py`:

```python
# tools.py
from texoflow.tools import ToolContext


async def search(query: str, texo: ToolContext) -> dict:
    """Search the web."""
    page = await texo.fetch("https://api.search.example.com/find", params={"q": query})
    return {"results": page["text"][:4000]}
```

and name it in `texo.toml`:

```toml
# texo.toml
[tools.search]
function = "tools:search"
description = "Search the web. Returns the best matches as text."
input_schema = { query = { type = "string" } }
output_trust = "untrusted"
outbound = true
```

The last two lines are labels, and the security check relies on them:

| Label | Set it when the tool |
| --- | --- |
| `output_trust = "untrusted"` | returns something other people wrote: a web page, an email, a file |
| `reads_private = true` | reads private data, or uses a secret |
| `outbound = true` | can send something out |

A tool that takes a `texo` parameter gets network, files and secrets through it: `texo.fetch`,
`texo.read_text`, `texo.read_folder`, `texo.write_text` and `texo.secret`. They follow the permissions
and refuse whatever the labels do not mention. In an ordinary function, not `async`, use
`texo.fetch_sync`.

A tool can also be plain Python that never uses `texo`. Texo Flow cannot check what such a function
does, so set its labels with care.

After you change a tool, restart the program that uses it. A run is refused if the code changed under it.

### Ready-made tools

| `function` | What it does |
| --- | --- |
| `texoflow.tools:fetch_url` | Read a web page |
| `texoflow.tools:read_file` | Read a text file of the project |
| `texoflow.tools:read_folder` | Read the `.md` and `.txt` files in a folder |
| `texoflow.tools:write_file` | Write a text file |

Their labels are fixed. Files need `permissions.files`, and pages need `permissions.network`.

### Functions of other packages

A function that is not in your project is refused, because a model could call it with anything. Write a
small function of your own that calls it. If you trust every way it could be called, add
`installed = true` to the tool.

### A tool with a secret

```python
# weather.py
from texoflow.tools import ToolContext


async def forecast(city: str, texo: ToolContext) -> dict:
    """Tomorrow's weather."""
    headers = {"X-Api-Key": texo.secret("weather")}
    url = "https://api.weather.example.com/tomorrow"
    page = await texo.fetch(url, params={"city": city}, headers=headers)
    return {"forecast": page["text"]}
```

```toml
# texo.toml
[tools.forecast]
function = "weather:forecast"
input_schema = { city = { type = "string" } }
output_trust = "untrusted"
reads_private = true
outbound = true
```

```bash
texo secrets set weather --host api.weather.example.com
```

This tool has all three labels, so an agent that can use it is refused by the
[security check](security.md#the-dangerous-mix). Call it from a `tool` step, where no model chooses what
to send.

## Agents that hand work to agents

List other agents under `delegates`, and the agent can use them like tools:

```yaml
# agents/lead.agent.yaml
version: 1
id: lead
name: Project lead
description: Plans the work and hands it to others.
task: Answer the question. Ask the researcher for facts you do not have.
model: smart
delegates: [researcher]
permissions:
  network: [api.search.example.com]
limits: {max_steps: 12, max_delegations: 4}
```

What a delegate spends counts towards the limits of the agent that asked. Agents cannot delegate in a
circle.
