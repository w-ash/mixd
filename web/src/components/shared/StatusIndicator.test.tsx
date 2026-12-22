import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import {
  confidenceVariant,
  StatusIndicator,
  syncStatusVariant,
} from "./StatusIndicator";

describe("StatusIndicator", () => {
  it("renders detail text when provided", () => {
    render(<StatusIndicator variant="info" label="Syncing" detail="3 of 10" />);

    expect(screen.getByText("Syncing")).toBeInTheDocument();
    expect(screen.getByText("3 of 10")).toBeInTheDocument();
  });

  it("omits detail text when not provided", () => {
    const { container } = render(
      <StatusIndicator variant="success" label="Done" />,
    );

    // Only the label span and the icon — no detail span
    const spans = container.querySelectorAll("span > span");
    expect(spans).toHaveLength(1);
  });

  // Never a bare colored dot: every variant shows an icon and its text label.
  it.each([
    "success",
    "warning",
    "error",
    "info",
    "progress",
    "neutral",
  ] as const)("renders an icon and the label for the %s variant", (variant) => {
    const { container } = render(
      <StatusIndicator variant={variant} label="Weak match" />,
    );

    expect(container.querySelector("svg")).toBeInTheDocument();
    expect(container).toHaveTextContent(/^Weak match$/);
  });
});

describe("confidenceVariant", () => {
  it("returns success for confidence >= 80", () => {
    expect(confidenceVariant(80)).toBe("success");
    expect(confidenceVariant(100)).toBe("success");
    expect(confidenceVariant(95)).toBe("success");
  });

  it("returns warning for confidence >= 50 and < 80", () => {
    expect(confidenceVariant(50)).toBe("warning");
    expect(confidenceVariant(79)).toBe("warning");
    expect(confidenceVariant(65)).toBe("warning");
  });

  it("returns error for confidence < 50", () => {
    expect(confidenceVariant(49)).toBe("error");
    expect(confidenceVariant(0)).toBe("error");
    expect(confidenceVariant(25)).toBe("error");
  });
});

describe("syncStatusVariant", () => {
  it("returns success for synced", () => {
    expect(syncStatusVariant("synced")).toBe("success");
  });

  it("returns progress for syncing", () => {
    expect(syncStatusVariant("syncing")).toBe("progress");
  });

  it("returns error for error", () => {
    expect(syncStatusVariant("error")).toBe("error");
  });

  it("returns neutral for unknown status", () => {
    expect(syncStatusVariant("pending")).toBe("neutral");
    expect(syncStatusVariant("")).toBe("neutral");
    expect(syncStatusVariant("other")).toBe("neutral");
  });
});
