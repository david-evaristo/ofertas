import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { OfferOut } from "../api/types";
import { OfferCard } from "../components/catalog/OfferCard";

const BASE_OFFER: OfferOut = {
  id: 1,
  product_id: 42,
  product_name: "Café Torrado e Moído Pilão 500g",
  brand: "Pilão",
  unit: "500g",
  image_url: "https://example.com/cafe.jpg",
  category_name: "Bebidas",
  category_slug: "bebidas",
  supermarket_slug: "savegnago",
  supermarket_name: "Savegnago",
  store_id: 1,
  current_price: "14.90",
  previous_price: "20.90",
  discount_pct: "28.7",
  valid_from: null,
  valid_until: "2026-12-20T23:59:00Z",
  is_active: true,
  source_url: "https://www.savegnago.com.br/cafe-pilao",
  collected_at: "2026-12-10T15:00:00Z",
};

describe("OfferCard", () => {
  it("renders supermarket, discount badge, current price, and strikethrough previous price", () => {
    render(
      <MemoryRouter>
        <OfferCard offer={BASE_OFFER} />
      </MemoryRouter>,
    );

    expect(screen.getByText("Savegnago")).toBeInTheDocument();
    expect(screen.getByText("-29%")).toBeInTheDocument();
    expect(screen.getByText("R$ 14,90")).toBeInTheDocument();
    expect(screen.getByText("R$ 20,90")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Ver detalhes/i })).toHaveAttribute(
      "href",
      "/produtos/42",
    );
  });

  it("hides discount and previous price when absent", () => {
    render(
      <MemoryRouter>
        <OfferCard
          offer={{
            ...BASE_OFFER,
            previous_price: null,
            discount_pct: null,
          }}
        />
      </MemoryRouter>,
    );

    expect(screen.queryByText(/-\d+%/)).not.toBeInTheDocument();
    expect(screen.queryByText("R$ 20,90")).not.toBeInTheDocument();
  });

  it("falls back to shopping_basket icon when image fails to load", () => {
    render(
      <MemoryRouter>
        <OfferCard offer={BASE_OFFER} />
      </MemoryRouter>,
    );

    const img = screen.getByRole("img", { name: BASE_OFFER.product_name });
    fireEvent.error(img);

    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText("shopping_basket")).toBeInTheDocument();
  });
});
