/** The Studio's own icons: one for each kind of agent work and each kind of step. */

import type { ReactNode } from "react";

import type { NodeType } from "../lib/types";

/**
 * The Studio's own icons, on a 24 px grid: one line, and a dab of a second colour under it
 * (`dab`). `move` marks the part that works while the agent does, and how (nodes.css).
 */
export const AGENT = {
  search: (
    <g className="move move-sweep">
      <circle className="dab" cx="10.5" cy="10.5" r="6.5" />
      <circle cx="10.5" cy="10.5" r="6.5" />
      <path d="M15.4 15.4l5.1 5.1M7.5 10.5a3 3 0 0 1 3-3" />
    </g>
  ),
  compass: (
    <>
      <circle cx="12" cy="12" r="8.75" />
      <g className="move move-turn">
        <path className="dab" d="M15.9 8.1l-2.2 5.6-5.6 2.2 2.2-5.6z" />
        <path d="M15.9 8.1l-2.2 5.6-5.6 2.2 2.2-5.6z" />
      </g>
    </>
  ),
  pen: (
    <>
      <path d="M13.5 20.25h7" />
      <g className="move move-write">
        <path className="dab" d="M3.75 20.25l1-4.5L16.2 4.3a2.2 2.2 0 0 1 3.1 0l.4.4a2.2 2.2 0 0 1 0 3.1L8.25 19.25z" />
        <path d="M3.75 20.25l1-4.5L16.2 4.3a2.2 2.2 0 0 1 3.1 0l.4.4a2.2 2.2 0 0 1 0 3.1L8.25 19.25zM13.9 6.6l3.5 3.5" />
      </g>
    </>
  ),
  note: (
    <>
      <path className="dab" d="M14 3.25V8.5h5.25zM5 14.5h14v4.25a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2z" />
      <path d="M7 3.25h7l5.25 5.25v10.25a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V5.25a2 2 0 0 1 2-2zM14 3.25V8.5h5.25" />
      <path className="move move-write" d="M8.5 12.5h5M8.5 16.25h3.5" />
    </>
  ),
  book: (
    <>
      <path className="dab" d="M12 6.75c2-1.6 5-2.1 8.5-1.75v13c-3.5-.35-6.5.15-8.5 1.75z" />
      <path d="M12 6.75C10 5.15 7 4.65 3.5 5v13c3.5-.35 6.5.15 8.5 1.75 2-1.6 5-2.1 8.5-1.75V5c-3.5-.35-6.5.15-8.5 1.75z" />
      <path className="move move-nod" d="M12 6.75v13" />
    </>
  ),
  chat: (
    <>
      <g className="move move-nod">
        <path className="dab" d="M11 11.5h8a2 2 0 0 1 2 2v3.25a2 2 0 0 1-2 2v2.5l-3.25-2.5H11a2 2 0 0 1-2-2V13.5a2 2 0 0 1 2-2z" />
        <path d="M18 9.75h1a2 2 0 0 1 2 2v5a2 2 0 0 1-2 2v2.5l-3.25-2.5H11.5" />
      </g>
      <path d="M5 3.75h8.5a2 2 0 0 1 2 2V11a2 2 0 0 1-2 2H9l-3.5 2.75V13H5a2 2 0 0 1-2-2V5.75a2 2 0 0 1 2-2z" />
    </>
  ),
  headset: (
    <>
      <path className="dab" d="M3.5 13.5h3a1 1 0 0 1 1 1v4a1 1 0 0 1-1 1h-1a2 2 0 0 1-2-2zM20.5 13.5h-3a1 1 0 0 0-1 1v4a1 1 0 0 0 1 1h1a2 2 0 0 0 2-2z" />
      <path d="M3.5 17.5v-5.25a8.5 8.5 0 0 1 17 0v5.25M3.5 13.5h3a1 1 0 0 1 1 1v4a1 1 0 0 1-1 1h-1a2 2 0 0 1-2-2zM20.5 13.5h-3a1 1 0 0 0-1 1v4a1 1 0 0 0 1 1h1a2 2 0 0 0 2-2z" />
      <path className="move move-nod" d="M18.5 19.5c0 1.25-1.75 2-4.5 2" />
    </>
  ),
  people: (
    <>
      <g className="move move-nod">
        <circle className="dab" cx="16.75" cy="8.75" r="2.75" />
        <path className="dab" d="M14.5 13.8c.7-.2 1.4-.3 2.25-.3 2.9 0 4.75 1.9 4.75 5.25h-5.25" />
        <path d="M15.4 6.35a2.75 2.75 0 1 1 1.35 5.15M17.25 13.5c2.6.2 4.25 2.05 4.25 5.25h-2.25" />
      </g>
      <circle cx="9" cy="8.25" r="3.5" />
      <path d="M2.75 19.25c0-3.4 2.5-5.25 6.25-5.25s6.25 1.85 6.25 5.25z" />
    </>
  ),
  receipt: (
    <>
      <path className="dab" d="M5.25 3.5h13.5V11H5.25z" />
      <path d="M5.25 3.5h13.5v17l-2.25-1.6-2.25 1.6L12 18.9l-2.25 1.6-2.25-1.6-2.25 1.6z" />
      <path className="move move-write" d="M8.75 7.5h4.5M8.75 11.5h6.5M8.75 15h3.5" />
    </>
  ),
  coins: (
    <>
      <g className="move move-nod">
        <ellipse className="dab" cx="12" cy="6.75" rx="7.25" ry="3.25" />
        <ellipse cx="12" cy="6.75" rx="7.25" ry="3.25" />
      </g>
      <path d="M4.75 6.75V12c0 1.8 3.25 3.25 7.25 3.25s7.25-1.45 7.25-3.25V6.75M4.75 12v5.25c0 1.8 3.25 3.25 7.25 3.25s7.25-1.45 7.25-3.25V12" />
    </>
  ),
  wrench: (
    <g className="move move-rock">
      <path className="dab" d="M20.3 7.1l-3.2 3.2-2.7-.7-.7-2.7 3.2-3.2a5.2 5.2 0 0 0-6.7 6.7L3.9 16.7a2.4 2.4 0 0 0 3.4 3.4l6.3-6.3a5.2 5.2 0 0 0 6.7-6.7z" />
      <path d="M20.3 7.1l-3.2 3.2-2.7-.7-.7-2.7 3.2-3.2a5.2 5.2 0 0 0-6.7 6.7L3.9 16.7a2.4 2.4 0 0 0 3.4 3.4l6.3-6.3a5.2 5.2 0 0 0 6.7-6.7z" />
    </g>
  ),
  code: (
    <>
      <path className="dab" d="M3 9V7a2.5 2.5 0 0 1 2.5-2.5h13A2.5 2.5 0 0 1 21 7v2z" />
      <path d="M5.5 4.5h13A2.5 2.5 0 0 1 21 7v10a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 17V7a2.5 2.5 0 0 1 2.5-2.5zM3 9h18M7 12l2.25 2.25L7 16.5" />
      <path className="move move-blink" d="M12.5 16.5H16" />
    </>
  ),
  chart: (
    <>
      <g className="move move-rise">
        <rect className="dab" x="15" y="4" width="4.25" height="13" rx="1" />
        <rect x="15" y="4" width="4.25" height="13" rx="1" />
      </g>
      <path d="M3.5 20.25h17M5.75 12.5h2.5a.75.75 0 0 1 .75.75V17H5v-3.75a.75.75 0 0 1 .75-.75zM10.75 8.5h2.5a.75.75 0 0 1 .75.75V17h-4V9.25a.75.75 0 0 1 .75-.75z" />
    </>
  ),
  scales: (
    <>
      <path d="M12 3.75V20M8 20.25h8" />
      <g className="move move-rock">
        <path className="dab" d="M5.25 7.25L2.5 13.5a2.9 2.9 0 0 0 5.5 0zM18.75 7.25L16 13.5a2.9 2.9 0 0 0 5.5 0z" />
        <path d="M4.5 7.25h15M5.25 7.25L2.5 13.5a2.9 2.9 0 0 0 5.5 0zM18.75 7.25L16 13.5a2.9 2.9 0 0 0 5.5 0z" />
      </g>
    </>
  ),
  shield: (
    <>
      <path className="dab" d="M12 3.25l7.5 2.9v5.35c0 4.4-2.9 7.6-7.5 9.25z" />
      <path d="M12 3.25l7.5 2.9v5.35c0 4.4-2.9 7.6-7.5 9.25-4.6-1.65-7.5-4.85-7.5-9.25V6.15z" />
      <path className="move move-nod" d="M8.75 12l2.35 2.35 4.4-4.6" />
    </>
  ),
  checklist: (
    <>
      <rect className="dab" x="8.5" y="2.75" width="7" height="4" rx="1.25" />
      <path d="M8.5 4.75H7a2.25 2.25 0 0 0-2.25 2.25v11.5A2.25 2.25 0 0 0 7 20.75h10a2.25 2.25 0 0 0 2.25-2.25V7A2.25 2.25 0 0 0 17 4.75h-1.5M9.75 2.75h4.5a1.25 1.25 0 0 1 1.25 1.25v1.5a1.25 1.25 0 0 1-1.25 1.25h-4.5A1.25 1.25 0 0 1 8.5 5.5V4a1.25 1.25 0 0 1 1.25-1.25z" />
      <path className="move move-nod" d="M8.5 13.5l2.5 2.5 4.5-4.75" />
    </>
  ),
  mail: (
    <>
      <path d="M5.5 5h13A2.5 2.5 0 0 1 21 7.5v9a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 16.5v-9A2.5 2.5 0 0 1 5.5 5z" />
      <g className="move move-nod">
        <path className="dab" d="M3.6 6.25h16.8L12 13.25z" />
        <path d="M3.6 6.25L12 13.25l8.4-7" />
      </g>
    </>
  ),
  calendar: (
    <>
      <path className="dab" d="M3.5 9.75V7.5A2.5 2.5 0 0 1 6 5h12a2.5 2.5 0 0 1 2.5 2.5v2.25z" />
      <path d="M6 5h12a2.5 2.5 0 0 1 2.5 2.5V18a2.5 2.5 0 0 1-2.5 2.5H6A2.5 2.5 0 0 1 3.5 18V7.5A2.5 2.5 0 0 1 6 5zM3.5 9.75h17M8 3v3.75M16 3v3.75" />
      <path className="move move-nod" d="M8.75 15l2.25 2.1 4.25-4" />
    </>
  ),
  globe: (
    <>
      <ellipse className="dab" cx="12" cy="12" rx="3.9" ry="8.75" />
      <circle cx="12" cy="12" r="8.75" />
      <path d="M3.25 12h17.5" />
      <ellipse className="move move-narrow" cx="12" cy="12" rx="3.9" ry="8.75" />
    </>
  ),
  megaphone: (
    <g className="move move-rock">
      <path className="dab" d="M8 8.75l8.5-4.5v14.5L8 14.25z" />
      <path d="M8 8.75l8.5-4.5v14.5L8 14.25H5a1.75 1.75 0 0 1-1.75-1.75v-2A1.75 1.75 0 0 1 5 8.75zM19.5 9.25a3.5 3.5 0 0 1 0 4.5M8.25 14.25l1.25 5.5h2.75l-1-4" />
    </g>
  ),
  box: (
    <>
      <g className="move move-nod">
        <path className="dab" d="M12 3l8.25 4.25L12 11.5 3.75 7.25z" />
        <path d="M12 3l8.25 4.25L12 11.5 3.75 7.25z" />
      </g>
      <path d="M3.75 7.25v9.5L12 21l8.25-4.25v-9.5M12 11.5V21" />
    </>
  ),
  bulb: (
    <>
      <path className="dab" d="M9 17.25c0-1.6-.6-2.6-1.6-3.7a6.25 6.25 0 1 1 9.2 0c-1 1.1-1.6 2.1-1.6 3.7z" />
      <path d="M9 17.25c0-1.6-.6-2.6-1.6-3.7a6.25 6.25 0 1 1 9.2 0c-1 1.1-1.6 2.1-1.6 3.7zM9.75 20.75h4.5" />
      <path className="move move-blink" d="M12 17v-4.5l-1.75-1.75M12 12.5l1.75-1.75" />
    </>
  ),
  flask: (
    <>
      <path className="dab" d="M7.9 13.75h8.2l2.75 4.6a1.6 1.6 0 0 1-1.4 2.4H6.55a1.6 1.6 0 0 1-1.4-2.4z" />
      <path d="M9 3.25h6M10.25 3.25V9.8l-5.1 8.55a1.6 1.6 0 0 0 1.4 2.4h10.9a1.6 1.6 0 0 0 1.4-2.4l-5.1-8.55V3.25M7.9 13.75h8.2" />
      <path className="move move-blink" d="M10.5 17h.01M13.5 17.75h.01" />
    </>
  ),
  image: (
    <>
      <circle className="dab move move-nod" cx="8.75" cy="9.25" r="2.25" />
      <path d="M5.5 4.25h13A2.5 2.5 0 0 1 21 6.75v10.5a2.5 2.5 0 0 1-2.5 2.5h-13A2.5 2.5 0 0 1 3 17.25V6.75a2.5 2.5 0 0 1 2.5-2.5zM3.25 17.5l5.5-4.75 3.5 3 3.25-2.5 5.25 4.25" />
      <circle cx="8.75" cy="9.25" r="1.75" />
    </>
  ),
  spool: (
    <>
      <path className="dab" d="M7.75 6.5h8.5v11h-8.5z" />
      <path d="M6.75 3.25h10.5a1 1 0 0 1 1 1V5.5a1 1 0 0 1-1 1H6.75a1 1 0 0 1-1-1V4.25a1 1 0 0 1 1-1zM6.75 17.5h10.5a1 1 0 0 1 1 1v1.25a1 1 0 0 1-1 1H6.75a1 1 0 0 1-1-1V18.5a1 1 0 0 1 1-1zM7.75 6.5v11M16.25 6.5v11" />
      <path className="move move-wind" d="M7.75 10.25l8.5-1.75M7.75 13.25l8.5-1.75M7.75 16.25l8.5-1.75" />
    </>
  ),
} satisfies Record<string, ReactNode>;

type AgentGlyph = keyof typeof AGENT;
export const AGENT_GLYPHS = Object.keys(AGENT) as AgentGlyph[];

function isAgentGlyph(name: string | undefined): name is AgentGlyph {
  return name !== undefined && Object.hasOwn(AGENT, name);
}

export const STEP: Record<NodeType, ReactNode> = {
  agent: AGENT.spool,
  router: (
    <>
      <circle className="dab" cx="18.25" cy="12" r="2.5" />
      <path d="M3 12h12.75M7 12c3.75 0 2.75-6.75 8.75-6.75M7 12c3.75 0 2.75 6.75 8.75 6.75" />
      <circle cx="18.25" cy="5.25" r="2.5" />
      <circle cx="18.25" cy="12" r="2.5" />
      <circle cx="18.25" cy="18.75" r="2.5" />
    </>
  ),
  llm: (
    <>
      <path className="dab" d="M5.75 4h12.5A2.75 2.75 0 0 1 21 6.75v7a2.75 2.75 0 0 1-2.75 2.75h-5L8.5 20.25V16.5H5.75A2.75 2.75 0 0 1 3 13.75v-7A2.75 2.75 0 0 1 5.75 4z" />
      <path d="M5.75 4h12.5A2.75 2.75 0 0 1 21 6.75v7a2.75 2.75 0 0 1-2.75 2.75h-5L8.5 20.25V16.5H5.75A2.75 2.75 0 0 1 3 13.75v-7A2.75 2.75 0 0 1 5.75 4zM7.5 8.5h9M7.5 12h5" />
    </>
  ),
  tool: AGENT.wrench,
  http: AGENT.globe,
  branch: (
    <>
      <path className="dab" d="M8.25 7.25L13 12l-4.75 4.75L3.5 12z" />
      <path d="M8.25 7.25L13 12l-4.75 4.75L3.5 12zM8.25 7.25V6a2 2 0 0 1 2-2h9M8.25 16.75V18a2 2 0 0 0 2 2h9M17 1.75L19.25 4 17 6.25M17 17.75L19.25 20 17 22.25" />
    </>
  ),
  parallel: (
    <>
      <path className="dab" d="M14 3.5h5.5A1.5 1.5 0 0 1 21 5v3a1.5 1.5 0 0 1-1.5 1.5H14A1.5 1.5 0 0 1 12.5 8V5A1.5 1.5 0 0 1 14 3.5zM14 14.5h5.5A1.5 1.5 0 0 1 21 16v3a1.5 1.5 0 0 1-1.5 1.5H14a1.5 1.5 0 0 1-1.5-1.5v-3a1.5 1.5 0 0 1 1.5-1.5z" />
      <path d="M14 3.5h5.5A1.5 1.5 0 0 1 21 5v3a1.5 1.5 0 0 1-1.5 1.5H14A1.5 1.5 0 0 1 12.5 8V5A1.5 1.5 0 0 1 14 3.5zM14 14.5h5.5A1.5 1.5 0 0 1 21 16v3a1.5 1.5 0 0 1-1.5 1.5H14a1.5 1.5 0 0 1-1.5-1.5v-3a1.5 1.5 0 0 1 1.5-1.5zM3 12h4.5M12.5 6.5h-3a2 2 0 0 0-2 2v7a2 2 0 0 0 2 2h3" />
    </>
  ),
  merge: (
    <>
      <path className="dab" d="M4.5 3.5H10A1.5 1.5 0 0 1 11.5 5v3A1.5 1.5 0 0 1 10 9.5H4.5A1.5 1.5 0 0 1 3 8V5a1.5 1.5 0 0 1 1.5-1.5zM4.5 14.5H10a1.5 1.5 0 0 1 1.5 1.5v3a1.5 1.5 0 0 1-1.5 1.5H4.5A1.5 1.5 0 0 1 3 19v-3a1.5 1.5 0 0 1 1.5-1.5z" />
      <path d="M4.5 3.5H10A1.5 1.5 0 0 1 11.5 5v3A1.5 1.5 0 0 1 10 9.5H4.5A1.5 1.5 0 0 1 3 8V5a1.5 1.5 0 0 1 1.5-1.5zM4.5 14.5H10a1.5 1.5 0 0 1 1.5 1.5v3a1.5 1.5 0 0 1-1.5 1.5H4.5A1.5 1.5 0 0 1 3 19v-3a1.5 1.5 0 0 1 1.5-1.5zM11.5 6.5h3a2 2 0 0 1 2 2v7a2 2 0 0 1-2 2h-3M16.5 12H21" />
    </>
  ),
  map: (
    <>
      <rect className="dab" x="3.5" y="9.5" width="13" height="5" rx="1.5" />
      <path d="M5 3.5h10A1.5 1.5 0 0 1 16.5 5v2A1.5 1.5 0 0 1 15 8.5H5A1.5 1.5 0 0 1 3.5 7V5A1.5 1.5 0 0 1 5 3.5zM5 9.5h10a1.5 1.5 0 0 1 1.5 1.5v2a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 13v-2A1.5 1.5 0 0 1 5 9.5zM5 15.5h10a1.5 1.5 0 0 1 1.5 1.5v2a1.5 1.5 0 0 1-1.5 1.5H5A1.5 1.5 0 0 1 3.5 19v-2A1.5 1.5 0 0 1 5 15.5zM20.5 5v12.5M18.5 15.5l2 2.25 2-2.25" />
    </>
  ),
  loop: (
    <>
      <circle className="dab" cx="12" cy="12" r="3.25" />
      <path d="M4 11.25a8 8 0 0 1 14.25-4.5M18.75 3v4h-4M20 12.75a8 8 0 0 1-14.25 4.5M5.25 21v-4h4" />
    </>
  ),
  transform: (
    <>
      <circle className="dab" cx="12" cy="12" r="3" />
      <path d="M9 4H8a2.25 2.25 0 0 0-2.25 2.25V9.5c0 1.5-.75 2.5-2.25 2.5 1.5 0 2.25 1 2.25 2.5v3.25A2.25 2.25 0 0 0 8 20h1M15 4h1a2.25 2.25 0 0 1 2.25 2.25V9.5c0 1.5.75 2.5 2.25 2.5-1.5 0-2.25 1-2.25 2.5v3.25A2.25 2.25 0 0 1 16 20h-1M12 12h.01" />
    </>
  ),
  input: (
    <>
      <path className="dab" d="M12.5 3.75H18A2.25 2.25 0 0 1 20.25 6v12A2.25 2.25 0 0 1 18 20.25h-5.5z" />
      <path d="M12.5 3.75H18A2.25 2.25 0 0 1 20.25 6v12A2.25 2.25 0 0 1 18 20.25h-5.5M3.5 12h11M11 8.5l3.5 3.5-3.5 3.5" />
    </>
  ),
  output: (
    <>
      <path className="dab" d="M11.5 3.75H6A2.25 2.25 0 0 0 3.75 6v12A2.25 2.25 0 0 0 6 20.25h5.5z" />
      <path d="M11.5 3.75H6A2.25 2.25 0 0 0 3.75 6v12A2.25 2.25 0 0 0 6 20.25h5.5M9.5 12h11M17 8.5l3.5 3.5-3.5 3.5" />
    </>
  ),
  human_approval: (
    <>
      <circle className="dab" cx="10" cy="7.75" r="3.75" />
      <circle cx="10" cy="7.75" r="3.75" />
      <path d="M12.5 14.4a9.6 9.6 0 0 0-2.5-.3c-3.9 0-6.5 1.95-6.5 5.9h7.75M14.25 17.5l2.35 2.35 4.4-4.6" />
    </>
  ),
};

/** Drawn at the size of its tile. What it stands for is always in words beside it. */
function Glyph({ children }: { children: ReactNode }) {
  return (
    <svg className="glyph" viewBox="0 0 24 24" aria-hidden>
      {children}
    </svg>
  );
}

export function AgentMark({ glyph }: { glyph: AgentGlyph }) {
  return <Glyph>{AGENT[glyph]}</Glyph>;
}

export function StepGlyph({ type }: { type: NodeType }) {
  return <Glyph>{STEP[type]}</Glyph>;
}

/**
 * Words that say what an agent is for, the most telling kinds of work first. A word matches from
 * its start, so "bill" finds "billing".
 */
const WORDS: [AgentGlyph, string][] = [
  ["receipt", "bill invoic receipt refund expens"],
  ["coins", "fees pric cost budget financ payment money salar taxes sales"],
  ["shield", "privacy secur risk fraud safe complian guard policy moderat"],
  ["scales", "legal law contract compar judg decid terms"],
  ["code", "code coder develop engineer program sql script"],
  ["wrench", "tech repair fix bug maint troubleshoot"],
  ["mail", "mail email inbox newsletter outreach"],
  ["calendar", "calendar schedul meeting appointment booking event"],
  ["globe", "translat locali languag web travel"],
  ["megaphone", "marketing campaign promot social announc advert"],
  ["chart", "market analy data metric trend forecast statistic number report"],
  ["people", "customer people hiring recruit candidate team hr user audience"],
  ["headset", "support help service desk"],
  ["box", "order ship stock inventor product deliver parcel"],
  ["flask", "test experiment scien laborat"],
  ["image", "design image photo visual brand"],
  ["checklist", "critic check review edit proof quality approv valid"],
  ["pen", "writ draft author copy blog article"],
  ["note", "summar digest minutes brief note"],
  ["book", "answer librar document knowledge read teach tutor folder faq"],
  ["search", "research search find look fact source"],
  ["compass", "plan guide strateg coach lead"],
  ["bulb", "idea brainstorm creat inspir suggest"],
  ["chat", "chat convers talk reply assist interview feedback survey"],
];

function told(text: string): AgentGlyph | undefined {
  const words = text.toLowerCase().split(/[^\p{L}]+/u);
  return WORDS.find(([, starts]) =>
    starts.split(" ").some((start) => words.some((word) => word.startsWith(start))),
  )?.[0];
}

/** The icon the agent's file names, or one that fits its name, or else its description. */
export function glyphOf(agent: {
  icon?: string | undefined;
  name: string;
  description?: string | undefined;
}): AgentGlyph {
  return isAgentGlyph(agent.icon)
    ? agent.icon
    : (told(agent.name) ?? told(agent.description ?? "") ?? "spool");
}
