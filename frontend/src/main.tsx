import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import EvalPage from "./EvalPage";
import "./index.css";

// ?page=eval → 정확도 평가 (정답 표시 · 평가 결과), 그 외 → 주행 분석
const page = new URLSearchParams(window.location.search).get("page");

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>{page === "eval" ? <EvalPage /> : <App />}</React.StrictMode>
);
