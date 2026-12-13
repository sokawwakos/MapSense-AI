import type { Selection } from "./types";

/**
 * F10：地图/节点/边选择的键盘等价。
 *
 * 指针操作（点选、拖拽平移、滚轮缩放、拖顶点）全部提供等价的键盘入口，
 * 并把当前落点用文字播报出来，键盘与读屏用户不依赖视觉也能确认选中了什么。
 */

/** 键盘操作说明（同时用于 aria-describedby 与界面提示行）。 */
export const MAP_KBD_HINT =
  "键盘：方向键平移 · +/− 缩放 · N/P 下一个/上一个要素 · Home/End 首/末要素 · Esc 取消选择";

/** 顶点键盘编辑说明（仅当选中的要素有顶点几何）。 */
export const VERTEX_KBD_HINT =
  "顶点键盘编辑：V/Shift+V 切换当前顶点 · Shift+方向键移动当前顶点 · 再到右侧「属性/纠错」提交几何";

/** 快捷键帮助（08 规范：以分组键帽展示，替代常驻长提示串）。 */
export const MAP_KBD_GROUPS: { title: string; items: { keys: string; desc: string }[] }[] = [
  {
    title: "视图",
    items: [
      { keys: "方向键", desc: "平移画布" },
      { keys: "+ / −", desc: "放大 / 缩小" },
      { keys: "滚轮", desc: "以指针为中心缩放" },
      { keys: "拖拽", desc: "平移画布（触屏单指拖动）" },
      { keys: "双指", desc: "触屏捏合缩放" },
    ],
  },
  {
    title: "选择",
    items: [
      { keys: "N / P", desc: "下一个 / 上一个要素" },
      { keys: "Home / End", desc: "首个 / 末个要素" },
      { keys: "Esc", desc: "取消选择" },
      { keys: "单击", desc: "选中要素" },
    ],
  },
  {
    title: "几何纠错",
    items: [
      { keys: "V / Shift+V", desc: "切换当前顶点" },
      { keys: "Shift+方向键", desc: "移动当前顶点" },
      { keys: "拖方形手柄", desc: "直接改边界，再到「属性」提交" },
    ],
  },
];

/** 在有序要素列表中前进一步 / 后退一步（循环）。 */
export function stepIndex(len: number, cur: number, dir: 1 | -1): number {
  if (len <= 0) return -1;
  if (cur < 0) return dir > 0 ? 0 : len - 1;
  return (cur + dir + len) % len;
}

export interface KbdAction {
  /** 已处理（调用方应 preventDefault）。 */
  handled: boolean;
  pan?: { dx: number; dy: number };
  zoom?: number;
  /** 需要把选中项切到列表中的第几个；-1 表示清空选择。 */
  step?: number;
}

/**
 * 把一次 keydown 翻译成地图键盘动作。
 * 只处理本视图约定的按键，其余一律交回页面（Tab 等导航键不被吞掉）。
 */
export function mapKeyAction(
  e: { key: string; shiftKey: boolean; ctrlKey: boolean; metaKey: boolean; altKey: boolean },
  opts: { count: number; index: number },
): KbdAction {
  if (e.ctrlKey || e.metaKey || e.altKey) return { handled: false };
  const k = e.key;
  // Shift+方向键由调用方保留给「移动当前顶点」，这里不吞掉。
  if (e.shiftKey && k.startsWith("Arrow")) return { handled: false };
  if (k === "ArrowLeft" || k === "ArrowRight" || k === "ArrowUp" || k === "ArrowDown") {
    const step = 60;
    return {
      handled: true,
      pan: {
        dx: k === "ArrowLeft" ? step : k === "ArrowRight" ? -step : 0,
        dy: k === "ArrowUp" ? step : k === "ArrowDown" ? -step : 0,
      },
    };
  }
  if (k === "+" || k === "=") return { handled: true, zoom: 1.25 };
  if (k === "-" || k === "_") return { handled: true, zoom: 0.8 };
  if (k === "Escape") return { handled: true, step: -1 };
  if (k === "Home") return opts.count > 0 ? { handled: true, step: 0 } : { handled: false };
  if (k === "End") {
    return opts.count > 0 ? { handled: true, step: opts.count - 1 } : { handled: false };
  }
  if (k === "n" || k === "N" || k === "PageDown") {
    return opts.count > 0
      ? { handled: true, step: stepIndex(opts.count, opts.index, 1) }
      : { handled: false };
  }
  if (k === "p" || k === "P" || k === "PageUp") {
    return opts.count > 0
      ? { handled: true, step: stepIndex(opts.count, opts.index, -1) }
      : { handled: false };
  }
  return { handled: false };
}

/** 要素列表的稳定顺序：空间 → 墙体 → 门窗 → 连接体 → 设施（只含已开启图层）。 */
export function buildSelectableItems(
  doc: {
    spaces: { id: string }[];
    walls: { id: string }[];
    openings: { id: string }[];
    connectors: { id: string }[];
    facilities: { id: string }[];
  },
  layers: {
    spaces: boolean;
    walls: boolean;
    openings: boolean;
    connectors: boolean;
    facilities: boolean;
  },
): Selection[] {
  const out: Selection[] = [];
  if (layers.spaces) for (const s of doc.spaces) out.push({ type: "space", id: s.id });
  if (layers.walls) for (const w of doc.walls) out.push({ type: "wall", id: w.id });
  if (layers.openings) for (const o of doc.openings) out.push({ type: "opening", id: o.id });
  if (layers.connectors) for (const c of doc.connectors) out.push({ type: "connector", id: c.id });
  if (layers.facilities) for (const f of doc.facilities) out.push({ type: "facility", id: f.id });
  return out;
}

export function indexOfSelection(items: Selection[], sel: Selection | null): number {
  if (!sel) return -1;
  return items.findIndex((it) => it.type === sel.type && it.id === sel.id);
}

/** 顶点键盘编辑动作。 */
export type VertexKeyAction = "prev" | "next" | { dx: number; dy: number } | null;

/**
 * 顶点编辑的键盘等价（替代「鼠标拖方形手柄」）：
 * V / Shift+V 切换当前顶点，Shift+方向键按步长移动当前顶点。
 * 未选中可编辑要素时返回 null，按键交回页面。
 */
export function vertexKeyAction(
  e: { key: string; shiftKey: boolean },
  editable: boolean,
  step: number,
): VertexKeyAction {
  if (!editable) return null;
  if (e.key === "v" || e.key === "V") return e.shiftKey ? "prev" : "next";
  if (!e.shiftKey || !e.key.startsWith("Arrow")) return null;
  return {
    dx: e.key === "ArrowLeft" ? -step : e.key === "ArrowRight" ? step : 0,
    dy: e.key === "ArrowUp" ? -step : e.key === "ArrowDown" ? step : 0,
  };
}
