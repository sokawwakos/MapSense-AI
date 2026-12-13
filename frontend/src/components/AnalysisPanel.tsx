import { useCallback, useEffect, useMemo, useState } from "react";
import { fetchDiagnosis, fetchPath, fetchRelation } from "../lib/api";
import { buildSpaceLabels, labelOf } from "../lib/labels";
import type {
  DiagnosisPayload,
  MapDocument,
  PathReport,
  SpatialRelation,
  TopologyPayload,
} from "../lib/types";

interface Props {
  mapId: string;
  doc: MapDocument;
  topo: TopologyPayload | null;
  /** 当前选中空间：作为关系/路径查询的默认起点。 */
  selectedSpaceId: string | null;
  onHighlight: (h: { spaces: string[]; connectors: string[]; openings: string[] }) => void;
  onStatus: (s: string) => void;
}

const DIAG_LABEL: Record<string, string> = {
  WINDOW_EXCLUDED: "窗户已排除",
  NOT_A_DOOR: "非门洞",
  NO_WALL: "无所属墙",
  SIDE_AMBIGUOUS: "两侧空间不唯一",
  SIDE_UNKNOWN: "单侧空间未知",
  SELF_LOOP: "自环",
};

/** P03 分析面板：空间关系查询、有依据的路径计算、连通性诊断。 */
export default function AnalysisPanel({
  mapId,
  doc,
  topo,
  selectedSpaceId,
  onHighlight,
  onStatus,
}: Props) {
  const [fromId, setFromId] = useState("");
  const [toId, setToId] = useState("");
  const [relation, setRelation] = useState<SpatialRelation | null>(null);
  const [path, setPath] = useState<PathReport | null>(null);
  const [requireAccessible, setRequireAccessible] = useState(false);
  const [diag, setDiag] = useState<DiagnosisPayload | null>(null);
  const [showDiag, setShowDiag] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const spaces = doc.spaces;
  const spaceLabels = useMemo(() => buildSpaceLabels(spaces), [spaces]);
  const nameOf = useCallback(
    (id: string) => labelOf(spaceLabels, id, spaces.find((s) => s.id === id)?.name),
    [spaces, spaceLabels],
  );

  // 选中空间自动作为查询起点
  useEffect(() => {
    if (selectedSpaceId) setFromId((cur) => cur || selectedSpaceId);
  }, [selectedSpaceId]);

  useEffect(() => {
    setRelation(null);
    setPath(null);
    setDiag(null);
    setShowDiag(false);
    setErr(null);
  }, [mapId]);

  const runRelation = async () => {
    if (!fromId || !toId || fromId === toId) {
      setErr("请选择两个不同的空间");
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const r = await fetchRelation(mapId, fromId, toId);
      setRelation(r);
      setPath(null);
      onHighlight({ spaces: [r.from_id, r.to_id], connectors: [], openings: [] });
      onStatus(`已查询空间关系 ${r.from_id} ↔ ${r.to_id}`);
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const runPath = async () => {
    if (!fromId || !toId || fromId === toId) {
      setErr("请选择两个不同的空间");
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      const p = await fetchPath(mapId, fromId, toId, requireAccessible);
      setPath(p);
      setRelation(null);
      const openings = p.connector_ids.map((c) => (c.startsWith("conn_") ? c.slice(5) : c));
      onHighlight({ spaces: p.space_ids, connectors: p.connector_ids, openings });
      onStatus(
        p.found
          ? `候选路径 ${p.hops} 跳（已核验 ${p.verified_hops ?? 0} / 未核验 ${p.unverified_hops ?? p.hops}）`
          : `不可达（${p.unreachable_label ?? "原因未分类"}）`,
      );
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const runDiagnosis = async () => {
    if (diag) {
      setShowDiag((v) => !v);
      return;
    }
    setBusy(true);
    setErr(null);
    try {
      setDiag(await fetchDiagnosis(mapId));
      setShowDiag(true);
    } catch (e) {
      setErr(String(e));
    } finally {
      setBusy(false);
    }
  };

  const isolated = topo?.isolated_spaces ?? [];
  const summary = topo?.adjacency?.[0]?.summary ?? {};

  return (
    <>
      <div className="panel">
        <h3>空间关系查询</h3>
        <div className="panel-body">
          <SpacePickers
            spaces={spaces}
            fromId={fromId}
            toId={toId}
            onFrom={setFromId}
            onTo={setToId}
          />
          <div className="row">
            <button disabled={busy} onClick={runRelation}>
              查询关系
            </button>
            <button className="primary" disabled={busy} onClick={runPath}>
              计算路径
            </button>
          </div>
          <label className="layer-row" style={{ marginTop: 4 }}>
            <input
              type="checkbox"
              checked={requireAccessible}
              onChange={(e) => setRequireAccessible(e.target.checked)}
            />
            <span>仅走无障碍通行确定的连接体</span>
          </label>
          {err && <div className="err" style={{ marginTop: 6 }}>{err}</div>}

          {relation && (
            <div className="result">
              <div className="r-title">
                {nameOf(relation.from_id)} ↔ {nameOf(relation.to_id)}
              </div>
              <table className="tbl">
                <tbody>
                  <Row k="相邻（共墙）" v={relation.adjacent ? "是" : "否"} />
                  <Row
                    k="共享边界长度"
                    v={`${relation.shared_boundary.toFixed(1)} 坐标单位${
                      doc.coordinate_system.meters_per_unit == null ? "（无比例尺，非米）" : ""
                    }`}
                  />
                  <Row k="已判定连通" v={relation.connected ? "是" : "否"} />
                  <Row
                    k="直线距离"
                    v={
                      relation.straight_distance == null
                        ? "不可计算"
                        : `${relation.straight_distance.toFixed(1)} 坐标单位${
                            relation.straight_distance_m != null
                              ? ` ≈ ${relation.straight_distance_m.toFixed(2)} m`
                              : "（无比例尺，不换算米）"
                          }`
                    }
                  />
                  <Row
                    k="方位"
                    v={
                      relation.compass
                        ? `${relation.compass}${
                            relation.direction_reference === "true_north" ? "方向" : ""
                          }（方位角 ${relation.bearing?.toFixed(0)}°，基准：${
                            relation.direction_reference === "true_north" ? "地理北" : "图纸上方"
                          }）`
                        : "未知"
                    }
                  />
                  <Row k="路径跳数" v={relation.path_hops == null ? "不可达" : `${relation.path_hops} 跳`} />
                </tbody>
              </table>
              <div className="note">{relation.note}</div>
            </div>
          )}

          {path && <PathResult path={path} nameOf={nameOf} />}
        </div>
      </div>

      <div className="panel">
        <h3>拓扑概览与连通性诊断</h3>
        <div className="panel-body">
          <div className="kv">
            <label>节点 / 边</label>
            <span>
              {topo ? `${topo.nodes.length} 空间 / ${topo.edges.length} 连接体` : "计算中…"}
            </span>
            <label>图纸候选关系</label>
            <span>
              连通 {summary.connected ?? 0} · 仅相邻 {summary.adjacent_only ?? 0} · 分离{" "}
              {summary.separated ?? 0}
            </span>
          </div>
          {isolated.length > 0 && (
            <div className="warn-box">
              <b>{isolated.length} 个空间未登记连接</b>
              <div className="muted">当前图纸数据无法生成候选路径，现场通行情况未知。</div>
              <details className="src-more">
                <summary>查看空间列表</summary>
                <div className="small">{isolated.map((s) => s.name || s.id).join("、")}</div>
              </details>
            </div>
          )}
          <div className="row" style={{ marginTop: 6 }}>
            <button disabled={busy} onClick={runDiagnosis}>
              {showDiag ? "收起诊断" : "连通性诊断"}
            </button>
          </div>
          {showDiag && diag && (
            <div className="result">
              <div className="muted">
                已生成连接体 {diag.connector_count} 条（本次重算 {diag.derived_count}）；
                窗户排除 {diag.window_count} 处；未判定 {diag.unresolved_count} 处。
              </div>
              {diag.diagnoses.map((d) => (
                <div className="diag" key={`${d.opening_id}-${d.code}`}>
                  <span className={`badge ${d.code === "WINDOW_EXCLUDED" ? "ok" : "warn"}`}>
                    {DIAG_LABEL[d.code] ?? d.code}
                  </span>
                  <span className="mono">{d.opening_id}</span>
                  <div className="muted">{d.message}</div>
                </div>
              ))}
              {diag.diagnoses.length === 0 && <div className="muted">所有开口均已判定。</div>}
            </div>
          )}
        </div>
      </div>
    </>
  );
}

function PathResult({ path, nameOf }: { path: PathReport; nameOf: (id: string) => string }) {
  return (
    <div className="result">
      <div className={`r-title ${path.found ? "" : "bad"}`}>
        {path.found
          ? `候选可达：${path.hops} 跳（按已登记连接体计算，未确认现场可通行）`
          : `不可达 · ${path.unreachable_label ?? "原因未分类"}`}
        <span className={`badge ${path.confidence === "verified" ? "ok" : "warn"}`}>
          {path.confidence === "verified"
            ? "全部已核验"
            : path.confidence === "unverified"
              ? `含未核验连接体（已核验 ${path.verified_hops ?? 0}/${path.hops} 跳）`
              : "无结果"}
        </span>
      </div>
      {!path.found && <div className="err">{path.reason ?? "两个空间之间不存在已判定的连接体序列"}</div>}
      {!path.found && path.edge_states && (
        <div className="muted" style={{ marginTop: 4 }}>
          登记连接体：已核验 {path.edge_states.verified} · 候选未核验{" "}
          {path.edge_states.candidate_only} · 通行条件未知 {path.edge_states.unknown} ·
          明确不可通行 {path.edge_states.impassable}
        </div>
      )}
      {path.found && (
        <ol className="steps">
          {path.steps.map((st, i) => (
            <li key={`${st.space_id}-${i}`}>
              <span className="nm">{st.space_name ?? st.space_id}</span>
              {st.via_connector_id && (
                <span className="via">
                  经 {st.via_kind}{" "}
                  <span className="mono">{st.via_connector_id}</span>
                  {/* F02：徽标只认「真实通行属性 + 人工核验记录」，候选连通一律标未核验 */}
                  <span
                    className={`badge ${st.via_traversable_confirmed ? "ok" : "warn"}`}
                  >
                    {st.via_traversable_confirmed
                      ? "已核验可通行"
                      : st.via_candidate_connected
                        ? "候选连通·未经人工核验"
                        : "通行条件未知"}
                  </span>
                  {st.via_accessible === true && <span className="badge ok">无障碍</span>}
                  {st.via_accessible === null && <span className="badge warn">无障碍条件未知</span>}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
      <div className="note">{path.note}</div>
      <div className="muted" style={{ marginTop: 4 }}>
        途经空间：{path.space_ids.map(nameOf).join(" → ") || "—"}
      </div>
    </div>
  );
}

function SpacePickers({
  spaces,
  fromId,
  toId,
  onFrom,
  onTo,
}: {
  spaces: MapDocument["spaces"];
  fromId: string;
  toId: string;
  onFrom: (v: string) => void;
  onTo: (v: string) => void;
}) {
  const labels = useMemo(() => buildSpaceLabels(spaces), [spaces]);
  return (
    <div className="kv">
      <label htmlFor="analysis-from-space">起点空间</label>
      <select id="analysis-from-space" value={fromId} onChange={(e) => onFrom(e.target.value)}>
        <option value="">— 选择 —</option>
        {spaces.map((s) => (
          <option key={s.id} value={s.id}>
            {labelOf(labels, s.id, s.name)}
          </option>
        ))}
      </select>
      <label htmlFor="analysis-to-space">终点空间</label>
      <select id="analysis-to-space" value={toId} onChange={(e) => onTo(e.target.value)}>
        <option value="">— 选择 —</option>
        {spaces.map((s) => (
          <option key={s.id} value={s.id}>
            {labelOf(labels, s.id, s.name)}
          </option>
        ))}
      </select>
    </div>
  );
}

function Row({ k, v }: { k: string; v: string }) {
  return (
    <tr>
      <td>{k}</td>
      <td>{v}</td>
    </tr>
  );
}
