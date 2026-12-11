import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { CategoriesPage } from "../pages/CategoriesPage";

describe("CategoriesPage", () => {
  it("lists categories with offer counts and filtered catalog links", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        new Response(
          JSON.stringify({
            items: [
              { id: 1, name: "Bebidas", slug: "bebidas", offer_count: 14 },
              { id: 2, name: "Hortifruti", slug: "hortifruti", offer_count: 8 },
            ],
            total: 2,
            limit: 24,
            offset: 0,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        ),
      ),
    );

    render(
      <MemoryRouter initialEntries={["/categorias"]}>
        <Routes>
          <Route path="/categorias" element={<CategoriesPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Bebidas")).toBeInTheDocument();
    expect(screen.getByText("14")).toBeInTheDocument();

    const bebidasLink = screen.getByRole("link", { name: /Bebidas/i });
    expect(bebidasLink).toHaveAttribute("href", "/?category=bebidas");
  });
});
