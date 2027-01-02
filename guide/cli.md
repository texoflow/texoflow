<!-- Written by scripts/make_reference.py. Change the code or that script, not this page. -->

# Command line reference

Commands look for `texo.toml` in the current folder and the folders above it. `texo --version` shows the version, and `--help` works on every command.

| Exit code | Meaning |
| --- | --- |
| 0 | Done |
| 1 | It failed, was rejected, or found problems |
| 2 | The command was typed wrong |
| 3 | The run is paused and waits for an approval |

Output is plain text when it is piped or when `NO_COLOR` is set.

## texo init

Set up Texo Flow in a project folder. Never overwrites existing files.

```
texo init [folder] [options]
```

| | |
| --- | --- |
| `folder` | The project folder (default: here). |
| `--template`, `-t` | Starter workflow to add (see 'texo templates'). |
| `--bare` | Only texo.toml and folders, no template. |
| `--wizard` | Answer three questions to find the right template (offline). |

## texo studio

Open the visual editor in your browser. Only this computer can reach it.

```
texo studio [options]
```

| | |
| --- | --- |
| `--port` | The port to use (default: 4747, or a free one). |
| `--open`, `--no-open` | Open the browser, or only print the link. |

## texo run

Run a workflow. Exit codes: 0 completed, 1 failed or rejected, 3 paused for approval.

```
texo run [flow] [options]
```

| | |
| --- | --- |
| `flow` | Workflow name (from workflows/) or path. With --demo: a template name. |
| `--input`, `-i` | An input as name=value (repeat). Non-text inputs are JSON. |
| `--input-file` | A JSON file with the inputs. |
| `--demo` | Run a template on recorded answers: no API key, no cost. |
| `--approve`, `--reject` | With --resume or --demo: answer the approval the run is waiting at. (In a terminal you are asked instead.) |
| `--resume` | Continue a paused or failed run by id. |
| `--seal` | With --approve or --reject: the code shown with the value, so the answer counts for that value only. |
| `--note` | A note to keep with your approval. |
| `--record` | Save the model answers to a recording (for texo test). Recordings hold the answers in full: check them before you commit them. |
| `--replay` | Answer from a recording instead of calling models. |
| `--json` | Print the result as JSON. |

With `--json`, the command prints one object with these fields:

| Field | |
| --- | --- |
| `run_id` | The id for `--resume`. |
| `status` | `completed`, `paused`, `rejected` or `failed`. |
| `outputs` | The outputs by name. Empty unless the run is completed. |
| `cost_usd` | What the whole run has cost, with the parts before a `--resume`. |
| `duration_s` | How long this command worked on it, in seconds. |
| `error` | What went wrong and how to fix it, or `null`. |
| `pending` | The approvals it waits for: `node` (the step), `message`, `value` and `seal`. |

An answer without `--seal` answers nothing: `error` says so, and `outputs`, `cost_usd` and
`duration_s` are left out. A run that cannot start, for example because an input is missing, prints
no JSON. The message is on the error output, and the exit code is 1.

## texo lint

Check workflows for errors and security risks before running them.

```
texo lint [flows...] [options]
```

| | |
| --- | --- |
| `flows` | Workflows to check (default: all). |
| `--json` | Print what was found as JSON, for programs. |

## texo schema

Print the JSON Schema of a kind of file, for editors and coding agents.

```
texo schema [kind]
```

| | |
| --- | --- |
| `kind` | The kind of file: flow, agent, test or project. |

## texo test

Run workflows/<flow>.test.yaml cases on recorded model answers.

```
texo test [flows...]
```

| | |
| --- | --- |
| `flows` | Workflows to test (default: all). |

## texo export

Write a workflow as a Python file that runs without Texo Flow.

```
texo export <flow> [options]
```

| | |
| --- | --- |
| `flow` | Workflow name (from workflows/) or path. |
| `--to` | The SDK the file uses: openai, anthropic or gemini (default: the one that fits the workflow's models). |
| `--out` | The file to write (default: <flow>_<sdk>.py in the project folder). |
| `--accept-losses` | Write the file without asking about what it leaves out. |
| `--force` | Replace a file that was exported before. |

## texo doctor

Check your setup and local model servers, and scan the project for leaked API keys.

```
texo doctor [path]
```

| | |
| --- | --- |
| `path` | Folder to check (default: the whole project). |

## texo templates

List starter workflows.

```
texo templates
```

## texo mcp trust

Show a server and its tools, and ask whether this project may use them.

```
texo mcp trust <server> [options]
```

| | |
| --- | --- |
| `server` | The server's name: files for [mcp.files] in texo.toml. |
| `--add` | Also add this tool of the server to texo.toml (repeat for more). |
| `--check` | Only say whether it is trusted, and print its hash for CI. |

## texo mcp list

List the project's servers and whether they are trusted. Starts none.

```
texo mcp list
```

## texo mcp untrust

Take the trust in a server back.

```
texo mcp untrust <server>
```

| | |
| --- | --- |
| `server` | The server's name. |

## texo runs list

List the latest runs in this project.

```
texo runs list [flow] [options]
```

| | |
| --- | --- |
| `flow` | Only runs of this workflow. |
| `--limit`, `-n` | How many to show, the latest first. |
| `--json` | Print them as JSON. |

## texo runs show

Show one run: its inputs, the result of each step, its outputs and its error.

```
texo runs show <run_id> [options]
```

| | |
| --- | --- |
| `run_id` | The run's id, as texo runs list shows it. |
| `--json` | Print it as JSON, with whole results. |

## texo runs rm

Delete runs with their inputs and results. They cannot be brought back.

```
texo runs rm [run_ids...] [options]
```

| | |
| --- | --- |
| `run_ids` | The runs to delete, by id. |
| `--older-than` | Delete every run that ended this long ago, like 12h, 30d or 8w. Runs that wait for an approval are kept. |
| `--yes`, `-y` | With --older-than: do not ask first. |

## texo agents new

Create agents/<id>.agent.yaml.

```
texo agents new <agent_id> [options]
```

| | |
| --- | --- |
| `agent_id` | The agent's id, like reviewer or billing_agent. |
| `--description`, `-d` | What the agent is good at. |
| `--task` | The job it does each time. |
| `--model`, `-m` | A model alias from texo.toml. |

## texo agents list

List the agents in this project.

```
texo agents list
```

## texo agents try

Send one test input to an agent.

```
texo agents try <agent_id> <text> [options]
```

| | |
| --- | --- |
| `agent_id` | The agent's id. |
| `text` | What to send it. |
| `--replay` | Answer from a recording. |
| `--record` | Save the model answers to a recording. |

## texo secrets set

Store a key in the OS keychain. The value is typed at a hidden prompt, or piped in.

```
texo secrets set <name> [options]
```

| | |
| --- | --- |
| `name` | The secret's name, as texo.toml refers to it (e.g. openai). |
| `--host` | Another server this key may be sent to (repeat for more). The provider's own server, and servers on this computer, are always allowed. |

## texo secrets list

List stored key names (never their values).

```
texo secrets list
```

## texo secrets allow

Let a stored key be sent to one more server.

```
texo secrets allow <name> <host>
```

| | |
| --- | --- |
| `name` | The secret's name. |
| `host` | The server it may also be sent to, like api.groq.com. |

## texo secrets rm

Remove a key from the OS keychain.

```
texo secrets rm <name>
```

| | |
| --- | --- |
| `name` | The secret's name. |
