import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { ToolCall } from "#/stores/chat-store";

import { ToolCallIndicator } from "./ToolCallIndicator";

const LOOKUP: ToolCall = { id: "1", name: "query_plays", kind: "read" };
const ANALYSIS: ToolCall = {
  id: "2",
  name: "delegate_analysis",
  kind: "agentic",
};
const CHANGE: ToolCall = { id: "3", name: "manage_playlist", kind: "write" };

describe("ToolCallIndicator", () => {
  it.each([
    [LOOKUP, "Looking up your plays…"],
    [ANALYSIS, "Running deep analysis…"],
    [CHANGE, "Preparing a change…"],
    // A tool with no label of its own shows its humanized id.
    [
      { ...LOOKUP, name: "get_recent_scrobbles" },
      "Looking up recent scrobbles…",
    ],
  ])("says what runs while the reply streams", (toolCall, text) => {
    render(<ToolCallIndicator toolCall={toolCall} isActive />);
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it.each([
    [LOOKUP, "Checked your plays"],
    [ANALYSIS, "Ran deep analysis"],
  ])("says what was done once the result is in", (toolCall, text) => {
    render(
      <ToolCallIndicator toolCall={{ ...toolCall, result: {} }} isActive />,
    );
    expect(screen.getByText(text)).toBeInTheDocument();
  });

  it("does not report a failed lookup as done", () => {
    render(
      <ToolCallIndicator
        toolCall={{ ...LOOKUP, result: { error: "boom" }, isError: true }}
        isActive
      />,
    );
    expect(screen.getByText("Couldn't check your plays")).toBeInTheDocument();
  });

  it("does not go on running after the reply ended without a result", () => {
    render(<ToolCallIndicator toolCall={LOOKUP} isActive={false} />);
    expect(
      screen.getByText("Stopped looking up your plays"),
    ).toBeInTheDocument();
  });
});
