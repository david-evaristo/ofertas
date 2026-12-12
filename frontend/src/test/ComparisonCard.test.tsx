import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { ProductComparisonOut } from "../api/types";
import { ComparisonCard } from "../components/comparison/ComparisonCard";

const BASE_COMPARISON: ProductComparisonOut = {
  ean: "7891000100103",
  match_type: "ean",
  name: "Café Torrado e Moído Pilão 500g",
  brand: "Pilão",
  unit: "500g",
  image_url: "https://example.com/cafe.jpg",
  category: { id: 2, name: "Bebidas", slug: "bebidas" },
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
      product_id: 101,
      product_name: "Café Pilão 500g",
      store_id: 1,
      current_price: "8.00",
      previous_price: "11.00",
      discount_pct: "27.3",
      valid_from: null,
      valid_until: "2026-12-20T23:59:00Z",
      source_url: "https://www.savegnago.com.br/cafe",
      collected_at: "2026-12-10T15:00:00Z",
    },
    {
      supermarket_id: 2,
      supermarket_slug: "jau-serve",
      supermarket_name: "Jaú Serve",
      product_id: 202,
      product_name: "Café Pilão 500g",
      store_id: 2,
      current_price: "10.00",
      previous_price: null,
      discount_pct: null,
      valid_from: null,
      valid_until: null,
      source_url: "https://www.jauserve.com.br/cafe",
      collected_at: "2026-12-10T14:00:00Z",
    },
  ],
};

describe("ComparisonCard", () => {
  it("highlights the best offer and shows formatted savings", () => {
    render(
      <MemoryRouter>
        <ComparisonCard comparison={BASE_COMPARISON} />
      </MemoryRouter>,
    );

    expect(
      screen.getByRole("heading", {
        name: "Café Torrado e Moído Pilão 500g",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("2 supermercados")).toBeInTheDocument();
    expect(screen.getByText("Menor preço")).toBeInTheDocument();
    expect(screen.getByText("R$ 2,00")).toBeInTheDocument();
    expect(screen.getByText("(20%)")).toBeInTheDocument();

    const bestRow = screen.getByText("Savegnago").closest("li");
    expect(bestRow).toHaveClass("bg-success-container");
  });

  it("explains when the product has no counterpart in another supermarket", () => {
    render(
      <MemoryRouter>
        <ComparisonCard
          comparison={{
            ...BASE_COMPARISON,
            supermarket_count: 1,
            min_price: "8.00",
            max_price: "8.00",
            savings_amount: "0.00",
            savings_pct: "0.00",
            offers: [BASE_COMPARISON.offers[0]],
          }}
        />
      </MemoryRouter>,
    );

    expect(
      screen.getByText(/não possui correspondência pelo EAN em outro supermercado/i),
    ).toBeInTheDocument();
    expect(screen.queryByText("Menor preço")).not.toBeInTheDocument();
  });

  it("falls back to shopping_basket icon when the product image fails", () => {
    render(
      <MemoryRouter>
        <ComparisonCard comparison={BASE_COMPARISON} />
      </MemoryRouter>,
    );

    const image = screen.getByRole("img", {
      name: "Café Torrado e Moído Pilão 500g",
    });
    fireEvent.error(image);

    expect(
      screen.queryByRole("img", {
        name: "Café Torrado e Moído Pilão 500g",
      }),
    ).not.toBeInTheDocument();
    expect(screen.getByText("shopping_basket")).toBeInTheDocument();
  });
});
