import { useEffect } from "react";
import { Link } from "react-router-dom";

/**
 * Fallback 404 page for unknown client-side routes.
 */
export function NotFoundPage() {
  useEffect(() => {
    document.title = "Página não encontrada | Se Ta Caro Não Compra";
  }, []);

  return (
    <div className="flex flex-col items-center justify-center gap-4 rounded-md border border-outline-variant bg-surface-container-low px-6 py-16 text-center">
      <span className="font-mono-tabular text-4xl font-bold text-primary">404</span>
      <h1 className="font-display text-2xl text-on-surface">Página não encontrada</h1>
      <p className="max-w-md text-sm text-on-surface-variant">
        O endereço acessado não existe neste catálogo. Volte para a página inicial para conferir as
        ofertas ativas.
      </p>
      <Link
        to="/"
        className="inline-flex min-h-10 items-center gap-2 rounded-md border border-primary bg-primary px-4 py-2 text-sm font-bold text-on-primary"
      >
        Ir para ofertas
      </Link>
    </div>
  );
}
