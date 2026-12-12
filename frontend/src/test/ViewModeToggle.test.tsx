import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { ViewModeToggle } from "../components/ui/ViewModeToggle";

describe("ViewModeToggle", () => {
  it("marks the active mode with aria-pressed and calls onChange on click", () => {
    const onChange = vi.fn();
    render(<ViewModeToggle value="grid" onChange={onChange} />);

    const group = screen.getByRole("group", { name: "Modo de visualização" });
    expect(group).toBeInTheDocument();

    const gridButton = screen.getByRole("button", { name: /Grade/i });
    const listButton = screen.getByRole("button", { name: /Lista/i });

    expect(gridButton).toHaveAttribute("aria-pressed", "true");
    expect(listButton).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(listButton);
    expect(onChange).toHaveBeenCalledWith("list");
  });
});
