<!-- Written by scripts/make_reference.py. Change the code or that script, not this page. -->

# File format reference

Four kinds of file make a project. All are text, and an unknown field is an error, so a typing mistake is never silently ignored.

| File | What it holds |
| --- | --- |
| `workflows/<name>.flow.yaml` | [A workflow](#workflow-file) |
| `agents/<id>.agent.yaml` | [An agent](#agent-file) |
| `workflows/<name>.test.yaml` | [Tests for a workflow](#test-file) |
| `texo.toml` | [Models, tools and limits of the project](#texotoml) |

The Studio also keeps `workflows/<name>.layout.json`, which only says where steps are drawn.

YAML files may be 256 KiB long and nest 64 levels deep. Anchors, aliases, merge keys and tags are refused. Ids start with a letter and use letters, digits and `_`.

## Workflow file

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `version` | `1` | required | The file format version. |
| `name` | text | required | The workflow's name. Use the same name for the file. |
| `description` | text |  | One sentence about what it does. |
| `inputs` | [field](#fields) by name |  | What `run()` takes, by name. |
| `outputs` | [output](#fields) by name |  | What a run returns, by name. |
| `nodes` | [step](#steps) by name | required | The steps, by id. |
| `edges` | list of pair of ids |  | Pairs of step ids: the second runs after the first. |
| `limits` | [limits](#limits) |  | Caps on a whole run. |
| `permissions` | [permissions](#permissions) |  | What the steps may reach. |
| `accept_risk` | text by name |  | `trifecta: <reason>` turns that error into a warning. |

## Steps

Every step has a `type`, and these fields if you want them:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `description` | text |  | A note for people; the Studio shows it. |
| `retry` | [retry](#retry) |  | Try again after a failure that may pass. |
| `timeout_s` | number, above 0 to 86,400 |  | Stop the step after this many seconds. |

### agent

Run a library agent (by id) or a one-off inline agent.

Output: `{text}`, or the fields of the agent's `output_schema`.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `agent` | text or [agent](#agent-file) | required | An agent's id, or a whole agent written here. |
| `input` | value |  | What the agent gets. |
| `task` | text |  | Replaces the agent's task in this step only. |
| `tools` | list of text |  | A shorter list than the agent's own tools. |
| `limits` | [limits](#limits) |  | Tighter limits than the agent's own. |
| `fallback_model` | text |  | The model to use if the first one fails. |

### router

Pick one agent: rules first, then a model reading the agents' descriptions.

Output: What the chosen agent returns.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `agents` | list of text | required | The agents to choose from. |
| `input` | value |  | What the chosen agent gets. |
| `model` | text |  | The model that chooses when no rule fits (default: the alias `fast`). |
| `rules` | list of [rule](#router) |  | Conditions tried in order, before any model is asked. |
| `default` | text |  | The agent to use when no rule fits, instead of asking a model. |

Each rule:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `when` | text | required | A condition. |
| `agent` | text | required | The agent to use when it is true. |

### parallel

Fan out: every step after this one starts at the same time.

Output: Its `input`.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `input` | value |  | A value to pass on, read as `$<this step>`. |

### merge

Wait for every incoming edge and combine the results.

Output: The outputs of the steps before it.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `mode` | `object`, `list` | `object` | `object` gives `{step id: output}`, `list` a list in edge order. |

### loop

Repeat a few steps until `until` is true or `max_rounds` is reached.

Output: The outputs of the last round by step id, and `rounds`.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `input` | value |  | Values the steps inside read as `$loop.input.<field>`. |
| `max_rounds` | whole number, 1 to 50 | required | The most rounds to run. |
| `until` | text |  | A condition checked after each round; the loop ends when it is true. |
| `nodes` | [step](#steps) by name | required | The steps of one round. |
| `edges` | list of pair of ids |  | Their order. |

### llm

One model call, optionally with a validated output schema.

Output: `{text}`, or the fields of `output_schema`.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `model` | text | required | A model alias from `texo.toml`. |
| `prompt` | text | required | The prompt, or a file such as `prompts/classify.md`. |
| `system` | text |  | A system prompt, or a file. |
| `input` | value |  | Added after the prompt, or used by `{{ name }}` in it. |
| `output_schema` | [field](#fields) by name |  | The fields the answer must have. Without it the output is `{text}`. |
| `temperature` | number, 0 to 2 | `0.0` | Left out for models that do not take it. |
| `fallback_model` | text |  | The model to use if the first one fails. |

### tool

Call a tool registered in `texo.toml`.

Output: What the function returns.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `tool` | text | required | A tool from `texo.toml`. |
| `input` | value |  | The arguments, by name. |

### http

Call a REST endpoint on an allowlisted host.

Output: `{status, headers, body}`.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `method` | `GET`, `POST`, `PUT`, `PATCH`, `DELETE` | `GET` | The request method. |
| `url` | text | required | A fixed address, starting with `https://`. |
| `query` | value |  | Query parameters, by name. |
| `headers` | text by name |  | Fixed headers. Keys and tokens are refused here; use `auth`. |
| `body` | value |  | Sent as JSON. |
| `auth` | [auth](#http) |  | Sends a stored secret with the request. |
| `response` | `json`, `text` | `json` | Read the answer as JSON or as text. |
| `max_bytes` | whole number, 1 to 50,000,000 | `1000000` | The largest answer to accept. A step's result holds 10,000,000 at most. |

Each auth:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `secret` | text | required | The secret's name. |
| `scheme` | `bearer`, `header` | `bearer` | `bearer` sends `Bearer <secret>`, `header` the secret alone. |
| `header` | text | `Authorization` | The header to send it in. |

### branch

Choose the next step from safe expressions; the other targets are skipped.

Output: `{goto}`: the id of the step it chose.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `cases` | list of [case](#branch) | required | Tried in order; the first true one wins. |
| `default` | text |  | The step to go to when none is true. |

Each case:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `when` | text | required | A condition. |
| `goto` | text | required | The step to go to. It needs an edge from this step. |

### map

Run one sub-step for every item of a list (`$item` inside the sub-step).

Output: A list with the output for each item, in order.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `over` | text | required | A reference to a list. |
| `node` | [step](#steps) | required | The step to run for each item, which it reads as `$item`. |
| `concurrency` | whole number, 1 to 32 | `4` | How many run at the same time. |
| `max_items` | whole number, 1 to 10,000 | `100` | A longer list is an error. |

### transform

Fill a template (sandboxed Jinja2) or reshape data with `set`.

Output: `{text}` with `template`, the named values with `set`.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `input` | value |  | Values for the template. |
| `template` | text |  | Text with `{{ name }}`; the output is `{text}`. |
| `set` | value |  | Named values, which are the output. |

### human_approval

Pause until a person approves (CLI, Studio or callback). Never auto-approved.

Output: `{approved, value}`, and `note` if the person wrote one. Without one, `$step.note` is empty.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `input` | value |  | The value the person sees and approves. |
| `message` | text |  | The question to ask. |
| `on_reject` | `stop`, `continue` | `stop` | `stop` ends the run. `continue` passes on `approved: false`. |

### input

The workflow's typed inputs, as a step on the canvas (same values as `$inputs`).

Output: The workflow's inputs.

### output

Set the workflow's outputs.

Output: The values it sets.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `values` | values by name | required | Workflow outputs, by name. |

## References

A value that starts with `$` is read from somewhere else when the step runs. Write `$$` for text that starts with a dollar sign.

| Reference | Value |
| --- | --- |
| `$inputs.ticket` | An input of the workflow |
| `$classify` | Everything the step `classify` returned |
| `$classify.category` | One field of it. `$search.results.0` is the first of a list |
| `$item` | Inside `map`: the item at hand |
| `$loop.round`, `$loop.input.<field>` | Inside `loop`: the round, counted from 1, and the loop's input |
| `$loop.last.<step>.<field>` | Inside `loop`: the round before (empty in the first) |

A step can only read from steps that run before it.

## Conditions

`when` and `until` take a small, safe expression language: `==`, `!=`, `<`, `<=`, `>`, `>=`, `in`, `not in`, `and`, `or`, `not`, references, text in quotes, numbers, `true`, `false`, `null` and lists. There are no function calls.

```yaml
when: $classify.category in ["billing", "refund"] and not $classify.urgent
```

## Fields

Inputs, outputs and schemas describe their values with these. `{type: string}` is enough for most.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `type` | `string`, `number`, `integer`, `boolean`, `array`, `object`, `any` |  | Taken from `enum`, `items` or `properties` when left out. |
| `description` | text |  | Shown to people, and to models that fill the field in. |
| `enum` | list of values |  | The only values allowed. |
| `items` | [field](#fields) |  | For arrays: the type of each item. |
| `properties` | [field](#fields) by name |  | For objects: the fields. |
| `required` | true or false | `true` | Whether it must be there. |
| `default` | value |  | The value when it is left out (for an output: when its step was). |
| `trust` | `trusted`, `untrusted` |  | `untrusted` for content written by somebody else. |
| `sensitivity` | `public`, `private` |  | `private` for data that must not leak. |

An output of a workflow has one field more:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `from` | text |  | The reference that gives the output its value. |

## Limits

A smaller number is always stricter, and the strictest limit that applies wins.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `max_steps` | whole number, 1 to 200 |  | Model calls. An agent has 8 unless it says otherwise. |
| `max_cost_usd` | number, 0 or more |  | Spending in US dollars. 0 allows only models that cost nothing. |
| `timeout_s` | number, above 0 to 86,400 |  | Seconds. The time a person takes to answer an approval does not count. |
| `max_delegations` | whole number, 0 to 50 |  | Hand-offs from one agent to another. An agent has 4 unless it says otherwise, and they go at most 3 agents deep. |

## Permissions

Anything not listed is blocked when the step runs.

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `network` | list of text |  | Hosts, such as `api.example.com` or `*.example.com`. |
| `private_network` | true or false | `false` | Let those hosts be private or local addresses. |
| `files` | [file permissions](#permissions) |  | Files in the project. |
| `secrets` | list of text |  | Names of stored secrets, the model provider's included. |

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `read` | list of text |  | Paths or patterns such as `data` or `notes/*.md`. |
| `write` | list of text |  | The same; writing allows reading too. |

## Retry

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `attempts` | whole number, 1 to 10 | `1` | How many times to try in all. |
| `backoff_s` | number, 0 to 300 | `1.0` | Seconds before the second try; it doubles each time. |

## Agent file

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `version` | `1` | required | The file format version. |
| `id` | text | required | The same as the file name: `agents/<id>.agent.yaml`. |
| `name` | text | required | The name people see. |
| `description` | text | required | What the agent is good at. Routers read it to choose an agent. |
| `task` | text | required | The job it does each time. |
| `instructions` | text |  | The system prompt, or a file such as `prompts/researcher.md`. |
| `model` | text | required | A model alias from `texo.toml`. |
| `tools` | list of text |  | The only tools it may use. |
| `delegates` | list of text |  | Other agents it may hand work to. |
| `skills` | list of text |  | Folders in `.agents/skills/` with instructions that it loads when its work calls for them. |
| `input_schema` | [field](#fields) by name |  | The fields it needs. Without it, it takes any input. |
| `output_schema` | [field](#fields) by name |  | The fields it answers with. Without it the output is `{text}`. |
| `limits` | [limits](#limits) |  | Caps on one use of the agent. |
| `permissions` | [permissions](#permissions) |  | What it may reach. The workflow has to allow it too. |
| `color` | `indigo`, `teal`, `plum`, `slate`, `madder`, `weld`, `saffron`, `moss` | `indigo` | Its colour in the Studio. |
| `icon` | `search`, `compass`, `pen`, `note`, `book`, `chat`, `headset`, `people`, `receipt`, `coins`, `wrench`, `code`, `chart`, `scales`, `shield`, `checklist`, `mail`, `calendar`, `globe`, `megaphone`, `box`, `bulb`, `flask`, `image`, `spool` |  | Its icon in the Studio. Without one, the Studio picks one that fits. |

## Test file

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `version` | `1` | required | The file format version. |
| `flow` | text |  | The workflow to test. Without it, the one the file is named after. |
| `recording` | text |  | A file next to this one. Without it, `<flow>.recording.json`. |
| `tools` | values by name |  | What a tool gives back in these tests, by its name, instead of being called. Tools of MCP servers need one: tests start no servers. |
| `cases` | list of [case](#test-file) | required | The cases, run one by one. |

Each case:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `name` | text | required | What the case shows. |
| `inputs` | values by name |  | The workflow's inputs. |
| `approve` | true or false |  | Answers every approval. Left out, the run stays paused. |
| `expect` | [expect](#test-file) |  | What must come out. |

What a case expects:

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `status` | `completed`, `paused`, `failed`, `rejected` | `completed` | How the run must end. |
| `outputs` | values by name |  | Exact values, or `{contains: some text}`. |
| `error_contains` | text |  | Text that must be in the error. |

## texo.toml

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `project` | [project](#texotoml) |  | About the project. |
| `providers` | [provider](#texotoml) by name |  | Where models run, by a name you choose. |
| `models` | text by name |  | Your names for models, each as `provider:model`. |
| `tools` | [tool](#texotoml) by name |  | Python functions that agents and steps may call. |
| `mcp` | [server](#texotoml) by name |  | MCP servers whose tools the project uses. |
| `limits` | [limits](#texotoml) |  | Spending caps for the whole project. |
| `prices` | [price](#texotoml) by name |  | Your own prices, by `provider:model`. |

### `[project]`

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `name` | text | `texo-project` | The project's name. |

### `[providers.<name>]`

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `kind` | `openai_compat`, `anthropic`, `gemini`, `fake` | required | `openai_compat` is OpenAI, and every server that speaks its API. |
| `base_url` | text |  | The server. Left out, the vendor's own. |
| `api` | `responses`, `chat_completions` |  | Which of its two APIs OpenAI is asked through. Left out, `responses`. Only for OpenAI itself. |
| `api_key` | text |  | `secret:<name>`, never the key itself. |
| `timeout_s` | number, above 0 to 3,600 | `120.0` | Seconds to wait for an answer. |

### `[tools.<name>]`

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `function` | text |  | `module:function`, such as `tools:search` in `tools.py`. |
| `mcp` | text |  | `server:tool`, for a tool of an MCP server. Instead of `function`. |
| `description` | text |  | What it does. Models read it. For the tool of a server, the server's own unless you write one. |
| `input_schema` | [field](#fields) by name |  | Its arguments; `{}` if it takes none. Without it, any are passed on, and a model has to guess them. |
| `output_schema` | [field](#fields) by name |  | The fields it returns; checked at run time. |
| `output_trust` | `trusted`, `untrusted` | `trusted` | `untrusted` if it returns web, email or file content. |
| `reads_private` | true or false | `false` | It reads private data or a secret. |
| `outbound` | true or false | `false` | It can send data out. |
| `installed` | true or false | `false` | Allow a function of an installed package. |

### `[mcp.<name>]`

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `command` | list of text |  | The program and its arguments. `{project}` is the project's folder, `{python}` the Python that runs Texo Flow. Either this or `url`. |
| `url` | text |  | The address of a service, for servers that are not on this computer. |
| `env` | text by name |  | Variables for the program. `secret:<name>` for keys. |
| `token` | text |  | `secret:<name>`, sent to `url` as a bearer token. |
| `token_header` | text |  | The header for the token, if the service wants another one. |
| `timeout_s` | number, 1 to 600 | `60.0` | Seconds one call may take. |
| `data` | list of text |  | Files and folders of the project that the program reads or changes, and never runs, as `{project}/...`. Changes in them do not ask for trust again. |

### `[limits]`

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `max_cost_usd_per_run` | number, 0 or more |  | Spending of one run, in US dollars; 0 as above. |
| `max_cost_usd_per_day` | number, 0 or more |  | Spending since midnight, all runs together; 0 as above. |

### `[prices."<provider>:<model>"]`

| Field | Type | Default | What it is |
| --- | --- | --- | --- |
| `input` | number, 0 to 10,000 | required | US dollars for a million input tokens. |
| `output` | number, 0 to 10,000 | required | US dollars for a million output tokens. |
