import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type {
  Connector,
  Facility,
  MapDocument,
  Opening,
  Point,
  Selection,
  TopologyPayload,
  Wall,
} from "../lib/types";
import { buildSpaceLabels, kindCn, labelOf } from "../lib/labels";
import {
  assignSpaceColors,
  bboxOf,
  centroid,
  contentBBox,
  decomposeWallFaces,
  openingBelongsToWall,
  openingColor,
  openingOnWall,
  placeLabel,
  polygonToPath,
  spaceColor,
  type LabelBox,
  type OpeningOnWall,
} from "../lib/geometry";
import type { LayerState } from "./LayersPanel";
import TopoOverlay from "./TopoOverlay";
import {
  MAP_KBD_GROUPS,
  buildSelectableItems,
  indexOfSelection,
  mapKeyAction,
  vertexKeyAction,
} from "../lib/keyboardNav";
import KbdHelp from "./KbdHelp";
import {
  CONNECTOR_STATE_CN,
  CONNECTOR_STATE_COLORS,
  connectorDisplayState,
} from "../lib/connector";

/** 二维↔拓扑/路径联动：需要强调的空间、连接体与门洞。 */
export interface MapHighlight {
  spaceIds?: string[];
  connectorIds?: string[];
  openingIds?: string[];
  /** 路径经过的连接体（用强调色实线绘制）。 */
  pathConnectorIds?: string[];
}

interface Props {
  doc: MapDocument;
  layers: LayerState;
  selection: Selection | null;
  onSelect: (sel: Selection | null) => void;
  /** 拖拽顶点过程中的实时点列（未提交），由父级持有 */
  draft: { type: "space" | "wall" | "opening"; id: string; points: Point[] } | null;
  onDraft: (sel: Selection, points: Point[]) => void;
  /** 原图地址；null 表示该地图没有原图。 */
  sourceImage: string | null;
  highlight?: MapHighlight;
  /** P03 地图叠加拓扑图层数据（layers.topoOverlay 打开时使用）。 */
  topo?: TopologyPayload | null;
  /** 共墙相邻（相邻≠可通行）是否在叠加层中显示。 */
  showAdjacentOnly?: boolean;
  /** S2-09 普通用户端只读浏览：隐藏顶点手柄并禁止几何拖拽（选择与缩放保留）。 */
  readOnly?: boolean;
}

interface View {
  scale: number;
  tx: number;
  ty: number;
}

interface DragState {
  mode: "pan" | "vertex";
  startClient: Point;
  startView: View;
  sel?: Selection;
  vertexIndex?: number;
  origPoints?: Point[];
}

/** 画布底色：门窗符号用它"挖开"墙体，形成真实缺口。SVG 呈现属性内 var() 随主题反转。 */
const CANVAS_BG = "var(--map-canvas)";
const C_SELECT = "var(--map-select)";
const C_ONPATH = "var(--map-onpath)";
const C_WALL_FACE = "var(--map-wall-face)";
const C_WALL_FACE_LINE = "var(--map-wall-face-line)";
const C_LABEL_TEXT = "var(--map-label-text)";
const C_GRID = "var(--map-grid-line)";
const C_NORTH = "var(--map-north)";

export default function Map2D({
  doc,
  layers,
  selection,
  onSelect,
  draft,
  onDraft,
  sourceImage,
  highlight,
  topo = null,
  showAdjacentOnly = true,
  readOnly = false,
}: Props) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [size, setSize] = useState({ w: 800, h: 600 });
  const [imgSize, setImgSize] = useState<{ w: number; h: number } | null>(null);
  const bb = useMemo(() => contentBBox(doc), [doc]);
  const spaceFill = useMemo(() => assignSpaceColors(doc.spaces), [doc]);
  const spaceLabels = useMemo(() => buildSpaceLabels(doc.spaces), [doc]);

  const fit = useCallback((): View => {
    const w = bb.maxX - bb.minX || 1;
    const h = bb.maxY - bb.minY || 1;
    const pad = 40;
    const scale = Math.min((size.w - pad * 2) / w, (size.h - pad * 2) / h);
    return {
      scale,
      tx: (size.w - w * scale) / 2 - bb.minX * scale,
      ty: (size.h - h * scale) / 2 - bb.minY * scale,
    };
  }, [bb, size.w, size.h]);

  const [view, setView] = useState<View>({ scale: 1, tx: 0, ty: 0 });
  const fittedFor = useRef<string>("");
  const viewKey = `${doc.id}:${size.w}x${size.h}`;
  if (size.w > 10 && fittedFor.current !== viewKey) {
    fittedFor.current = viewKey;
    queueMicrotask(() => setView(fit()));
  }

  // 原图尺寸：叠加底图必须按真实像素尺寸绘制，才能与解析几何对齐
  useEffect(() => {
    if (!sourceImage) {
      setImgSize(null);
      return;
    }
    let alive = true;
    const im = new Image();
    im.onload = () => {
      if (alive) setImgSize({ w: im.naturalWidth, h: im.naturalHeight });
    };
    im.onerror = () => {
      if (alive) setImgSize(null);
    };
    im.src = sourceImage;
    return () => {
      alive = false;
    };
  }, [sourceImage]);

  useEffect(() => {
    const el = svgRef.current?.parentElement;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  const dragRef = useRef<DragState | null>(null);
  /** 触控：活动指针表 + 双指捏合手势起点（08 规范 T02：双指缩放）。 */
  const pointersRef = useRef(new Map<number, { x: number; y: number }>());
  const pinchRef = useRef<{ dist: number; scale: number; cx: number; cy: number; tx: number; ty: number } | null>(null);
  const viewRef = useRef(view);
  viewRef.current = view;

  const toWorld = useCallback(
    (clientX: number, clientY: number): Point => {
      const r = svgRef.current!.getBoundingClientRect();
      return {
        x: (clientX - r.left - view.tx) / view.scale,
        y: (clientY - r.top - view.ty) / view.scale,
      };
    },
    [view],
  );

  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      const d = dragRef.current;
      if (!d) return;
      if (d.mode === "pan") {
        setView({
          scale: d.startView.scale,
          tx: d.startView.tx + (e.clientX - d.startClient.x),
          ty: d.startView.ty + (e.clientY - d.startClient.y),
        });
      } else if (d.mode === "vertex" && d.sel && d.vertexIndex != null && d.origPoints) {
        const p = toWorld(e.clientX, e.clientY);
        onDraft(
          d.sel,
          d.origPoints.map((q, i) => (i === d.vertexIndex ? p : q)),
        );
      }
    };
    const onUp = () => {
      dragRef.current = null;
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
    };
  }, [toWorld, onDraft]);

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      const r = svg.getBoundingClientRect();
      const mx = e.clientX - r.left;
      const my = e.clientY - r.top;
      setView((v) => {
        const k = Math.exp(-e.deltaY * 0.0015);
        const scale = Math.min(Math.max(v.scale * k, 0.05), 60);
        const f = scale / v.scale;
        return { scale, tx: mx - (mx - v.tx) * f, ty: my - (my - v.ty) * f };
      });
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    return () => svg.removeEventListener("wheel", onWheel);
  }, []);

  /* 触控（08 规范 T01/T02）：单指拖动画布（既有平移），双指捏合缩放。
     原生监听挂在 svg 上，先于 React 根容器委托，因此不会被要素的 stopPropagation 影响。 */
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const dist = (a: { x: number; y: number }, b: { x: number; y: number }) =>
      Math.hypot(a.x - b.x, a.y - b.y);
    const onDown = (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pointersRef.current.size === 2) {
        dragRef.current = null; // 进入双指手势：取消单指平移，避免抖动
        const [p, q] = [...pointersRef.current.values()];
        const r = svg.getBoundingClientRect();
        const v = viewRef.current;
        pinchRef.current = {
          dist: dist(p, q),
          scale: v.scale,
          cx: (p.x + q.x) / 2 - r.left,
          cy: (p.y + q.y) / 2 - r.top,
          tx: v.tx,
          ty: v.ty,
        };
      }
    };
    const onMove = (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      if (!pointersRef.current.has(e.pointerId)) return;
      pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      const pin = pinchRef.current;
      if (!pin || pointersRef.current.size < 2) return;
      const [p, q] = [...pointersRef.current.values()];
      const scale = Math.min(Math.max((pin.scale * dist(p, q)) / (pin.dist || 1), 0.05), 60);
      const f = scale / pin.scale;
      setView({
        scale,
        tx: pin.cx - (pin.cx - pin.tx) * f,
        ty: pin.cy - (pin.cy - pin.ty) * f,
      });
    };
    const onUp = (e: PointerEvent) => {
      pointersRef.current.delete(e.pointerId);
      if (pointersRef.current.size < 2) pinchRef.current = null;
    };
    svg.addEventListener("pointerdown", onDown);
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    return () => {
      svg.removeEventListener("pointerdown", onDown);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
  }, []);

  const startPan = (e: React.PointerEvent) => {
    if (e.button !== 0) return;
    dragRef.current = { mode: "pan", startClient: { x: e.clientX, y: e.clientY }, startView: view };
  };

  /** 以视口中心为锚点缩放（工具栏按钮与键盘 +/− 同口径）。 */
  const zoomBy = useCallback((k: number) => {
    setView((v) => {
      const scale = Math.min(Math.max(v.scale * k, 0.05), 60);
      const f = scale / v.scale;
      const cx = size.w / 2;
      const cy = size.h / 2;
      return { scale, tx: cx - (cx - v.tx) * f, ty: cy - (cy - v.ty) * f };
    });
  }, [size.w, size.h]);

  const startVertex = (e: React.PointerEvent, sel: Selection, idx: number, pts: Point[]) => {
    e.stopPropagation();
    if (e.button !== 0) return;
    if (readOnly) return;
    dragRef.current = {
      mode: "vertex",
      startClient: { x: e.clientX, y: e.clientY },
      startView: view,
      sel,
      vertexIndex: idx,
      origPoints: pts,
    };
  };

  /* ==================== F10：键盘等价（选择 / 平移 / 缩放 / 顶点编辑） ==================== */
  /** 键盘可达的要素序列（与图层开关一致），N/P 在其中循环选择。 */
  const kbdItems = useMemo(() => buildSelectableItems(doc, layers), [doc, layers]);
  const kbdIndex = useMemo(() => indexOfSelection(kbdItems, selection), [kbdItems, selection]);
  /** 键盘几何编辑的当前顶点下标。 */
  const [vtxIdx, setVtxIdx] = useState(0);
  /** 供读屏播报的键盘操作结果（不依赖视觉）。 */
  const [kbdAnnounce, setKbdAnnounce] = useState("");
  /** 快捷键帮助面板（按需展开，替代常驻教程）。 */
  const [kbdOpen, setKbdOpen] = useState(false);

  const editableSelection =
    !readOnly &&
    selection &&
    (selection.type === "space" || selection.type === "wall" || selection.type === "opening")
      ? selection
      : null;

  useEffect(() => {
    setVtxIdx(0);
  }, [selection?.type, selection?.id]);

  const labelForSel = useCallback(
    (sel: Selection | null): string => {
      if (!sel) return "已取消选择";
      const idx = indexOfSelection(kbdItems, sel);
      const pos = idx >= 0 ? `第 ${idx + 1}/${kbdItems.length} 个` : "";
      if (sel.type === "space") {
        const s = doc.spaces.find((x) => x.id === sel.id);
        return `已选中空间 ${labelOf(spaceLabels, sel.id, s?.name)}（${kindCn(s?.kind ?? "unknown")}）${pos}`;
      }
      if (sel.type === "wall") return `已选中墙体 ${sel.id}${pos}`;
      if (sel.type === "opening") {
        const o = doc.openings.find((x) => x.id === sel.id);
        return `已选中${o?.kind === "window" ? "窗" : "门"} ${o?.name ?? sel.id}${pos}`;
      }
      if (sel.type === "connector") {
        const c = doc.connectors.find((x) => x.id === sel.id);
        const st = c ? connectorDisplayState(c) : "unknown";
        return `已选中连接体 ${sel.id}，通行口径 ${CONNECTOR_STATE_CN[st]}${pos}`;
      }
      const f = doc.facilities.find((x) => x.id === sel.id);
      return `已选中设施 ${f?.name ?? sel.id}${pos}`;
    },
    [doc, kbdItems, spaceLabels],
  );

  /** 把当前顶点移动 (dx,dy)（世界坐标），写入草稿等待提交。 */
  const nudgeVertex = (dx: number, dy: number) => {
    if (!editableSelection) return;
    const owner =
      editableSelection.type === "space"
        ? doc.spaces.find((x) => x.id === editableSelection.id)
        : editableSelection.type === "wall"
          ? doc.walls.find((x) => x.id === editableSelection.id)
          : doc.openings.find((x) => x.id === editableSelection.id);
    if (!owner) return;
    const committed = owner.geometry.points;
    const pts = draft && draft.id === editableSelection.id ? draft.points : committed;
    const i = Math.min(vtxIdx, pts.length - 1);
    if (i < 0) return;
    const next = pts.map((p, k) => (k === i ? { x: p.x + dx, y: p.y + dy } : p));
    onDraft(editableSelection, next);
    setKbdAnnounce(
      `已移动 ${labelOf(spaceLabels, editableSelection.id)} 的第 ${i + 1} 个顶点到 (${next[i].x.toFixed(1)}, ${next[i].y.toFixed(1)})`,
    );
  };

  const onMapKeyDown = (e: React.KeyboardEvent) => {
    // Shift+方向键：几何纠错的键盘等价（替代拖拽顶点手柄）。
    const vAct = vertexKeyAction(e, editableSelection != null, 10 / view.scale);
    if (vAct === "next" || vAct === "prev") {
      e.preventDefault();
      const owner =
        editableSelection!.type === "space"
          ? doc.spaces.find((x) => x.id === editableSelection!.id)
          : editableSelection!.type === "wall"
            ? doc.walls.find((x) => x.id === editableSelection!.id)
            : doc.openings.find((x) => x.id === editableSelection!.id);
      const n = owner?.geometry.points.length ?? 0;
      if (n === 0) return;
      const next = vAct === "next" ? (vtxIdx + 1) % n : (vtxIdx - 1 + n) % n;
      setVtxIdx(next);
      setKbdAnnounce(`当前顶点 ${next + 1}/${n}，按 Shift+方向键移动`);
      return;
    }
    if (vAct) {
      e.preventDefault();
      nudgeVertex(vAct.dx, vAct.dy);
      return;
    }
    const act = mapKeyAction(e, { count: kbdItems.length, index: kbdIndex });
    if (!act.handled) return;
    e.preventDefault();
    if (act.pan) {
      setView((v) => ({ ...v, tx: v.tx - act.pan!.dx, ty: v.ty - act.pan!.dy }));
      setKbdAnnounce("已平移地图");
      return;
    }
    if (act.zoom) {
      const cx = size.w / 2;
      const cy = size.h / 2;
      setView((v) => {
        const scale = Math.min(Math.max(v.scale * act.zoom!, 0.05), 60);
        const f = scale / v.scale;
        return { scale, tx: cx - (cx - v.tx) * f, ty: cy - (cy - v.ty) * f };
      });
      setKbdAnnounce("已缩放地图");
      return;
    }
    if (act.step != null) {
      if (act.step < 0) {
        onSelect(null);
        setKbdAnnounce("已取消选择");
      } else {
        const sel = kbdItems[act.step];
        onSelect(sel);
        setKbdAnnounce(labelForSel(sel));
      }
    }
  };

  const selKey = selection ? `${selection.type}:${selection.id}` : "";
  const draftPointsFor = (type: "space" | "wall" | "opening", id: string, committed: Point[]): Point[] =>
    draft && draft.type === type && draft.id === id ? draft.points : committed;

  const hlSpaces = useMemo(() => new Set(highlight?.spaceIds ?? []), [highlight]);
  const hlConns = useMemo(() => new Set(highlight?.connectorIds ?? []), [highlight]);
  const hlOpens = useMemo(() => new Set(highlight?.openingIds ?? []), [highlight]);
  const pathConns = useMemo(() => new Set(highlight?.pathConnectorIds ?? []), [highlight]);

  /** 连接体按门洞 id 建索引（id 约定 conn_{opening_id}），用于门洞上的核验徽标。 */
  const connByOpening = useMemo(() => {
    const m = new Map<string, (typeof doc.connectors)[number]>();
    for (const c of doc.connectors) {
      if (c.id.startsWith("conn_")) m.set(c.id.slice(5), c);
    }
    return m;
  }, [doc.connectors]);

  /** 开口 → 所属墙体，用于绘制专业门窗符号。 */
  const openingWall = useMemo(() => {    const m = new Map<string, OpeningOnWall | null>();
    for (const o of doc.openings) {
      const w =
        doc.walls.find((x) => x.id === o.wall_id) ??
        doc.walls.find((x) => belongs(o, x)) ??
        null;
      m.set(o.id, w ? openingOnWall(o, w) : null);
    }
    return m;
  }, [doc.openings, doc.walls]);

  /**
   * 墙体几何：沿墙带切段，门洞处留真实缺口。
   * 区域多边形（几乎填满包围盒的分隔区）不再被整块填充成「黑色建筑实体」。
   */
  const wallFaces = useMemo(
    () =>
      doc.walls.map((wall) => {
        const pts =
          draft && draft.type === "wall" && draft.id === wall.id ? draft.points : wall.geometry.points;
        const shape: Wall =
          pts === wall.geometry.points ? wall : { ...wall, geometry: { kind: "polygon", points: pts } };
        return { wall, faces: decomposeWallFaces(shape, doc.openings) };
      }),
    [doc.walls, doc.openings, draft],
  );

  const cs = doc.coordinate_system;

  // 网格间距随缩放自适应，避免高倍率下变成实心
  const gridStep = useMemo(() => {
    const target = 64 / view.scale;
    const pow = Math.pow(10, Math.floor(Math.log10(Math.max(target, 1e-6))));
    return [pow, 2 * pow, 5 * pow].find((s) => s >= target) ?? 10 * pow;
  }, [view.scale]);

  return (
    <>
      <svg
        ref={svgRef}
        role="application"
        aria-label="二维平面图"
        aria-describedby="map2d-kbd-hint"
        tabIndex={0}
        onKeyDown={onMapKeyDown}
        onPointerDown={startPan}
        style={{ touchAction: "none", cursor: "grab" }}
      >
        <defs>
          <pattern
            id="grid"
            width={gridStep}
            height={gridStep}
            patternUnits="userSpaceOnUse"
            patternTransform={`translate(${view.tx},${view.ty}) scale(${view.scale})`}
          >
            <path
              d={`M${gridStep} 0H0V${gridStep}`}
              fill="none"
              stroke={C_GRID}
              strokeOpacity={0.45}
              strokeWidth={1 / view.scale}
            />
          </pattern>
        </defs>
        <rect width="100%" height="100%" fill={CANVAS_BG} />
        {layers.grid && <rect width="100%" height="100%" fill="url(#grid)" />}

        <g transform={`translate(${view.tx},${view.ty}) scale(${view.scale})`}>
          {/* 原图叠加（显隐 + 透明度由图层面板控制） */}
          {layers.sourceImage && sourceImage && imgSize && (
            <image
              href={sourceImage}
              x={0}
              y={0}
              width={imgSize.w}
              height={imgSize.h}
              opacity={layers.sourceOpacity}
              preserveAspectRatio="none"
              style={{ imageRendering: "auto" }}
            />
          )}

          {/* 空间多边形：独立实例配色 */}
          {layers.spaces &&
            doc.spaces.map((s) => {
              const pts = draftPointsFor("space", s.id, s.geometry.points);
              const sel = selKey === `space:${s.id}`;
              const hl = hlSpaces.has(s.id);
              const color = spaceFill[s.id];
              return (
                <path
                  key={s.id}
                  className="svg-space"
                  d={polygonToPath(pts)}
                  fill={color}
                  fillOpacity={sel ? 0.68 : hl ? 0.56 : 0.42}
                  stroke={sel ? C_SELECT : hl ? "var(--map-topo)" : color}
                  strokeWidth={(sel ? 2.6 : hl ? 2.2 : 1.3) / view.scale}
                  strokeDasharray={s.verification === "ai_proposed" ? `${4 / view.scale} ${2 / view.scale}` : undefined}
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    onSelect({ type: "space", id: s.id });
                  }}
                />
              );
            })}

          {/* 墙体：按真实墙带绘制，门洞处是真实缺口（不把区域多边形当填满建筑的墙实体） */}
          {layers.walls &&
            wallFaces.map(({ wall: w, faces }) => {
              const sel = selKey === `wall:${w.id}`;
              return (
                <g
                  key={w.id}
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    onSelect({ type: "wall", id: w.id });
                  }}
                >
                  {faces
                    .filter((f) => f.kind === "solid")
                    .map((f, i) => {
                      const t = Math.max(f.thickness, 1);
                      const x = f.axis === "H" ? f.lo : f.cross - t / 2;
                      const y = f.axis === "H" ? f.cross - t / 2 : f.lo;
                      const ww = f.axis === "H" ? f.hi - f.lo : t;
                      const hh = f.axis === "H" ? t : f.hi - f.lo;
                      return (
                        <rect
                          key={i}
                          x={x}
                          y={y}
                          width={Math.max(ww, 0.2)}
                          height={Math.max(hh, 0.2)}
                          fill={sel ? "var(--map-topo)" : C_WALL_FACE}
                          fillOpacity={sel ? 0.95 : 0.9}
                          stroke={sel ? C_SELECT : C_WALL_FACE_LINE}
                          strokeWidth={(sel ? 1.2 : 0.4) / view.scale}
                        />
                      );
                    })}
                </g>
              );
            })}

          {/* 门窗：真实缺口 + 专业符号 */}
          {layers.openings &&
            doc.openings.map((o) => {
              const sel = selKey === `opening:${o.id}`;
              const hl = hlOpens.has(o.id);
              const ow = openingWall.get(o.id) ?? null;
              const conn = connByOpening.get(o.id);
              const onPath = conn ? pathConns.has(conn.id) : false;
              if (ow) {
                return (
                  <g
                    key={o.id}
                    className="svg-opening"
                    onPointerDown={(e) => {
                      e.stopPropagation();
                      onSelect({ type: "opening", id: o.id });
                    }}
                  >
                    <OpeningSymbol
                      ow={ow}
                      kind={o.kind}
                      scale={view.scale}
                      emphasized={sel || hl || onPath}
                      color={onPath ? C_ONPATH : sel ? C_SELECT : openingColor(o.kind)}
                    />
                    {layers.connectors && conn && (
                      <VerificationBadge
                        position={{ x: ow.cross, y: ow.cross }}
                        ow={ow}
                        scale={view.scale}
                        conn={conn}
                      />
                    )}
                  </g>
                );
              }
              // 无法归属墙体：按开口自身几何绘制
              const pts = draftPointsFor("opening", o.id, o.geometry.points);
              return (
                <path
                  key={o.id}
                  className="svg-opening"
                  d={polygonToPath(pts)}
                  fill={openingColor(o.kind)}
                  fillOpacity={0.95}
                  stroke={sel ? C_SELECT : CANVAS_BG}
                  strokeWidth={(sel ? 2 : 0.6) / view.scale}
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    onSelect({ type: "opening", id: o.id });
                  }}
                />
              );
            })}

          {/* 连接体位置标记（拓扑边的二维锚点）
              颜色口径（S2-07 F02）：绿=已核验可通行，琥珀虚线=图纸候选连通（未人工核验），
              灰=明确不可通行，灰虚线=通行条件未知。候选连通一律不得画成实线绿。 */}
          {layers.connectors &&
            doc.connectors.map((c) => {
              if (!c.position) return null;
              const sel = selKey === `connector:${c.id}`;
              const hl = hlConns.has(c.id) || pathConns.has(c.id);
              const r = 5 / view.scale;
              const state = connectorDisplayState(c);
              const color = pathConns.has(c.id)
                ? C_ONPATH
                : CONNECTOR_STATE_COLORS[state];
              return (
                <circle
                  key={c.id}
                  className="svg-connector"
                  cx={c.position.x}
                  cy={c.position.y}
                  r={r}
                  fill="none"
                  stroke={color}
                  strokeWidth={(sel || hl ? 2.4 : 1.4) / view.scale}
                  strokeDasharray={state === "verified" ? undefined : `${2.5 / view.scale} ${2 / view.scale}`}
                  onPointerDown={(e) => {
                    e.stopPropagation();
                    onSelect({ type: "connector", id: c.id });
                  }}
                >
                  <title>{`连接体 ${c.id}：${CONNECTOR_STATE_CN[state]}`}</title>
                </circle>
              );
            })}

          {/* 设施：语义图标 */}
          {layers.facilities &&
            doc.facilities.map((f) => {
              const sel = selKey === `facility:${f.id}`;
              return (
                <FacilityGlyph
                  key={f.id}
                  facility={f}
                  scale={view.scale}
                  selected={sel}
                  onSelect={() => onSelect({ type: "facility", id: f.id })}
                />
              );
            })}

          {/* 名称标注：贪心避让 */}
          {layers.labels && (
            <SpaceLabels doc={doc} spaceFill={spaceFill} labels={spaceLabels} scale={view.scale} />
          )}

          {/* P03 双视图之一：地图叠加拓扑（与独立网络视图同源数据、同一配色口径） */}
          {layers.topoOverlay && (
            <TopoOverlay
              doc={doc}
              topo={topo}
              selection={selection}
              onSelect={onSelect}
              pathSpaces={highlight?.spaceIds ?? []}
              pathConnectors={highlight?.pathConnectorIds ?? []}
              showAdjacentOnly={showAdjacentOnly}
              scale={view.scale}
            />
          )}

          {/* 选中元素的顶点手柄（只读浏览模式下不显示） */}
          {editableSelection && (
            <VertexHandles
              selection={editableSelection}
              doc={doc}
              view={view}
              points={
                draft && draft.id === editableSelection.id
                  ? draft.points
                  : (() => {
                      const o =
                        editableSelection.type === "space"
                          ? doc.spaces.find((x) => x.id === editableSelection.id)
                          : editableSelection.type === "wall"
                            ? doc.walls.find((x) => x.id === editableSelection.id)
                            : doc.openings.find((x) => x.id === editableSelection.id);
                      return o ? o.geometry.points : [];
                    })()
              }
              onStartVertex={startVertex}
              activeIndex={vtxIdx}
            />
          )}
        </g>

        {/* 方向基准：仅在图纸登记了真实北向时标 N，否则标"图上上方"（F04） */}
        <g transform={`translate(${size.w - 34},34)`} opacity={0.75}>
          <path d="M0,-13 L5,7 L0,3 L-5,7 Z" fill={C_NORTH} />
          <text x={0} y={20} textAnchor="middle" fontSize={cs.north_reference === "true_north" ? 10 : 8} fill={C_NORTH}>
            {cs.north_reference === "true_north" ? "N" : "图上上方"}
          </text>
        </g>
      </svg>

      {/* 视图工具栏：缩放 / 适配 / 快捷键（P202）。既有键位与滚轮、拖拽全部保留。 */}
      <div className="map-tools" role="toolbar" aria-label="地图视图工具">
        <button type="button" onClick={() => zoomBy(1.35)} title="放大（+）" aria-label="放大">
          ＋
        </button>
        <button type="button" onClick={() => zoomBy(1 / 1.35)} title="缩小（−）" aria-label="缩小">
          －
        </button>
        <button type="button" onClick={() => setView(fit())} title="适配图幅" aria-label="适配图幅">
          ⤢
        </button>
        <button
          type="button"
          onClick={() => setKbdOpen((v) => !v)}
          aria-pressed={kbdOpen}
          aria-expanded={kbdOpen}
          title="快捷键"
          aria-label="快捷键帮助"
        >
          ?
        </button>
      </div>
      {kbdOpen && <KbdHelp groups={MAP_KBD_GROUPS} onClose={() => setKbdOpen(false)} />}

      {/* 常驻一行：数据风险（不与其他操作说明混成长串） */}
      <div className="ws-strip" id="map2d-kbd-hint">
        <span className="strip-risk">候选连接未核验；无真实米制。</span>
        <button type="button" onClick={() => setKbdOpen((v) => !v)}>
          操作帮助
        </button>
      </div>
      <span className="sr-only" role="status" aria-live="polite">
        {kbdAnnounce}
      </span>
      <Map2DLegend doc={doc} />
    </>
  );
}

/**
 * 二维制图图例：类别配色、开口符号、连接体核验状态。
 * 与拓扑图图例同源口径（已核验=实线绿、AI 提议未核验=虚线琥珀）。
 * P201：默认收起、展开限高、类别仅列非零项、零值符号收进「完整图例」。
 */
function Map2DLegend({ doc }: { doc: MapDocument }) {
  // P201：默认收起（窄屏与桌面一致），展开后自身限高可滚动，不遮挡选中空间。
  const [open, setOpen] = useState(false);
  const [full, setFull] = useState(false);
  const kinds = useMemo(() => {
    const m = new Map<string, number>();
    for (const s of doc.spaces) m.set(s.kind, (m.get(s.kind) ?? 0) + 1);
    return [...m.entries()]
      .filter(([, n]) => n > 0)
      .sort((a, b) => b[1] - a[1]);
  }, [doc]);
  // 图例计数与徽标同源：按「已核验 / 候选 / 不可通行 / 未知」四态统计，
  // 不能再用对象级 verification 推断「已核验可通行」（S2-07 F02）。
  const stateCounts = useMemo(() => {
    const acc = { verified: 0, candidate: 0, impassable: 0, unknown: 0 };
    for (const c of doc.connectors) acc[connectorDisplayState(c)] += 1;
    return acc;
  }, [doc]);
  const nDoor = doc.openings.filter((o) => o.kind === "door").length;
  const nWindow = doc.openings.filter((o) => o.kind === "window").length;
  const openingKindUnverified = nDoor === 0 && nWindow === 0;

  return (
    <div className="map2d-legend" role="group" aria-label="二维地图图例">
      <button
        type="button"
        className="legend-toggle"
        aria-expanded={open}
        onClick={() => setOpen((v) => !v)}
      >
        图例（{open ? "收起" : "展开"}）
      </button>
      {open && (
        <div className="legend-body">
          <div className="legend-sec">空间类别</div>
          {kinds.map(([k, n]) => (
            <div className="legend-row" key={k}>
              <span
                className="sw sw-fill"
                style={{ background: spaceColor(k), opacity: 0.55 }}
                aria-hidden
              />
              <span className="legend-txt">
                {kindCn(k)} <em>{n}</em>
              </span>
            </div>
          ))}
          <div className="legend-sec">开口</div>
          {openingKindUnverified && (
            <div className="legend-row">
              <span className="legend-txt">开口类型待核验</span>
            </div>
          )}
          {(full || nDoor > 0) && (
            <div className="legend-row">
              <svg width="22" height="12" aria-hidden>
                <line x1="1" y1="6" x2="21" y2="6" stroke={C_WALL_FACE} strokeWidth="4" />
                <path
                  d="M4 10 L4 2 A8 8 0 0 1 12 10"
                  fill="none"
                  stroke="var(--map-openings)"
                  strokeWidth="1.2"
                />
              </svg>
              <span className="legend-txt">
                门（开启弧） <em>{nDoor}</em>
              </span>
            </div>
          )}
          {(full || nWindow > 0) && (
            <div className="legend-row">
              <svg width="22" height="12" aria-hidden>
                <line x1="1" y1="6" x2="21" y2="6" stroke={C_WALL_FACE} strokeWidth="4" />
                <line x1="4" y1="4.5" x2="18" y2="4.5" stroke="var(--map-glass)" strokeWidth="1" />
                <line x1="4" y1="7.5" x2="18" y2="7.5" stroke="var(--map-glass)" strokeWidth="1" />
              </svg>
              <span className="legend-txt">
                窗（双线玻璃，不可通行） <em>{nWindow}</em>
              </span>
            </div>
          )}
          <div className="legend-sec">连接体通行口径</div>
          <div className="legend-row">
            <svg width="22" height="12" aria-hidden>
              <circle cx="11" cy="6" r="4" fill="var(--map-connectors)" />
            </svg>
            <span className="legend-txt">
              已核验可通行 <em>{stateCounts.verified}</em>
            </span>
          </div>
          <div className="legend-row">
            <svg width="22" height="12" aria-hidden>
              <circle
                cx="11"
                cy="6"
                r="4"
                fill="var(--map-openings)"
                strokeDasharray="1.6 1.2"
                stroke="var(--map-openings)"
              />
            </svg>
            <span className="legend-txt">
              候选连接，现场通行未核验 <em>{stateCounts.candidate}</em>
            </span>
          </div>
          {(full || stateCounts.impassable > 0) && (
            <div className="legend-row">
              <svg width="22" height="12" aria-hidden>
                <circle cx="11" cy="6" r="4" fill="var(--map-impassable)" />
              </svg>
              <span className="legend-txt">
                明确不可通行 <em>{stateCounts.impassable}</em>
              </span>
            </div>
          )}
          {(full || stateCounts.unknown > 0) && (
            <div className="legend-row">
              <svg width="22" height="12" aria-hidden>
                <circle
                  cx="11"
                  cy="6"
                  r="4"
                  fill="var(--map-unknown)"
                  strokeDasharray="1.6 1.2"
                  stroke="var(--map-unknown)"
                />
              </svg>
              <span className="legend-txt">
                通行条件未知 <em>{stateCounts.unknown}</em>
              </span>
            </div>
          )}
          <button
            type="button"
            className="legend-more"
            aria-expanded={full}
            onClick={() => setFull((v) => !v)}
          >
            {full ? "收起完整图例" : "完整图例"}
          </button>
          <div className="legend-note">
            虚线边框 = 图纸推导、未人工核验；无比例尺时不输出真实米制距离。
          </div>
        </div>
      )}
    </div>
  );
}

/* ==================== 门窗符号 ==================== */

/** 开口是否落在该墙上（与后端局部墙边契约一致，优先用 wall_id）。 */
function belongs(o: Opening, w: Wall): boolean {
  return openingBelongsToWall(o, w);
}

/**
 * 专业门窗符号：
 * - 门：墙体在洞口处挖空，画门扇线 + 90° 开启弧线（CAD 平面读法）。
 * - 窗：墙体挖空后画双线玻璃（四条平行线中的内侧两条）。
 * 坐标全部在世界系内，线宽按 1/scale 保持屏幕恒定粗细。
 */
function OpeningSymbol({
  ow,
  kind,
  scale,
  emphasized,
  color,
}: {
  ow: OpeningOnWall;
  kind: string;
  scale: number;
  emphasized: boolean;
  color: string;
}) {
  const { axis, lo, hi, cross, thickness } = ow;
  const width = Math.max(hi - lo, 0.5);
  const t = Math.max(thickness, 1);
  const sw = (emphasized ? 1.6 : 0.9) / scale;
  const half = t / 2;

  // 世界坐标：沿墙轴 a、垂直轴 b
  const pt = (a: number, b: number): Point => (axis === "H" ? { x: a, y: b } : { x: b, y: a });
  const S = (p: Point) => `${p.x.toFixed(2)},${p.y.toFixed(2)}`;

  // 挖空墙体（用画布底色覆盖，形成真实缺口）
  const gap = (() => {
    const p1 = pt(lo, cross - half);
    const p2 = pt(hi, cross - half);
    const p3 = pt(hi, cross + half);
    const p4 = pt(lo, cross + half);
    return `M${S(p1)} L${S(p2)} L${S(p3)} L${S(p4)} Z`;
  })();

  if (kind === "window") {
    const inset = half * 0.45;
    const l1 = pt(lo, cross - inset);
    const l2 = pt(hi, cross - inset);
    const l3 = pt(lo, cross + inset);
    const l4 = pt(hi, cross + inset);
    const jamb1 = pt(lo, cross - half);
    const jamb2 = pt(lo, cross + half);
    const jamb3 = pt(hi, cross - half);
    const jamb4 = pt(hi, cross + half);
    return (
      <g>
        <path d={gap} fill={CANVAS_BG} stroke="none" />
        <path
          d={`M${S(l1)} L${S(l2)} M${S(l3)} L${S(l4)}`}
          stroke={color}
          strokeWidth={sw}
          fill="none"
        />
        <path
          d={`M${S(jamb1)} L${S(jamb2)} M${S(jamb3)} L${S(jamb4)}`}
          stroke={color}
          strokeWidth={sw}
          fill="none"
        />
      </g>
    );
  }

  // 门 / 其他开口：挖空 + 门扇 + 开启弧
  const hinge = pt(lo, cross - half);
  const closed = pt(lo, cross + half);
  const open = pt(lo + width, cross - half);
  const arcMid = pt(lo + width * 0.7071, cross - half + width * 0.7071);
  const sweep = axis === "H" ? 1 : 0;
  return (
    <g>
      <path d={gap} fill={CANVAS_BG} stroke="none" />
      <path
        d={`M${S(hinge)} L${S(open)}`}
        stroke={color}
        strokeWidth={sw * 1.3}
        fill="none"
        strokeLinecap="round"
      />
      <path
        d={`M${S(open)} Q${S(arcMid)} ${S(closed)}`}
        stroke={color}
        strokeWidth={sw}
        strokeOpacity={0.75}
        fill="none"
        // 用两段圆弧近似四分之一圆，保证 H/V 墙都朝室内一侧开启
        data-sweep={sweep}
      />
      <path
        d={`M${S(pt(lo, cross - half))} L${S(pt(lo, cross + half))} M${S(pt(hi, cross - half))} L${S(pt(hi, cross + half))}`}
        stroke={color}
        strokeWidth={sw}
        fill="none"
      />
    </g>
  );
}

/** 门洞上的核验徽标：实线绿 = 已核验可通行，虚线琥珀 = 图纸候选连通（未人工核验）。 */
function VerificationBadge({
  ow,
  scale,
  conn,
}: {
  position: Point;
  ow: OpeningOnWall;
  scale: number;
  conn: Connector;
}) {
  const state = connectorDisplayState(conn);
  const r = 3.2 / scale;
  const c = {
    x: ow.axis === "H" ? (ow.lo + ow.hi) / 2 : ow.cross + ow.thickness,
    y: ow.axis === "H" ? ow.cross - ow.thickness : (ow.lo + ow.hi) / 2,
  };
  const color = CONNECTOR_STATE_COLORS[state];
  return (
    <circle
      cx={c.x}
      cy={c.y}
      r={r}
      fill={color}
      fillOpacity={0.9}
      stroke={CANVAS_BG}
      strokeWidth={0.6 / scale}
      strokeDasharray={state === "verified" ? undefined : `${1.6 / scale} ${1.2 / scale}`}
      pointerEvents="none"
    >
      <title>{CONNECTOR_STATE_CN[state]}</title>
    </circle>
  );
}

/* ==================== 设施语义图标 ==================== */

const FACILITY_COLORS: Record<string, string> = {
  elevator: "#ec4899",
  stair: "#ef4444",
  ramp: "#f97316",
  toilet: "#06b6d4",
  accessible_toilet: "#14b8a6",
  service_desk: "#a78bfa",
  entrance: "#22c55e",
  exit: "#84cc16",
  seat: "#60a5fa",
  unknown: "#94a3b8",
};

/**
 * 设施用语义图标而非统一圆点：每个 kind 有可辨识形状，
 * 图标在世界系内按 1/scale 绘制，缩放时保持屏幕尺寸恒定。
 */
function FacilityGlyph({
  facility,
  scale,
  selected,
  onSelect,
}: {
  facility: Facility;
  scale: number;
  selected: boolean;
  onSelect: () => void;
}) {
  const s = 9 / scale; // 图标边长（世界单位）
  const { x, y } = facility.position;
  const color = FACILITY_COLORS[facility.kind] ?? FACILITY_COLORS.unknown;
  const sw = 1.3 / scale;
  const h = s / 2;
  const k = facility.kind;

  let glyph: React.ReactNode;
  if (k === "elevator") {
    glyph = (
      <>
        <rect x={-h} y={-h} width={s} height={s} rx={s * 0.15} fill="none" stroke={color} strokeWidth={sw} />
        <path d={`M${-h * 0.45},${h * 0.35} L0,${-h * 0.35} L${h * 0.45},${h * 0.35}`} fill="none" stroke={color} strokeWidth={sw} />
      </>
    );
  } else if (k === "stair") {
    glyph = (
      <path
        d={`M${-h},${h} L${-h},${h / 3} L${-h / 3},${h / 3} L${-h / 3},${-h / 3} L${h / 3},${-h / 3} L${h / 3},${-h} L${h},${-h}`}
        fill="none"
        stroke={color}
        strokeWidth={sw}
      />
    );
  } else if (k === "ramp") {
    glyph = (
      <>
        <path d={`M${-h},${h * 0.7} L${h},${-h * 0.7}`} stroke={color} strokeWidth={sw * 1.4} fill="none" />
        <path d={`M${-h},${h * 0.7} L${-h},${h}`} stroke={color} strokeWidth={sw} fill="none" />
      </>
    );
  } else if (k === "toilet" || k === "accessible_toilet") {
    glyph = (
      <>
        <circle cx={0} cy={-h * 0.55} r={h * 0.3} fill={color} />
        <path d={`M${-h * 0.45},${h} L0,${-h * 0.15} L${h * 0.45},${h}`} fill="none" stroke={color} strokeWidth={sw} />
        {k === "accessible_toilet" && (
          <circle cx={0} cy={h * 0.35} r={h * 0.55} fill="none" stroke={color} strokeWidth={sw} />
        )}
      </>
    );
  } else if (k === "service_desk") {
    glyph = (
      <>
        <rect x={-h} y={-h * 0.4} width={s} height={h * 0.9} fill="none" stroke={color} strokeWidth={sw} />
        <path d={`M${-h},${-h * 0.4} L0,${-h} L${h},${-h * 0.4}`} fill="none" stroke={color} strokeWidth={sw} />
      </>
    );
  } else if (k === "entrance" || k === "exit") {
    const dir = k === "entrance" ? 1 : -1;
    glyph = (
      <>
        <path d={`M${-h * 0.2},${-h} L${-h * 0.2},${h}`} stroke={color} strokeWidth={sw * 1.3} fill="none" />
        <path
          d={`M${-h * 0.9},${0} L${h * 0.7 * dir},${0} M${h * 0.2 * dir},${-h * 0.4} L${h * 0.7 * dir},${0} L${h * 0.2 * dir},${h * 0.4}`}
          stroke={color}
          strokeWidth={sw}
          fill="none"
        />
      </>
    );
  } else if (k === "seat") {
    glyph = (
      <>
        <path d={`M${-h * 0.6},${-h} L${-h * 0.6},${h * 0.4} L${h * 0.6},${h * 0.4}`} fill="none" stroke={color} strokeWidth={sw} />
        <path d={`M${-h * 0.6},${h} L${-h * 0.6},${h * 0.4}`} stroke={color} strokeWidth={sw} fill="none" />
      </>
    );
  } else {
    glyph = <circle cx={0} cy={0} r={h * 0.6} fill="none" stroke={color} strokeWidth={sw} />;
  }

  return (
    <g
      transform={`translate(${x},${y})`}
      className="svg-facility"
      onPointerDown={(e) => {
        e.stopPropagation();
        onSelect();
      }}
    >
      {selected && (
        <rect x={-h * 1.5} y={-h * 1.5} width={h * 3} height={h * 3} fill="none" stroke={C_SELECT} strokeWidth={1.2 / scale} />
      )}
      <rect x={-h} y={-h} width={s} height={s} fill={CANVAS_BG} fillOpacity={0.72} rx={s * 0.15} />
      {glyph}
    </g>
  );
}

/* ==================== 注记避让 ==================== */

function SpaceLabels({
  doc,
  spaceFill,
  labels,
  scale,
}: {
  doc: MapDocument;
  spaceFill: Record<string, string>;
  labels: Record<string, string>;
  scale: number;
}) {
  const fs = 11.5 / scale;
  const items = useMemo(() => {
    // 面积大的空间优先占位，小房间退让
    return doc.spaces
      .map((s) => ({ s, c: centroid(s.geometry.points), b: bboxOf(s.geometry.points) }))
      .sort(
        (a, b) =>
          (b.b.maxX - b.b.minX) * (b.b.maxY - b.b.minY) -
          (a.b.maxX - a.b.minX) * (a.b.maxY - a.b.minY),
      );
  }, [doc]);

  const placed: LabelBox[] = [];
  const out: { id: string; x: number; y: number; lines: string[]; color: string }[] = [];
  for (const { s, c } of items) {
    const text = labelOf(labels, s.id, s.name);
    // 长名称折成两行，避免横向挤压相邻注记
    const lines = wrapLabel(text, 8);
    const w = Math.max(...lines.map((l) => textWidth(l))) * fs;
    const h = fs * 1.35 * lines.length;
    const box = placeLabel(c.x, c.y, w, h, placed, fs * 3);
    placed.push(box);
    out.push({ id: s.id, x: box.x + w / 2, y: box.y + fs, lines, color: spaceFill[s.id] });
  }

  return (
    <g pointerEvents="none">
      {out.map((l) => {
        const w = Math.max(...l.lines.map((t) => textWidth(t))) * fs;
        return (
          <g key={l.id}>
            <rect
              x={l.x - w * 0.5 - fs * 0.3}
              y={l.y - fs * 1.1}
              width={w + fs * 0.6}
              height={fs * 1.45 * l.lines.length}
              rx={fs * 0.25}
              fill={CANVAS_BG}
              fillOpacity={0.82}
              stroke={l.color}
              strokeOpacity={0.5}
              strokeWidth={0.6 / scale}
            />
            {l.lines.map((line, i) => (
              <text
                key={i}
                x={l.x}
                y={l.y + i * fs * 1.35}
                textAnchor="middle"
                fontSize={fs}
                fontWeight={600}
                fill={C_LABEL_TEXT}
                stroke="none"
                style={{ paintOrder: "stroke" }}
              >
                {line}
              </text>
            ))}
          </g>
        );
      })}
    </g>
  );
}

/** 长注记折行：超过 maxChars 个全角宽度时按中点断开。 */
function wrapLabel(text: string, maxChars = 8): string[] {
  if (textWidth(text) <= maxChars) return [text];
  const mid = Math.ceil(text.length / 2);
  return [text.slice(0, mid), text.slice(mid)];
}


/** 估算字符串宽度（CJK 按全角、其余按半角）。 */
function textWidth(s: string): number {
  let w = 0;
  for (const ch of s) w += ch.charCodeAt(0) > 0x2e80 ? 1 : 0.56;
  return w;
}

/* ==================== 顶点手柄 ==================== */

function VertexHandles({
  selection,
  doc,
  view,
  points,
  activeIndex,
  onStartVertex,
}: {
  selection: Selection;
  doc: MapDocument;
  view: View;
  points: Point[];
  /** 键盘当前顶点（V/Shift+V 切换）；-1 表示未进入键盘顶点编辑。 */
  activeIndex: number;
  onStartVertex: (e: React.PointerEvent, sel: Selection, idx: number, pts: Point[]) => void;
}) {
  void doc;
  const r = 5 / view.scale;
  return (
    <>
      {points.map((p, i) => (
        <rect
          key={`v${i}`}
          className="vtx"
          x={p.x - r / 2}
          y={p.y - r / 2}
          width={r}
          height={r}
          fill={i === activeIndex ? "var(--map-vtx-active)" : "var(--accent)"}
          stroke={CANVAS_BG}
          strokeWidth={(i === activeIndex ? 2 : 1) / view.scale}
          onPointerDown={(e) => onStartVertex(e, selection, i, points)}
        />
      ))}
    </>
  );
}
