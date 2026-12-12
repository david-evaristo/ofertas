import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import { useApiHealth } from "../../hooks/useApiHealth";
import { Badge } from "../ui/Badge";
import { NavLinks } from "./NavLinks";

export interface AppShellProps {
  children: ReactNode;
}

/**
 * Shared page shell with sticky header, navigation, live API health badge, and 1280px container.
 */
export function AppShell({ children }: AppShellProps) {
  const { status } = useApiHealth();

  const healthLabel =
    status === "online"
      ? "API Online"
      : status === "offline"
        ? "API Offline"
        : "Verificando API";

  const healthVariant = status === "offline" ? "error" : status === "online" ? "success" : "dot";

  return (
    <div className="flex min-h-screen flex-col bg-surface text-on-surface">
      <a
        href="#main-content"
        className="visually-hidden fixed top-3 left-3 z-50 rounded-md border border-primary bg-primary px-3 py-2 text-sm font-bold text-on-primary"
      >
        Pular para o conteúdo principal
      </a>

      <header className="sticky top-0 z-30 border-b border-outline-variant bg-surface/95 backdrop-blur-xs">
        <div className="mx-auto flex max-w-[1280px] flex-wrap items-center justify-between gap-3 px-4 py-3 sm:px-6">
          <div className="flex items-center gap-3">
            <Link
              to="/"
              className="flex items-center gap-2 rounded-md text-on-surface no-underline"
            >
              <span
                className="flex h-9 w-9 items-center justify-center rounded-md border border-primary/30 bg-primary-container text-on-primary-container"
                aria-hidden="true"
              >
                <span className="material-symbols-outlined text-[20px]">shopping_basket</span>
              </span>
              <span className="font-display text-lg leading-none tracking-tight sm:text-xl">
                Se Ta Caro Não Compra
              </span>
            </Link>
          </div>

          <div className="flex w-full min-w-0 items-center justify-between gap-3 sm:w-auto sm:justify-end">
            <NavLinks />
            <Badge variant={healthVariant} className="shrink-0">
              <span
                className={`h-2 w-2 rounded-full ${
                  status === "online"
                    ? "bg-success"
                    : status === "offline"
                      ? "bg-error"
                      : "bg-outline"
                }`}
                aria-hidden="true"
              />
              <span>{healthLabel}</span>
            </Badge>
          </div>
        </div>
      </header>

      <main
        id="main-content"
        tabIndex={-1}
        className="mx-auto w-full max-w-[1280px] flex-1 px-4 py-6 outline-none sm:px-6 sm:py-8"
      >
        {children}
      </main>

      <footer className="border-t border-outline-variant bg-surface-container-low">
        <div className="mx-auto flex max-w-[1280px] flex-col gap-2 px-4 py-5 text-xs text-on-surface-variant sm:flex-row sm:items-center sm:justify-between sm:px-6">
          <p className="font-medium">
            Se Ta Caro Não Compra · Catálogo somente leitura de promoções locais
          </p>
          <p>Preços e validade sujeitos à confirmação no site original de cada rede.</p>
        </div>
      </footer>
    </div>
  );
}
