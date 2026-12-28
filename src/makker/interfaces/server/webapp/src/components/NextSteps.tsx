// Under a finished turn: where the work stands, and what could follow. A click sends a
// request as the user's next message, and the next turn takes the card away.

import { useController } from "../context";
import { Markdown } from "../markdown";

export function NextSteps({ stands, requests }: { stands: string; requests: string[] }) {
  const controller = useController();
  return (
    <div className="next-steps" role="group" aria-label="Next steps">
      <Markdown text={stands} />
      <div className="next-requests">
        {requests.map((text) => (
          <button key={text} className="btn" onClick={() => controller.ask(text)}>
            {text}
          </button>
        ))}
      </div>
    </div>
  );
}
