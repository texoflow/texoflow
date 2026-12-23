import "./nodes.css";

import { Cpu, Wrench } from "lucide-react";
import type { CSSProperties } from "react";

import { plural } from "../lib/format";
import {
  agentOf,
  type Agents,
  dyesInside,
  dyesOf,
  isRecord,
  names,
  readable,
  type Severity,
  text,
  titleOf,
} from "../lib/graph";
import type { NodeSpec, StepStatus } from "../lib/types";
import { dye } from "../theme/tokens";
import { Chip, Monogram, Status } from "../ui";
import { KindIcon } from "./KindIcon";
import { KINDS } from "./kinds";

interface StepProps {
  id: string;
  node: NodeSpec;
  agents: Agents;
  selected?: boolean;
  /** Uses the agent chosen in the library. */
  related?: boolean;
  /** Set once there is a run on screen. */
  status?: StepStatus | undefined;
  /** What the checks of the file found in this step. */
  problem?: Severity | undefined;
}

const colour = (value: string | undefined) => ({ "--dye": dye(value) }) as CSSProperties;

/** One step as drawn on the canvas: cards for agents and people, pills for everything else. */
export function StepCard(props: StepProps) {
  switch (props.node.type) {
    case "agent":
      return <AgentCard {...props} />;
    case "router":
      return <RouterCard {...props} />;
    case "human_approval":
      return <ApprovalCard {...props} />;
    default:
      return <StepPill {...props} />;
  }
}

function look(kind: string, { selected, related, status, problem }: StepProps): string {
  return [
    "step",
    kind,
    selected ? "step-selected" : "",
    related ? "step-related" : "",
    status === "running" || status === "pending" ? "step-running" : "",
    status === "failed" || problem === "error" ? "step-failed" : "",
  ].join(" ");
}

/** How the step is doing: in the run on screen, or in the file. */
function State({ status, problem }: StepProps) {
  const value = problem === "error" ? problem : (status ?? problem);
  return value ? <Status value={value} /> : null;
}

/** The woven edge of a step that has agents: a block of colour for each. */
export function Selvedge({ dyes }: { dyes: (string | undefined)[] }) {
  if (dyes.length === 0) {
    return null;
  }
  return (
    <span className="selvedge" aria-hidden>
      {dyes.map((value, index) => (
        <span key={index} style={colour(value)} />
      ))}
    </span>
  );
}

/** How a step looks in a list: an agent by its monogram, as on its card, others by their icon. */
export function StepMark({ id, node, agents }: Pick<StepProps, "id" | "node" | "agents">) {
  return node.type === "agent" ? (
    <Monogram name={titleOf(id, node, agents)} color={agentOf(node, agents).color} />
  ) : (
    <KindIcon type={node.type} />
  );
}

function AgentCard(props: StepProps) {
  const agent = agentOf(props.node, props.agents);
  return (
    <div className={look("card", props)}>
      <Selvedge dyes={[agent.color]} />
      <div className="step-head">
        <Monogram name={agent.name} color={agent.color} />
        <span className="step-title">{agent.name}</span>
      </div>
      <p className="card-about">{agent.description}</p>
      <div className="step-foot">
        <span className="chips">
          {agent.model && <Chip icon={<Cpu size={12} aria-hidden />}>{agent.model}</Chip>}
          {agent.tools.length > 0 && (
            <Chip icon={<Wrench size={12} aria-hidden />}>
              {plural(agent.tools.length, "tool")}
            </Chip>
          )}
        </span>
        <State {...props} />
      </div>
    </div>
  );
}

function RouterCard(props: StepProps) {
  const { id, node, agents } = props;
  const dyes = dyesOf(node, agents);
  const choices = names(node.agents);
  return (
    <div className={look("card", props)}>
      <Selvedge dyes={dyes} />
      <div className="step-head">
        <KindIcon type="router" />
        <span className="step-title">{readable(id)}</span>
        <State {...props} />
      </div>
      <p className="card-about">{node.description ?? "Picks one agent:"}</p>
      <div className="step-foot">
        <span className="chips">
          {choices.slice(0, 2).map((agent, index) => (
            <Chip key={agent} icon={<span className="dot" style={colour(dyes[index])} />}>
              {agents.get(agent)?.spec?.name ?? readable(agent)}
            </Chip>
          ))}
        </span>
        {choices.length > 2 && <Chip>{`${String(choices.length - 2)} more`}</Chip>}
      </div>
    </div>
  );
}

function ApprovalCard(props: StepProps) {
  const { id, node } = props;
  return (
    <div className={look("card approval", props)}>
      <div className="step-head">
        <KindIcon type="human_approval" />
        <span className="step-title">{readable(id)}</span>
      </div>
      <p className="card-about">{text(node.message) || "Approve this step?"}</p>
      <div className="step-foot">
        <Chip>Approval</Chip>
        <State {...props} />
      </div>
    </div>
  );
}

function StepPill(props: StepProps) {
  const { id, node, agents, status, problem } = props;
  return (
    <div className={look("pill", props)}>
      <KindIcon type={node.type} />
      <span className="pill-text">
        <span className="step-title">{titleOf(id, node, agents)}</span>
        {(status ?? problem) ? (
          <State {...props} />
        ) : (
          <span className="pill-kind">
            {/* A loop is a fixed step, but the agents inside it are not: their threads show. */}
            {dyesInside(node, agents).map((value, index) => (
              <span key={index} className="dot" style={colour(value)} />
            ))}
            {short(node)}
          </span>
        )}
      </span>
    </div>
  );
}

/** The same on a small card, where a loop's icon already says what it is. */
function short(node: NodeSpec): string {
  const rounds = plural(Number(node.max_rounds ?? 1), "round");
  return node.type === "loop" ? `Up to ${rounds}` : detail(node);
}

/** The one thing worth knowing about a small step without opening it. */
export function detail(node: NodeSpec): string {
  const { label } = KINDS[node.type];
  const extra: Partial<Record<NodeSpec["type"], string>> = {
    llm: text(node.model),
    tool: text(node.tool),
    http: text(node.method) || "GET",
    loop: `up to ${plural(Number(node.max_rounds ?? 1), "round")}`,
    map: isRecord(node.node) ? KINDS[node.node.type as NodeSpec["type"]].label.toLowerCase() : "",
    router: plural(names(node.agents).length, "agent"),
  };
  const more = extra[node.type];
  return more ? `${label}, ${more}` : label;
}
