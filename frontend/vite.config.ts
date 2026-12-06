import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// /api 로 시작하는 요청은 FastAPI 서버(기본 8000)로 넘긴다.
// 같은 주소로 보이므로 FastAPI에 CORS 설정이 따로 필요 없다.
// 서버 주소를 바꾸려면 환경변수 RISKZERO_API_URL (예: http://127.0.0.1:8010)
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, ".", "");
  return {
    plugins: [react(), tailwindcss()],
    server: {
      port: 5173,
      proxy: {
        "/api": {
          target: env.RISKZERO_API_URL || "http://127.0.0.1:8000",
          changeOrigin: true,
          rewrite: (path) => path.replace(/^\/api/, ""),
        },
      },
    },
  };
});
