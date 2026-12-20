import { Component, createRef } from "react";
import type { ErrorInfo, ReactNode } from "react";
import { btnClass } from "./ui";

/* The page's last line of defence: a view that throws while drawing takes
   itself down, not the app. The header, the tabs and the chat sit outside this
   boundary, so a broken panel costs the reader the panel and not their place in
   the ledger.

   Recovery is one press — the state clears and the children render again. A
   failure that is really gone draws the page; one that is not comes straight
   back here and says the same sentence again, because the boundary never claims
   to have fixed anything it did not. Navigating to another tab remounts it
   (App gives it a key), which is the other way out.

   The exception's own message is kept quiet under the sentence. Naming what
   threw is what makes this reportable; "something went wrong" on its own leaves
   the reader with nothing to say and whoever debugs it with nothing to go on.

   No animation and no timer: the failure is a state, and the reader's
   `prefers-reduced-motion` has nothing here to switch off. */

interface Props {
  children: ReactNode;
}

interface State {
  /** What threw. Null while the children are drawing normally. */
  error: Error | null;
}

export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null };
  heading = createRef<HTMLHeadingElement>();

  static getDerivedStateFromError(thrown: unknown): State {
    // Anything can be thrown, including a string: the message is what the
    // reader is shown, so a non-Error is carried in an Error rather than
    // stringified here and lost.
    return { error: thrown instanceof Error ? thrown : new Error(String(thrown)) };
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    // The console is the only place the component stack survives. The reader
    // needs the sentence; whoever debugs this needs the tree.
    console.error("A view threw while drawing:", error, info.componentStack);
    // Focus moves to the failure, so a keyboard or a screen reader meets it
    // where it happened instead of at the top of a page that looks unchanged.
    // Done here and not in `componentDidUpdate`: React 19 does not call the
    // latter on the render that replaces a thrown view (measured, not assumed).
    this.heading.current?.focus();
  }

  reset = () => {
    this.setState({ error: null });
  };

  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div role="alert" className="rounded-sm border border-rule bg-surface p-4">
        <h2
          ref={this.heading}
          tabIndex={-1}
          className="font-display text-xl leading-tight text-ink focus:outline-none"
        >
          This view stopped
        </h2>
        <p className="mt-1 max-w-[68ch] text-sm text-ink-soft">
          Something in this view failed while drawing it. The rest of Aurelio is still there, and
          this view can be tried again.
        </p>
        {error.message && (
          <p className="mt-2 break-words font-mono text-xs text-ink-faint">{error.message}</p>
        )}
        <button type="button" onClick={this.reset} className={btnClass + " mt-3"}>
          Try again
        </button>
      </div>
    );
  }
}
