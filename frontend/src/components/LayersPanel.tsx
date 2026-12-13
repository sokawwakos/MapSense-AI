import { useState } from "react";
import type { MapDocument, Selection, TargetType } from "../lib/types";
import { assignSpaceColors, openingColor } from "../lib/geometry";
import { buildSpaceLabels, labelOf } from "../lib/labels";

export interface LayerState {
  spaces: boolean;
  walls: boolean;
  openings: boolean;
  connectors: boolean;
  facilities: boolean;
  labels: boolean;
  grid: boolean;
  /** P03 双视图之一：在二维地图上叠加拓扑网络（另一视图为独立网络图）。 */
  topoOverlay: boolean;
  sourceImage: boolean;
  /** 原图叠加透明度 0–1。 */
  sourceOpacity: number;
}

/** 布尔图层开关（排除数值型透明度）。 */
type BoolKey = Exclude<keyof LayerState, "sourceOpacity">;

/** 默认图层状态（S2-09：普通用户端只读浏览也复用同一套默认值）。 */
export function defaultLayerState(): LayerState {
  return {
    spaces: true,
    walls: true,
    openings: true,
    connectors: true,
    facilities: true,
    labels: true,
    grid: true,
    topoOverlay: false,
    sourceImage: false,
    sourceOpacity: 0.5,
  };
}

interface Props {
  doc: MapDocument | null;
  layers: LayerState;
  onLayers: (l: LayerState) => void;
  selection: Selection | null;
  onSelect: (sel: Selection | null) => void;
  /** 该地图是否有可用原图。 */
  hasSourceImage: boolean;
  /** 拓扑节点数（用于「拓扑叠加」图层计数）；未计算时为 null。 */
  topoNodeCount?: number | null;
}

const KIND_LABEL: Record<TargetType, string> = {
  space: "空间",
  wall: "墙体",
  opening: "开口",
  connector: "连接体",
  facility: "设施",
};

interface Row {
  type: TargetType;
  id: string;
  name: string;
  color: string;
  ver: string;
  /** 分组标题（空间按语义类别、开口按门/窗分组）。 */
  group: string;
}

export default function LayersPanel({
  doc,
  layers,
  onLayers,
  selection,
  onSelect,
  hasSourceImage,
  topoNodeCount = null,
}: Props) {
  const toggle = (k: BoolKey) => onLayers({ ...layers, [k]: !layers[k] });
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({
    墙体: true,
    连接体: true,
  });

  const spaceFill = doc ? assignSpaceColors(doc.spaces) : {};
  /* F10：要素列表使用可读标签，重名追加稳定短号，无名空间不显示裸 id。 */
  const spaceLabels = doc ? buildSpaceLabels(doc.spaces) : {};
  const rows: Row[] = [];
  if (doc) {
    for (const s of doc.spaces)
      rows.push({
        type: "space",
        id: s.id,
        name: labelOf(spaceLabels, s.id, s.name),
        color: spaceFill[s.id],
        ver: s.verification,
        group: "空间",
      });
    for (const w of doc.walls)
      rows.push({
        type: "wall",
        id: w.id,
        name: w.name ?? w.id,
        color: "#64748b",
        ver: w.verification,
        group: "墙体",
      });
    for (const o of doc.openings)
      rows.push({
        type: "opening",
        id: o.id,
        name: `${o.name ?? o.id}${o.wall_id ? ` → ${o.wall_id}` : ""}`,
        color: openingColor(o.kind),
        ver: o.verification,
        group: o.kind === "window" ? "窗" : "门与开口",
      });
    for (const c of doc.connectors)
      rows.push({
        type: "connector",
        id: c.id,
        name: `${labelOf(spaceLabels, c.from_space_id)} → ${labelOf(spaceLabels, c.to_space_id)}`,
        color:
          c.verification === "verified" || c.verification === "manual" ? "#22c55e" : "#fbbf24",
        ver: c.verification,
        group: "连接体",
      });
    for (const f of doc.facilities)
      rows.push({
        type: "facility",
        id: f.id,
        name: f.name ?? f.id,
        color: "#a78bfa",
        ver: f.verification,
        group: "设施",
      });
  }

  const groups: [string, Row[]][] = [];
  for (const r of rows) {
    const found = groups.find(([g]) => g === r.group);
    if (found) found[1].push(r);
    else groups.push([r.group, [r]]);
  }

  const layerRows: [BoolKey, string, string, number | null][] = [
    ["spaces", "空间多边形", "#3b82f6", doc?.spaces.length ?? null],
    ["walls", "墙体", "#64748b", doc?.walls.length ?? null],
    ["openings", "开口（类型待核验）", "#fbbf24", doc?.openings.length ?? null],
    ["connectors", "拓扑连接体", "#22c55e", doc?.connectors.length ?? null],
    ["facilities", "室内设施", "#a78bfa", doc?.facilities.length ?? null],
    ["labels", "名称标注", "#94a3b8", null],
    ["grid", "背景网格", "#1e293b", null],
    ["topoOverlay", "拓扑关系", "#38bdf8", topoNodeCount ?? null],
  ];

  return (
    <>
      <div className="panel">
        <h3>地图资源</h3>
        <div className="panel-body muted">
          {doc ? (
            <>
              <div>{doc.name}</div>
              <div style={{ marginTop: 4 }}>
                {doc.is_real_place ? "真实场所" : "开发测试数据（非真实场所）"}
              </div>
            </>
          ) : (
            <div>未加载</div>
          )}
        </div>
      </div>

      <div className="panel">
        <h3>图层</h3>
        <div className="panel-body">
          {layerRows.map(([k, label, color, count]) => (
            <label className="layer-row" key={k}>
              <input type="checkbox" checked={layers[k]} onChange={() => toggle(k)} />
              <span className="swatch" style={{ background: color }} />
              <span>{label}</span>
              <span className="count">{count ?? ""}</span>
            </label>
          ))}
          <label className="layer-row" style={{ marginTop: 6 }}>
            <input
              type="checkbox"
              checked={layers.sourceImage}
              disabled={!hasSourceImage}
              onChange={() => toggle("sourceImage")}
            />
            <span>原图叠加比对</span>
            <span className="count">{hasSourceImage ? "" : "无"}</span>
          </label>
          {hasSourceImage && (
            <div className="slider-row">
              <span className="muted">原图透明度</span>
              <input
                type="range"
                min={0}
                max={100}
                value={Math.round(layers.sourceOpacity * 100)}
                onChange={(e) => onLayers({ ...layers, sourceOpacity: Number(e.target.value) / 100 })}
              />
              <span className="mono">{Math.round(layers.sourceOpacity * 100)}%</span>
            </div>
          )}
        </div>
      </div>

      <div className="panel">
        <h3>要素列表</h3>
        <div className="el-list">
          {groups.map(([group, items]) => {
            const open = !collapsed[group];
            return (
              <div key={group}>
                <button
                  type="button"
                  className="el-group"
                  aria-expanded={open}
                  onClick={() => setCollapsed({ ...collapsed, [group]: open })}
                >
                  <span className="caret">{open ? "▾" : "▸"}</span>
                  <span>{group}</span>
                  <span className="count">{items.length}</span>
                </button>
                {open &&
                  items.map((r) => {
                    const active = selection?.type === r.type && selection.id === r.id;
                    return (
                      <button
                        key={`${r.type}:${r.id}`}
                        type="button"
                        className={`el-item${active ? " sel" : ""}`}
                        aria-pressed={active}
                        onClick={() =>
                          onSelect(active ? null : { type: r.type, id: r.id })
                        }
                      >
                        <span className="swatch" style={{ background: r.color }} />
                        <span className="nm">
                          {KIND_LABEL[r.type]} · {r.name}
                        </span>
                        <span className="id">{r.id}</span>
                      </button>
                    );
                  })}
              </div>
            );
          })}
        </div>
      </div>
    </>
  );
}
