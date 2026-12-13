import React from "react";
import ReactDOM from "react-dom/client";
import VoiceGuide from "./components/VoiceGuide";
import App from "./App";
import { initTheme } from "./lib/theme";
import "./styles.css";
import "./styles-s209.css";

initTheme();

ReactDOM.createRoot(document.getElementById("root")!).render(
  <React.StrictMode>
    <VoiceGuide />
    <App />
  </React.StrictMode>,
);
