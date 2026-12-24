/** Catches an error while a part of the page is drawn, so it does not take the rest with it. */

import { Component, type ReactNode } from "react";

import { Button, Notice } from "./index";

interface BoundaryProps {
  /** What the part is, as the start of a sentence: "The canvas". */
  what: string;
  children: ReactNode;
}

/**
 * Without this React takes the whole page away. The unsaved work is held outside the part that
 * failed, so it can still be saved.
 */
export class Boundary extends Component<BoundaryProps, { failed: boolean }> {
  override state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  override render() {
    if (!this.state.failed) {
      return this.props.children;
    }
    return (
      <div className="broken" role="alert">
        <Notice
          title={`${this.props.what} could not be shown.`}
          fix="This is a fault in the Studio. Your files are as they were, and unsaved changes are still here: save them, then try again."
        >
          <span className="actions">
            <Button
              onClick={() => {
                this.setState({ failed: false });
              }}
            >
              Try again
            </Button>
          </span>
        </Notice>
      </div>
    );
  }
}

/** The last resort: the page itself could not be drawn. */
export class PageBoundary extends Component<{ children: ReactNode }, { error: string | null }> {
  override state: { error: string | null } = { error: null };

  static getDerivedStateFromError(error: unknown) {
    return { error: error instanceof Error ? error.message : "" };
  }

  override render() {
    const { error } = this.state;
    if (error === null) {
      return this.props.children;
    }
    return (
      <main className="broken-page" role="alert">
        <h1>The Studio could not show this page</h1>
        <p>
          Your files are as they were. Changes that were not saved are lost. Reload the page to go
          on; if this happens again, please report it with the message below.
        </p>
        {error !== "" && (
          <pre className="value" tabIndex={0}>
            {error}
          </pre>
        )}
        <span>
          <Button
            kind="primary"
            onClick={() => {
              window.location.reload();
            }}
          >
            Reload
          </Button>
        </span>
      </main>
    );
  }
}
