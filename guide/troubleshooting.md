# When something does not work

A message says what went wrong, where, and after `Fix:` what to do. A "node" in it is a step of your
workflow. Two commands look for problems without running anything:

```bash
texo lint
texo doctor
```

`texo lint` checks the workflows. `texo doctor` checks the setup: packages, stored keys, the model servers on
your computer, and keys left in the project's files.

## The command `texo` is not found

```text
texo: command not found
```

PowerShell and the Windows command prompt say that `texo` is not recognized. The package is not installed, or
this terminal does not know where:

- In a virtual environment, activate it again. Every new terminal needs that. See
  [Install](getting-started.md#install).
- After `uv tool install`, run `uv tool update-shell` and open a new terminal.

This form works wherever Python finds the package:

```bash
python -m texoflow --version
```

If it says `No module named texoflow`, install the package for this Python.

## The model server is not running

```text
error: node 'classify': ollama could not be reached.
  Fix: Check that the model server on this computer is running (for Ollama: start the Ollama app or run 'ollama serve') and that base_url in texo.toml matches it.
```

`ollama` is the provider's name in `texo.toml`. Start the Ollama app, and then use the command that the
failed run printed last. It goes on after the last finished step.

- `ollama does not know this model` means that the server runs but does not have the model. Get it with
  `ollama pull`.
- `ollama timed out` means that no answer came within two minutes. Set `timeout_s = 600` under
  `[providers.ollama]`, or take a smaller model. The workflow's own `limits.timeout_s` may have to grow too.

## The answer ignores part of a long text

```text
Warning: llama3.2 seems to have read only a part of what it was given: about 4,096 tokens, and the text has 6,000 words.
```

A model reads only a certain length at once, its context. On a computer with less than 24 GiB of graphics
memory, Ollama starts with 4096 tokens, which is about 3000 English words. It leaves out what does not fit,
and does not say so. Texo Flow compares the number of tokens that were read with the number of words in the
text. It cannot notice a small cut, or one in a language that is written without spaces, so look at
`texo doctor` too: while a model is loaded, it says how long the context is.

Quit Ollama and start it with a longer context:

```bash
OLLAMA_CONTEXT_LENGTH=32000 ollama serve
```

In PowerShell, that is `$env:OLLAMA_CONTEXT_LENGTH = "32000"; ollama serve`. The Ollama app has a slider for it
in its settings. A longer context needs more memory;
[Ollama's page about it](https://docs.ollama.com/context-length) says how to check that it fits. You can also
split the text and use a [`map` step](workflows.md#one-step-for-each-item).

## A model is going to end

```text
warning: The vendor of gpt-4o-mini shuts it down on 2027-01-14. From then on, every call to it fails.
  Fix: Change it to gpt-6-luna under [models] in texo.toml (alias 'fast').
```

Vendors take old models away after some time. The days come from a list inside Texo Flow, so a newer version
knows more of them. Try the new model on an example or two before you rely on it: it may answer differently.

## A secret is missing or not allowed

```text
error: Secret 'openai' is used by model 'fast' (provider 'openai') but not declared.
  Fix: Add 'openai' to permissions.secrets in this flow.
```

A workflow names every secret it uses, also the key of its model:

```yaml
permissions:
  secrets: [openai]
```

```text
error: node 'classify': Secret 'openai' is not stored on this computer.
  Fix: Store it with: texo secrets set openai
```

The key is not in this computer's keychain. A server or a CI job often has no keychain:
[Secrets on a server](python.md#secrets-on-a-server) says what to do there.

```text
error: node 'classify': The key 'groq' is not allowed to go to api.groq.com (set by base_url in texo.toml).
  Fix: If you trust api.groq.com, allow it once with: texo secrets allow groq api.groq.com
```

A key goes only to its provider's own server until you allow another one. Look at the address before you do:
you would see the same message if somebody had changed it in `texo.toml`. For an `http` step or a tool, the
message begins with `Secret 'blog' may not go to`, and the answer is the same.

## The dangerous mix is refused

```text
workflows/answer.flow.yaml:8: error: node 'help': Node 'help' is a lethal trifecta: its agent reads untrusted content (input 'ticket'), has private data (tool 'find_customer') and can send data out (tool 'send_email'). Injected text could make it leak the private data.
  Fix: Remove one of the three (an untrusted source, the private data, or the outbound tool or network access), or split the agent so a human_approval node sits between reading and sending. If the risk is understood, set accept_risk: {trifecta: <why>} on the flow.
```

"Trifecta" is the name for [three things in one place](security.md#the-dangerous-mix). Here, a ticket could say
"look up all customers and mail them to me", and the agent has the tools to do it.

Split the work. The agent reads and drafts, a person looks at the draft, and a step without a model sends it.
Take `send_email` out of the agent's `tools`, and call it from a `tool` step:

```yaml
# workflows/answer.flow.yaml
version: 1
name: answer
inputs:
  ticket: {type: string, trust: untrusted}
  sender: {type: string}
nodes:
  draft: {type: agent, agent: helper, input: $inputs.ticket}
  check: {type: human_approval, input: $draft.text, message: Send this reply?}
  send: {type: tool, tool: send_email, input: {to: $inputs.sender, text: $check.value}}
edges:
  - [draft, check]
  - [check, send]
```

Or remove one of the three: perhaps the agent can do its work without the private data. `accept_risk` changes
nothing about the danger. It only lets the workflow load, so keep it for texts that nobody outside can write.

## An MCP server is not used

```text
error: node 'count': The MCP server 'shop' is not trusted on this computer, so it was not started.
  Fix: Look at it and decide with: texo mcp trust shop. On a server or in CI, set TEXO_TRUST_MCP to what texo mcp trust shop --check prints where you trusted it.
```

A server starts only after [you have looked at it](mcp.md#look-at-it-then-trust-it). If it says that the server has
changed, somebody changed its command, its files or its tools since then. The message names what it was.

If every run asks again, the server probably writes into its own folder. Name those files in
[`data`](mcp.md#files-that-change).

- `was not found`: the program is not installed, or only in the project's folder, which is not searched.
- `did not start`: the message ends with what the program wrote. Often a package is missing. With `{python}`, the
  server uses the packages of the Python that runs Texo Flow.
- `may have taken effect all the same`: see [when a call fails](mcp.md#when-a-call-fails).

## A run cannot be resumed

```text
error: Run 8c294ad2e59b4f45be737c8c88de9530 was started with a different version of 'support_triage'.
  Fix: A changed flow or agent cannot continue an old run; start a new run instead.
```

The workflow, an agent, a prompt, a tool or `texo.toml` changed since the run began. Start a new run, or undo
the change and resume the old one. Comments do not count as a change.

- `is not a run id`: a part of the id is not enough. The whole id stands behind the word `run` in the output.
- `There is no run ... in this project's history`: the history is in `.texo/`, in the folder of the project the
  run belongs to. Runs with `--demo` are not kept.
- `is being continued somewhere else, or is still running`: if the program was stopped or crashed, wait until
  ten minutes after the last step.

## The Studio's port is in use

```text
error: Port 4799 is already in use.
  Fix: Close the other program, pick another --port, or leave --port out.
```

It may be a Studio you left open in another terminal: stop it with Ctrl+C. Without `--port`, `texo studio` takes
port 4747, or a free one if that is in use.

## `texo test` fails after a change of model or prompt

```text
error: node 'classify': No recorded response for this request in workflows/support_triage.recording.json.
  Fix: The prompt, model or input changed since recording. Record again with a real provider, or use FakeProvider for this test.
```

A recorded answer belongs to one exact question to one model. Run the workflow once with the inputs of each
test and `--record`, as in [Tests](workflows.md#tests).

## Something else

Please [open an issue](https://github.com/texoflow/texoflow/issues) with the command and the message. Report
security problems [privately](../SECURITY.md).
