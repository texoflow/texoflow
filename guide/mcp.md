# Tools from MCP servers

Many programs and services offer their functions through MCP, the Model Context Protocol: file servers, issue
trackers, databases. Agents and `tool` steps can use them like the tools you write yourself. You name each tool
in `texo.toml`, so a server cannot add one on its own.

```bash
pip install "texoflow[mcp]"
```

## A server of your own

This one needs no download and no network. Put it into a folder of its own:

```python
# servers/shop/server.py
from mcp.server.mcpserver import MCPServer

shop = MCPServer("shop")
STOCK = {"needles 4 mm": 12, "needles 5 mm": 3, "blue wool": 0}


@shop.tool()
def count_items(words: str) -> dict[str, int]:
    """How many of each item are left. Takes words from the item's name."""
    wanted = words.lower().split()
    return {name: left for name, left in STOCK.items() if any(w in name for w in wanted)}


if __name__ == "__main__":
    shop.run()
```

Name the server and the tool:

```toml
# texo.toml
[mcp.shop]
command = ["{python}", "{project}/servers/shop/server.py"]

[tools.count_items]
mcp = "shop:count_items"
reads_private = false
outbound = false
```

`{project}` is the folder of `texo.toml`, and `{python}` the Python that runs Texo Flow. Both are needed because
servers start in an empty folder.

## Look at it, then trust it

A project can name any program, also a project that you got from somebody else. So a server starts only after you
have looked at it:

```bash
texo mcp trust shop
```

This shows the program, its arguments and settings, and the files that are checked. After your first yes it starts
the server and shows every tool as models will read it. After your second yes the tool can be used.

Two things are saved. The definitions of the tools go into `mcp.lock`; commit it together with `texo.toml`. Your
yes stays on this computer, outside the project. **Every change asks again**: another command, a changed label, a
changed file of the server, or a definition that is not the one you read. That also holds for changes that come
with `git pull`. The one exception is what is [not checked](#files-that-change), and `texo mcp trust` lists that for
each server.

`texo mcp list` shows all servers of a project, and `texo mcp untrust shop` takes your yes back. The Studio shows
the same, but it cannot trust a server. Only a person at a terminal can.

## Use it

```yaml
# workflows/stock.flow.yaml
version: 1
name: stock
inputs:
  words: {type: string}
outputs:
  found: {from: $count.data}
nodes:
  count: {type: tool, tool: count_items, input: {words: $inputs.words}}
```

A `tool` step gives the answer as `text`, and as `data` if the server sends fields too. For an agent, add the tool
to its `tools`, as with [your own](agents.md#tools).

What a server answers counts as untrusted, always. The labels `reads_private` and `outbound` start at `true`, which
is the strictest, and the [security check](security.md#the-dangerous-mix) relies on them. Set one to `false` only if
you know that it is so. What a server says about its tools is shown to you, but never believed.

## A server from npm or PyPI

```toml
# texo.toml
[mcp.files]
command = [
  "npx", "-y", "--before", "2026-12-20",
  "@modelcontextprotocol/server-filesystem@2.4.3", "{project}/notes",
]

[tools.read_note]
mcp = "files:read_text_file"
description = "Read one of the notes. Takes its full path."
outbound = false
```

To see what a server offers, write only the `[mcp.*]` part and run `texo mcp trust files`. Then add the tools you
want with `texo mcp trust files --add read_text_file`.

- `npx` and `uvx` need an exact version. `--before` for `npx`, or `--exclude-newer` for `uvx`, also fixes the
  versions of everything the package needs.
- `docker run` needs the image with its digest, `name@sha256:...`.
- A shell, code on the command line and other package runners are refused, because nobody could tell what they
  will start.
- Give a server a folder of its own, not the whole project.
- Programs and folders on other computers, such as `\\server\share`, are refused. Copy them to yours.

## A service at an address

```toml
# texo.toml
[mcp.tracker]
url = "https://mcp.example.com/mcp"
token = "secret:tracker"

[tools.find_issue]
mcp = "tracker:search"
```

```bash
texo secrets set tracker --host mcp.example.com
```

The workflow and the agent have to allow the host and the secret. Everything you send to such a tool leaves your
computer, so `outbound` cannot be `false`.

```yaml
permissions:
  network: [mcp.example.com]
  secrets: [tracker]
```

Redirects are not followed. Services that only offer a sign-in in the browser (OAuth) do not work yet, nor does
the older transport that ends in `/sse`.

A program on your computer gets a key through a variable: `env = { TRACKER_KEY = "secret:tracker" }`. A model
provider's key is never given to a server.

## Files that change

The files of a server are checked, and so is code in a folder that you give it. If the server writes to a file
beside its script, or only reads code that is not its own, say so, or each change would ask for trust again:

```toml
# texo.toml
[mcp.notes]
command = ["{python}", "{project}/servers/notes/server.py", "{project}/src"]
data = ["{project}/servers/notes/notes.db", "{project}/src"]
```

`texo mcp trust` lists what is not checked:

- what stands in `data`;
- in a folder that you give a server, all files that are not code;
- files elsewhere in the project that a script loads. Keep everything a server needs beside its script;
- installed packages. If a folder `node_modules` appears where Node.js looks for the packages of a script, you are asked
  again, but not when the packages in it change. So never commit that folder, and be careful with a project that does.

## On a server or in CI

Nobody is there to say yes. Look at the server on your own computer, and then run:

```bash
texo mcp trust shop --check
```

It prints a line such as `TEXO_TRUST_MCP=shop:3f9c...`. Set that variable where the program runs. It names exactly
this state of the server, so after any change you have to set it anew. Files that only your computer has change it too, so
run the command in a fresh copy of the project, with the same packages installed as on the server. A project cannot set it for itself: found in
a file such as `.env` or `.vscode/settings.json`, it is refused.

`texo test` never starts a server. Say in the test file what the tool answers:

```yaml
# workflows/stock.test.yaml
version: 1
tools:
  count_items: {text: "", data: {blue wool: 0}}
cases:
  - name: counts the wool
    inputs: {words: wool}
    expect:
      outputs: {found: {blue wool: 0}}
```

## In the Studio

The library's "Steps" tab lists the tools of the project, where each one comes from and what it may do. If a workflow
needs a server that you have not trusted, it shows a warning with the command to type. The Studio can run such a
workflow after that, but it has no button for trust: you decide in a terminal, where you see everything first.

## When a call fails

A server starts at the first call of a run and ends with the run. A call has 60 seconds; `timeout_s` under
`[mcp.*]` changes that.

If the time runs out or the connection breaks, nobody knows whether the call did its work. Texo Flow then stops the
step and says so. It does not try again, not even with `retry`, and the agent is not asked to. A call that the
server refused can be made again.

A step with `retry` or `fallback_model` starts from the beginning. If an agent has sent a mail and its model then
fails, the next try can send it again. So leave `retry` out for agents whose tools change something, or let the agent write
the text and a `tool` step after it send it.

## What this does not protect you from

**A program on your computer runs with all your rights.** It can read, change and send whatever you can, and the
permissions of a workflow do not hold it back. They only decide which workflow may call it. So trust a server as
you would trust any program that you install.

Other limits:

- A new version of the program itself, or of a package it is installed with, is not noticed.
- Servers can also offer texts and prompts, and ask questions. Only their tools are used.
- A workflow with such tools cannot be [exported](export.md) yet.
