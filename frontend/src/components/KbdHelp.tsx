import { useEffect, useRef } from "react";

export type KbdGroup = { title: string; items: { keys: string; desc: string }[] };

/**
 * 快捷键帮助面板：分组键帽展示原有键位（替代常驻长提示串）。
 * 按需展开，Esc 关闭；关闭后焦点回到触发按钮。
 */
export default function KbdHelp({
  groups,
  onClose,
}: {
  groups: KbdGroup[];
  onClose: () => void;
}) {
  const ref = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        e.stopPropagation();
        onClose();
      }
    };
    // 捕获阶段拦截，避免地图的 Esc 处理先消费
    window.addEventListener("keydown", onKey, true);
    ref.current?.focus();
    return () => window.removeEventListener("keydown", onKey, true);
  }, [onClose]);

  return (
    <div
      className="kbd-help"
      role="dialog"
      aria-label="快捷键帮助"
      tabIndex={-1}
      ref={ref}
      onKeyDown={(e) => {
        if (e.key === "Escape") onClose();
      }}
    >
      {groups.map((g) => (
        <section key={g.title}>
          <h4>{g.title}</h4>
          <ul>
            {g.items.map((it) => (
              <li key={it.keys + it.desc}>
                <kbd>{it.keys}</kbd>
                <span>{it.desc}</span>
              </li>
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}
