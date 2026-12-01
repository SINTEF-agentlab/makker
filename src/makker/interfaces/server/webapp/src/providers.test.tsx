import { act, fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { api, type EndpointInfo } from "./api";
import { Providers } from "./components/Providers";
import { renderWithStore } from "./test/util";

const gateway: EndpointInfo = {
  name: "gateway",
  label: "Gateway",
  base_url: "https://llm.example.org/v1",
  env_var: "GATEWAY_API_KEY",
  key_set: true,
  models: [{ id: "moonshotai/Kimi-K2.6", max_input_tokens: 174762, supports_vision: true }],
};

function open(saved: EndpointInfo[] = []) {
  vi.spyOn(api, "providers").mockResolvedValue(saved);
  const utils = renderWithStore(<Providers />);
  const changed = vi.spyOn(utils.controller, "providersChanged").mockResolvedValue();
  act(() => utils.store.setState({ providersOpen: true }));
  return { ...utils, changed };
}

describe("Providers", () => {
  it("adds an endpoint with the models chosen from the server's list", async () => {
    const probe = vi.spyOn(api, "probeProvider").mockResolvedValue({
      models: [
        { id: "moonshotai/Kimi-K2.6", max_input_tokens: 174762, max_output_tokens: 87381 },
        { id: "openai/gpt-oss-120b" },
      ],
    });
    const save = vi.spyOn(api, "saveProvider").mockResolvedValue({ name: "gateway", env_var: "GATEWAY_API_KEY" });
    const { changed } = open();

    fireEvent.change(screen.getByPlaceholderText("gateway"), { target: { value: "gateway" } });
    fireEvent.change(screen.getByPlaceholderText("https://llm.example.org/v1"), {
      target: { value: "https://llm.example.org/v1" },
    });
    fireEvent.change(screen.getByPlaceholderText("Paste the key"), { target: { value: "sk-1" } });
    fireEvent.click(screen.getByRole("button", { name: "List models" }));
    await screen.findByText("openai/gpt-oss-120b");
    expect(probe).toHaveBeenCalledWith("https://llm.example.org/v1", "sk-1");

    fireEvent.click(screen.getByRole("checkbox", { name: "Offer moonshotai/Kimi-K2.6" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "Offer openai/gpt-oss-120b" }));
    fireEvent.click(screen.getByRole("checkbox", { name: "openai/gpt-oss-120b takes images" }));
    fireEvent.change(screen.getByRole("spinbutton", { name: "Input tokens for openai/gpt-oss-120b" }), {
      target: { value: "87380" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));

    await waitFor(() => expect(changed).toHaveBeenCalled());
    expect(save).toHaveBeenCalledWith({
      name: "gateway",
      base_url: "https://llm.example.org/v1",
      key: "sk-1",
      models: [
        { id: "moonshotai/Kimi-K2.6", max_input_tokens: 174762, max_output_tokens: 87381 },
        { id: "openai/gpt-oss-120b", max_input_tokens: 87380, supports_vision: false },
      ],
    });
  });

  it("shows why the server could not list its models", async () => {
    vi.spyOn(api, "probeProvider").mockRejectedValue(new Error("Could not reach https://x.org/v1."));
    open();
    fireEvent.change(screen.getByPlaceholderText("https://llm.example.org/v1"), {
      target: { value: "https://x.org/v1" },
    });
    fireEvent.click(screen.getByRole("button", { name: "List models" }));
    expect(await screen.findByText("Could not reach https://x.org/v1.")).toBeTruthy();
  });

  it("changes a saved endpoint, keeping its key, or removes it", async () => {
    const save = vi.spyOn(api, "saveProvider").mockResolvedValue({ name: "gateway", env_var: "GATEWAY_API_KEY" });
    const remove = vi.spyOn(api, "deleteProvider").mockResolvedValue({ name: "gateway" });
    open([gateway]);

    fireEvent.click(await screen.findByRole("button", { name: "Gateway" }));
    expect(screen.getByPlaceholderText("Leave empty to keep the saved key")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(save).toHaveBeenCalledWith({
        name: "gateway",
        base_url: "https://llm.example.org/v1",
        key: "",
        models: [{ id: "moonshotai/Kimi-K2.6", max_input_tokens: 174762, supports_vision: true }],
      }),
    );

    fireEvent.click(screen.getByRole("button", { name: "Remove Gateway" }));
    await waitFor(() => expect(remove).toHaveBeenCalledWith("gateway"));
  });
});
