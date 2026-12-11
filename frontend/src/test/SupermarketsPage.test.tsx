import { fireEvent, render, screen } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { describe, expect, it, vi } from "vitest";

import { SupermarketsPage } from "../pages/SupermarketsPage";

function mockJsonResponse(body: unknown) {
  return new Response(JSON.stringify(body), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

describe("SupermarketsPage", () => {
  it("loads supermarkets and switches monitored stores when another chain is selected", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn((input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/supermarkets/jauserve/stores")) {
          return Promise.resolve(
            mockJsonResponse({
              items: [
                {
                  id: 2,
                  supermarket_id: 2,
                  name: "Jaú Serve Centro",
                  city: "São Carlos",
                  region_key: "13560-190",
                },
              ],
              total: 1,
              limit: 100,
              offset: 0,
            }),
          );
        }
        if (url.includes("/supermarkets/savegnago/stores")) {
          return Promise.resolve(
            mockJsonResponse({
              items: [
                {
                  id: 1,
                  supermarket_id: 1,
                  name: "Savegnago Passeio",
                  city: "São Carlos",
                  region_key: "13563-150",
                },
              ],
              total: 1,
              limit: 100,
              offset: 0,
            }),
          );
        }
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
                slug: "jauserve",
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
      }),
    );

    render(
      <MemoryRouter initialEntries={["/supermercados"]}>
        <Routes>
          <Route path="/supermercados" element={<SupermarketsPage />} />
        </Routes>
      </MemoryRouter>,
    );

    expect(await screen.findByText("Savegnago Passeio")).toBeInTheDocument();
    expect(screen.getByText(/CEP\/Região: 13563-150/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Ver lojas" }));

    expect(await screen.findByText("Jaú Serve Centro")).toBeInTheDocument();
    expect(screen.getByText(/CEP\/Região: 13560-190/)).toBeInTheDocument();
  });
});
