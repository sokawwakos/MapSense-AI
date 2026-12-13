import { useTheme } from "../lib/theme";

/** 白天 / 深色主题切换（工作台与无障碍用户端共用同一状态）。 */
export default function ThemeToggle() {
  const [theme, setTheme] = useTheme();
  return (
    <div className="seg" role="group" aria-label="界面主题">
      <button
        className={theme === "light" ? "on" : ""}
        aria-pressed={theme === "light"}
        onClick={() => setTheme("light")}
      >
        白天
      </button>
      <button
        className={theme === "dark" ? "on" : ""}
        aria-pressed={theme === "dark"}
        onClick={() => setTheme("dark")}
      >
        深色
      </button>
    </div>
  );
}
