# How Texo Flow is built

This page is for people who change Texo Flow itself. It says what happens when a workflow runs, where each
part lives, and what you have to touch to add something. Every module also starts with a few lines about
its purpose; read those next.

## What happens when a workflow runs

1. **Read.** `spec/yamlio.py` reads the YAML file and `spec/` checks its form. The result is a `FlowSpec`.
2. **Check.** `compile/compiler.py` checks everything that can be known before a run: names, types,
   expressions, templates, permissions. It collects all problems instead of stopping at the first.
   `security/trifecta.py` follows untrusted and private values through the steps. The result is a `Plan`.
3. **Load.** `workflow.load()` does both, and puts the plan together with a `Runtime`: the project, the
   model providers, the tools, the secrets and the run history.
4. **Run.** `runtime/executor.py` starts each step when the steps before it are done, side by side where
   possible. It handles retries, timeouts and fallback models.
5. **Do the step.** `nodes/` has one handler for each kind of step. A handler gets a `NodeCall` and returns
   the step's output.
6. **Reach outside.** A handler never does this alone. Model calls go through `RunContext.call_model`, which
   checks the budget first. Tools go through `RunContext.call_tool`. Requests go through `security/net.py`.
7. **Save.** Each finished step goes to `.texo/runs.sqlite` (`runtime/checkpoints.py`), so `resume()` can go
   on from there. For an approval, the run is saved as paused and ends.

An `Agent` that runs alone skips steps 1 to 4 and starts with its tool loop, `agents/loop.py`. An `agent`
step uses the same loop.

## Where things are

| Folder in `src/texoflow/` | What it holds |
| --- | --- |
| `spec/` | The file formats, and reading and writing them. Nothing else defines a format. |
| `compile/` | Checks, expressions, and the plan the runtime follows |
| `runtime/` | The executor, values, budgets, templates, answers against a schema, run history |
| `nodes/` | One handler for each kind of step |
| `agents/` | The `Agent` class, the tool loop, the router |
| `providers/` | One adapter for each kind of model provider, prices, and the fake provider |
| `security/` | Permissions, secrets, requests, masking, untrusted text |
| `export/` | Workflows as Python files. `parts/` holds the functions that are copied into such a file. |
| `cli/` | The `texo` command. `__init__.py` reads options; `commands.py` and the files beside it do the work. |
| `studio/` | The Studio's server. The page itself is in `frontend/`. |
| `advisor/`, `templates/` | The three-question wizard, and the starter projects |

At the top, `workflow.py` and `agents/agent.py` are the public interface, `project.py` reads `texo.toml`,
`tools.py` is what a tool function gets as `texo`, and `errors.py` has the errors people see.

## Rules that must stay true

People trust Texo Flow with their keys and their money. A change must not break these:

- **No text becomes code.** No `eval`, `exec`, `pickle`, unsafe YAML or shell commands. Expressions have
  their own small parser. `tests/test_banned_calls.py` checks this.
- **Secrets have one door,** `security/secrets.py`. A value that was read is masked everywhere by
  `security/redact.py`. A stored key goes only to hosts it was stored for.
- **Requests for workflows and tools have one door,** `security/net.py`. It checks the address it
  connects to, not only the name, and does not follow redirects. Clients for model providers do not follow
  redirects either, and ignore proxy settings and headers from the environment.
- **Permissions only get narrower.** A `Grant` is a list of layers, such as workflow and agent, and all of
  them have to allow an access. No layer means no access.
- **The budget is asked before a call, not after.** A call that broke off is charged an estimate.
- **An approval counts for one exact value.** Values are copied before they are shown and passed on.
- **A resumed run is the same run.** Its fingerprint covers the workflow, `texo.toml`, agents, prompts and
  tool code. If one changed, `resume()` refuses.
- **Saving keeps the person's file.** Comments, order and quotes stay when the Studio writes YAML.
- **The Studio is for this computer.** It listens on `127.0.0.1`, every route needs the session, and it
  loads nothing from the internet.
- **An error says what went wrong and how to fix it,** and never contains a secret.
- **`import texoflow` stays fast.** Heavy packages are imported inside functions. A test checks this.

## Adding something

### A kind of step

1. `spec/nodes.py`: a class, and its place in `Node` and `NODE_CLASSES`.
2. `compile/compiler.py`: a method that checks it and sets its output type, listed in `_HANDLERS`.
3. `security/trifecta.py`, the method `node`: what it reads, and whether it sends something out. **Do not
   skip this.** A kind that is not mentioned passes labels on and counts as harmless.
4. `compile/score.py`, `kind_of`: fixed, bounded or agentic. A kind that is not mentioned counts as fixed.
5. `nodes/`: the handler, listed in `HANDLERS`.
6. `frontend/src/`: `lib/types.ts`, `lib/edit.ts`, `lib/graph.ts`, `nodes/kinds.ts`, `nodes/glyphs.tsx` and
   `nodes/StepCard.tsx`.
7. `scripts/make_reference.py`: a description, then run it. Add the step to [Workflows](workflows.md).

### A kind of model provider

Most servers speak OpenAI's API and only need a `base_url`. For one that does not:

1. `providers/<name>.py`: a class with `async complete(request) -> ChatResponse`. Use `safe_client`,
   `provider_error` and `missing_extra` from `providers/_sdk.py`.
2. `project.py`: its name in `ProviderConfig.kind`. `providers/_sdk.py`: its address in `DEFAULT_URLS`.
3. `runtime/context.py`, `Providers._build`: create it.
4. `providers/models.toml`: prices. Without one, a model counts as the most expensive in the table.
5. `security/redact.py`: how its keys begin, in `KEY_KINDS` and `OWN_KEYS`.
6. `pyproject.toml`: its package as an extra. `cli/doctor.py`: the same in `_PACKAGES`.
7. `tests/providers/test_protocol.py`: add it to the list.

### A command

Read the options in `cli/__init__.py` and do the work in `cli/commands.py`. Call it through `_call`, which
prints errors. Then run `scripts/make_reference.py`.

### A route of the Studio

Add it to `routes()` in `studio/api.py`. `studio/guard.py` has checked the host, the origin and the session
before it is called. `tests/studio/test_routes.py` has the full list of routes, so that adding one is a
decision and not an accident.

### A check for `texo lint`

Call `self.report(code, message, fix, place, step)` in the compiler. Use a warning if there can be a good
reason to do it anyway. The Studio shows it without further work.

### A template

Add a folder in `templates/` with a `template.toml`, and its answers in `scripts/record_demos.py`. Run that
script. The tests find the template by themselves.

## Tests

| Folder in `tests/` | What it covers |
| --- | --- |
| `spec/`, `compile/`, `runtime/`, `providers/`, `cli/`, `studio/`, `templates/`, `export/`, `advisor/` | The part with the same name |
| `security/` | What must not be possible. A fixed security problem gets its test here. |
| `adversarial/` | Odd input: huge or broken files, strange characters, attempts to mislead a model |
| `perf/` | That it stays fast |
| `e2e/` | The Studio in a real browser. Pictures are saved in `.texo/screens/`. |
| `live/` | Real model providers. Skipped unless `TEXO_LIVE=1` is set; they cost money. |
| `test_guide.py` | Every example in this guide loads, and every link leads somewhere |

Tests use `FakeProvider` and a keychain in memory. `make_flow` in `tests/conftest.py` turns a few lines of
YAML into a workflow.

## The Studio's page

`frontend/` is a React app. `npm run build` writes it to `src/texoflow/studio/static`, which is not in Git
but is part of the released package. There is no separate development server: build, then reload the page
that `texo studio` opened.

- `routes/Editor.tsx` puts the page together. `canvas/`, `panels/` and `nodes/` hold its parts, and `ui/`
  the buttons and fields they share. `/styleguide` shows all of those.
- `lib/edit.ts` has the changes to a workflow, as plain functions. The server checks each result, so the
  page does not repeat the rules.
- `lib/useDraft.ts` saves and undoes, `lib/useRun.ts` follows a run, `lib/api.ts` talks to the server.
- Colours and sizes come from `theme/tokens.css` only.

## Good to know

- `runtime/` and `nodes/` import each other. That is why some imports are inside functions.
- The run history has no version number. `CREATE TABLE IF NOT EXISTS` does not add a column to a table
  that is there, so a change to it needs a plan for existing files.
- A row in `runs` whose `fingerprint` is `agent` is not a run. It only keeps what was spent, for the limit per
  day: by an agent on its own, or by a run that was deleted. Nothing lists such rows.
- A Python thread cannot be stopped. A tool that is not `async` may still be working after its timeout,
  which is why such a step is not tried again.
