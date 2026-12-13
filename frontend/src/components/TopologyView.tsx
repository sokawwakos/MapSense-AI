import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MapDocument, Selection, TopologyNode, TopologyPayload } from "../lib/types";
import { assignSpaceColors, contentBBox } from "../lib/geometry";
import { buildSpaceLabels, kindCn, labelOf } from "../lib/labels";
import {
  CONNECTOR_STATE_CN,
  CONNECTOR_STATE_COLORS,
  connectorDisplayState,
} from "../lib/connector";
import { indexOfSelection, mapKeyAction } from "../lib/keyboardNav";
import KbdHelp, { type KbdGroup } from "./KbdHelp";
import { isNarrowViewport } from "../lib/viewport";

/** 拓扑视图快捷键（08 规范：分组键帽，替代常驻长提示串）。 */
const TOPO_KBD_GROUPS: KbdGroup[] = [
  {
    title: "视图",
    items: [
      { keys: "方向键", desc: "平移画布" },
      { keys: "+ / −", desc: "放大 / 缩小" },
      { keys: "滚轮", desc: "以指针为中心缩放" },
      { keys: "拖拽", desc: "平移画布（触屏单指拖动）" },
    ],
  },
  {
    title: "选择",
    items: [
      { keys: "N / P", desc: "下一个 / 上一个空间" },
      { keys: "Home / End", desc: "首个 / 末个空间" },
      { keys: "Tab", desc: "逐个聚焦节点与连线" },
      { keys: "Enter / 空格", desc: "选中或取消" },
      { keys: "Esc", desc: "取消选择" },
    ],
  },
];

interface Props {
  doc: MapDocument;
  topo: TopologyPayload | null;
  selection: Selection | null;
  onSelect: (sel: Selection | null) => void;
  /** 路径查询命中的空间/连接体。 */
  pathSpaces: string[];
  pathConnectors: string[];
  /** 是否叠加显示"共墙相邻但无门洞"的关系（红线：相邻≠可通行）。 */
  showAdjacentOnly: boolean;
}

interface View {
  scale: number;
  tx: number;
  ty: number;
}

/**
 * 空间拓扑图：节点=空间单元（位于其真实质心，便于与二维视图对照），
 * 边=连接体（位于门洞真实位置）。共墙相邻但无门洞的空间对以极淡虚线显示，
 * 明确表达「相邻但不可通行」，不与真正的连通边混淆。
 */
export default function TopologyView({
  doc,
  topo,
  selection,
  onSelect,
  pathSpaces,
  pathConnectors,
  showAdjacentOnly,
}: Props) {
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [size, setSize] = useState({ w: 800, h: 600 });
  const [view, setView] = useState<View>({ scale: 1, tx: 0, ty: 0 });
  /* F10：图例可收起；展开时为它预留右侧边距，避免压住节点。
     窄屏默认收起，避免图例越出地图区遮挡内容。 */
  const [legendOpen, setLegendOpen] = useState(() => !isNarrowViewport());
  const [kbdOpen, setKbdOpen] = useState(false);
  const fittedFor = useRef("");
  const bb = useMemo(() => contentBBox(doc), [doc]);
  const spaceFill = useMemo(() => assignSpaceColors(doc.spaces), [doc]);
  /** 可读名称：与二维/三维同源，杜绝把 B02F2-sp-r005 这类内部 id 当标签。 */
  const spaceLabels = useMemo(() => buildSpaceLabels(doc.spaces), [doc]);

  const fit = useCallback((): View => {
    const w = bb.maxX - bb.minX || 1;
    const h = bb.maxY - bb.minY || 1;
    const pad = 70;
    const padRight = legendOpen ? pad + 190 : pad;
    const scale = Math.min(
      (size.w - pad - padRight) / w,
      (size.h - pad * 2) / h,
    );
    return {
      scale,
      tx: (pad + padRight + (size.w - pad - padRight - w * scale) / 2) - bb.minX * scale,
      ty: (size.h - h * scale) / 2 - bb.minY * scale,
    };
  }, [bb, size.w, size.h, legendOpen]);

  const viewKey = `${doc.id}:${size.w}x${size.h}:${legendOpen ? "lg" : "no"}`;
  if (size.w > 10 && fittedFor.current !== viewKey) {
    fittedFor.current = viewKey;
    queueMicrotask(() => setView(fit()));
  }

  useEffect(() => {
    const el = svgRef.current?.parentElement;
    if (!el) return;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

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

  const dragRef = useRef<{ start: { x: number; y: number }; view: View } | null>(null);
  const pointersRef = useRef(new Map<number, { x: number; y: number }>());
  const pinchRef = useRef<{ dist: number; scale: number; cx: number; cy: number; tx: number; ty: number } | null>(null);
  const viewRef = useRef(view);
  viewRef.current = view;
  useEffect(() => {
    const onMove = (e: PointerEvent) => {
      if (e.pointerType === "touch" && pointersRef.current.has(e.pointerId)) {
        pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
        const pin = pinchRef.current;
        if (!pin || pointersRef.current.size < 2) return;
        const [p, q] = [...pointersRef.current.values()];
        const d = Math.hypot(p.x - q.x, p.y - q.y);
        const scale = Math.min(Math.max((pin.scale * d) / (pin.dist || 1), 0.05), 60);
        const f = scale / pin.scale;
        setView({
          scale,
          tx: pin.cx - (pin.cx - pin.tx) * f,
          ty: pin.cy - (pin.cy - pin.ty) * f,
        });
        return;
      }
      const d = dragRef.current;
      if (!d) return;
      setView({
        scale: d.view.scale,
        tx: d.view.tx + (e.clientX - d.start.x),
        ty: d.view.ty + (e.clientY - d.start.y),
      });
    };
    const onUp = (e: PointerEvent) => {
      pointersRef.current.delete(e.pointerId);
      if (pointersRef.current.size < 2) pinchRef.current = null;
      dragRef.current = null;
    };
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    return () => {
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
  }, []);

  /* 触控（08 规范 T01/T02）：单指拖动平移（既有），双指捏合缩放。 */
  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const onDown = (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pointersRef.current.size !== 2) return;
      dragRef.current = null;
      const [p, q] = [...pointersRef.current.values()];
      const r = svg.getBoundingClientRect();
      const v = viewRef.current;
      pinchRef.current = {
        dist: Math.hypot(p.x - q.x, p.y - q.y),
        scale: v.scale,
        cx: (p.x + q.x) / 2 - r.left,
        cy: (p.y + q.y) / 2 - r.top,
        tx: v.tx,
        ty: v.ty,
      };
    };
    svg.addEventListener("pointerdown", onDown);
    return () => svg.removeEventListener("pointerdown", onDown);
  }, []);

  const nodeById = useMemo(() => {
    const m = new Map<string, TopologyNode>();
    for (const n of topo?.nodes ?? []) m.set(n.id, n);
    return m;
  }, [topo]);

  /**
   * 选中空间时高亮与之相连的边及邻居；选中连接体时高亮该边及其两端空间。
   * focus 为「焦点集合」，非焦点元素淡出，实现地图↔拓扑双向联动。
   */
  const active = useMemo(() => {
    const selSpace = selection?.type === "space" ? selection.id : null;
    const selConn = selection?.type === "connector" ? selection.id : null;
    const focus = new Set<string>();
    const edges = topo?.edges ?? [];
    if (selSpace) {
      focus.add(selSpace);
      for (const e of edges) {
        if (e.from === selSpace) focus.add(e.to);
        if (e.to === selSpace) focus.add(e.from);
      }
    } else if (selConn) {
      const e = edges.find((x) => x.id === selConn);
      if (e) {
        focus.add(e.from);
        focus.add(e.to);
      }
    }
    return { selSpace, selConn, focus };
  }, [selection, topo]);

  const pathSpaceSet = useMemo(() => new Set(pathSpaces), [pathSpaces]);
  const pathConnSet = useMemo(() => new Set(pathConnectors), [pathConnectors]);
  const isolated = useMemo(
    () => new Set((topo?.isolated_spaces ?? []).map((s) => s.id)),
    [topo]
  );

  /** 邻接但不可通行的空间对（去重、排除已有连接体的对）。 */
  const adjacentOnly = useMemo(() => {
    if (!topo || !showAdjacentOnly) return [];
    const out: { from: string; to: string; shared: number }[] = [];
    for (const fl of topo.adjacency) {
      for (const p of fl.pairs) {
        if (p.relation !== "adjacent_only") continue;
        out.push({ from: p.from, to: p.to, shared: p.shared_boundary });
      }
    }
    return out;
  }, [topo, showAdjacentOnly]);

  if (!topo) {
    return <div style={{ padding: 40, color: "var(--text-2)" }}>正在计算空间拓扑…</div>;
  }

  const nodeR = 16 / view.scale;
  const dim = (id: string) => active.focus.size > 0 && !active.focus.has(id);

  /** F10：键盘平移/缩放（与二维视图同一套键位）。 */
  const onTopoKeyDown = (e: React.KeyboardEvent) => {
    const act = mapKeyAction(e, {
      count: topo.nodes.length,
      index: indexOfSelection(
        topo.nodes.map((n) => ({ type: "space" as const, id: n.id })),
        selection,
      ),
    });
    if (!act.handled) return;
    e.preventDefault();
    if (act.pan) {
      setView((v) => ({ ...v, tx: v.tx - act.pan!.dx, ty: v.ty - act.pan!.dy }));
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
      return;
    }
    if (act.step != null) {
      onSelect(act.step < 0 ? null : { type: "space", id: topo.nodes[act.step].id });
    }
  };

  /** 工具栏缩放：以视口中心为基准，与 +/− 键完全一致。 */
  const zoomBy = (k: number) => {
    const cx = size.w / 2;
    const cy = size.h / 2;
    setView((v) => {
      const scale = Math.min(Math.max(v.scale * k, 0.05), 60);
      const f = scale / v.scale;
      return { scale, tx: cx - (cx - v.tx) * f, ty: cy - (cy - v.ty) * f };
    });
  };

  /** 节点/边自身的键盘选择（Enter/空格 = 与点选完全等价）。 */
  const kbdSelect = (sel: Selection) => (e: React.KeyboardEvent) => {
    if (e.key !== "Enter" && e.key !== " " && e.key !== "Spacebar") return;
    e.preventDefault();
    e.stopPropagation();
    onSelect(selection?.type === sel.type && selection.id === sel.id ? null : sel);
  };

  return (
    <>
      <svg
        ref={svgRef}
        role="application"
        aria-label="空间拓扑图"
        aria-describedby="topo-kbd-hint"
        tabIndex={0}
        onKeyDown={onTopoKeyDown}
        style={{ touchAction: "none", cursor: "grab" }}
        onPointerDown={(e) => {
          if (e.button !== 0) return;
          dragRef.current = { start: { x: e.clientX, y: e.clientY }, view };
        }}
      >
        <rect width="100%" height="100%" fill="var(--map-canvas)" />
        <g transform={`translate(${view.tx},${view.ty}) scale(${view.scale})`}>
          {/* 共墙相邻但无门洞：极淡虚线，明确"不可通行" */}
          {adjacentOnly.map((p) => {
            const a = nodeById.get(p.from);
            const b = nodeById.get(p.to);
            if (!a || !b) return null;
            if (dim(p.from) && dim(p.to)) return null;
            return (
              <line
                key={`adj-${p.from}-${p.to}`}
                x1={a.centroid.x}
                y1={a.centroid.y}
                x2={b.centroid.x}
                y2={b.centroid.y}
                stroke="var(--map-wall)"
                strokeOpacity={0.5}
                strokeWidth={1 / view.scale}
                strokeDasharray={`${2 / view.scale} ${4 / view.scale}`}
              />
            );
          })}

          {/* 连接体边 */}
          {topo.edges.map((e) => {
            const a = nodeById.get(e.from);
            const b = nodeById.get(e.to);
            if (!a || !b) return null;
            const onPath = pathConnSet.has(e.id);
            const selEdge = selection?.type === "connector" && selection.id === e.id;
            const activeEdge =
              active.selSpace != null && (e.from === active.selSpace || e.to === active.selSpace);
            const faded =
              active.focus.size > 0 &&
              !active.focus.has(e.from) &&
              !active.focus.has(e.to) &&
              !onPath &&
              !selEdge;
            const edgeState = connectorDisplayState(e);
            const color = onPath ? "var(--map-onpath)" : CONNECTOR_STATE_COLORS[edgeState];
            const mx = (a.centroid.x + b.centroid.x) / 2;
            const my = (a.centroid.y + b.centroid.y) / 2;
            // 有门洞位置时边经过门洞（真实空间证据），否则退化为直线
            const mid = e.position ?? { x: mx, y: my };
            return (
              <g
                key={e.id}
                opacity={faded ? 0.45 : 1}
                style={{ cursor: "pointer" }}
                role="button"
                tabIndex={0}
                aria-label={`连接体 ${e.id}，连接 ${labelOf(spaceLabels, e.from)} 与 ${labelOf(spaceLabels, e.to)}，通行口径 ${CONNECTOR_STATE_CN[edgeState]}`}
                aria-pressed={selEdge}
                onKeyDown={kbdSelect({ type: "connector", id: e.id })}
                onPointerDown={(ev) => {
                  ev.stopPropagation();
                  onSelect(
                    selection?.type === "connector" && selection.id === e.id
                      ? null
                      : { type: "connector", id: e.id }
                  );
                }}
              >
                {/* 命中加宽：细线难以点选，透明粗线只用于拾取 */}
                <path
                  d={`M${a.centroid.x},${a.centroid.y} Q${mid.x},${mid.y} ${b.centroid.x},${b.centroid.y}`}
                  fill="none"
                  stroke="transparent"
                  strokeWidth={14 / view.scale}
                />
                <path
                  d={`M${a.centroid.x},${a.centroid.y} Q${mid.x},${mid.y} ${b.centroid.x},${b.centroid.y}`}
                  fill="none"
                  stroke={color}
                  strokeWidth={(onPath ? 3.4 : selEdge || activeEdge ? 2.8 : 1.8) / view.scale}
                  strokeDasharray={
                    edgeState === "verified" ? undefined : `${5 / view.scale} ${3 / view.scale}`
                  }
                />
                {e.position && (
                  <rect
                    x={mid.x - 3 / view.scale}
                    y={mid.y - 3 / view.scale}
                    width={6 / view.scale}
                    height={6 / view.scale}
                    transform={`rotate(45 ${mid.x} ${mid.y})`}
                    fill="var(--map-canvas)"
                    stroke={color}
                    strokeWidth={1.4 / view.scale}
                  />
                )}
                <title>
                  {`${labelOf(spaceLabels, e.from)} ↔ ${labelOf(spaceLabels, e.to)}\n连接体：${e.id} · ${kindCn(e.kind)}\n通行口径：${CONNECTOR_STATE_CN[edgeState]}\n${e.note}`}
                </title>
              </g>
            );
          })}

          {/* 节点 */}
          {topo.nodes.map((n) => {
            const sel = selection?.type === "space" && selection.id === n.id;
            const onPath = pathSpaceSet.has(n.id);
            const iso = isolated.has(n.id);
            const color = spaceFill[n.id] ?? "var(--map-unknown)";
            const r = nodeR * (onPath ? 1.25 : 1);
            return (
              <g
                key={n.id}
                opacity={dim(n.id) ? 0.55 : 1}
                style={{ cursor: "pointer" }}
                role="button"
                tabIndex={0}
                aria-label={`空间节点 ${labelOf(spaceLabels, n.id, n.name)}，${kindCn(n.kind)}，连接度 ${n.degree}${iso ? "，孤立空间" : ""}`}
                aria-pressed={sel}
                onKeyDown={kbdSelect({ type: "space", id: n.id })}
                onPointerDown={(e) => {
                  e.stopPropagation();
                  onSelect(sel ? null : { type: "space", id: n.id });
                }}
              >
                {(sel || onPath) && (
                  <circle
                    cx={n.centroid.x}
                    cy={n.centroid.y}
                    r={r * 1.5}
                    fill="none"
                    stroke={onPath ? "var(--map-onpath)" : "var(--map-select)"}
                    strokeWidth={1.6 / view.scale}
                  />
                )}
                <circle
                  cx={n.centroid.x}
                  cy={n.centroid.y}
                  r={r}
                  fill={color}
                  fillOpacity={0.9}
                  stroke={iso ? "var(--err)" : "var(--map-canvas)"}
                  strokeWidth={(iso ? 3 : 1.6) / view.scale}
                  strokeDasharray={
                    n.verification === "verified" || n.verification === "manual"
                      ? undefined
                      : `${3 / view.scale} ${2 / view.scale}`
                  }
                />
                <text
                  x={n.centroid.x}
                  y={n.centroid.y + r * 1.9}
                  textAnchor="middle"
                  fontSize={11 / view.scale}
                  fill={iso ? "var(--err-ink)" : "var(--map-label-text)"}
                  stroke="var(--map-canvas)"
                  strokeWidth={2.5 / view.scale}
                  paintOrder="stroke"
                >
                  {labelOf(spaceLabels, n.id, n.name)}
                </text>
                <text
                  x={n.centroid.x}
                  y={n.centroid.y + 3.5 / view.scale}
                  textAnchor="middle"
                  fontSize={10 / view.scale}
                  fill="var(--map-canvas)"
                  fontWeight={700}
                >
                  {n.degree}
                </text>
                <title>
                  {`${labelOf(spaceLabels, n.id, n.name)}（${kindCn(n.kind)}）\n连接度：${n.degree}${iso ? "\n⚠ 孤立空间：无任何已判定连接体" : ""}`}
                </title>
              </g>
            );
          })}
        </g>
      </svg>

      {/* 视图工具栏：缩放 / 适配 / 快捷键（与二维视图同一入口） */}
      <div className="map-tools" role="toolbar" aria-label="拓扑视图工具">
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
          aria-expanded={kbdOpen}
          title="快捷键"
          aria-label="快捷键帮助"
        >
          ?
        </button>
      </div>
      {kbdOpen && <KbdHelp groups={TOPO_KBD_GROUPS} onClose={() => setKbdOpen(false)} />}

      <div className="ws-strip" id="topo-kbd-hint">
        <span className="strip-risk">图纸候选关系，现场通行未核验。</span>
        <button type="button" onClick={() => setKbdOpen((v) => !v)}>
          操作帮助
        </button>
      </div>

      <div className="topo-legend">
        <button
          className="lg-toggle"
          onClick={() => setLegendOpen((v) => !v)}
          aria-expanded={legendOpen}
        >
          拓扑图例 {legendOpen ? "（收起）" : "（展开）"}
        </button>
        {legendOpen && (
          <>
            <LegendRow color="var(--map-connectors)" label="已核验可通行（实线）" width={2} />
            <LegendRow color="var(--map-openings)" label="图纸候选连通、未经人工核验（虚线）" dashed width={2} />
            <LegendRow color="var(--map-impassable)" label="明确不可通行（虚线）" dashed width={2} />
            <LegendRow color="var(--map-unknown)" label="通行条件未知（虚线）" dashed width={2} />
            <LegendRow color="var(--map-onpath)" label="当前路径（加粗实线）" width={3.4} />
            <LegendRow color="var(--map-wall)" label="共墙相邻但无门洞（不可通行）" dashed width={1} />
            <LegendRow color="var(--err)" label="孤立空间（红圈）" ring />
            <div className="lg-note">
              节点内数字 = 连接度。候选连通只证明图纸上有门洞，不等于现场可通行。
              {!topo.has_scale && " 无比例尺：不表达米制距离。"}
            </div>
          </>
        )}
      </div>
    </>
  );
}

function LegendRow({
  color,
  label,
  dashed,
  ring,
  width,
}: {
  color: string;
  label: string;
  dashed?: boolean;
  ring?: boolean;
  width?: number;
}) {
  return (
    <div className="lg-row">
      {ring ? (
        <span className="lg-dot" style={{ borderColor: color }} />
      ) : (
        /* F10：图例用与地图完全相同的颜色 / dash / 线宽渲染，
           不再依赖 currentColor（旧写法所有线都显示成同一灰色）。 */
        <svg className="lg-swatch" width={26} height={10} aria-hidden>
          <line
            x1="1"
            y1="5"
            x2="25"
            y2="5"
            stroke={color}
            strokeWidth={width ?? 2}
            strokeDasharray={dashed ? "4 3" : undefined}
          />
        </svg>
      )}
      <span>{label}</span>
    </div>
  );
}
