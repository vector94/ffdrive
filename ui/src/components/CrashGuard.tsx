import { Component, type ErrorInfo, type ReactNode } from "react";
import { SECONDARY } from "../lib/styles";

interface State {
  error: Error | null;
}

/** If drawing part of the page fails, it says so and offers a way out, instead of leaving the page blank. */
export class CrashGuard extends Component<{ children: ReactNode }, State> {
  state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error(error, info.componentStack); // for a bug report
  }

  render() {
    if (!this.state.error) return this.props.children;
    return (
      <div role="alert" className="max-w-3xl rounded-md border-l-4 border-bad bg-bad-soft px-4 py-3">
        <p className="font-semibold">Something went wrong on this page.</p>
        <p className="mt-1 text-sm">Reloading usually helps. Your files and Slimstore's results are kept.</p>
        <button type="button" onClick={() => window.location.reload()} className={`${SECONDARY} mt-3`}>
          Reload the page
        </button>
        <details className="mt-3 text-sm">
          <summary className="cursor-pointer">Details</summary>
          <pre className="mt-2 font-mono text-xs whitespace-pre-wrap">{this.state.error.message}</pre>
        </details>
      </div>
    );
  }
}
