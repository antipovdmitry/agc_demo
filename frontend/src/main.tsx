import React from "react";
import ReactDOM from "react-dom/client";
import App from "./App";
import DbViewer from "./DbViewer";
import VectorLab from "./VectorLab";
import MemoryLab from "./MemoryLab";
import ToolsLab from "./ToolsLab";
import "./styles.css";

// Минимальный роутинг по pathname без зависимости от react-router:
// /db — просмотр БД, /vector — векторизация Postgres → Chroma,
// /memory — retrieve из Chroma, /tools — полигон инструментов, всё остальное — чат.
const path = window.location.pathname;
const Page = path.startsWith("/db")
  ? DbViewer
  : path.startsWith("/vector")
    ? VectorLab
    : path.startsWith("/memory")
      ? MemoryLab
      : path.startsWith("/tools")
        ? ToolsLab
        : App;

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <Page />
  </React.StrictMode>,
);
