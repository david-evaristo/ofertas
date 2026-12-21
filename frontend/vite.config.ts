import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

const DEFAULT_ALLOWED_HOSTS = ["ofertas.tailbde255.ts.net"];

const apiProxy = {
  "/api": {
    target: "http://127.0.0.1:8000",
    changeOrigin: true,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
  },
};

/**
 * Build the allowed host list from the built-in defaults and `VITE_ALLOWED_HOSTS`.
 */
function resolveAllowedHosts(env: Record<string, string>): string[] {
  const extraHosts = (env.VITE_ALLOWED_HOSTS ?? "")
    .split(",")
    .map((host) => host.trim())
    .filter((host) => host.length > 0);
  return [...new Set([...DEFAULT_ALLOWED_HOSTS, ...extraHosts])];
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  const allowedHosts = resolveAllowedHosts(env);

  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
      allowedHosts,
      proxy: apiProxy,
    },
    preview: {
      allowedHosts,
      proxy: apiProxy,
    },
  };
});
