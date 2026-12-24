/** How one step is drawn on the canvas, and its small mark in lists. */

import "./nodes.css";

import { Cpu, Wrench } from "lucide-react";
import type { ReactNode } from "react";

import { plural } from "../lib/format";
import {
  agentOf,
  type Agents,
  isRecord,
  names,
  readable,
  type Severity,
  teamOf,
  text,
  titleOf,
} from "../lib/graph";
import { insideOf } from "../lib/scope";
import type { NodeSpec, StepStatus } from "../lib/types";
import { dyed } from "../theme/tokens";
import { Status } from "../ui";
import { KINDS } from "./kinds";
import { AgentTile, KindIcon } from "./Tile";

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
  /** Another step has the same name, so this one also shows its name in the file. */
  twin?: boolean;
}

/**
 * One step as drawn on the canvas: cards for agents, people and steps with others inside, small
 * cards for the rest.
 */
export function StepCard(props: StepProps) {
  switch (props.node.type) {
    case "agent":
      return <AgentCard {...props} />;
    case "router":
      return <RouterCard {...props} />;
    case "human_approval":
      return <ApprovalCard {...props} />;
    case "loop":
    case "map":
      return <RepeatCard {...props} />;
    default:
      return <SmallCard {...props} />;
  }
}

function look(kind: string, { selected, related, status, problem }: StepProps): string {
  return [
    "step",
    kind,
    selected ? "step-selected" : "",
    related ? "step-related" : "",
    status === "running" || status === "pending" ? "step-running" : "",
    status === "waiting" || status === "unreached" || status === "skipped" ? "step-idle" : "",
    status === "failed" || problem === "error" ? "step-failed" : "",
  ].join(" ");
}

/** How the step is doing: in the run on screen, or in the file. */
function State({ status, problem }: StepProps) {
  const value = problem === "error" ? problem : (status ?? problem);
  return value ? <Status value={value} /> : null;
}

/** How a step looks in a list: the same tile as on its card. */
export function StepMark({
  node,
  agents,
  size = 32,
  working = false,
}: Pick<StepProps, "node" | "agents"> & { size?: 24 | 32; working?: boolean }) {
  return node.type === "agent" ? (
    <AgentTile agent={agentOf(node, agents)} size={size} working={working} />
  ) : (
    <KindIcon type={node.type} size={size} working={working} />
  );
}

/** One detail in a card's foot, with its icon. */
function Detail({ icon, children }: { icon?: ReactNode; children: ReactNode }) {
  return (
    <span className="detail">
      {icon}
      <span className="detail-text">{children}</span>
    </span>
  );
}

function AgentCard(props: StepProps) {
  const agent = agentOf(props.node, props.agents);
  return (
    <div className={look("card", props)} style={dyed(agent.color)}>
      <div className="step-head">
        <AgentTile agent={agent} size={40} working={props.status === "running"} />
        <span className="step-names">
          <span className="step-title">{agent.name}</span>
          {props.twin && <span className="step-id mono">{props.id}</span>}
        </span>
      </div>
      <p className={agent.missing ? "card-about card-wrong" : "card-about"}>{agent.description}</p>
      <div className="step-foot">
        {agent.model && <Detail icon={<Cpu size={13} aria-hidden />}>{agent.model}</Detail>}
        {agent.tools.length > 0 && (
          <Detail icon={<Wrench size={13} aria-hidden />}>
            {plural(agent.tools.length, "tool")}
          </Detail>
        )}
        <State {...props} />
      </div>
    </div>
  );
}

/** How many tiles fit beside the state of a step. */
const TEAM = 3;

/** A step that is about other steps: it picks an agent, or repeats what is inside it. */
function TeamCard({ about, fact, ...props }: StepProps & { about: string; fact: string }) {
  const { id, node, agents, status, problem } = props;
  const team = teamOf(node, agents);
  return (
    <div className={look("card", props)}>
      <div className="step-head">
        <KindIcon type={node.type} size={40} working={status === "running"} />
        <span className="step-title">{titleOf(id, node, agents)}</span>
      </div>
      <p className="card-about">{node.description ?? about}</p>
      <div className="step-foot">
        {/* The agents, by the same tiles as on their own cards. */}
        {team.length > 0 && (
          <span className="team">
            {team.slice(0, TEAM).map((agent, index) => (
              <AgentTile key={index} agent={agent} size={24} />
            ))}
            {team.length > TEAM && <span className="detail">+{team.length - TEAM}</span>}
          </span>
        )}
        {/* The state takes its place when there is one. */}
        {!(status ?? problem) && <Detail>{fact}</Detail>}
        <State {...props} />
      </div>
    </div>
  );
}

function RouterCard(props: StepProps) {
  const team = teamOf(props.node, props.agents);
  return (
    <TeamCard
      {...props}
      about={`Picks ${team.map(({ name }) => name).join(" or ")}.`}
      fact={plural(team.length, "agent")}
    />
  );
}

function RepeatCard(props: StepProps) {
  const { node, agents } = props;
  const inside = insideOf(node)?.nodes ?? {};
  const steps = Object.entries(inside).map(([id, step]) =>
    id === "node" ? KINDS[step.type].label.toLowerCase() : titleOf(id, step, agents),
  );
  return node.type === "loop" ? (
    <TeamCard
      {...props}
      about={`Repeats ${steps.join(", then ") || "the steps inside it"}.`}
      fact={`Up to ${plural(Number(node.max_rounds ?? 1), "round")}`}
    />
  ) : (
    <TeamCard {...props} about="Repeats one step for every item in a list." fact={detail(node)} />
  );
}

function ApprovalCard(props: StepProps) {
  const { id, node } = props;
  return (
    <div className={look("card approval", props)}>
      <div className="step-head">
        <KindIcon type="human_approval" size={40} working={props.status === "pending"} />
        <span className="step-title">{readable(id)}</span>
      </div>
      <p className="card-about">{text(node.message) || "Approve this step?"}</p>
      <div className="step-foot">
        <Detail>Approval</Detail>
        <State {...props} />
      </div>
    </div>
  );
}

function SmallCard(props: StepProps) {
  const { id, node, agents, status, problem } = props;
  const { label } = KINDS[node.type];
  return (
    <div className={look("small-card", props)}>
      <KindIcon type={node.type} size={40} working={status === "running"} />
      <span className="small-text">
        <span className="step-title">{titleOf(id, node, agents)}</span>
        {(status ?? problem) ? (
          <State {...props} />
        ) : (
          <span className="small-kind">
            {label}
            <span className="small-more">{detail(node).slice(label.length)}</span>
          </span>
        )}
      </span>
    </div>
  );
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
