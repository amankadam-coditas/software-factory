import { useCallback, useState } from "react";

export function useTheme() {
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  const toggle = useCallback(() => {
    const next = document.documentElement.classList.toggle("dark");
    setDark(next);
    try { localStorage.setItem("fl-theme", next ? "dark" : "light"); } catch { /* storage blocked */ }
  }, []);
  return { dark, toggle };
}
