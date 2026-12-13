/**
 * 统一的要素命名（S2-05 F10 / 视觉基线）。
 *
 * 原则：
 * 1. 有真实名称就用真实名称；
 * 2. 没有名称时绝不把内部 id（B02F2-sp-r005）直接甩给用户，
 *    而是给出「未命名 + 语义类别 + 稳定短号」，短号取自稳定空间 ID 尾段，
 *    既能口播朗读，又能在要素列表/后端日志里反查到同一个对象；
 * 3. 同名要素（武大馆二层有 5 个「庭院」）必须可区分，追加稳定短号后缀。
 */

export const KIND_CN: Record<string, string> = {
  room: "房间",
  corridor: "走廊",
  stairwell: "楼梯间",
  elevator: "电梯",
  entrance_hall: "门厅",
  restroom: "卫生间",
  outdoor: "室外",
  unknown: "未分类",
  door: "门",
  window: "窗",
  opening: "开口",
  stair: "楼梯",
  ramp: "坡道",
  toilet: "卫生间",
  accessible_toilet: "无障碍卫生间",
  service_desk: "服务台",
  entrance: "入口",
  exit: "出口",
  seat: "座位",
};

export function kindCn(kind?: string | null): string {
  if (!kind) return KIND_CN.unknown;
  return KIND_CN[kind] ?? kind;
}

/** 稳定短号：取稳定空间 ID 的尾段（B02F2-sp-r005 → r005）。 */
export function shortId(id: string): string {
  const tail = id.split(/[-_/]/).filter(Boolean).pop() ?? id;
  return tail;
}

interface NamedSpace {
  id: string;
  name?: string | null;
  kind: string;
}

/**
 * 为文档内所有空间生成可读标签：真实名称优先，重名追加稳定短号，
 * 无名称时用「未命名 + 类别 + 稳定短号」。返回 id → 标签。
 */
export function buildSpaceLabels(spaces: NamedSpace[]): Record<string, string> {
  const nameCount = new Map<string, number>();
  for (const s of spaces) {
    const n = (s.name ?? "").trim();
    if (n) nameCount.set(n, (nameCount.get(n) ?? 0) + 1);
  }
  const out: Record<string, string> = {};
  for (const s of spaces) {
    const n = (s.name ?? "").trim();
    if (n) {
      const dup = (nameCount.get(n) ?? 0) > 1;
      out[s.id] = dup ? `${n}（${shortId(s.id)}）` : n;
    } else if (s.kind === "unknown" || !s.kind) {
      out[s.id] = `未知空间 ${shortId(s.id)}`;
    } else {
      out[s.id] = `未命名${kindCn(s.kind)}（${shortId(s.id)}）`;
    }
  }
  return out;
}

/** 从已构建的表里取标签，取不到时退回稳定短号，绝不返回空串。 */
export function labelOf(labels: Record<string, string>, id: string, fallback?: string | null): string {
  const l = labels[id];
  if (l) return l;
  const n = (fallback ?? "").trim();
  return n || shortId(id);
}
