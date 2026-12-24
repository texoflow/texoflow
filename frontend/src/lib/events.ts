/** The stream of news from the server: files that change on disk, and how runs go. */

import { BASE } from "./api";
import type { StudioEvent } from "./types";

const LOST_AFTER_MS = 1500;

interface Listener {
  /** Also called after every reconnect: anything may have changed, so load it again. */
  onOpen: () => void;
  onEvent: (event: StudioEvent) => void;
  onLost: () => void;
}

/**
 * Listen for file changes and run progress. Returns a function that stops listening.
 *
 * A browser allows six connections to one address, for all tabs together, and each stream holds
 * one. So a tab nobody looks at lets go of its own, and catches up when it is shown again.
 */
export function listen({ onOpen, onEvent, onLost }: Listener): () => void {
  let source: EventSource | null = null;
  let timer: number | undefined;
  const close = () => {
    window.clearTimeout(timer);
    timer = undefined;
    source?.close();
    source = null;
  };
  const open = () => {
    source = new EventSource(`${BASE}/api/events`);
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
  };
  const follow = () => {
    if (document.hidden) {
      close();
    } else if (source === null) {
      open();
    }
  };
  follow();
  document.addEventListener("visibilitychange", follow);
  return () => {
    document.removeEventListener("visibilitychange", follow);
    close();
  };
}
