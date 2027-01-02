# Agents

An agent is a worker with one task. You describe it once, in a file or in the Studio, and use it in as
many workflows as you like.

```bash
texo agents new stock_clerk
```

makes `agents/stock_clerk.agent.yaml`. Filled in, it could look like this:

```yaml
# agents/stock_clerk.agent.yaml
version: 1
id: stock_clerk
name: Stock clerk
description: Knows what the shop has in stock, and what it costs.
task: Answer the question about our stock.
instructions: >-
  Look up every item before you answer. If the shop does not have it, say so.
model: fast
tools: [find_item]
output_schema:
  answer: {type: string}
  in_stock: {type: boolean}
limits: {max_steps: 6, max_cost_usd: 0.05}
```

- **`description`** says what the agent is good at. A router reads it to choose between agents.
- **`task`** is the job itself. **`instructions`** is how to do it: text, or the name of a file such as
  `prompts/stock_clerk.md`.
- **`model`** is one of your own names for models, from `[models]` in `texo.toml`.
- **`tools`** are the functions it may call. `find_item` is made in the next section.
- **`output_schema`** lists the fields of the answer. If the model gets them wrong it is asked once more,
  and then the step fails. Without a schema, the output is `text`.
- **`limits`** ends the work when it takes too many model calls or too much money.
- **`permissions`** is what the agent may reach: hosts, files and secrets. This agent needs none. The
  workflow that uses an agent has to allow the same.

Every field is in the [file format reference](file-format.md#agent-file).

## Tools

A tool is a Python function in your project. This one needs no network and no key. Put it in a file, for
example `tools.py`:

```python
# tools.py
STOCK = {
    "needles 4 mm": {"left": 12, "price": 6.50},
    "needles 5 mm": {"left": 3, "price": 6.50},
    "blue wool": {"left": 0, "price": 4.20},
}


def find_item(words: str) -> dict:
    """Items with one of the words in their name."""
    wanted = words.lower().split()
    return {"items": {n: item for n, item in STOCK.items() if any(w in n for w in wanted)}}
```

and name it in `texo.toml`. The model sees the description and the arguments, not the code:

```toml
# texo.toml
[tools.find_item]
function = "tools:find_item"
description = "Find items in the shop by words in their name."
input_schema = { words = { type = "string" } }
```

Now ask the agent something:

```bash
texo agents try stock_clerk "Do you have 4 mm needles?"
```

This uses the model that `fast` stands for. The Studio has the same under "Try it".

After you change a tool, restart the program that uses it. A run is refused if the code changed under it.

## Use it in a workflow

An `agent` step gives the agent its input, and later steps read the fields of its answer:

```yaml
# workflows/ask_shop.flow.yaml
version: 1
name: ask_shop
inputs:
  question: {type: string}
outputs:
  answer: {type: string, from: $look_up.answer}
nodes:
  look_up: {type: agent, agent: stock_clerk, input: $inputs.question}
```

```bash
texo run ask_shop -i question="Is there any blue wool left?"
```

[Workflows](workflows.md) has the rest. This page goes on with what tools can do.

## Tools that reach outside

A tool that takes a `texo` parameter gets network, files and secrets through it: `texo.fetch`,
`texo.read_text`, `texo.read_folder`, `texo.write_text` and `texo.secret`. In an ordinary function, not
`async`, use `texo.fetch_sync`. The address in this example is made up, so put in one of your own:

```python
# web.py
from texoflow.tools import ToolContext


async def search(query: str, texo: ToolContext) -> dict:
    """Search the web."""
    page = await texo.fetch("https://api.search.example.com/find", params={"q": query})
    return {"results": page["text"][:4000]}
```

```toml
# texo.toml
[tools.search]
function = "web:search"
description = "Search the web. Returns the best matches as text."
input_schema = { query = { type = "string" } }
output_trust = "untrusted"
outbound = true
```

The last two lines are labels, and the [security check](security.md#the-dangerous-mix)
relies on them:

| Label | Set it when the tool |
| --- | --- |
| `output_trust = "untrusted"` | returns something other people wrote: a web page, an email, a file |
| `reads_private = true` | reads private data, or uses a secret |
| `outbound = true` | can send something out |

The agent that uses the tool has to allow the host, and so has the workflow:

```yaml
permissions:
  network: [api.search.example.com]
```

The methods of `texo` follow these permissions, and refuse whatever the labels do not mention: `fetch` needs
`outbound = true` and `output_trust = "untrusted"`, and `read_text`, `read_folder` and `secret` need
`reads_private = true`. A tool that
never uses `texo` can do whatever Python can, and Texo Flow cannot check it, so set its labels with care.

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

### Tools of other programs and services

Many offer their functions through MCP. [Tools from MCP servers](mcp.md) says how to use them.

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
# agents/shopkeeper.agent.yaml
version: 1
id: shopkeeper
name: Shopkeeper
description: Answers what customers ask the shop.
task: Answer the customer. Ask the stock clerk what we have and what it costs.
model: smart
delegates: [stock_clerk]
limits: {max_steps: 12, max_delegations: 4}
```

What a delegate spends counts towards the limits of the agent that asked. Agents cannot delegate in a
circle.

## Skills

Instructions that several agents share, or that an agent needs only now and then, can live in folders of their own.
See [Skills](skills.md).
