import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { ProductComparisonOut } from "../api/types";
import { ComparisonListItem } from "../components/comparison/ComparisonListItem";

const BASE_COMPARISON: ProductComparisonOut = {
  ean: "7891000100103",
  match_type: "ean",
  name: "White Rice 5kg",
  brand: "Brand B",
  unit: "5kg",
  image_url: null,
  category: { id: 1, name: "Grocery", slug: "grocery" },
  supermarket_count: 2,
  min_price: "24.90",
  max_price: "31.90",
  savings_amount: "7.00",
  savings_pct: "21.94",
  best_supermarket_slug: "savegnago",
  offers: [
    {
      supermarket_id: 1,
      supermarket_slug: "savegnago",
      supermarket_name: "Savegnago",
      product_id: 101,
      product_name: "White Rice 5kg",
      store_id: 1,
      current_price: "24.90",
      previous_price: "31.90",
      discount_pct: "22.0",
      valid_from: null,
      valid_until: null,
      source_url: "https://www.savegnago.com.br/rice",
      collected_at: "2026-12-10T15:00:00Z",
    },
    {
      supermarket_id: 2,
      supermarket_slug: "jau-serve",
      supermarket_name: "Jau Serve",
      product_id: 202,
      product_name: "White Rice 5kg",
      store_id: 2,
      current_price: "31.90",
      previous_price: null,
      discount_pct: null,
      valid_from: null,
      valid_until: null,
      source_url: "https://www.jauserve.com.br/rice",
      collected_at: "2026-12-10T14:00:00Z",
    },
  ],
};

describe("ComparisonListItem", () => {
  it("renders product identity, store price matrix, and savings summary", () => {
    render(
      <MemoryRouter>
        <ComparisonListItem comparison={BASE_COMPARISON} />
      </MemoryRouter>,
    );

    expect(screen.getByText("White Rice 5kg")).toBeInTheDocument();
    expect(screen.getByText("Savegnago")).toBeInTheDocument();
    expect(screen.getByText("Jau Serve")).toBeInTheDocument();
    expect(screen.getByText("Menor")).toBeInTheDocument();
    expect(screen.getAllByText("R$ 7,00").length).toBeGreaterThan(0);
    expect(screen.getByRole("link", { name: /Ver ofertas/i })).toHaveAttribute(
      "href",
      "/produtos/101",
    );
  });

  it("renders single-offer fallback when supermarket_count is 1 and ean is null", () => {
    render(
      <MemoryRouter>
        <ComparisonListItem
          comparison={{
            ...BASE_COMPARISON,
            ean: null,
            supermarket_count: 1,
            offers: [BASE_COMPARISON.offers[0]],
          }}
        />
      </MemoryRouter>,
    );

    expect(screen.getAllByText("Sem EAN").length).toBeGreaterThan(0);
    expect(screen.getByText("Oferta única")).toBeInTheDocument();
    expect(screen.queryByText("Menor")).not.toBeInTheDocument();
  });
});
