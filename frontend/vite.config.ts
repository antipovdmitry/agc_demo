import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  server: {
    host: true,
    port: 5173,
    watch: {
      // Исходники прокинуты в контейнер bind-mount'ом, а inotify-события с
      // хоста внутрь долетают не на всех системах (классика для Docker на
      // macOS/Windows). Поллинг медленнее, но работает везде — для учебного
      // стенда правильный размен.
      usePolling: true,
      interval: 300,
    },
    proxy: {
      // Прокидываем /api на backend-контейнер — так в браузере нет CORS,
      // а фронт ходит по относительному пути. Стриминг http-proxy держит.
      "/api": {
        target: "http://backend:8080",
        changeOrigin: true,
      },
    },
  },
});
