import { act, fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { api, type SkillInfo, type SkillsListing } from "./api";
import { Composer } from "./components/Composer";
import { Skills } from "./components/Skills";
import { Thread } from "./components/Thread";
import { callableSkills, skillCalls } from "./slash";
import { renderWithStore } from "./test/util";

function skill(name: string, source: string, extra: Partial<SkillInfo> = {}): SkillInfo {
  const scope =
    ({ Project: "project", User: "user", Agents: "agents" } as const)[source as "User"] ??
    "bundled";
  return {
    name,
    description: `Does ${name}.`,
    source,
    scope,
    path: `/skills/${name}/SKILL.md`,
    enabled: true,
    error: null,
    problems: [],
    replaced_by: null,
    replaces: [],
    model_invocable: true,
    ...extra,
  };
}

const listing: SkillsListing = {
  folders: [
    { label: "Built-in", path: "/pkg/skills", scope: "bundled" },
    { label: "JutulDarcy", path: "/pkg/jutuldarcy/skills", scope: "bundled" },
    { label: "Agents", path: "/home/.agents/skills", scope: "agents" },
    { label: "User", path: "/state/skills", scope: "user" },
    { label: "Project", path: "/ws/.agents/skills", scope: "project" },
  ],
  skills: [
    skill("plotting-basics", "Built-in", { replaced_by: "User" }),
    skill("ensembles", "Built-in"),
    skill("memory", "Built-in"),
    skill("jutuldarcy-wells", "JutulDarcy"),
    skill("notes", "Agents", { error: "no description in the frontmatter", description: "" }),
    skill("pdf", "Agents", { enabled: false }),
    skill("plotting-basics", "User", { replaces: ["Built-in"] }),
    skill("weekly-report", "User", { model_invocable: false }),
    skill("history-match", "Project"),
  ],
};

describe("calling skills by name", () => {
  it("offers the skills that are in use, your own first, and lets a command win", () => {
    expect(callableSkills(listing).map((s) => `${s.source}/${s.name}`)).toEqual([
      "Project/history-match",
      "User/plotting-basics",
      "User/weekly-report",
      "JutulDarcy/jutuldarcy-wells",
      "Built-in/ensembles",
    ]);
  });

  it("reads the leading /names of a message", () => {
    const skills = callableSkills(listing);
    expect(skillCalls("/history-match /weekly-report fit it", skills)).toEqual([
      "history-match",
      "weekly-report",
    ]);
    expect(skillCalls("/tmp/data.csv is empty", skills)).toEqual([]);
    expect(skillCalls("/pdf extract this", skills)).toEqual([]); // turned off
  });

  it("sends /name as a message and anything else as a command", () => {
    const { store, controller } = renderWithStore(<Composer />);
    act(() => store.setState({ skills: listing }));
    vi.spyOn(api, "createSession").mockReturnValue(new Promise(() => {}));
    const runSlash = vi.spyOn(controller, "runSlash").mockImplementation(() => {});

    controller.send("/history-match fit the rates");
    expect(runSlash).not.toHaveBeenCalled();
    expect(store.getState().items.at(-1)).toMatchObject({
      kind: "user",
      text: "/history-match fit the rates",
    });

    controller.send("/memory");
    expect(runSlash).toHaveBeenCalledWith("/memory");
  });

  it("lists skills under the commands in the slash menu and completes one", () => {
    const { store } = renderWithStore(<Composer />);
    act(() => store.setState({ skills: listing }));
    const composer = screen.getByRole("textbox", { name: "Message" }) as HTMLTextAreaElement;

    fireEvent.change(composer, { target: { value: "/h" } });
    expect(screen.getByText("Skills")).toBeTruthy();
    expect(screen.getByText("/history-match")).toBeTruthy();
    fireEvent.keyDown(composer, { key: "ArrowDown" }); // past /help
    fireEvent.keyDown(composer, { key: "Tab" });
    expect(composer.value).toBe("/history-match ");
  });

  it("sends a skill's bare name as any message, for after the turn too", () => {
    const { store, controller } = renderWithStore(<Composer />);
    act(() => store.setState({ skills: listing, busy: true }));
    const send = vi.spyOn(controller, "send").mockReturnValue(true);
    const composer = screen.getByRole("textbox", { name: "Message" });
    for (const ctrlKey of [false, true]) {
      fireEvent.change(composer, { target: { value: "/history-match" } });
      fireEvent.keyDown(composer, { key: "Enter", ctrlKey });
      expect(send).toHaveBeenLastCalledWith("/history-match", [], ctrlKey);
    }
  });

  it("shows the skills a message called up as chips", () => {
    const { store } = renderWithStore(<Thread />);
    act(() => {
      store.setState({ skills: listing });
      store.getState().addUser("/history-match fit the rates");
    });
    const chip = screen.getByText("/history-match");
    expect(chip.className).toBe("skill-chip");
    expect(chip.parentElement?.textContent).toBe("/history-matchfit the rates");
  });
});

describe("the Skills dialog", () => {
  function open() {
    const utils = renderWithStore(<Skills />);
    vi.spyOn(api, "skills").mockResolvedValue(listing);
    act(() => utils.store.setState({ sessionId: "s1", skills: listing, skillsOpen: true }));
    return utils;
  }

  it("groups skills by where they live, own ones first, with their state in a word", () => {
    open();
    const groups = screen.getAllByRole("group").map((g) => g.getAttribute("aria-label"));
    expect(groups).toEqual([
      "This folder",
      "Yours",
      "Shared with other agents",
      "JutulDarcy",
      "Built-in",
    ]);
    expect(screen.getByText("Not loaded")).toBeTruthy();
    expect(screen.getByText("Overrides built-in")).toBeTruthy();
    expect(screen.getByText("Replaced").getAttribute("title")).toBe("Yours is used instead.");
    expect(screen.getByText("On request")).toBeTruthy();
    // A replaced or broken skill has no switch: it is not the one in use.
    expect(screen.getAllByRole("switch")).toHaveLength(7);
  });

  it("opens a skill in place: where it is, and the way to its page", () => {
    const { controller } = open();
    const view = vi.spyOn(controller.setup, "viewSkill").mockImplementation(() => {});
    const row = screen.getByText("ensembles").closest(".skill-row") as HTMLElement;
    const opener = within(row).getAllByRole("button")[0];
    expect(opener.getAttribute("aria-expanded")).toBe("false");

    fireEvent.click(opener);
    expect(opener.getAttribute("aria-expanded")).toBe("true");
    const detail = row.parentElement!.querySelector(".mcp-detail") as HTMLElement;
    const shown = listing.skills.find((s) => s.name === "ensembles")!;
    expect(within(detail).getByText(shown.path)).toBeTruthy();
    fireEvent.click(within(detail).getByRole("button", { name: "Open" }));
    expect(view).toHaveBeenCalledWith(shown);
  });

  it("finds a skill by name or description", () => {
    open();
    fireEvent.change(screen.getByRole("textbox", { name: "Search skills" }), {
      target: { value: "wells" },
    });
    expect(screen.getAllByRole("group").map((g) => g.getAttribute("aria-label"))).toEqual([
      "JutulDarcy",
    ]);
  });

  it("turns a skill off", async () => {
    open();
    const toggle = vi.spyOn(api, "setSkillEnabled").mockResolvedValue(listing);

    fireEvent.click(screen.getByRole("switch", { name: "Use ensembles" }));
    await waitFor(() => expect(toggle).toHaveBeenCalledWith("s1", "ensembles", false));
  });

  it("deletes one of your skills only after you confirm", async () => {
    const { store } = open();
    const remove = vi.spyOn(api, "removeSkill").mockResolvedValue(listing);
    const row = screen.getByText("history-match").closest(".skill-row") as HTMLElement;

    fireEvent.click(within(row).getByRole("button", { name: "Delete history-match" }));
    expect(remove).not.toHaveBeenCalled();
    expect(within(row).getByText("Delete this skill and its folder?")).toBeTruthy();
    fireEvent.click(within(row).getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("s1", "history-match", "project"));
    // A skill of your own that this folder's replaces can still be deleted, from Yours.
    act(() =>
      store.setState({
        skills: {
          ...listing,
          skills: [
            skill("fit", "User", { replaced_by: "Project" }),
            skill("fit", "Project", { replaces: ["User"] }),
          ],
        },
      }),
    );
    const yours = within(screen.getByRole("group", { name: "Yours" }));
    fireEvent.click(yours.getByRole("button", { name: "Delete fit" }));
    fireEvent.click(yours.getByRole("button", { name: "Delete" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("s1", "fit", "user"));
    // Bundled skills can only be turned off.
    const bundled = screen.getByText("ensembles").closest(".skill-row") as HTMLElement;
    expect(within(bundled).queryByRole("button", { name: /Delete/ })).toBeNull();
  });

  it("writes a new skill into this folder", async () => {
    open();
    const added = {
      ...listing,
      skills: [...listing.skills, skill("calibrate-permeability", "Project")],
    };
    const create = vi.spyOn(api, "createSkill").mockResolvedValue(added);

    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    fireEvent.change(screen.getByLabelText("Save to"), { target: { value: "project" } });
    const save = screen.getByRole("button", { name: "Add" }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    fireEvent.change(screen.getByPlaceholderText("calibrate-permeability"), {
      target: { value: "Calibrate Permeability" },
    });
    fireEvent.change(screen.getByLabelText("Description"), {
      target: { value: "History-match permeability." },
    });
    fireEvent.click(save);

    await waitFor(() =>
      expect(create).toHaveBeenCalledWith("s1", {
        name: "calibrate-permeability",
        description: "History-match permeability.",
        body: "",
        scope: "project",
      }),
    );
    // Back on the list, with the new skill marked.
    await waitFor(() => expect(screen.getByText("calibrate-permeability")).toBeTruthy());
    const row = screen.getByText("calibrate-permeability").closest(".skill-row");
    expect(row?.className).toContain("new");
  });

  it("offers the other ways to add one from the same form, for where it is saved", () => {
    const { controller } = open();
    const ask = vi.spyOn(controller.setup, "askForSkill").mockImplementation(() => {});
    fireEvent.click(screen.getByRole("button", { name: "Add" }));

    expect(screen.getByRole("button", { name: "Upload a .zip or SKILL.md…" })).toBeTruthy();
    fireEvent.change(screen.getByLabelText("Save to"), { target: { value: "project" } });
    fireEvent.click(screen.getByRole("button", { name: "Ask Makker to write one" }));
    expect(ask).toHaveBeenCalledWith("project");
  });

  it("adds a skill dropped on the dialog, and says why one was refused", async () => {
    open();
    const upload = vi
      .spyOn(api, "uploadSkill")
      .mockRejectedValue(new Error("SKILL.md: no frontmatter"));
    const file = new File(["# x"], "SKILL.md", { type: "text/markdown" });
    const frame = document.querySelector(".skills-frame") as HTMLElement;

    fireEvent.drop(frame, { dataTransfer: { files: [file], types: ["Files"] } });
    await waitFor(() => expect(upload).toHaveBeenCalledWith("s1", file, "user"));
    await waitFor(() => expect(screen.getByText("SKILL.md: no frontmatter")).toBeTruthy());
  });
});
