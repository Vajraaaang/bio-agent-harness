import { render, screen } from "@testing-library/react";
import "@testing-library/jest-dom/vitest";
import axe from "axe-core";
import { describe, expect, it } from "vitest";
import App from "./App";

describe("Companion Research Studio", () => {
  it("renders clinical_release_allowed=false banner and accessible bootstrap gate", async () => {
    HTMLCanvasElement.prototype.getContext = (() => null) as unknown as typeof HTMLCanvasElement.prototype.getContext;
    const { container } = render(<App />);
    expect(screen.getByTestId("clinical-banner")).toHaveTextContent(
      "clinical_release_allowed=false",
    );
    expect(screen.getByLabelText("Bootstrap Code")).toBeInTheDocument();

    const results = await axe.run(container);
    const severe = results.violations.filter(
      (v) => v.impact === "serious" || v.impact === "critical",
    );
    expect(severe).toEqual([]);
  });
});
