import "@fontsource/bai-jamjuree/500.css";
import "@fontsource/bai-jamjuree/600.css";
import "@fontsource/sarabun/400.css";
import "@fontsource/sarabun/400-italic.css";
import "@fontsource/sarabun/600.css";
import { createRoot } from "react-dom/client";
import { App } from "./App";
import "./styles.css";
import { applyTheme } from "./ui";

applyTheme();
createRoot(document.getElementById("root")!).render(<App />);
