/** The library: agents, kinds of steps and templates, ready to add to the workflow. */

import { Cpu, PanelLeftClose, PenLine, Plus, Wrench } from "lucide-react";
import { type DragEvent, useState } from "react";

import { DRAG_TYPE, type Dropped } from "../canvas/Canvas";
import { Sketch } from "../canvas/Sketch";
import { plural } from "../lib/format";
import { readable } from "../lib/graph";
import type { Agent, NodeType, Template } from "../lib/types";
import { FAMILIES, type Family, KIND_LIST } from "../nodes/kinds";
import { AgentTile, KindIcon } from "../nodes/Tile";
import { Button, Chip, Empty, ICON, IconButton, SearchField, Tabs } from "../ui";

export type Tab = "agents" | "steps" | "templates";
const TABS: { value: Tab; label: string }[] = [
  { value: "agents", label: "Agents" },
  { value: "steps", label: "Steps" },
  { value: "templates", label: "Templates" },
];

/** What the library can do to the open workflow; null when nothing is open to change. */
export interface LibraryEditing {
  onAdd: (dropped: Dropped) => void;
  /** The canvas is open, so agents and steps can be dragged onto it. */
  draggable: boolean;
  /** Why a kind of step cannot be added from here, or null when it can. */
  whyNot: (kind: NodeType) => string | null;
}

interface LibraryProps {
  agents: Agent[];
  templates: Template[];
  /** Workflows already in the project, by file name. */
  flows: ReadonlySet<string>;
  selected: string | null;
  /** Agents whose form has changes that are not saved. */
  unsaved: ReadonlySet<string>;
  onSelect: (id: string) => void;
  onNewAgent: () => void;
  onAddTemplate: (template: Template) => void;
  /** Opens the wizard that recommends a template. */
  onWizard: () => void;
  adding: boolean;
  onClose: () => void;
  editing: LibraryEditing | null;
  tab: Tab;
  onTab: (tab: Tab) => void;
}

export function Library(props: LibraryProps) {
  const { tab, onTab: setTab } = props;
  return (
    <aside className="panel library" aria-label="Library">
      <div className="panel-head">
        <h2 tabIndex={-1}>Library</h2>
        <IconButton label="Hide library" data-toggles="library" onClick={props.onClose}>
          <PanelLeftClose size={ICON} aria-hidden />
        </IconButton>
      </div>
      <Tabs label="Library" tabs={TABS} value={tab} onChange={setTab}>
        {tab === "agents" && (
          <AgentList
            {...props}
            onTemplates={() => {
              setTab("templates");
            }}
          />
        )}
        {tab === "steps" && <StepKinds editing={props.editing} />}
        {tab === "templates" && <TemplateList {...props} />}
      </Tabs>
    </aside>
  );
}

function carry(dropped: Dropped) {
  return (event: DragEvent) => {
    event.dataTransfer.setData(DRAG_TYPE, JSON.stringify(dropped));
    event.dataTransfer.effectAllowed = "copy";
  };
}

function AgentList(props: LibraryProps & { onTemplates: () => void }) {
  const { agents, selected, unsaved, onSelect, onTemplates, onNewAgent, editing } = props;
  const [search, setSearch] = useState("");
  const create = (
    <Button onClick={onNewAgent}>
      <Plus size={ICON} aria-hidden />
      New agent
    </Button>
  );
  if (agents.length === 0) {
    return (
      <Empty
        action={
          <span className="actions">
            {create}
            <Button onClick={onTemplates}>See templates</Button>
          </span>
        }
      >
        No agents yet. Create one or start from a template.
      </Empty>
    );
  }
  const wanted = search.trim().toLowerCase();
  const found = agents.filter(({ id, spec }) =>
    [id, spec?.name, spec?.description].join(" ").toLowerCase().includes(wanted),
  );
  return (
    <>
      <div className="library-tools">
        {create}
        <SearchField
          label="Search agents"
          value={search}
          onChange={(event) => {
            setSearch(event.target.value);
          }}
        />
      </div>
      {found.length === 0 && <p className="muted">No agent matches “{search}”.</p>}
      <ul className="entries">
        {found.map((agent) => (
          <li key={agent.id} className="entry-row">
            <AgentEntry
              agent={agent}
              selected={agent.id === selected}
              unsaved={unsaved.has(agent.id)}
              draggable={editing?.draggable === true && agent.spec !== null}
              onSelect={() => {
                onSelect(agent.id);
              }}
            />
            {editing && agent.spec && (
              <IconButton
                label={`Add ${agent.spec.name} to the workflow`}
                onClick={() => {
                  editing.onAdd({ agent: agent.id });
                }}
              >
                <Plus size={ICON} aria-hidden />
              </IconButton>
            )}
          </li>
        ))}
      </ul>
      {editing?.draggable && <p className="muted library-tip">Drag an agent onto the canvas to use it.</p>}
    </>
  );
}

interface AgentEntryProps {
  agent: Agent;
  selected: boolean;
  unsaved: boolean;
  draggable: boolean;
  onSelect: () => void;
}

function AgentEntry(props: AgentEntryProps) {
  const { agent, selected, unsaved, draggable, onSelect } = props;
  const { id, spec } = agent;
  const face = spec ? { color: "indigo", ...spec } : { name: readable(id) };
  const tools = spec?.tools?.length ?? 0;
  return (
    <button
      type="button"
      className="entry entry-agent"
      aria-pressed={selected}
      onClick={onSelect}
      draggable={draggable}
      onDragStart={draggable ? carry({ agent: id }) : undefined}
    >
      <AgentTile agent={face} size={40} />
      <span className="entry-title">{spec?.name ?? readable(id)}</span>
      <span className="entry-about">
        {spec?.description ?? "This file has a problem. Select it to see what."}
      </span>
      {spec && (
        <span className="chips">
          <Chip icon={<Cpu size={12} aria-hidden />}>{spec.model}</Chip>
          {tools > 0 && (
            <Chip icon={<Wrench size={12} aria-hidden />}>{plural(tools, "tool")}</Chip>
          )}
          {unsaved && <Chip icon={<PenLine size={12} aria-hidden />}>Not saved</Chip>}
        </span>
      )}
    </button>
  );
}

function StepKinds({ editing }: { editing: LibraryEditing | null }) {
  return (Object.keys(FAMILIES) as Family[]).map((family) => (
    <section key={family} className="family">
      <h3>{FAMILIES[family].label}</h3>
      <p className="entry-about">{FAMILIES[family].blurb}</p>
      <ul>
        {KIND_LIST.filter(([, kind]) => kind.family === family).map(([type, kind]) => {
          const whyNot = editing?.whyNot(type) ?? null;
          const addable = editing !== null && whyNot === null;
          const draggable = addable && editing.draggable;
          return (
            <li
              key={type}
              className={`kind${draggable ? " kind-addable" : ""}${whyNot ? " kind-off" : ""}`}
              draggable={draggable}
              onDragStart={draggable ? carry({ kind: type }) : undefined}
            >
              <KindIcon type={type} size={40} />
              <span className="entry-title">{kind.label}</span>
              {addable ? (
                <IconButton
                  label={`Add ${kind.label.toLowerCase()} step`}
                  onClick={() => {
                    editing.onAdd({ kind: type });
                  }}
                >
                  <Plus size={ICON} aria-hidden />
                </IconButton>
              ) : (
                <span />
              )}
              <span className="entry-about">
                {kind.blurb}
                {editing && whyNot && <span className="kind-note">{whyNot}</span>}
              </span>
            </li>
          );
        })}
      </ul>
    </section>
  ));
}

function TemplateList({ templates, flows, onAddTemplate, onWizard, adding }: LibraryProps) {
  return (
    <>
      <span>
        <Button onClick={onWizard}>Help me choose</Button>
      </span>
      <ul className="entries">
        {templates.map((template) => (
          <li key={template.name}>
            <div className="entry entry-plain">
              <Sketch template={template} />
              <span className="entry-title">{template.title}</span>
              <span className="entry-about">{template.description}</span>
              {flows.has(template.flow) ? (
                <span className="entry-about">Already in this project</span>
              ) : (
                <span className="entry-add">
                  <Button
                    waiting={adding}
                    aria-label={`Add ${template.title}`}
                    onClick={() => {
                      onAddTemplate(template);
                    }}
                  >
                    <Plus size={ICON} aria-hidden />
                    Add
                  </Button>
                </span>
              )}
            </div>
          </li>
        ))}
      </ul>
    </>
  );
}
