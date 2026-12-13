import { useEffect } from "react";
import type { Connector, MapDocument, Point, Selection } from "../lib/types";
import { bboxOf } from "../lib/geometry";
import { CONNECTOR_STATE_CN, CONNECTOR_STATE_HINT, connectorDisplayState } from "../lib/connector";

interface Props {
  doc: MapDocument | null;
  selection: Selection | null;
  /** Map2D 中正在拖拽的顶点（尚未提交） */
  draft: { type: "space" | "wall" | "opening"; id: string; points: Point[] } | null;
  nameDraft: string;
  kindDraft: string;
  onNameDraft: (v: string) => void;
  onKindDraft: (v: string) => void;
  onCommitName: () => void;
  onCommitKind: () => void;
  onCommitGeometry: () => void;
  onCommitTraversable: (v: boolean | null) => void;
  onCommitAccessible: (v: boolean | null) => void;
  onResetDraft: () => void;
  onRevert: () => void;
  busy: boolean;
  correctionCount: number;
}

const VER_LABEL: Record<string, string> = {
  verified: "已核验",
  ai_proposed: "AI 提议（未核验）",
  manual: "人工确认",
  unknown: "未知",
};

/** 字段级核验标签（F06），与后端 _FIELD_LABELS 一致。 */
const FIELD_LABEL: Record<string, string> = {
  name: "名称",
  kind: "类别",
  geometry: "几何",
  traversable: "可通行",
  accessible: "无障碍通行",
};

/** 类别候选必须与后端枚举一致，否则提交会被 422 拒绝。 */
const KIND_OPTIONS: Record<string, string[]> = {
  space: [
    "room",
    "corridor",
    "stairwell",
    "elevator",
    "entrance_hall",
    "restroom",
    "outdoor",
    "unknown",
  ],
  wall: [],
  opening: ["door", "window", "opening", "unknown"],
  connector: ["door", "opening", "stair", "elevator", "ramp"],
  facility: [
    "elevator",
    "stair",
    "ramp",
    "toilet",
    "accessible_toilet",
    "service_desk",
    "entrance",
    "exit",
    "seat",
    "unknown",
  ],
};

const TYPE_LABEL: Record<string, string> = {
  space: "空间",
  wall: "墙体",
  opening: "开口",
  connector: "连接体",
  facility: "设施",
};

type AnyObj = MapDocument["spaces"][number] | Connector;

export default function PropertiesPanel(props: Props) {
  const { doc, selection, draft, busy, correctionCount } = props;

  const obj: AnyObj | null = (() => {
    if (!doc || !selection) return null;
    const col: { id: string }[] =
      selection.type === "space"
        ? doc.spaces
        : selection.type === "wall"
          ? doc.walls
          : selection.type === "opening"
            ? doc.openings
            : selection.type === "connector"
              ? doc.connectors
              : doc.facilities;
    return (col.find((o) => o.id === selection.id) as AnyObj | undefined) ?? null;
  })();

  const isConnector = selection?.type === "connector";
  const conn = isConnector ? (obj as Connector | null) : null;

  // 选中对象变化、或对象内容被撤销/提交改写时同步草稿（F13）。
  // 只依赖 selection/id 会让撤销后的输入框继续留着旧名，故把 name/kind 也纳入依赖。
  useEffect(() => {
    if (!obj) return;
    props.onNameDraft((obj as { name?: string | null }).name ?? "");
    props.onKindDraft((obj as { kind: string }).kind);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selection?.type, selection?.id, obj?.id, (obj as { name?: string | null } | null)?.name, (obj as { kind: string } | null)?.kind]);

  if (!doc) {
    return (
      <div className="panel">
        <h3>属性 / 纠错</h3>
        <div className="panel-body muted">未加载地图</div>
      </div>
    );
  }

  if (!selection || !obj) {
    return (
      <>
        <div className="panel">
          <h3>属性 / 纠错</h3>
          <div className="panel-body muted">选择要素以查看属性。</div>
        </div>
        <CorrectionSummary doc={doc} count={correctionCount} onRevert={props.onRevert} busy={busy} />
      </>
    );
  }

  const kindOptions = KIND_OPTIONS[selection.type] ?? [];
  const hasName = selection.type !== "connector" && selection.type !== "wall";
  const committedPts: Point[] =
    selection.type === "facility"
      ? [(obj as { position: Point }).position]
      : selection.type === "connector"
        ? []
        : (obj as { geometry: { points: Point[] } }).geometry.points;
  const livePts = draft && draft.id === selection.id ? draft.points : committedPts;
  const dirty =
    draft != null &&
    draft.id === selection.id &&
    JSON.stringify(draft.points) !== JSON.stringify(committedPts);

  const b = committedPts.length > 0 ? bboxOf(committedPts) : null;
  const kindChanged = kindOptions.length > 0 && props.kindDraft !== (obj as { kind: string }).kind;
  const nameChanged =
    hasName && props.nameDraft.trim() !== "" && props.nameDraft !== (obj as { name?: string }).name;

  return (
    <>
      <div className="panel">
        <h3>
          属性 · {TYPE_LABEL[selection.type]} {selection.id}
        </h3>
        <div className="panel-body">
          <div className="kv">
            {hasName && (
              <>
                <label htmlFor="prop-name-input">名称</label>
                <input
                  id="prop-name-input"
                  value={props.nameDraft}
                  onChange={(e) => props.onNameDraft(e.target.value)}
                />
              </>
            )}
            {kindOptions.length > 0 && (
              <>
                <label htmlFor="prop-kind-select">类别</label>
                <select
                  id="prop-kind-select"
                  value={props.kindDraft}
                  onChange={(e) => props.onKindDraft(e.target.value)}
                >
                  {kindOptions.map((k) => (
                    <option key={k} value={k}>
                      {k}
                    </option>
                  ))}
                </select>
              </>
            )}
            <label>核验状态</label>
            <span className={`badge ${obj.verification}`}>{VER_LABEL[obj.verification]}</span>
            <label>已核验字段</label>
            {/* F06：字段级核验。只改过名称不代表整个对象已核验。 */}
            <span className="muted">
              {(() => {
                const vf = (obj as { verified_fields?: string[] }).verified_fields ?? [];
                return vf.length > 0
                  ? vf.map((f) => FIELD_LABEL[f] ?? f).join("、")
                  : "无（整体仍为 AI 解析结果）";
              })()}
            </span>
            <label>来源</label>
            <span className="muted">{obj.provenance.source_url ?? obj.provenance.kind}</span>
            {b && (
              <>
                <label>几何</label>
                <span className="muted mono">
                  {selection.type === "facility"
                    ? `点 (${(obj as { position: Point }).position.x.toFixed(1)}, ${(obj as { position: Point }).position.y.toFixed(1)})`
                    : `${committedPts.length} 顶点 · x[${b.minX.toFixed(0)},${b.maxX.toFixed(0)}] y[${b.minY.toFixed(0)},${b.maxY.toFixed(0)}]`}
                </span>
              </>
            )}
            {conn && <ConnectorFacts conn={conn} doc={doc} />}
          </div>

          {conn && (
            <ConnectorEditor
              conn={conn}
              busy={busy}
              onTraversable={props.onCommitTraversable}
              onAccessible={props.onCommitAccessible}
            />
          )}

          <div className="row">
            <button disabled={busy || !nameChanged} onClick={props.onCommitName}>
              提交名称
            </button>
            <button disabled={busy || !kindChanged} onClick={props.onCommitKind}>
              提交类别
            </button>
          </div>
          {selection.type !== "connector" && (
            <div className="row">
              <button
                className="primary"
                disabled={busy || !dirty}
                onClick={props.onCommitGeometry}
                title="在二维视图中拖动顶点后提交"
              >
                提交几何纠错
              </button>
              <button disabled={busy || !dirty} onClick={props.onResetDraft}>
                放弃修改
              </button>
            </div>
          )}
          {dirty && (
            <div className="muted" style={{ marginTop: 6 }}>
              几何已修改（{livePts.length} 顶点），尚未提交。
            </div>
          )}
          {obj.verification === "ai_proposed" && (
            <div className="muted" style={{ marginTop: 6 }}>
              该结果为 AI 提议，未经核验。人工纠错后标记为「人工确认」。
            </div>
          )}
          {isConnector && (
            <div className="muted" style={{ marginTop: 6 }}>
              连接体由门洞几何推导，其几何随门洞纠错自动重算；此处只核验通行属性。
            </div>
          )}
        </div>
      </div>

      <CorrectionSummary doc={doc} count={correctionCount} onRevert={props.onRevert} busy={busy} />
    </>
  );
}

function ConnectorFacts({ conn, doc }: { conn: Connector; doc: MapDocument }) {
  const nameOf = (id: string) => doc.spaces.find((s) => s.id === id)?.name ?? id;
  const openingId = conn.id.startsWith("conn_") ? conn.id.slice(5) : null;
  const state = connectorDisplayState(conn);
  return (
    <>
      <label>连接空间</label>
      <span>
        {nameOf(conn.from_space_id)} ↔ {nameOf(conn.to_space_id)}
      </span>
      <label>图纸候选连通</label>
      <span>{conn.candidate_connected ? "是（门洞几何证据）" : "否"}</span>
      <label>真实通行属性</label>
      <span>
        {conn.traversable === true ? "是" : conn.traversable === false ? "否" : "未知"}
        <span className="muted"> · {CONNECTOR_STATE_CN[state]}</span>
      </span>
      <label>证据门洞</label>
      <span className="mono">{openingId ?? "非门洞推导"}</span>
      <label>净宽</label>
      <span className="muted">
        {conn.width_m == null ? "无比例尺，不输出米制" : `${conn.width_m.toFixed(2)} m`}
      </span>
      <label>口径说明</label>
      <span className="muted">{CONNECTOR_STATE_HINT[state]}</span>
    </>
  );
}

/** 三态选择：true / false / null（未知）。null 不得被当作 false 使用。 */
function TriState({
  label,
  value,
  disabled,
  onChange,
}: {
  label: string;
  value: boolean | null;
  disabled: boolean;
  onChange: (v: boolean | null) => void;
}) {
  return (
    <div className="tri-row">
      <span className="tri-label">{label}</span>
      {([true, false, null] as (boolean | null)[]).map((v) => (
        <button
          key={String(v)}
          className={`tri-btn${value === v ? " on" : ""}`}
          disabled={disabled}
          onClick={() => onChange(v)}
        >
          {v === true ? "是" : v === false ? "否" : "未知"}
        </button>
      ))}
    </div>
  );
}

function ConnectorEditor({
  conn,
  busy,
  onTraversable,
  onAccessible,
}: {
  conn: Connector;
  busy: boolean;
  onTraversable: (v: boolean | null) => void;
  onAccessible: (v: boolean | null) => void;
}) {
  const state = connectorDisplayState(conn);
  return (
    <div className="tri-box">
      <div className="tri-title">人工核验通行属性</div>
      <div className="muted" style={{ marginBottom: 4 }}>
        当前口径：{CONNECTOR_STATE_CN[state]}。
        {conn.candidate_connected &&
          " 图纸门洞只证明「候选连通」，它不是真实通行属性，也不会随人工判定消失。"}
      </div>
      <TriState
        label="真实可通行"
        value={conn.traversable}
        disabled={busy}
        onChange={onTraversable}
      />
      <TriState
        label="轮椅可通行"
        value={conn.accessible}
        disabled={busy}
        onChange={onAccessible}
      />
      <div className="muted" style={{ marginTop: 4 }}>
        未现场核验请保留「未知」。候选连接仅用于行前模拟，不证明可通行。
      </div>
    </div>
  );
}

function CorrectionSummary({
  doc,
  count,
  onRevert,
  busy,
}: {
  doc: MapDocument;
  count: number;
  onRevert: () => void;
  busy: boolean;
}) {
  const manual = {
    空间: doc.spaces.filter((s) => s.verification === "manual").length,
    墙: doc.walls.filter((w) => w.verification === "manual").length,
    开口: doc.openings.filter((o) => o.verification === "manual").length,
    连接体: doc.connectors.filter((c) => c.verification === "manual").length,
    设施: doc.facilities.filter((f) => f.verification === "manual").length,
  };
  return (
    <div className="panel">
      <h3>人工纠错记录</h3>
      <div className="panel-body">
        <div className="corr-log">
          <div>累计纠错：{count} 条</div>
          <div>
            人工确认对象：
            {Object.entries(manual)
              .map(([k, v]) => `${k} ${v}`)
              .join(" · ")}
          </div>
          <div className="muted">修改记录可追溯。</div>
        </div>
        <div className="row">
          <button disabled={busy || count === 0} onClick={onRevert}>
            撤销最近一次纠错
          </button>
        </div>
      </div>
    </div>
  );
}
