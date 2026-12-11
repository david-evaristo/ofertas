import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { FilterBar } from "../components/catalog/FilterBar";
import { getDefaultCatalogFilters } from "../utils/queryParams";

describe("FilterBar", () => {
  it("renders search, selects, and triggers filter callbacks", () => {
    const onSearchInputChange = vi.fn();
    const onFilterChange = vi.fn();
    const onClearFilters = vi.fn();

    render(
      <FilterBar
        searchInput=""
        onSearchInputChange={onSearchInputChange}
        filters={getDefaultCatalogFilters()}
        categories={[{ id: 1, name: "Mercearia", slug: "mercearia", offer_count: 12 }]}
        supermarkets={[
          {
            id: 1,
            slug: "savegnago",
            name: "Savegnago",
            website: "https://www.savegnago.com.br",
            city: "São Carlos",
          },
        ]}
        onFilterChange={onFilterChange}
        onClearFilters={onClearFilters}
      />,
    );

    const search = screen.getByLabelText(/Buscar produto/i);
    fireEvent.change(search, { target: { value: "arroz" } });
    expect(onSearchInputChange).toHaveBeenCalledWith("arroz");

    const category = screen.getByLabelText(/Categoria/i);
    fireEvent.change(category, { target: { value: "mercearia" } });
    expect(onFilterChange).toHaveBeenCalledWith({ category: "mercearia", offset: 0 });
  });

  it("toggles mobile filter drawer aria-expanded state", () => {
    render(
      <FilterBar
        searchInput="cafe"
        onSearchInputChange={vi.fn()}
        filters={getDefaultCatalogFilters()}
        categories={[]}
        supermarkets={[]}
        onFilterChange={vi.fn()}
        onClearFilters={vi.fn()}
      />,
    );

    const toggle = screen.getByRole("button", { name: /Mais filtros/i });
    expect(toggle).toHaveAttribute("aria-expanded", "false");
    fireEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-expanded", "true");
  });
});
