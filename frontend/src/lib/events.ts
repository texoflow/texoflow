import { BASE } from "./api";
import type { StudioEvent } from "./types";

const LOST_AFTER_MS = 1500;

interface Listener {
  /** Also called after every reconnect: anything may have changed, so load it again. */
  onOpen: () => void;
  onEvent: (event: StudioEvent) => void;
  onLost: () => void;
}

/** Listen for file changes and run progress. Returns a function that stops listening. */
export function listen({ onOpen, onEvent, onLost }: Listener): () => void {
  const source = new EventSource(`${BASE}/api/events`);
  let timer: number | undefined;
  source.onopen = () => {
    window.clearTimeout(timer);
    timer = undefined;
    onOpen();
  };
  source.onerror = () => {
    // The browser reconnects by itself; only say so when that takes a while.
    timer ??= window.setTimeout(onLost, LOST_AFTER_MS);
  };
  source.onmessage = (message: MessageEvent<string>) => {
    onEvent(JSON.parse(message.data) as StudioEvent);
  };
  return () => {
    window.clearTimeout(timer);
    source.close();
  };
}
