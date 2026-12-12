import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { CatalogPage } from "../pages/CatalogPage";

function mockJsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("CatalogPage", () => {
  it("renders offers, debounces search, and clears filters on empty state", async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/categories")) {
        return Promise.resolve(
          mockJsonResponse({
            items: [{ id: 1, name: "Mercearia", slug: "mercearia", offer_count: 1 }],
            total: 1,
            limit: 100,
            offset: 0,
          }),
        );
      }
      if (url.includes("/supermarkets")) {
        return Promise.resolve(
          mockJsonResponse({
            items: [
              {
                id: 1,
                slug: "savegnago",
                name: "Savegnago",
                website: "https://www.savegnago.com.br",
                city: "São Carlos",
              },
            ],
            total: 1,
            limit: 100,
            offset: 0,
          }),
        );
      }
      if (url.includes("q=inexistente")) {
        return Promise.resolve(
          mockJsonResponse({ items: [], total: 0, limit: 20, offset: 0 }),
        );
      }
      return Promise.resolve(
        mockJsonResponse({
          items: [
            {
              id: 10,
              product_id: 101,
              product_name: "Arroz Branco 5kg",
              brand: "Camil",
              unit: "5kg",
              image_url: null,
              category_name: "Mercearia",
              category_slug: "mercearia",
              supermarket_slug: "savegnago",
              supermarket_name: "Savegnago",
              store_id: 1,
              current_price: "24.90",
              previous_price: "29.90",
              discount_pct: "16.7",
              valid_from: null,
              valid_until: null,
              is_active: true,
              source_url: "https://www.savegnago.com.br/arroz",
              collected_at: "2026-12-10T15:00:00Z",
            },
          ],
          total: 1,
          limit: 20,
          offset: 0,
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route path="/" element={<CatalogPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Arroz Branco 5kg")).toBeInTheDocument();

    vi.useFakeTimers();
    const searchInput = screen.getByLabelText(/Buscar produto/i);
    fireEvent.change(searchInput, { target: { value: "inexistente" } });

    await act(async () => {
      vi.advanceTimersByTime(350);
    });
    vi.useRealTimers();

    expect(await screen.findByText("Nenhuma oferta encontrada")).toBeInTheDocument();

    const clearButtons = screen.getAllByRole("button", { name: /Limpar filtros/i });
    fireEvent.click(clearButtons[clearButtons.length - 1]);

    await waitFor(() => {
      expect(screen.getByText("Arroz Branco 5kg")).toBeInTheDocument();
    });
  });

  it("displays API validation error detail on HTTP 422", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/offers")) {
          return Promise.resolve(
            mockJsonResponse(
              {
                detail: [
                  {
                    loc: ["query", "min_price"],
                    msg: "Input should be greater than or equal to 0",
                  },
                ],
              },
              422,
            ),
          );
        }
        return Promise.resolve(
          mockJsonResponse({ items: [], total: 0, limit: 100, offset: 0 }),
        );
      }),
    );

    render(
      <MemoryRouter initialEntries={["/?min_price=-5"]}>
        <Routes>
          <Route path="/" element={<CatalogPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(
      await screen.findByText(/min_price: Input should be greater than or equal to 0/i),
    ).toBeInTheDocument();
  });

  it("switches between grid and list views and persists the selection", async () => {
    window.localStorage.clear();
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/offers")) {
          return Promise.resolve(
            mockJsonResponse({
              items: [
                {
                  id: 10,
                  product_id: 101,
                  product_name: "Arroz Branco 5kg",
                  brand: "Camil",
                  unit: "5kg",
                  image_url: null,
                  category_name: "Mercearia",
                  category_slug: "mercearia",
                  supermarket_slug: "savegnago",
                  supermarket_name: "Savegnago",
                  store_id: 1,
                  current_price: "24.90",
                  previous_price: "29.90",
                  discount_pct: "16.7",
                  valid_from: null,
                  valid_until: null,
                  is_active: true,
                  source_url: "https://www.savegnago.com.br/arroz",
                  collected_at: "2026-12-10T15:00:00Z",
                },
              ],
              total: 1,
              limit: 20,
              offset: 0,
            }),
          );
        }
        return Promise.resolve(
          mockJsonResponse({ items: [], total: 0, limit: 100, offset: 0 }),
        );
      }),
    );

    render(
      <MemoryRouter initialEntries={["/"]}>
        <Routes>
          <Route path="/" element={<CatalogPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Arroz Branco 5kg")).toBeInTheDocument();

    const gridButton = screen.getByRole("button", { name: /Grade/i });
    const listButton = screen.getByRole("button", { name: /Lista/i });
    expect(listButton).toHaveAttribute("aria-pressed", "true");
    expect(gridButton).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByText("Mercearia")).toBeInTheDocument();

    fireEvent.click(gridButton);

    expect(gridButton).toHaveAttribute("aria-pressed", "true");
    expect(listButton).toHaveAttribute("aria-pressed", "false");
    expect(window.localStorage.getItem("ofertas:catalog_view_mode")).toBe("grid");
  });
});
