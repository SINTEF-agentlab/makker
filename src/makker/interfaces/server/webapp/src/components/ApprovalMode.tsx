// The approval mode under the message box, beside the model: what the agent
// does without asking, and a menu to change it.

import { useController, useSel } from "../context";
import { CheckIcon } from "../icons";
import { MenuButton, MenuItem } from "./Menu";

export const MODES = [
  { mode: "ask", name: "Ask", does: "Asks before edits and shell commands" },
  { mode: "workspace", name: "Accept edits", does: "Edits files in the project without asking" },
  { mode: "auto", name: "Auto", does: "Never asks" },
];

export function ApprovalModeControl() {
  const current = useSel((s) => s.approvalMode);
  const controller = useController();
  const here = MODES.find((m) => m.mode === current);
  if (!here) return null;
  return (
    <div className="mode-control">
      <MenuButton
        className="model-btn"
        label={`Approval: ${here.name}`}
        menuLabel="Approval"
        items={(close) => (
          <>
            <div className="model-menu-title">Approval</div>
            {MODES.map((m) => (
              <MenuItem
                key={m.mode}
                onClick={() => {
                  close();
                  if (m.mode !== current) controller.setApproval(m.mode);
                }}
              >
                <span className="model-check mode-check">
                  {m.mode === current ? <CheckIcon /> : null}
                </span>
                <span className="mode-text">
                  {m.name}
                  <span className="mode-does">{m.does}</span>
                </span>
              </MenuItem>
            ))}
          </>
        )}
      >
        {here.name}
      </MenuButton>
    </div>
  );
}
