import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";

import type { OfferOut } from "../api/types";
import { OfferListItem } from "../components/catalog/OfferListItem";

const BASE_OFFER: OfferOut = {
  id: 1,
  product_id: 42,
  product_name: "Roasted Coffee 500g",
  brand: "Brand A",
  unit: "500g",
  image_url: "https://example.com/coffee.jpg",
  category_name: "Beverages",
  category_slug: "beverages",
  supermarket_slug: "savegnago",
  supermarket_name: "Savegnago",
  store_id: 1,
  current_price: "14.90",
  previous_price: "20.90",
  discount_pct: "28.7",
  valid_from: null,
  valid_until: "2026-12-20T23:59:00Z",
  is_active: true,
  source_url: "https://www.savegnago.com.br/coffee",
  collected_at: "2026-12-10T15:00:00Z",
};

describe("OfferListItem", () => {
  it("renders supermarket, category, discount badge, prices, and links", () => {
    render(
      <MemoryRouter>
        <OfferListItem offer={BASE_OFFER} />
      </MemoryRouter>,
    );

    expect(screen.getByText("Savegnago")).toBeInTheDocument();
    expect(screen.getByText("Beverages")).toBeInTheDocument();
    expect(screen.getByText("-29%")).toBeInTheDocument();
    expect(screen.getByText("R$ 14,90")).toBeInTheDocument();
    expect(screen.getByText("R$ 20,90")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Ver detalhes/i })).toHaveAttribute(
      "href",
      "/produtos/42",
    );
    expect(screen.getByRole("link", { name: /Site original/i })).toHaveAttribute(
      "href",
      "https://www.savegnago.com.br/coffee",
    );
  });

  it("hides discount and previous price when absent", () => {
    render(
      <MemoryRouter>
        <OfferListItem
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
        <OfferListItem offer={BASE_OFFER} />
      </MemoryRouter>,
    );

    const img = screen.getByRole("img", { name: BASE_OFFER.product_name });
    fireEvent.error(img);

    expect(screen.queryByRole("img")).not.toBeInTheDocument();
    expect(screen.getByText("shopping_basket")).toBeInTheDocument();
  });
});
