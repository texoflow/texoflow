# The Studio

```bash
texo studio
```

opens the editor for the project you are in, and prints the link. Stop it with Ctrl+C. It needs the
`studio` extra.

Only your computer can reach it, and the link works for this session only. It loads nothing from the
internet, so it also works offline.

![A step is selected, and the panel on the right shows its settings.](images/step-light.png)

## Build a workflow

1. Press the plus sign next to the workflow's name, and start from a template or from nothing.
2. Drag agents and steps from the library onto the canvas.
3. Pull a thread from the dot on the right of one step to the dot on the left of the next. If the two do not fit, the Studio
   says why.
4. Click a step to change its settings.
5. Save with Ctrl+S.

"Checks passed" at the top turns into a list of problems when something is wrong. Each one says how to
fix it. "Not checked" means that the last change could not be checked yet. A setting that is only half
written counts as a problem, and saving waits until it is complete.

## Make an agent

![The form for a new agent.](images/new-agent-light.png)

Choose "New agent" in the library. With a model set up, say what the agent should do and press "Draft":
the model fills in the form. Read it before you save it. A half-written agent is marked "Not saved" and
stays until you save it or press Cancel, but not after you close the page. When you save a change to an agent, the Studio
says which workflows use it.

## Run it

Press Run, and fill in the inputs below the canvas. Each step shows whether it waits, works or is done.
At an approval the run stops and shows you the value. Characters that are normally invisible are shown
as codes. A waiting run goes on only with the workflow and agents it was started with: if you change them,
start a new run.

If a run fails or is interrupted, Continue goes on after its last finished step. "Interrupted, or running
in another program" means that this Studio does not know how the run ended. Continue works once it has been
quiet for ten minutes. You can start a new run at any time.

## Export it

"Export as Python", next to Save, turns the saved workflow into one Python file that runs without Texo
Flow. The Studio first shows the whole file, and what it leaves out of what Texo Flow does for a run.
It starts with the SDK that fits the workflow's models. "Write file" puts the file in the project folder and
shows the commands to run it.

A file from an earlier export is replaced only when you press "Replace file", and that drops your
changes in it. A file of your own with the same name is never touched. If the workflow cannot be
exported, the Studio lists the reasons. [Export to Python](export.md) says more about the file.

## Outline and keyboard

![The outline: the same workflow as a list of steps.](images/outline-light.png)

The outline is the whole workflow as a list, and it can change everything the canvas can. It works with a
keyboard and a screen reader.

On the canvas, the arrow keys follow the threads, Shift with an arrow moves a step, Enter opens its
settings, Escape goes back and Delete or Backspace removes it. Ctrl+/ lists all keys.

## Files

The Studio edits the same files as you do. It keeps your comments and changes only the lines it has to.
If a file changes on disk while it is open, the Studio notices and never overwrites it silently: with
unsaved changes, you have to load the file first, which drops them. If the file was deleted, your version
stays, and you can save it again.
Positions on the canvas are in a separate file, `workflows/<name>.layout.json`.
