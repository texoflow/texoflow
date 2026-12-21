import { Cpu, PanelLeftClose, Plus, Wrench } from "lucide-react";
import { type CSSProperties, useState } from "react";

import { plural } from "../lib/format";
import { readable } from "../lib/graph";
import type { Agent, Template } from "../lib/types";
import { FAMILIES, type Family, KIND_LIST } from "../nodes/kinds";
import { dye } from "../theme/tokens";
import { Button, Chip, Empty, ICON, IconButton, SearchField, Tabs } from "../ui";

type Tab = "agents" | "steps" | "templates";
const TABS: { value: Tab; label: string }[] = [
  { value: "agents", label: "Agents" },
  { value: "steps", label: "Steps" },
  { value: "templates", label: "Templates" },
];

interface LibraryProps {
  agents: Agent[];
  templates: Template[];
  /** Workflows already in the project, by file name. */
  flows: ReadonlySet<string>;
  selected: string | null;
  onSelect: (id: string) => void;
  onAddTemplate: (template: Template) => void;
  adding: boolean;
  onClose: () => void;
}

export function Library(props: LibraryProps) {
  const [tab, setTab] = useState<Tab>("agents");
  return (
    <aside className="panel library" aria-label="Library">
      <div className="panel-head">
        <h2>Library</h2>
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
        {tab === "steps" && <StepKinds />}
        {tab === "templates" && <TemplateList {...props} />}
      </Tabs>
    </aside>
  );
}

function AgentList(props: LibraryProps & { onTemplates: () => void }) {
  const { agents, selected, onSelect, onTemplates } = props;
  const [search, setSearch] = useState("");
  if (agents.length === 0) {
    return (
      <Empty action={<Button onClick={onTemplates}>See templates</Button>}>
        No agents yet. Start from a template, or run <code className="mono">texo agents new</code>{" "}
        in your terminal.
      </Empty>
    );
  }
  const wanted = search.trim().toLowerCase();
  const found = agents.filter(({ id, spec }) =>
    [id, spec?.name, spec?.description].join(" ").toLowerCase().includes(wanted),
  );
  return (
    <>
      <SearchField
        label="Search agents"
        value={search}
        onChange={(event) => {
          setSearch(event.target.value);
        }}
      />
      {found.length === 0 && <p className="muted">No agent matches “{search}”.</p>}
      <ul className="entries">
        {found.map((agent) => (
          <li key={agent.id}>
            <AgentEntry
              agent={agent}
              selected={agent.id === selected}
              onSelect={() => {
                onSelect(agent.id);
              }}
            />
          </li>
        ))}
      </ul>
    </>
  );
}

interface AgentEntryProps {
  agent: Agent;
  selected: boolean;
  onSelect: () => void;
}

function AgentEntry({ agent: { id, spec }, selected, onSelect }: AgentEntryProps) {
  const color = spec ? (spec.color ?? "indigo") : undefined;
  const tools = spec?.tools?.length ?? 0;
  return (
    <button type="button" className="entry" aria-pressed={selected} onClick={onSelect}>
      <span className="entry-stripe" style={{ "--dye": dye(color) } as CSSProperties} />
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
        </span>
      )}
    </button>
  );
}

function StepKinds() {
  return (Object.keys(FAMILIES) as Family[]).map((family) => (
    <section key={family} className="family">
      <h3>{FAMILIES[family].label}</h3>
      <p className="entry-about">{FAMILIES[family].blurb}</p>
      <ul>
        {KIND_LIST.filter(([, kind]) => kind.family === family).map(([type, kind]) => (
          <li key={type} className="kind">
            <kind.icon size={ICON} aria-hidden />
            <span className="entry-title">{kind.label}</span>
            <span />
            <span className="entry-about">{kind.blurb}</span>
          </li>
        ))}
      </ul>
    </section>
  ));
}

function TemplateList({ templates, flows, onAddTemplate, adding }: LibraryProps) {
  return (
    <ul className="entries">
      {templates.map((template) => (
        <li key={template.name}>
          <div className="entry entry-plain">
            <span className="entry-title">{template.title}</span>
            <span className="entry-about">{template.description}</span>
            {flows.has(template.flow) ? (
              <span className="entry-about">Already in this project</span>
            ) : (
              <span>
                <Button
                  disabled={adding}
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
  );
}
