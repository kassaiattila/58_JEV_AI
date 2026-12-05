// 155: IBM Plex Sans for text (clear, tabular figures for amounts and dates), IBM Plex Mono for codes; self-hosted
import "@fontsource/ibm-plex-sans/400.css";
import "@fontsource/ibm-plex-sans/500.css";
import "@fontsource/ibm-plex-sans/600.css";
import "@fontsource/ibm-plex-mono/400.css";
import "./styles.css";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./domains"; // 231 (C3e): the domains register their screens before the first render
import { App } from "./App";
import { ErrorBoundary } from "./components/ErrorBoundary";
import { initAppearance } from "./appearance";
import { initLanguage } from "./i18n";
import { installStaleBuildReload } from "./staleBuild";

installStaleBuildReload(); // 318: a tab left open across a new build reloads once instead of showing an error
initAppearance(); // 057: the saved theme, already before rendering
void initLanguage(); // 057: the saved language (default: Hungarian); for English it updates after the dictionary loads

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ErrorBoundary>
      <App />
    </ErrorBoundary>
  </StrictMode>,
);
