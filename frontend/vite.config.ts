import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

const apiProxy = {
  "/api": {
    target: "http://127.0.0.1:8000",
    changeOrigin: true,
    rewrite: (path: string) => path.replace(/^\/api/, ""),
  },
};

export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    port: 5173,
    allowedHosts: ["ofertas.tailbde255.ts.net"],
    proxy: apiProxy,
  },
  preview: {
    allowedHosts: ["ofertas.tailbde255.ts.net"],
    proxy: apiProxy,
  },
});
