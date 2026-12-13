import type { Geometry, Opening, Point, Wall } from "./types";

export interface BBox {
  minX: number;
  minY: number;
  maxX: number;
  maxY: number;
}

export function bboxOf(points: Point[]): BBox {
  let minX = Infinity;
  let minY = Infinity;
  let maxX = -Infinity;
  let maxY = -Infinity;
  for (const p of points) {
    if (p.x < minX) minX = p.x;
    if (p.y < minY) minY = p.y;
    if (p.x > maxX) maxX = p.x;
    if (p.y > maxY) maxY = p.y;
  }
  return { minX, minY, maxX, maxY };
}

export function contentBBox(doc: {
  spaces: { geometry: Geometry }[];
  walls: { geometry: Geometry }[];
}): BBox {
  const pts: Point[] = [];
  for (const s of doc.spaces) pts.push(...s.geometry.points);
  for (const w of doc.walls) pts.push(...w.geometry.points);
  if (pts.length === 0) return { minX: 0, minY: 0, maxX: 100, maxY: 100 };
  return bboxOf(pts);
}

export function centroid(points: Point[]): Point {
  const n = points.length || 1;
  return {
    x: points.reduce((a, p) => a + p.x, 0) / n,
    y: points.reduce((a, p) => a + p.y, 0) / n,
  };
}

export function polygonToPath(points: Point[]): string {
  if (points.length === 0) return "";
  return (
    points.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(2)},${p.y.toFixed(2)}`).join(" ") +
    " Z"
  );
}

/**
 * 墙体走向：长轴为水平（H）或垂直（V）。
 *
 * 注意：这是「整面墙包围盒长轴」，只对近似矩形的薄墙有物理意义。
 * 对「整张连通分隔带」这类 L/C 形多边形，长轴与开口处的真实墙走向无关，
 * 必须用 {@link localWallFrame}（与后端 `connectivity._local_axis_of` 同一契约）。
 */
export function wallOrientation(wall: Wall): "H" | "V" {
  const b = bboxOf(wall.geometry.points);
  return b.maxX - b.minX >= b.maxY - b.minY ? "H" : "V";
}

export function pointInPolygon(p: Point, pts: Point[]): boolean {
  if (pts.length < 3) return false;
  let inside = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
    const a = pts[i];
    const b = pts[j];
    if (a.y > p.y !== b.y > p.y) {
      const xInt = ((b.x - a.x) * (p.y - a.y)) / (b.y - a.y) + a.x;
      if (p.x < xInt) inside = !inside;
    }
  }
  return inside;
}

/** 与后端 `connectivity.MIN_LOCAL_EDGE_LEN` 一致：局部墙边最小长度（坐标单位）。 */
export const MIN_LOCAL_EDGE_LEN = 12.0;

function distPointSegment(p: Point, a: Point, b: Point): number {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const len2 = dx * dx + dy * dy;
  if (len2 === 0) return Math.hypot(p.x - a.x, p.y - a.y);
  let t = ((p.x - a.x) * dx + (p.y - a.y) * dy) / len2;
  t = Math.max(0, Math.min(1, t));
  return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
}

/** 离开口最近且足够长的墙边：返回下标、距离与该边走向。 */
function nearestWallEdge(
  center: Point,
  wallPoints: Point[],
): { index: number; dist: number; axis: "H" | "V" } | null {
  if (wallPoints.length < 3) return null;
  let best: { index: number; dist: number; axis: "H" | "V" } | null = null;
  const n = wallPoints.length;
  for (let i = 0; i < n; i++) {
    const a = wallPoints[i];
    const b = wallPoints[(i + 1) % n];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = Math.hypot(dx, dy);
    if (len < MIN_LOCAL_EDGE_LEN) continue;
    const d = distPointSegment(center, a, b);
    if (best === null || d < best.dist) {
      best = { index: i, dist: d, axis: Math.abs(dx) >= Math.abs(dy) ? "H" : "V" };
    }
  }
  return best;
}

/** 沿单位方向从内部向外走到多边形外所需的距离（步长步进，足够制图使用）。 */
function marchUntilOutside(
  pts: Point[],
  from: Point,
  dir: Point,
  maxDist: number,
  step: number,
): number {
  for (let d = step; d <= maxDist; d += step) {
    if (!pointInPolygon({ x: from.x + dir.x * d, y: from.y + dir.y * d }, pts)) {
      return Math.max(d - step / 2, step / 2);
    }
  }
  return maxDist;
}

/** 轴对齐矩形墙（4 顶点、四边均与轴平行）可以安全地按「一条直线薄墙」处理。 */
export function isRectilinearThinWall(wall: Wall): boolean {
  const pts = wall.geometry.points;
  if (pts.length !== 4) return false;
  for (let i = 0; i < 4; i++) {
    const a = pts[i];
    const b = pts[(i + 1) % 4];
    if (a.x !== b.x && a.y !== b.y) return false;
  }
  const b = bboxOf(pts);
  const thin = Math.min(b.maxX - b.minX, b.maxY - b.minY);
  const long = Math.max(b.maxX - b.minX, b.maxY - b.minY);
  return long > 0 && thin <= long * 0.35;
}

/** 多边形面积（绝对值）。 */
export function polygonArea(points: Point[]): number {
  const n = points.length;
  if (n < 3) return 0;
  let s = 0;
  for (let i = 0; i < n; i++) {
    const a = points[i];
    const b = points[(i + 1) % n];
    s += a.x * b.y - b.x * a.y;
  }
  return Math.abs(s) / 2;
}

/** 鞋带公式形心（面积加权）。凹多边形可能落在多边形之外。 */
export function polygonCentroid(points: Point[]): Point {
  const n = points.length;
  if (n < 3) return centroid(points);
  let a = 0;
  let cx = 0;
  let cy = 0;
  for (let i = 0; i < n; i++) {
    const p = points[i];
    const q = points[(i + 1) % n];
    const cross = p.x * q.y - q.x * p.y;
    a += cross;
    cx += (p.x + q.x) * cross;
    cy += (p.y + q.y) * cross;
  }
  if (Math.abs(a) < 1e-9) return centroid(points);
  a *= 0.5;
  return { x: cx / (6 * a), y: cy / (6 * a) };
}

/**
 * 保证落在多边形内部的代表点（S2-06 复验 P05 步骤/点位）。
 *
 * 与后端 `spatial/geometry.representative_point` 同一契约：形心越界时改用扫描线，
 * 取若干归一化高度上「最长内部水平段」的中点。
 * 它只是**渲染与播报用的落点**，不宣称是真实质心，也不代表可通行位置。
 */
export function representativePoint(points: Point[]): Point {
  if (points.length < 3) return centroid(points);
  const c = polygonCentroid(points);
  if (pointInPolygon(c, points)) return c;

  const b = bboxOf(points);
  const height = b.maxY - b.minY;
  if (height <= 0 || b.maxX <= b.minX) return c;

  let best: Point | null = null;
  let bestLen = -1;
  for (let k = 1; k < 12; k += 1) {
    const y = b.minY + (height * k) / 12;
    const xs: number[] = [];
    const n = points.length;
    for (let i = 0; i < n; i += 1) {
      const p = points[i];
      const q = points[(i - 1 + n) % n];
      if (p.y > y !== q.y > y) {
        xs.push(p.x + ((q.x - p.x) * (y - p.y)) / (q.y - p.y));
      }
    }
    xs.sort((m, n2) => m - n2);
    for (let i = 0; i + 1 < xs.length; i += 2) {
      const seg = xs[i + 1] - xs[i];
      if (seg > bestLen) {
        bestLen = seg;
        best = { x: (xs[i] + xs[i + 1]) / 2, y };
      }
    }
  }
  return best ?? c;
}

/**
 * 是否为「区域多边形」：多边形几乎填满自身包围盒，说明它是分隔区/结构区轮廓，
 * 而不是一条薄墙。这类多边形必须按**轮廓边**当墙画，
 * 不能把外轮廓当成填满建筑的墙实体（S2-04 审查报告 F04 / F05 根因）。
 */
export function isRegionPolygon(wall: Wall): boolean {
  const pts = wall.geometry.points;
  if (pts.length < 5) return false;
  const b = bboxOf(pts);
  const area = (b.maxX - b.minX) * (b.maxY - b.minY);
  if (area <= 0) return false;
  return polygonArea(pts) / area > 0.5;
}

/**
 * 开口在其所属墙上的局部几何（S2-04 审查报告 F04）。
 *
 * 旧实现用整面墙包围盒推墙轴与厚度：对 B02F1/F2 那种 1000×423 的连通分隔区，
 * 会把 1~3 单位厚的真实墙说成 423 单位厚、把 27 单位的门洞画成横贯整栋楼。
 *
 * 新契约：**开口自身几何就是权威洞口**——后端登记开口时，长边 = 沿墙洞口宽度、
 * 短边 = 该处墙厚（见 opening.provenance.note 的「缺口 Xpx、墙厚 Ypx」）。
 * 因此轴向、中线、洞口区间、墙厚全部取自开口，不再从墙多边形反推；
 * 只在开口短边不合理（过薄/过厚）时回退到墙多边形探针，并把 reliable 标 false。
 */
export function localWallFrame(
  opening: Opening,
  wall: Wall,
  opts: { maxThickness?: number; minThickness?: number } = {},
): { axis: "H" | "V"; cross: number; thickness: number; lo: number; hi: number; reliable: boolean } {
  const cap = opts.maxThickness ?? 40;
  const floor = opts.minThickness ?? 1;
  const ob = bboxOf(opening.geometry.points);
  const spanX = ob.maxX - ob.minX;
  const spanY = ob.maxY - ob.minY;
  const axis: "H" | "V" = spanX >= spanY ? "H" : "V";
  const along: [number, number] = axis === "H" ? [ob.minX, ob.maxX] : [ob.minY, ob.maxY];
  const crossRaw = axis === "H" ? (ob.minY + ob.maxY) / 2 : (ob.minX + ob.maxX) / 2;
  const measured = axis === "H" ? spanY : spanX;

  let thickness = measured;
  let reliable = true;
  if (thickness < floor || thickness > cap) {
    // 开口短边不可信（退化或异常）：退回墙多边形在开口中心的垂直探针
    const probed = probeWallThickness(
      wall,
      { x: (ob.minX + ob.maxX) / 2, y: (ob.minY + ob.maxY) / 2 },
      axis,
      cap,
    );
    thickness = Math.min(Math.max(probed, floor), cap);
    reliable = false;
  }
  const lo = along[0];
  let hi = along[1];
  if (hi - lo < floor) hi = lo + floor;
  return { axis, cross: crossRaw, thickness, lo, hi, reliable };
}

/** 从给定点沿垂直轴双向探针，求该处墙厚；不可靠时返回上限值。 */
function probeWallThickness(wall: Wall, at: Point, axis: "H" | "V", cap: number): number {
  const pts = wall.geometry.points;
  if (pts.length < 3) return cap;
  const bb = bboxOf(pts);
  const span = Math.max(bb.maxX - bb.minX, bb.maxY - bb.minY, 1);
  const step = Math.max(span / 2000, 0.5);
  const n: Point = axis === "H" ? { x: 0, y: 1 } : { x: 1, y: 0 };
  const origin = pointInPolygon(at, pts) ? at : nearestPointOnPolygon(at, pts);
  const dPos = marchUntilOutside(pts, origin, n, cap * 3, step);
  const dNeg = marchUntilOutside(pts, origin, { x: -n.x, y: -n.y }, cap * 3, step);
  return dPos + dNeg;
}

function nearestPointOnPolygon(p: Point, pts: Point[]): Point {
  let best: { d: number; p: Point } | null = null;
  const n = pts.length;
  for (let i = 0; i < n; i++) {
    const a = pts[i];
    const b = pts[(i + 1) % n];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len2 = dx * dx + dy * dy;
    let t = 0.5;
    if (len2 > 0) t = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len2));
    const q = { x: a.x + t * dx, y: a.y + t * dy };
    const d = Math.hypot(p.x - q.x, p.y - q.y);
    if (best === null || d < best.d) best = { d, p: q };
  }
  return best?.p ?? p;
}

/** 开口是否属于该墙：优先 wall_id，否则按中心与局部走向判定。 */
export function openingBelongsToWall(opening: Opening, wall: Wall, tol = 10): boolean {
  if (opening.wall_id != null) return opening.wall_id === wall.id;
  const c = centroid(opening.geometry.points);
  const b = bboxOf(wall.geometry.points);
  const inside =
    c.x >= b.minX - tol && c.x <= b.maxX + tol && c.y >= b.minY - tol && c.y <= b.maxY + tol;
  if (!inside) return false;
  const edge = nearestWallEdge(c, wall.geometry.points);
  if (!edge) return true;
  const ob = bboxOf(opening.geometry.points);
  const openingAxis: "H" | "V" = ob.maxX - ob.minX >= ob.maxY - ob.minY ? "H" : "V";
  return openingAxis === edge.axis || edge.dist <= tol;
}

export interface WallFace {
  /** 该段墙带自身的走向（复杂分隔带同一多边形内可能 H/V 混合） */
  axis: "H" | "V";
  /** 沿墙长轴的区间 */
  lo: number;
  hi: number;
  /** 垂直轴中心（墙厚中线） */
  cross: number;
  thickness: number;
  kind: "solid" | "door" | "window" | "opening";
  openingId?: string;
  /** 该缺口的几何是否来自可信的开口短边（false = 回退估计，需在界面上标注） */
  reliable?: boolean;
}

/** 墙带：多边形上一条足够长的直边所代表的真实墙段。 */
interface Band {
  axis: "H" | "V";
  lo: number;
  hi: number;
  cross: number;
  thickness: number;
}

const MAX_WALL_THICKNESS = 40;
/** 区域多边形没有可信厚度时使用的制图墙厚（图纸单位）。 */
const NOMINAL_WALL_THICKNESS = 6;

/** 该墙上开口的中位短边 = 真实墙厚；无开口时返回 null。 */
export function medianOpeningThickness(openings: Opening[]): number | null {
  const t = openings
    .map((op) => {
      const b = bboxOf(op.geometry.points);
      return Math.min(b.maxX - b.minX, b.maxY - b.minY);
    })
    .filter((v) => v > 0)
    .sort((a, b) => a - b);
  if (!t.length) return null;
  return Math.min(Math.max(t[Math.floor(t.length / 2)], 1), MAX_WALL_THICKNESS);
}
/**
 * 把墙多边形拆成真实墙带。
 * - 近似矩形的薄墙 → 单条带（厚度就是短边）。
 * - 区域多边形（几乎填满包围盒的分隔区/结构区）→ 按轮廓长边生成**标称厚度**墙带，
 *   不再用垂直探针（探针会一路走进区域内部，得到 40+ 的假厚度）。
 * - 其他多边形（L 形薄墙等）→ 每条长边垂直探针求真实厚度。
 */
export function wallBands(wall: Wall, nominalThickness?: number): Band[] {
  const pts = wall.geometry.points;
  if (pts.length < 3) return [];

  if (isRectilinearThinWall(wall)) {
    const b = bboxOf(pts);
    const axis = b.maxX - b.minX >= b.maxY - b.minY ? "H" : "V";
    return [
      {
        axis,
        lo: axis === "H" ? b.minX : b.minY,
        hi: axis === "H" ? b.maxX : b.maxY,
        cross: axis === "H" ? (b.minY + b.maxY) / 2 : (b.minX + b.maxX) / 2,
        thickness: Math.max(axis === "H" ? b.maxY - b.minY : b.maxX - b.minX, 1),
      },
    ];
  }

  const region = isRegionPolygon(wall);
  const nominal = Math.min(Math.max(nominalThickness ?? NOMINAL_WALL_THICKNESS, 1), MAX_WALL_THICKNESS);
  const bb = bboxOf(pts);
  const span = Math.max(bb.maxX - bb.minX, bb.maxY - bb.minY);
  const step = Math.max(span / 2000, 0.5);
  const raw: Band[] = [];
  const n = pts.length;
  for (let i = 0; i < n; i++) {
    const a = pts[i];
    const b = pts[(i + 1) % n];
    const dx = b.x - a.x;
    const dy = b.y - a.y;
    const len = Math.hypot(dx, dy);
    if (len < MIN_LOCAL_EDGE_LEN) continue;
    const axis: "H" | "V" = Math.abs(dx) >= Math.abs(dy) ? "H" : "V";
    const mid: Point = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
    const normal: Point = axis === "H" ? { x: 0, y: 1 } : { x: 1, y: 0 };
    const sign = pointInPolygon({ x: mid.x + normal.x * step, y: mid.y + normal.y * step }, pts)
      ? 1
      : -1;
    const inward: Point = { x: normal.x * sign, y: normal.y * sign };
    const thickness = region
      ? nominal
      : Math.min(marchUntilOutside(pts, mid, inward, MAX_WALL_THICKNESS * 3, step), MAX_WALL_THICKNESS);
    if (axis === "H") {
      raw.push({
        axis,
        lo: Math.min(a.x, b.x),
        hi: Math.max(a.x, b.x),
        cross: a.y + (inward.y * thickness) / 2,
        thickness: Math.max(thickness, 1),
      });
    } else {
      raw.push({
        axis,
        lo: Math.min(a.y, b.y),
        hi: Math.max(a.y, b.y),
        cross: a.x + (inward.x * thickness) / 2,
        thickness: Math.max(thickness, 1),
      });
    }
  }

  // 合并同轴、同中线且区间重叠的对边带（一条墙带会被多边形两条边各生成一次）
  const merged: Band[] = [];
  for (const band of raw) {
    const hit = merged.find(
      (m) =>
        m.axis === band.axis &&
        Math.abs(m.cross - band.cross) <= Math.max(m.thickness, band.thickness) * 0.6 &&
        m.lo < band.hi &&
        band.lo < m.hi,
    );
    if (!hit) {
      merged.push({ ...band });
      continue;
    }
    const lo = Math.min(hit.lo, band.lo);
    const hi = Math.max(hit.hi, band.hi);
    hit.cross = (hit.cross * hit.thickness + band.cross * band.thickness) / (hit.thickness + band.thickness);
    hit.thickness = Math.max(hit.thickness, band.thickness);
    hit.lo = lo;
    hit.hi = hi;
  }
  return merged;
}

/**
 * 把一面墙沿长轴切成互不重叠的段：实体段 + 真实开口段。
 * 三维墙体据此生成——开口处是真实缺口，不是装饰符号。
 *
 * 开口以**自身几何**为权威：能落到某条墙带上的，在该带上挖真缺口；
 * 落不到任何墙带上的（区域多边形内部的门），在该处生成一小段带缺口的墙垛，
 * 保证每个已登记的门都在真实位置上有真实缺口，而不是消失或被拉成整层宽。
 */
export function decomposeWallFaces(
  wall: Wall,
  openings: Opening[],
  gapPadding = 0,
): WallFace[] {
  const onWall = openings.filter((op) => openingBelongsToWall(op, wall));
  const faces: WallFace[] = [];
  const bands = wallBands(wall, medianOpeningThickness(onWall) ?? undefined);
  const matched = new Set<string>();

  for (const band of bands) {
    const cuts: { lo: number; hi: number; kind: WallFace["kind"]; id: string }[] = [];
    for (const op of onWall) {
      const frame = localWallFrame(op, wall);
      if (frame.axis !== band.axis) continue;
      if (Math.abs(frame.cross - band.cross) > Math.max(frame.thickness, band.thickness) * 1.2 + 6) continue;
      if (frame.hi <= band.lo || frame.lo >= band.hi) continue;
      matched.add(op.id);
      cuts.push({
        lo: Math.max(band.lo, frame.lo - gapPadding),
        hi: Math.min(band.hi, frame.hi + gapPadding),
        kind: op.kind === "door" || op.kind === "window" ? op.kind : "opening",
        id: op.id,
      });
    }
    cuts.sort((a, b) => a.lo - b.lo);

    let cursor = band.lo;
    for (const c of cuts) {
      if (c.lo > cursor + 0.01) {
        faces.push({ axis: band.axis, lo: cursor, hi: c.lo, cross: band.cross, thickness: band.thickness, kind: "solid" });
      }
      faces.push({ axis: band.axis, lo: c.lo, hi: c.hi, cross: band.cross, thickness: band.thickness, kind: c.kind, openingId: c.id });
      cursor = Math.max(cursor, c.hi);
    }
    if (cursor < band.hi - 0.01) {
      faces.push({ axis: band.axis, lo: cursor, hi: band.hi, cross: band.cross, thickness: band.thickness, kind: "solid" });
    }
  }

  // 未命中任何墙带的开口：以开口自身几何生成「短墙垛 + 真缺口」
  const stub = Math.max(...bands.map((b) => b.thickness), NOMINAL_WALL_THICKNESS) * 3;
  for (const op of onWall) {
    if (matched.has(op.id)) continue;
    const frame = localWallFrame(op, wall);
    const kind: WallFace["kind"] =
      op.kind === "door" || op.kind === "window" ? op.kind : "opening";
    faces.push({ axis: frame.axis, lo: frame.lo - stub, hi: frame.lo, cross: frame.cross, thickness: frame.thickness, kind: "solid" });
    faces.push({ axis: frame.axis, lo: frame.lo, hi: frame.hi, cross: frame.cross, thickness: frame.thickness, kind, openingId: op.id, reliable: frame.reliable });
    faces.push({ axis: frame.axis, lo: frame.hi, hi: frame.hi + stub, cross: frame.cross, thickness: frame.thickness, kind: "solid" });
  }
  return faces;
}

/** 把点列转成后端可接受的几何纠错载荷。 */
export function geometryPayload(points: Point[]): Geometry {
  return { kind: "polygon", points };
}

/** 空间语义基色：键与后端 SpaceKind 枚举严格一致。 */
export const SPACE_COLORS: Record<string, string> = {
  room: "#3b82f6",
  corridor: "#f59e0b",
  stairwell: "#ef4444",
  elevator: "#ec4899",
  entrance_hall: "#10b981",
  restroom: "#06b6d4",
  outdoor: "#22c55e",
  unknown: "#64748b",
};

export const OPENING_COLORS: Record<string, string> = {
  door: "#fbbf24",
  window: "#38bdf8",
  opening: "#e879f9",
  unknown: "#94a3b8",
};

export function spaceColor(kind: string): string {
  return SPACE_COLORS[kind] ?? SPACE_COLORS.unknown;
}

export function openingColor(kind: string): string {
  return OPENING_COLORS[kind] ?? OPENING_COLORS.unknown;
}

/**
 * 同一语义类别下的多个实例（如多个 room）需要可区分。
 * 以语义基色为起点，按实例序号在 HSL 色相/明度上做小步偏移，
 * 既保留语义（走廊仍是橙色系），又能一眼分辨"这是 3 号房间不是 2 号房间"。
 */
export function instanceColor(kind: string, index: number, total: number): string {
  const base = hexToHsl(spaceColor(kind));
  const spread = total > 1 ? 26 : 0; // 同类最多 ±13° 色相
  const t = total > 1 ? (index / (total - 1)) * 2 - 1 : 0;
  const hue = (base.h + t * spread + 360) % 360;
  const light = clamp(base.l + t * 7, 26, 74);
  return hslToHex(hue, base.s, light);
}

/** 为文档中的空间分配稳定配色（按 id 排序，保证刷新前后一致）。 */
export function assignSpaceColors(
  spaces: { id: string; kind: string }[],
): Record<string, string> {
  const byKind = new Map<string, string[]>();
  for (const s of [...spaces].sort((a, b) => a.id.localeCompare(b.id))) {
    const arr = byKind.get(s.kind) ?? [];
    arr.push(s.id);
    byKind.set(s.kind, arr);
  }
  const out: Record<string, string> = {};
  for (const [kind, ids] of byKind) {
    ids.forEach((id, i) => {
      out[id] = instanceColor(kind, i, ids.length);
    });
  }
  return out;
}

/* ---------- 颜色工具 ---------- */

export interface Hsl {
  h: number;
  s: number;
  l: number;
}

export function hexToHsl(hex: string): Hsl {
  const m = hex.replace("#", "");
  const r = parseInt(m.slice(0, 2), 16) / 255;
  const g = parseInt(m.slice(2, 4), 16) / 255;
  const b = parseInt(m.slice(4, 6), 16) / 255;
  const max = Math.max(r, g, b);
  const min = Math.min(r, g, b);
  const l = (max + min) / 2;
  let h = 0;
  let s = 0;
  const d = max - min;
  if (d > 0) {
    s = l > 0.5 ? d / (2 - max - min) : d / (max + min);
    if (max === r) h = ((g - b) / d + (g < b ? 6 : 0)) * 60;
    else if (max === g) h = ((b - r) / d + 2) * 60;
    else h = ((r - g) / d + 4) * 60;
  }
  return { h, s: s * 100, l: l * 100 };
}

function clamp(v: number, lo: number, hi: number): number {
  return Math.min(hi, Math.max(lo, v));
}

export function hslToHex(h: number, s: number, l: number): string {
  const sn = clamp(s, 0, 100) / 100;
  const ln = clamp(l, 0, 100) / 100;
  const a = sn * Math.min(ln, 1 - ln);
  const f = (n: number) => {
    const k = (n + h / 30) % 12;
    const c = ln - a * Math.max(-1, Math.min(k - 3, Math.min(9 - k, 1)));
    return Math.round(255 * c)
      .toString(16)
      .padStart(2, "0");
  };
  return `#${f(0)}${f(8)}${f(4)}`;
}

/* ---------- 注记避让 ---------- */

export interface LabelBox {
  x: number;
  y: number;
  w: number;
  h: number;
}

/** 贪心避让：候选位置按优先级尝试，返回第一个不与已放置标签相交的位置。 */
export function placeLabel(
  cx: number,
  cy: number,
  w: number,
  h: number,
  placed: LabelBox[],
  maxShift: number,
): LabelBox {
  const offsets = [
    [0, 0],
    [0, -h],
    [0, h],
    [-w, 0],
    [w, 0],
    [-w, -h],
    [w, -h],
    [-w, h],
    [w, h],
  ];
  for (const [dx, dy] of offsets) {
    const box: LabelBox = { x: cx - w / 2 + dx, y: cy - h / 2 + dy, w, h };
    if (Math.abs(dx) > maxShift * 3 && Math.abs(dy) > maxShift * 3) continue;
    if (!placed.some((p) => overlaps(p, box))) return box;
  }
  return { x: cx - w / 2, y: cy - h / 2, w, h };
}

function overlaps(a: LabelBox, b: LabelBox): boolean {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

/** 开口沿所属墙的一维净开口区间与墙参数，用于绘制专业门窗符号。 */
export interface OpeningOnWall {
  wall: Wall;
  axis: "H" | "V";
  lo: number;
  hi: number;
  cross: number;
  thickness: number;
  /** 墙厚由局部探针可靠求得（false 时为兜底值，制图上应弱化表达） */
  reliable: boolean;
}

/**
 * 开口在墙上的制图参数。
 * 轴向/墙厚/中线全部来自局部墙几何（与后端 `_local_axis_of` 同一契约），
 * 不再用整面墙包围盒——否则连通分隔带会被当成几百单位厚的墙。
 */
export function openingOnWall(opening: Opening, wall: Wall): OpeningOnWall {
  const frame = localWallFrame(opening, wall, { maxThickness: MAX_WALL_THICKNESS });
  return {
    wall,
    axis: frame.axis,
    lo: frame.lo,
    hi: frame.hi,
    cross: frame.cross,
    thickness: frame.thickness,
    reliable: frame.reliable,
  };
}
