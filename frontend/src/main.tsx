import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "@fontsource-variable/inter";
import "@fontsource-variable/source-serif-4";
import "@fontsource-variable/source-serif-4/wght-italic.css";
import "@fontsource-variable/jetbrains-mono";
import "./app/appearance";
import { App } from "./app/App";
import { watchOpenChat } from "./features/chat/notify";
import { keepExternalLinksOut } from "./lib/desktop";
import "./styles/index.css";

keepExternalLinksOut();
watchOpenChat();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
