import { createRoot } from "react-dom/client";
import App from "./App";
import "./style.css";
import "./glass.css";
// 嵌在监看中心里时：隐藏重复的品牌栏，并通过 URL 参数与 postMessage 同步 Studio Pearl / Obsidian Aurora 主题（Safari 安全兼容）
const applyTheme = (mode: string | null) => {
  const root = document.documentElement;
  if (mode === "light" || mode === "dark") {
    root.dataset.theme = mode;
    root.style.colorScheme = mode;
  } else {
    const dark = matchMedia("(prefers-color-scheme: dark)").matches;
    root.dataset.theme = dark ? "dark" : "light";
    root.style.colorScheme = dark ? "dark" : "light";
  }
};
const initialTheme = new URLSearchParams(location.search).get("theme");
applyTheme(initialTheme);
window.addEventListener("message", (event) => {
  if (event.origin !== location.origin || !event.data || typeof event.data !== "object") return;
  const data = event.data as { type?: string; theme?: string };
  if (data.type === "xiaoba-theme" || "theme" in data) applyTheme(data.theme ?? null);
});
if (window.self !== window.top) {
  const root = document.documentElement;
  root.classList.add("embedded");
  const sync = () => {
    try {
      const parentTheme = window.parent.document.documentElement.dataset.theme;
      if (parentTheme === "light" || parentTheme === "dark") applyTheme(parentTheme);
    } catch {
      /* rely on ?theme= and postMessage */
    }
    root.classList.add("see-through");
  };
  sync();
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", () => {
    if (!new URLSearchParams(location.search).get("theme")) applyTheme(null);
  });
}
createRoot(document.getElementById("root")!).render(<App />);
