import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import type { ProductComparisonOut } from "../api/types";
import { ComparisonPage } from "../pages/ComparisonPage";

function mockJsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function buildComparison(
  name: string,
  bestProductId: number,
): ProductComparisonOut {
  return {
    ean: "7891000100103",
    match_type: "ean",
    name,
    brand: "Pilão",
    unit: "500g",
    image_url: null,
    category: { id: 1, name: "Mercearia", slug: "mercearia" },
    supermarket_count: 2,
    min_price: "8.00",
    max_price: "10.00",
    savings_amount: "2.00",
    savings_pct: "20.00",
    best_supermarket_slug: "savegnago",
    offers: [
      {
        supermarket_id: 1,
        supermarket_slug: "savegnago",
        supermarket_name: "Savegnago",
        product_id: bestProductId,
        product_name: name,
        store_id: 1,
        current_price: "8.00",
        previous_price: null,
        discount_pct: null,
        valid_from: null,
        valid_until: null,
        source_url: "https://www.savegnago.com.br/produto",
        collected_at: "2026-12-10T15:00:00Z",
      },
      {
        supermarket_id: 2,
        supermarket_slug: "jau-serve",
        supermarket_name: "Jaú Serve",
        product_id: bestProductId + 1000,
        product_name: name,
        store_id: 2,
        current_price: "10.00",
        previous_price: null,
        discount_pct: null,
        valid_from: null,
        valid_until: null,
        source_url: "https://www.jauserve.com.br/produto",
        collected_at: "2026-12-10T14:00:00Z",
      },
    ],
  };
}

function buildFetchMock() {
  return vi.fn((input: RequestInfo | URL) => {
    const url = String(input);

    if (url.includes("/categories")) {
      return Promise.resolve(
        mockJsonResponse({
          items: [{ id: 1, name: "Mercearia", slug: "mercearia", offer_count: 3 }],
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
            {
              id: 2,
              slug: "jau-serve",
              name: "Jaú Serve",
              website: "https://www.jauserve.com.br",
              city: "São Carlos",
            },
          ],
          total: 2,
          limit: 100,
          offset: 0,
        }),
      );
    }

    if (url.includes("/products/compare")) {
      if (url.includes("q=inexistente")) {
        return Promise.resolve(
          mockJsonResponse({ items: [], total: 0, limit: 20, offset: 0 }),
        );
      }
      if (url.includes("offset=20")) {
        return Promise.resolve(
          mockJsonResponse({
            items: [buildComparison("Segundo produto", 202)],
            total: 21,
            limit: 20,
            offset: 20,
          }),
        );
      }
      return Promise.resolve(
        mockJsonResponse({
          items: [buildComparison("Café Pilão 500g", 101)],
          total: 21,
          limit: 20,
          offset: 0,
        }),
      );
    }

    return Promise.resolve(
      mockJsonResponse({ items: [], total: 0, limit: 20, offset: 0 }),
    );
  });
}

function renderPage(initialEntry = "/comparar") {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <Routes>
        <Route path="/comparar" element={<ComparisonPage />} />
      </Routes>
    </MemoryRouter>,
  );
}

describe("ComparisonPage", () => {
  it("renders comparison cards and paginates results", async () => {
    const fetchMock = buildFetchMock();
    vi.stubGlobal("fetch", fetchMock);

    renderPage();

    expect(await screen.findByText("Café Pilão 500g")).toBeInTheDocument();
    expect(screen.getByText("21 produtos com correspondência")).toBeInTheDocument();

    const categoryUrl = fetchMock.mock.calls
      .map(([input]) => String(input))
      .find((url) => url.includes("/categories"));
    expect(categoryUrl).toContain("only_comparable=true");
    expect(categoryUrl).toContain("min_supermarkets=2");

    fireEvent.click(screen.getByRole("button", { name: /Próxima/i }));

    expect(await screen.findByText("Segundo produto")).toBeInTheDocument();

    const compareUrls = fetchMock.mock.calls
      .map(([input]) => String(input))
      .filter((url) => url.includes("/products/compare"));
    expect(compareUrls[compareUrls.length - 1]).toContain("offset=20");
  });

  it("serializes multiple selected supermarkets as repeated query params", async () => {
    const fetchMock = buildFetchMock();
    vi.stubGlobal("fetch", fetchMock);

    renderPage();
    await screen.findByText("Café Pilão 500g");

    fireEvent.click(screen.getAllByRole("checkbox")[0]);
    await waitFor(() => {
      const compareUrls = fetchMock.mock.calls
        .map(([input]) => String(input))
        .filter((url) => url.includes("/products/compare"));
      expect(compareUrls[compareUrls.length - 1]).toContain(
        "supermarket=savegnago",
      );
    });

    fireEvent.click(screen.getAllByRole("checkbox")[1]);
    await waitFor(() => {
      const compareUrls = fetchMock.mock.calls
        .map(([input]) => String(input))
        .filter((url) => url.includes("/products/compare"));
      const lastUrl = compareUrls[compareUrls.length - 1];
      expect(lastUrl).toContain("supermarket=savegnago");
      expect(lastUrl).toContain("supermarket=jau-serve");
    });

    const categoryUrls = fetchMock.mock.calls
      .map(([input]) => String(input))
      .filter((url) => url.includes("/categories"));
    const lastCategoryUrl = categoryUrls[categoryUrls.length - 1];
    expect(lastCategoryUrl).toContain("supermarket=savegnago");
    expect(lastCategoryUrl).toContain("supermarket=jau-serve");
  });

  it("debounces search, shows the empty state, and clears filters", async () => {
    const fetchMock = buildFetchMock();
    vi.stubGlobal("fetch", fetchMock);

    renderPage();
    await screen.findByText("Café Pilão 500g");

    vi.useFakeTimers();
    fireEvent.change(screen.getByLabelText(/Buscar produto/i), {
      target: { value: "inexistente" },
    });

    await act(async () => {
      vi.advanceTimersByTime(350);
    });
    vi.useRealTimers();

    expect(
      await screen.findByText("Nenhum produto com correspondência"),
    ).toBeInTheDocument();

    const clearButtons = screen.getAllByRole("button", {
      name: /Limpar filtros/i,
    });
    fireEvent.click(clearButtons[clearButtons.length - 1]);

    expect(await screen.findByText("Café Pilão 500g")).toBeInTheDocument();
  });

  it("displays the API validation error detail when the request fails", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/products/compare")) {
          return Promise.resolve(
            mockJsonResponse(
              {
                detail: [
                  {
                    loc: ["query", "min_supermarkets"],
                    msg: "Input should be greater than or equal to 1",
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

    renderPage("/comparar?min_supermarkets=3");

    expect(
      await screen.findByText(
        /min_supermarkets: Input should be greater than or equal to 1/i,
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Tentar novamente/i }),
    ).toBeInTheDocument();
  });

  it("switches between grid and list views and persists the selection", async () => {
    window.localStorage.clear();
    vi.stubGlobal("fetch", buildFetchMock());

    renderPage();
    expect(await screen.findByText("Café Pilão 500g")).toBeInTheDocument();

    const gridButton = screen.getByRole("button", { name: /Grade/i });
    const listButton = screen.getByRole("button", { name: /Lista/i });
    expect(listButton).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.getByRole("list", { name: "Preços por supermercado" }),
    ).toBeInTheDocument();

    fireEvent.click(gridButton);

    expect(gridButton).toHaveAttribute("aria-pressed", "true");
    expect(listButton).toHaveAttribute("aria-pressed", "false");
    expect(window.localStorage.getItem("ofertas:comparison_view_mode")).toBe("grid");
    expect(
      screen.getByRole("heading", { name: "Ofertas por supermercado" }),
    ).toBeInTheDocument();
  });
});
