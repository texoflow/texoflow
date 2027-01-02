# Security

Models can be fooled. A web page, an email or a ticket can contain text that tells the model to do
something else, and no prompt reliably prevents that. Texo Flow assumes it will happen, and limits what
a fooled model can do.

## Permissions

A workflow lists what its steps may reach. Everything else is blocked when the step runs, and the attempt
is logged:

```yaml
permissions:
  network: [api.example.com]
  files: {read: [notes], write: [out]}
  secrets: [openai]
```

An agent has its own list, and both have to allow it. Some things are never allowed:

- reading `.env` files, `.git`, `.texo`, or files that usually hold keys, such as `.pem` files or `.ssh`.
  The list covers common names. Keep other secrets out of the project's folder.
- writing code, settings, workflows, or anything else that is run or obeyed later. That includes prompts:
  everything in `prompts/`, and each file that a workflow in `workflows/` or an agent in `agents/` uses as one.
- reaching a cloud's metadata address, which hands out credentials
- reaching private or local addresses, unless `private_network: true` is set

## The dangerous mix

Three things together make a leak possible:

1. text from somebody you do not trust,
2. private data,
3. a way to send something out.

Texo Flow follows values through the workflow and refuses to load one where they meet. Its messages call this
a "lethal trifecta". It can only follow what is labelled:

- inputs: `trust: untrusted` and `sensitivity: private`
- tools: `output_trust`, `reads_private` and `outbound`, see [Agents](agents.md#tools)

`http` steps and the ready-made tools are labelled already. With `private_network: true`, what an agent or an
`http` step reads counts as private too, because a server inside your network may answer without a login.

It follows values, not decisions. If untrusted text decides which way a `branch` or `router` goes, or when
a `loop` ends, that alone is not reported. An `http` step has a fixed address, so it may send untrusted text
and private data together when no model wrote either of them. Check that the text cannot name a recipient.

**What to do about it:** put a `human_approval` step before the value goes out, or split the work so that
the agent that reads the untrusted text has no access to private data. [An example of such a
split](troubleshooting.md#the-dangerous-mix-is-refused) is in the page about problems. If the risk is acceptable, write
down why:

```yaml
accept_risk:
  trifecta: The tickets come from our own staff, who can read the customer data anyway.
```

It becomes a warning, and the reason stays in the file for the next reader.

Untrusted text is also marked as such when it is shown to a model. That helps, but it is not a protection
to rely on, and names of fields inside such data are not marked. In a prompt with double braces, use the `json` filter if you want to pass such text as JSON.

## Approvals

The person sees the whole value. Characters that would be invisible, or that change the order of the
text, are shown as codes. The answer carries a seal, a code made from that exact value, so it cannot be
used for another one. Nothing approves itself: without an answer, the run stays paused.

## Secrets

- Keys are in the keychain of your operating system. A file only has their names.
- A key goes only to its provider's own server, to your own computer, or to hosts you allowed with
  `texo secrets allow`. Changing a workflow or `texo.toml` is not enough to send it elsewhere. This does
  not hold for keys [your program or CI passes in](python.md#secrets-on-a-server).
- A key that looks like another company's is not sent to a model provider, whatever its name says.
- A model provider's key is never given to a tool, an MCP server or an `http` step, unless you allowed that step's
  host for it.
- A model provider's address comes from `texo.toml`. `permissions.network` is for steps and tools, and does not
  limit it: look at `[providers]` in a project that you got from somebody else.
- Values are masked in errors, logs, saved runs and results.
- `texo doctor` asks the model servers on your own computer whether they are ready. It sends them no key, and
  asks no other computer.

## The Studio

It listens on `127.0.0.1` only. Each session has its own secret address, and requests from other websites
are refused. It loads nothing from the internet and sends no usage data.

## MCP servers

A project can name programs to start, and projects are cloned. So a [server](mcp.md) starts only after you have
looked at its command, its files and its tools at a terminal. Your yes is kept outside the project and holds for
exactly that state: a change to any of them asks again. New versions of installed packages do not, and the command that
asks you lists everything it does not check. What a server answers is always untrusted, and what it says about its
own tools is never believed.

## What it does not protect you from

- **MCP servers on your computer.** You decide whether one starts. After that it runs with all your rights, like
  any program you install. `permissions` decide who may call it, not what it does.
- **Your own Python tools.** They run in your program with all its rights. Labels describe what they do;
  nothing enforces it for code that does not use the `texo` parameter.
- **Wrong labels.** A tool that sends data but does not say `outbound = true` hides a way out.
- **Wrong answers.** A schema checks the form of an answer, not whether it is true.
- **Model providers.** They see what you send them. Use a local model for data that must not leave.
- **Somebody who can change your project.** Whoever can edit your code does not need Texo Flow to do
  harm. Review changes to workflows and agents as you review code.
- **Other programs under your user account.** They can read your files, and may be able to read your
  keychain. `.texo/` is not encrypted.

## Threats and answers

| Threat | Answer |
| --- | --- |
| A page or email tells an agent to send data away | Hosts are allowed one by one; the dangerous mix is refused |
| A workflow file from somebody else | It cannot run code of its own, reach what it does not list, or use a key at a new host |
| A cloned project starts a program of its own | An MCP server needs your yes at a terminal, for exactly this command and these files |
| An MCP server changes what its tools do, or hides instructions in them | The definitions you read are compared at each start; text that does not show on screen is refused |
| A skill from somebody else brings programs or hidden instructions | Nothing in a skill is run; characters that do not show on screen are refused, and `texo lint` points out comments and long gaps |
| A redirect or a changed DNS answer leads to an internal server | Redirects are not followed; the address is checked, and the checked address is used |
| A value looks harmless in the approval and is not | Hidden characters are shown; the answer is sealed to the value |
| A key ends up in Git | A workflow, agent or prompt with a well-known kind of key is refused; `texo doctor` searches the project, except installed packages and build folders |
| A loop or a long answer costs a fortune | Limits for each agent, run and day, checked before each call. Calls that run at the same time can go over by one call at most |
| A website you visit talks to the Studio | It is refused: wrong origin, and no session address |
| A broken or huge file, answer or template | Everything has a size limit, and nothing is ever run as code |

## Reporting a problem

Please report it privately, as described in [SECURITY.md](../SECURITY.md).
