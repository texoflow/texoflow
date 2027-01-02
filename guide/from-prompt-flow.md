# Coming from Prompt flow

Microsoft [ends Prompt flow](https://github.com/microsoft/promptflow) on 20 April 2027, and recommends its Agent
Framework instead. Texo Flow is another choice if you want to keep what Prompt flow gave you: a workflow in a YAML file,
steps in Python, and a picture of it on a canvas.

There is no converter. Most of the work in a move is in Python steps and prompts, and there you have to look at each one
anyway. This page says what becomes what.

## The same workflow in both

A flow in Prompt flow with one Python step and one model call:

```yaml
inputs:
  question: {type: string}
  order_id: {type: string}
outputs:
  answer: {type: string, reference: "${write.output}"}
nodes:
- name: find_order
  type: python
  source: {type: code, path: find_order.py}
  inputs: {order_id: "${inputs.order_id}"}
- name: write
  type: llm
  source: {type: code, path: write.jinja2}
  inputs:
    deployment_name: gpt-6-luna
    temperature: 0.2
    question: ${inputs.question}
    order: ${find_order.output}
  connection: open_ai_connection
  api: chat
```

And in Texo Flow:

```yaml
# workflows/reply.flow.yaml
version: 1
name: reply
inputs:
  question: {type: string}
  order_id: {type: string}
nodes:
  find_order: {type: tool, tool: find_order, input: {order_id: $inputs.order_id}}
  write:
    type: llm
    model: fast
    temperature: 0.2
    prompt: Answer the customer's question with what the order says.
    input: {question: $inputs.question, order: $find_order}
edges: [[find_order, write]]
outputs: {answer: {type: string, from: $write.text}}
```

The Python step is an ordinary function, without a decorator:

```python
# orders.py
def find_order(order_id: str) -> dict[str, str]:
    return {"id": order_id, "state": "sent on Monday"}
```

It is named in `texo.toml`, and labelled, so that Texo Flow can tell whether a workflow is
[safe to run](security.md#the-dangerous-mix):

```toml
[tools.find_order]
function = "orders:find_order"
reads_private = true
```

## What becomes what

| Prompt flow | Texo Flow |
| --- | --- |
| `flow.dag.yaml` in a folder of its own | `workflows/<name>.flow.yaml`; a project can have many |
| `${inputs.question}`, `${write.output}` | `$inputs.question`, `$write.text` |
| The order follows from the references | `edges:` name it |
| `llm` node with a Jinja file | [`llm`](file-format.md#llm) step. The `system:` and `user:` parts of the file become `system` and `prompt` |
| A Python step that parses the model's answer | `output_schema` on the model's step: the answer is checked, and asked for again if it does not fit |
| `python` node | [`tool`](file-format.md#tool) step and a function named in `texo.toml` |
| `prompt` node | [`transform`](file-format.md#transform) step with a template |
| `activate` | [`branch`](file-format.md#branch) step |
| Connection | `[providers.*]` in `texo.toml`. The key goes into your computer's keychain with `texo secrets set` |
| `deployment_name` | A model under `[models]` in `texo.toml`, used by its short name |
| `requirements.txt` | Your project's own dependencies |
| `pf flow test --flow .` | `texo run reply -i question="Where is it?" -i order_id=7` |
| Trace view | Every step in the Studio, or `texo runs show` |

Your models on Azure OpenAI should work as [another server](getting-started.md#other-servers), with Azure's `v1` address
as `base_url`: it takes the same requests as OpenAI's own. We have not tried this ourselves.

## What is missing

- **Runs over a table** (`pf run create --data`) and evaluation flows. Call the workflow in a loop from
  [Python](python.md) instead. To notice when a change breaks something, record answers and use
  [`texo test`](workflows.md#tests).
- **Variants.** Make a second workflow, or point a model's short name at another model and compare.
- **Chat history.** A workflow starts afresh each time. If it needs earlier messages, give them to it as an input.

## What is new

- A workflow reaches only the hosts, files and keys that it names under `permissions`.
- [Approval steps](workflows.md) stop a run until a person has seen the value.
- Agents that choose their own [tools](agents.md), with limits on steps, time and money.
