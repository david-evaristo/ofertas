import { NavLink } from "react-router-dom";

const NAV_ITEMS = [
  { to: "/", label: "Ofertas", end: true },
  { to: "/comparar", label: "Comparar", end: false },
  { to: "/categorias", label: "Categorias", end: false },
  { to: "/supermercados", label: "Supermercados", end: false },
];

/**
 * Primary navigation links highlighting the active route with the Editorial Sharp primary token.
 */
export function NavLinks() {
  return (
    <nav
      aria-label="Navegação principal"
      className="flex min-w-0 items-center gap-1 overflow-x-auto sm:gap-2"
    >
      {NAV_ITEMS.map((item) => (
        <NavLink
          key={item.to}
          to={item.to}
          end={item.end}
          className={({ isActive }) =>
            `rounded-md px-3 py-1.5 text-sm font-bold whitespace-nowrap transition-colors duration-100 ease-out ${
              isActive
                ? "bg-primary text-on-primary"
                : "text-on-surface-variant hover:bg-surface-container-high hover:text-on-surface"
            }`
          }
        >
          {item.label}
        </NavLink>
      ))}
    </nav>
  );
}
