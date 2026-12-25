// What the user sent while the agent works, above the message box until the agent
// gets it: at its next step, or once the turn has ended.

import { useController, useSel } from "../context";
import { CloseIcon } from "../icons";

export function Queue() {
  const controller = useController();
  const queue = useSel((s) => s.queue);
  if (!queue.length) return null;
  return (
    <ul className="queue" aria-label="Waiting for the agent">
      {queue.map(({ id, text, after, command, running }) => (
        <li key={id} className="queue-item">
          <span className="queue-text" title={text.slice(0, 500)}>
            {text.slice(0, 500)}
          </span>
          <span className="queue-when">
            {running
              ? "Running…"
              : after
                ? "After this turn"
                : command
                  ? "When the chat is ready"
                  : "Next step"}
          </span>
          {command ? null : (
            <button
              type="button"
              className="queue-btn queue-now"
              title="The agent stops what it is doing to read this. Simulations run on."
              onClick={() => controller.changeQueued(id, "now")}
            >
              Send now
            </button>
          )}
          {running ? null : (
            <button
              type="button"
              className="queue-btn"
              title={command ? "Remove" : "Cancel and edit"}
              aria-label={command ? "Remove" : "Cancel and edit"}
              onClick={() => controller.changeQueued(id, command ? "remove" : "edit")}
            >
              <CloseIcon />
            </button>
          )}
        </li>
      ))}
    </ul>
  );
}
