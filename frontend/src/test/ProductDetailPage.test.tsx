import { render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { ProductDetailPage } from "../pages/ProductDetailPage";

function mockJsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("ProductDetailPage", () => {
  it("renders product details, active offer, and price history chart", async () => {
    const fetchMock = vi.fn((input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/compare")) {
        return Promise.resolve(
          mockJsonResponse({
            ean: "7891000100103",
            match_type: "ean",
            name: "Feijão Carioca 1kg",
            brand: "Broto Legal",
            unit: "1kg",
            image_url: null,
            category: { id: 2, name: "Feijão", slug: "feijao" },
            supermarket_count: 2,
            min_price: "7.99",
            max_price: "9.49",
            savings_amount: "1.50",
            savings_pct: "15.81",
            best_supermarket_slug: "savegnago",
            offers: [
              {
                supermarket_id: 1,
                supermarket_slug: "savegnago",
                supermarket_name: "Savegnago",
                product_id: 42,
                product_name: "Feijão Carioca 1kg",
                store_id: 1,
                current_price: "7.99",
                previous_price: "9.49",
                discount_pct: "15.8",
                valid_from: null,
                valid_until: null,
                source_url: "https://www.savegnago.com.br/feijao",
                collected_at: "2026-12-10T15:00:00Z",
              },
              {
                supermarket_id: 2,
                supermarket_slug: "jau-serve",
                supermarket_name: "Jaú Serve",
                product_id: 142,
                product_name: "Feijão Carioca 1kg",
                store_id: 2,
                current_price: "9.49",
                previous_price: null,
                discount_pct: null,
                valid_from: null,
                valid_until: null,
                source_url: "https://www.jauserve.com.br/feijao",
                collected_at: "2026-12-10T14:00:00Z",
              },
            ],
          }),
        );
      }
      return Promise.resolve(
        mockJsonResponse({
          id: 42,
          supermarket_id: 1,
          supermarket_slug: "savegnago",
          supermarket_name: "Savegnago",
          external_id: "100",
          sku_id: "SKU-42",
          ean: "7891000100103",
          name: "Feijão Carioca 1kg",
          description: "Feijão selecionado tipo 1",
          brand: "Broto Legal",
          unit: "1kg",
          image_url: null,
          category: { id: 2, name: "Feijão", slug: "feijao" },
          active_offer: {
            id: 5,
            store_id: 1,
            current_price: "7.99",
            previous_price: "9.49",
            discount_pct: "15.8",
            valid_from: null,
            valid_until: null,
            is_active: true,
            source_url: "https://www.savegnago.com.br/feijao",
            collected_at: "2026-12-10T15:00:00Z",
          },
          updated_at: "2026-12-10T15:00:00Z",
          price_history: [
            {
              id: 1,
              product_id: 42,
              store_id: 1,
              current_price: "8.79",
              previous_price: "9.49",
              collected_at: "2026-12-08T15:00:00Z",
            },
            {
              id: 2,
              product_id: 42,
              store_id: 1,
              current_price: "7.99",
              previous_price: "9.49",
              collected_at: "2026-12-10T15:00:00Z",
            },
          ],
        }),
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter initialEntries={["/produtos/42"]}>
        <Routes>
          <Route path="/produtos/:id" element={<ProductDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(
      await screen.findByRole("heading", {
        name: "Feijão Carioca 1kg",
        level: 1,
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("7891000100103")).toBeInTheDocument();
    expect(
      screen.getByRole("img", { name: /Gráfico de histórico de preços de Feijão Carioca 1kg/i }),
    ).toBeInTheDocument();

    expect(
      await screen.findByRole("heading", { name: "Comparar preços" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Menor preço")).toBeInTheDocument();
    expect(screen.getByText("R$ 1,50")).toBeInTheDocument();
    expect(
      fetchMock.mock.calls.some(([input]) =>
        String(input).includes("/products/42/compare"),
      ),
    ).toBe(true);
  });

  it("shows an informational alert when no cross-supermarket match exists", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/compare")) {
          return Promise.resolve(
            mockJsonResponse({
              ean: "7891000100103",
              match_type: "ean",
              name: "Feijão Carioca 1kg",
              brand: "Broto Legal",
              unit: "1kg",
              image_url: null,
              category: null,
              supermarket_count: 1,
              min_price: "7.99",
              max_price: "7.99",
              savings_amount: "0.00",
              savings_pct: "0.00",
              best_supermarket_slug: "savegnago",
              offers: [
                {
                  supermarket_id: 1,
                  supermarket_slug: "savegnago",
                  supermarket_name: "Savegnago",
                  product_id: 42,
                  product_name: "Feijão Carioca 1kg",
                  store_id: 1,
                  current_price: "7.99",
                  previous_price: null,
                  discount_pct: null,
                  valid_from: null,
                  valid_until: null,
                  source_url: "https://www.savegnago.com.br/feijao",
                  collected_at: "2026-12-10T15:00:00Z",
                },
              ],
            }),
          );
        }
        return Promise.resolve(
          mockJsonResponse({
            id: 42,
            supermarket_id: 1,
            supermarket_slug: "savegnago",
            supermarket_name: "Savegnago",
            external_id: "100",
            sku_id: null,
            ean: "7891000100103",
            name: "Feijão Carioca 1kg",
            description: null,
            brand: "Broto Legal",
            unit: "1kg",
            image_url: null,
            category: null,
            active_offer: {
              id: 5,
              store_id: 1,
              current_price: "7.99",
              previous_price: null,
              discount_pct: null,
              valid_from: null,
              valid_until: null,
              is_active: true,
              source_url: "https://www.savegnago.com.br/feijao",
              collected_at: "2026-12-10T15:00:00Z",
            },
            updated_at: "2026-12-10T15:00:00Z",
            price_history: [],
          }),
        );
      }),
    );

    render(
      <MemoryRouter initialEntries={["/produtos/42"]}>
        <Routes>
          <Route path="/produtos/:id" element={<ProductDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Sem correspondência em outros supermercados/i)).toBeInTheDocument();
    expect(
      screen.getByText(/Não encontramos este produto pelo EAN em outra rede/i),
    ).toBeInTheDocument();
  });

  it("renders informational alert when active_offer is null", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(
        mockJsonResponse({
          id: 43,
          supermarket_id: 1,
          supermarket_slug: "savegnago",
          supermarket_name: "Savegnago",
          external_id: "101",
          sku_id: null,
          ean: null,
          name: "Azeite Extra Virgem 500ml",
          description: null,
          brand: "Andorinha",
          unit: "500ml",
          image_url: null,
          category: null,
          active_offer: null,
          updated_at: "2026-12-10T15:00:00Z",
          price_history: [],
        }),
      ),
    );

    render(
      <MemoryRouter initialEntries={["/produtos/43"]}>
        <Routes>
          <Route path="/produtos/:id" element={<ProductDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(
      await screen.findByText("Este produto não possui oferta ativa no momento."),
    ).toBeInTheDocument();
  });

  it("renders HTTP 404 screen when product does not exist", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn().mockResolvedValue(mockJsonResponse({ detail: "Product not found" }, 404)),
    );

    render(
      <MemoryRouter initialEntries={["/produtos/9999"]}>
        <Routes>
          <Route path="/produtos/:id" element={<ProductDetailPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText(/Produto não encontrado \(HTTP 404\)/i)).toBeInTheDocument();
  });
});
