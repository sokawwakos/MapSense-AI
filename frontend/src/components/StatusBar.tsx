import type { MapDocument, MapSummary } from "../lib/types";

interface Props {
  summary: MapSummary | null;
  doc: MapDocument | null;
  status: string;
  error: string | null;
  busy: boolean;
}

export default function StatusBar({ summary, doc, status, error, busy }: Props) {
  const cs = doc?.coordinate_system;
  return (
    <>
      <span className={error ? "err" : busy ? "" : "ok"}>
        {busy ? <span className="spin" /> : error ? "✕" : "●"} API
      </span>
      <span className={error ? "err" : "muted"}>{error ?? status}</span>
      {doc && (
        <span className="muted">
          {doc.spaces.length} 空间 / {doc.walls.length} 墙 / {doc.openings.length} 开口 /{" "}
          {doc.connectors.length} 连接体
          {doc.facilities.length > 0 ? ` / ${doc.facilities.length} 设施` : ""}
        </span>
      )}
      {cs && (
        <span className="muted">
          {cs.meters_per_unit == null
            ? "比例尺未知"
            : `比例尺 ${cs.meters_per_unit} m/单位`}
          {cs.north_reference === "true_north"
            ? " · 真北"
            : cs.north_reference === "map_up"
              ? " · 图上上方"
              : " · 北向未知"}
        </span>
      )}
      {summary && (
        <span className="muted">
          {summary.building ?? "建筑归属未登记"} · {summary.floor_name ?? "楼层未登记"} · 人工纠错{" "}
          {summary.corrections} 条
        </span>
      )}
    </>
  );
}
