import type { MapDocument } from "./types";
import { representativePoint } from "./geometry";

export interface RoutePoint {
  x: number;
  y: number;
  /** true = 空间内部代表点（步骤落点）；false = 真实连接体/门洞锚点 */
  isSpace: boolean;
  /** 空间内部代表点对应的预演步骤序号；门洞锚点为 -1 */
  stepIdx: number;
}

export interface RouteSegment {
  a: RoutePoint;
  b: RoutePoint;
  /** false = 两端都是空间代表点，中间缺少真实门洞锚点 */
  anchored: boolean;
}

/**
 * 候选路径顶点（S2-05 审查项 2 / S2-06 复验 P05 步骤与点位）。
 *
 * 顶点必须是「空间内部代表点 → 真实连接体（门洞）位置 → 下一空间内部代表点」，
 * 不能把两个空间代表点之间的直线当成行走轨迹。连接体缺少坐标时该段
 * `anchored=false`，渲染端必须单独弱化并说明「仅表示先后顺序」。
 *
 * 落点用 {@link representativePoint}（保证在多边形内部），不用顶点均值，
 * 也不称其为「真实质心」——二维幽灵、三维幽灵与逐步语音共用同一落点。
 */
export function buildRouteVertices(
  doc: MapDocument,
  spaceIds: string[],
  connectorIds: string[],
  /** 后端预演脚本给出的落点（与 step 一一对应）。提供时优先使用，保证语音与幽灵标记同源。 */
  overridePoints?: { x: number; y: number }[] | null,
): { pts: RoutePoint[]; segments: RouteSegment[] } {
  const pointOfSpace = (id: string, i: number) => {
    const o = overridePoints?.[i];
    if (o) return { x: o.x, y: o.y };
    const pts = doc.spaces.find((s) => s.id === id)?.geometry.points ?? [];
    if (pts.length === 0) return null;
    return representativePoint(pts);
  };
  const pts: RoutePoint[] = [];
  spaceIds.forEach((sid, i) => {
    const c = pointOfSpace(sid, i);
    if (!c) return;
    pts.push({ ...c, isSpace: true, stepIdx: i });
    if (i >= spaceIds.length - 1) return;
    const conn = doc.connectors.find((c2) => c2.id === connectorIds[i]);
    if (conn?.position) {
      pts.push({ x: conn.position.x, y: conn.position.y, isSpace: false, stepIdx: -1 });
    }
  });
  const segments: RouteSegment[] = [];
  for (let i = 0; i < pts.length - 1; i += 1) {
    const a = pts[i];
    const b = pts[i + 1];
    segments.push({ a, b, anchored: !(a.isSpace && b.isSpace) });
  }
  return { pts, segments };
}
