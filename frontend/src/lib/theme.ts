/**
 * 全局主题（S2-08 L01）：白天 / 深色。
 *
 * - 根节点 `data-theme` 驱动 styles.css 中的 token 集合；
 * - 首次访问跟随系统偏好（prefers-color-scheme），用户显式选择后写入 localStorage；
 * - 工作台与无障碍用户端共用同一份状态，跨模块、刷新后保持一致；
 * - 三维场景 / Canvas 2D 注记不是 DOM，需要读取计算后的 CSS 变量取色（readThemeColors）。
 *
 * 注意：P04 无障碍表达的「标准/高对比/大字号/简化/触觉」是**表达预设**，不是界面主题，
 * 不随本模块反转（视觉基线与交接文档明确禁止）。
 */

import { useEffect, useState } from "react";

export type Theme = "light" | "dark";

const STORAGE_KEY = "mapsense.theme";
const listeners = new Set<(t: Theme) => void>();
let current: Theme = "dark";

function systemTheme(): Theme {
  try {
    return window.matchMedia?.("(prefers-color-scheme: light)").matches ? "light" : "dark";
  } catch {
    return "dark";
  }
}

function stored(): Theme | null {
  try {
    const v = window.localStorage.getItem(STORAGE_KEY);
    return v === "light" || v === "dark" ? v : null;
  } catch {
    return null;
  }
}

/** 把主题写到根节点（在 React 渲染前调用可避免闪白/闪黑）。 */
export function applyTheme(t: Theme) {
  current = t;
  try {
    document.documentElement.dataset.theme = t;
    document.documentElement.style.colorScheme = t;
  } catch {
    /* 非浏览器环境忽略 */
  }
}

/** 初始化：显式选择优先，其次系统偏好。返回生效主题。 */
export function initTheme(): Theme {
  const t = stored() ?? systemTheme();
  applyTheme(t);
  return t;
}

export function getTheme(): Theme {
  return current;
}

/** 用户显式选择：持久化，之后不再跟随系统。 */
export function setTheme(t: Theme) {
  try {
    window.localStorage.setItem(STORAGE_KEY, t);
  } catch {
    /* 隐私模式忽略 */
  }
  applyTheme(t);
  listeners.forEach((fn) => fn(t));
}

export function toggleTheme(): Theme {
  setTheme(current === "light" ? "dark" : "light");
  return current;
}

/** 订阅主题变化（供 Canvas / 三维场景重建）。 */
export function subscribeTheme(fn: (t: Theme) => void): () => void {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

/** React 订阅：返回当前主题与切换函数。 */
export function useTheme(): [Theme, (t?: Theme) => void] {
  const [t, setT] = useState<Theme>(() => current);
  useEffect(() => subscribeTheme(setT), []);
  return [t, (next?: Theme) => setTheme(next ?? (current === "light" ? "dark" : "light"))];
}

/* ==================== Canvas / 三维取色 ==================== */

/**
 * 从根节点读取主题化颜色，供 SVG 之外的 Canvas 2D 与 three.js 使用。
 * token 缺失时回退到深色值，保证旧样式下仍可渲染。
 */
export interface ThemeColors {
  sceneBg: string;
  labelBg: string;
  labelBorder: string;
  labelText: string;
  labelSub: string;
  mapCanvas: string;
  floor: string;
  floorPolished: string;
  ground: string;
  gridA: string;
  gridB: string;
  wall: string;
  outline: string;
  glass: string;
  accent: string;
  err: string;
  ok: string;
  warn: string;
  onpath: string;
  impassable: string;
  unknown: string;
}

const FALLBACK: ThemeColors = {
  sceneBg: "#0a0e16",
  labelBg: "rgba(8,14,24,0.86)",
  labelBorder: "#3f5978",
  labelText: "#eef4fb",
  labelSub: "#93a8c4",
  mapCanvas: "#0b0f17",
  floor: "#1b2a3d",
  floorPolished: "#24405c",
  ground: "#0b1220",
  gridA: "#1c3448",
  gridB: "#131f2c",
  wall: "#9fb3cf",
  outline: "#a9c0dd",
  glass: "#38bdf8",
  accent: "#38bdf8",
  err: "#ef4444",
  ok: "#22c55e",
  warn: "#fbbf24",
  onpath: "#22d3ee",
  impassable: "#64748b",
  unknown: "#94a3b8",
};

function cssVar(name: string, fallback: string): string {
  try {
    const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return v || fallback;
  } catch {
    return fallback;
  }
}

export function readThemeColors(): ThemeColors {
  return {
    sceneBg: cssVar("--scene-bg", FALLBACK.sceneBg),
    labelBg: cssVar("--scene-label-bg", FALLBACK.labelBg),
    labelBorder: cssVar("--scene-label-border", FALLBACK.labelBorder),
    labelText: cssVar("--scene-label-text", FALLBACK.labelText),
    labelSub: cssVar("--scene-label-sub", FALLBACK.labelSub),
    mapCanvas: cssVar("--map-canvas", FALLBACK.mapCanvas),
    floor: cssVar("--scene-floor", FALLBACK.floor),
    floorPolished: cssVar("--scene-floor-polished", FALLBACK.floorPolished),
    ground: cssVar("--scene-ground", FALLBACK.ground),
    gridA: cssVar("--scene-grid-a", FALLBACK.gridA),
    gridB: cssVar("--scene-grid-b", FALLBACK.gridB),
    wall: cssVar("--scene-wall", FALLBACK.wall),
    outline: cssVar("--scene-outline", FALLBACK.outline),
    glass: cssVar("--map-glass", FALLBACK.glass),
    accent: cssVar("--accent", FALLBACK.accent),
    err: cssVar("--err", FALLBACK.err),
    ok: cssVar("--map-connectors", FALLBACK.ok),
    warn: cssVar("--map-openings", FALLBACK.warn),
    onpath: cssVar("--map-onpath", FALLBACK.onpath),
    impassable: cssVar("--map-impassable", FALLBACK.impassable),
    unknown: cssVar("--map-unknown", FALLBACK.unknown),
  };
}
