# Skills

A skill is a folder with written instructions for one kind of work, such as your house style or how you answer a
complaint. An agent sees what each of its skills is for, and loads the text only when the work calls for it. That keeps
its prompt short, and several agents can share a skill.

Skills follow the open [Agent Skills](https://agentskills.io) format, so you can share the same folder with other tools
that read it. Texo Flow reads the instructions and nothing else: it never runs anything in a skill.

## Write one

Make a folder in `.agents/skills/` with a file named `SKILL.md`. This is `.agents/skills/house-style/SKILL.md`:

```markdown
---
name: house-style
description: How our shop writes. Use it for every text that a customer will read.
---
# House style

- Write short sentences, and say "you".
- Begin with the answer, then the reason.
- Never promise a delivery date. references/delivery.md says what we can say.
```

- `name` is the name of the folder: lower-case letters, digits and single hyphens.
- `description` says what the skill is for and when to use it. It is all that the model sees at first, so it decides
  whether the skill is used at all.
- Put long or rarely needed parts into files of their own, such as `references/delivery.md`, and name them in the
  text. The model loads them one by one.

## Give it to an agent

```yaml
# agents/answerer.agent.yaml
version: 1
id: answerer
name: Answerer
description: Answers questions from customers.
task: Answer the customer's question.
model: fast
skills: [house-style]
```

```yaml
# workflows/answer.flow.yaml
version: 1
name: answer
inputs: {question: {type: string}}
nodes:
  answer: {type: agent, agent: answerer, input: $inputs.question}
outputs: {text: {type: string, from: $answer.text}}
```

Loading a skill takes one of the agent's `max_steps`, and its text counts as input of every model call after that. In the
Studio you find skills under "More settings" in the form of an agent.

If a text is always needed, put it into the agent's `instructions` instead. That is cheaper and cannot be forgotten.

## Use somebody else's

Copy its folder into `.agents/skills/`, and read it before you use it. It tells your agent what to do, so treat it
like code from a stranger. Read the files themselves in a text editor: a web page shows them formatted, without the
comments in them, and a model reads those too. Then run `texo lint`.

- Scripts in a skill are never run, and `allowed-tools` gives an agent nothing. `texo lint` says what a skill brings
  that is not used. If its instructions depend on that, the skill will not work here.
- Only files ending in `.md`, `.txt`, `.json`, `.yaml`, `.yml` and `.csv` can be loaded, each with at most 60,000
  characters.
- Characters that do not show on screen, keys and links are refused, also in names of files. `texo lint` points out
  comments and long empty stretches, which are easily missed.
- A skill can have 100 files and folders.
- Only skills that the agent names are read, and only from the project: never from your home folder.
- No workflow can write into `.agents/`, whatever its permissions say. A change in a skill counts as a change of the
  workflow, so a run that waits for approval does not go on with it.

`texo export` does not take workflows with skills.
