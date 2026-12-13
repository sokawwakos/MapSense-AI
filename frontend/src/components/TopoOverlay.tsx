import { useMemo } from "react";
import type { MapDocument, Selection, TopologyNode, TopologyPayload } from "../lib/types";
import { buildSpaceLabels, kindCn, labelOf } from "../lib/labels";
import {
  CONNECTOR_STATE_CN,
  CONNECTOR_STATE_COLORS,
  connectorDisplayState,
} from "../lib/connector";

interface Props {
  doc: MapDocument;
  topo: TopologyPayload | null;
  selection: Selection | null;
  onSelect: (sel: Selection | null) => void;
  pathSpaces: string[];
  pathConnectors: string[];
  /** 共墙相邻但无门洞（相邻≠可通行） */
  showAdjacentOnly: boolean;
  /** 当前缩放，用于保持符号屏幕尺寸恒定 */
  scale: number;
}

/**
 * P03 双视图之「地图叠加拓扑」（S2-05）。
 *
 * 与独立网络视图（TopologyView）共用同一份 topo 数据与同一套配色口径，
 * 但绘制在二维地图的真实坐标系里：节点落在空间真实质心、边经过门洞真实位置，
 * 因此「叠加态」看的是拓扑与平面图的对应关系，「独立态」看的是纯网络结构。
 * 选中状态与地图共享 selection，所以点地图节点=点拓扑节点，双向联动天然成立。
 */
export default function TopoOverlay({
  doc,
  topo,
  selection,
  onSelect,
  pathSpaces,
  pathConnectors,
  showAdjacentOnly,
  scale,
}: Props) {
  const spaceLabels = useMemo(() => buildSpaceLabels(doc.spaces), [doc]);
  const nodeById = useMemo(() => {
    const m = new Map<string, TopologyNode>();
    for (const n of topo?.nodes ?? []) m.set(n.id, n);
    return m;
  }, [topo]);
  const edges = topo?.edges ?? [];

  /** 焦点集合：选中空间→含邻居；选中连接体→含两端。 */
  const active = useMemo(() => {
    const selSpace = selection?.type === "space" ? selection.id : null;
    const selConn = selection?.type === "connector" ? selection.id : null;
    const focus = new Set<string>();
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
  }, [selection, edges]);

  const pathSpaceSet = useMemo(() => new Set(pathSpaces), [pathSpaces]);
  const pathConnSet = useMemo(() => new Set(pathConnectors), [pathConnectors]);
  const isolated = useMemo(
    () => new Set((topo?.isolated_spaces ?? []).map((s) => s.id)),
    [topo],
  );

  const adjacentOnly = useMemo(() => {
    if (!topo || !showAdjacentOnly) return [];
    const out: { from: string; to: string }[] = [];
    for (const fl of topo.adjacency) {
      for (const p of fl.pairs) {
        if (p.relation !== "adjacent_only") continue;
        out.push({ from: p.from, to: p.to });
      }
    }
    return out;
  }, [topo, showAdjacentOnly]);

  if (!topo || topo.nodes.length === 0) return null;

  const nodeR = 11 / scale;
  const dim = (id: string) => active.focus.size > 0 && !active.focus.has(id);

  return (
    <g className="topo-overlay" role="group" aria-label="地图叠加拓扑图层">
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
            stroke="var(--map-impassable)"
            strokeOpacity={0.55}
            strokeWidth={1 / scale}
            strokeDasharray={`${2 / scale} ${4 / scale}`}
            pointerEvents="none"
          />
        );
      })}

      {edges.map((e) => {
        const a = nodeById.get(e.from);
        const b = nodeById.get(e.to);
        if (!a || !b) return null;
        const onPath = pathConnSet.has(e.id);
        const selEdge = selection?.type === "connector" && selection.id === e.id;
        const faded =
          active.focus.size > 0 &&
          !active.focus.has(e.from) &&
          !active.focus.has(e.to) &&
          !onPath &&
          !selEdge;
        const edgeState = connectorDisplayState(e);
        const color = onPath ? "var(--map-onpath)" : CONNECTOR_STATE_COLORS[edgeState];
        const mid = e.position ?? {
          x: (a.centroid.x + b.centroid.x) / 2,
          y: (a.centroid.y + b.centroid.y) / 2,
        };
        const d = `M${a.centroid.x},${a.centroid.y} Q${mid.x},${mid.y} ${b.centroid.x},${b.centroid.y}`;
        return (
          <g
            key={e.id}
            opacity={faded ? 0.35 : 1}
            style={{ cursor: "pointer" }}
            onPointerDown={(ev) => {
              ev.stopPropagation();
              onSelect(
                selection?.type === "connector" && selection.id === e.id
                  ? null
                  : { type: "connector", id: e.id },
              );
            }}
          >
            <path d={d} fill="none" stroke="transparent" strokeWidth={14 / scale} />
            <path
              d={d}
              fill="none"
              stroke={color}
              strokeWidth={(onPath ? 3.2 : selEdge ? 2.8 : 1.9) / scale}
              strokeDasharray={edgeState === "verified" ? undefined : `${5 / scale} ${3 / scale}`}
            />
            {e.position && (
              <rect
                x={mid.x - 3 / scale}
                y={mid.y - 3 / scale}
                width={6 / scale}
                height={6 / scale}
                transform={`rotate(45 ${mid.x} ${mid.y})`}
                fill="var(--map-canvas)"
                stroke={color}
                strokeWidth={1.4 / scale}
              />
            )}
            <title>
              {`${labelOf(spaceLabels, e.from)} ↔ ${labelOf(spaceLabels, e.to)}\n连接体：${e.id} · ${kindCn(e.kind)}\n通行口径：${CONNECTOR_STATE_CN[edgeState]}\n${e.note}`}
            </title>
          </g>
        );
      })}

      {topo.nodes.map((n) => {
        const sel = selection?.type === "space" && selection.id === n.id;
        const onPath = pathSpaceSet.has(n.id);
        const iso = isolated.has(n.id);
        const r = nodeR * (onPath ? 1.3 : 1);
        return (
          <g
            key={`tn-${n.id}`}
            opacity={dim(n.id) ? 0.45 : 1}
            style={{ cursor: "pointer" }}
            onPointerDown={(ev) => {
              ev.stopPropagation();
              onSelect(selection?.type === "space" && selection.id === n.id ? null : { type: "space", id: n.id });
            }}
          >
            <circle
              cx={n.centroid.x}
              cy={n.centroid.y}
              r={r}
              fill="var(--map-canvas)"
              stroke={onPath ? "var(--map-onpath)" : sel ? "var(--map-select)" : iso ? "var(--err)" : "var(--map-topo)"}
              strokeWidth={(sel || onPath ? 2.6 : 1.6) / scale}
              strokeDasharray={iso ? `${3 / scale} ${2 / scale}` : undefined}
            />
            <text
              x={n.centroid.x}
              y={n.centroid.y + r * 0.42}
              textAnchor="middle"
              fontSize={9 / scale}
              fill={onPath ? "var(--map-onpath)" : "var(--text-1)"}
              pointerEvents="none"
            >
              {n.degree}
            </text>
            <title>
              {`${labelOf(spaceLabels, n.id)}\n连接度 ${n.degree}${iso ? " · 孤立空间（无登记门洞，不能通行）" : ""}`}
            </title>
          </g>
        );
      })}
    </g>
  );
}
