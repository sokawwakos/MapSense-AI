import Glyph from "./Glyph";
import { useCallback, useEffect, useMemo, useState } from "react";
import type {
  AccessibleProfile,
  AccessibleProfileMeta,
  MapDocument,
  MapSummary,
  Point,
  Selection,
  TopologyPayload,
} from "../lib/types";
import { fetchTopology, postCorrection, revertCorrection, sourceImageUrl } from "../lib/api";
import Map2D, { type MapHighlight } from "./Map2D";
import Map3D from "./Map3D";
import TopologyView from "./TopologyView";
import AccessibleMap from "./AccessibleMap";
import SensoryExplore from "./SensoryExplore";
import LayersPanel, { defaultLayerState, type LayerState } from "./LayersPanel";
import PropertiesPanel from "./PropertiesPanel";
import AnalysisPanel from "./AnalysisPanel";
import ParseWorkbench from "./ParseWorkbench";
import StatusBar from "./StatusBar";
import ThemeToggle from "./ThemeToggle";
import { PRO_STAGES, libraryHref, proHref, userHref, type ProStage } from "../lib/nav";

/**
 * 专业地图工作台（S2-09 §6）。
 *
 * 能力一项不减，但按真实地图生产流程组织：
 * 导入与解析 → 地图编辑 → 关系核查 → 无障碍生成 → 用户端预览。
 */

interface Props {
  mapId: string;
  doc: MapDocument | null;
  topo: TopologyPayload | null;
  summary: MapSummary | null;
  stage: ProStage;
  mode3d: boolean;
  onStage: (stage: ProStage, mode3d?: boolean) => void;
  onDoc: (d: MapDocument) => void;
  onTopo: (t: TopologyPayload) => void;
  onStatus: (msg: string) => void;
  onBusy: (b: boolean) => void;
  onError: (e: string | null) => void;
  onImported: (mapId: string) => void;
  onRefreshMaps: () => void;
  accProfile: AccessibleProfile;
  accProfiles: AccessibleProfileMeta[];
  onAccProfile: (p: AccessibleProfile) => void;
  busy: boolean;
  error: string | null;
  status: string;
}

const PROFILE_SHORT: Record<string, string> = {
  standard: "标准",
  high_contrast: "高对比",
  large_print: "大字号",
  simplified: "简化",
  tactile: "触觉",
};

type RTab = "prop" | "analysis" | "source";

/**
 * 来源与授权（G05）：界面只写「图纸使用授权待确认」，
 * 原始来源记录只读保留在折叠详情中，不改写正式数据。
 */
function SourcePanel({ doc, summary }: { doc: MapDocument | null; summary: MapSummary | null }) {
  const p = doc?.provenance;
  const cs = doc?.coordinate_system;
  const counts = summary?.counts;
  return (
    <div className="panel">
      <h3>来源与授权</h3>
      <div className="panel-body">
        <div className="src-lead">图纸使用授权待确认。</div>
        <div>来源：{summary?.building ?? doc?.name ?? "未登记"}</div>
        <div style={{ marginTop: 6 }}>
          比例尺：
          {cs?.meters_per_unit == null
            ? "未知，不输出真实米制距离"
            : `${cs.meters_per_unit} m/单位`}
        </div>
        <div>
          方向基准：
          {cs?.north_reference === "true_north"
            ? "真北"
            : cs?.north_reference === "map_up"
              ? "图上上方"
              : "未知"}
        </div>
        <div>触觉制版：实际打印与触读效果尚未验证</div>
        <details className="src-more">
          <summary>原始记录与统计</summary>
          <div className="mono small">
            <div>来源类型：{p?.kind ?? "-"}</div>
            <div>来源地址：{p?.source_url ?? "-"}</div>
            <div>登记时间：{p?.retrieved_at ?? "-"}</div>
            <div>原始许可记录：{p?.license ?? "未知"}</div>
            {p?.note && <div>备注：{p.note}</div>}
            {counts && (
              <div>
                要素统计：空间 {counts.spaces} / 墙 {counts.walls} / 开口 {counts.openings} /
                连接体 {counts.connectors} / 设施 {counts.facilities}
              </div>
            )}
            <div>地图编号：{doc?.id ?? "-"}；人工纠错 {summary?.corrections ?? 0} 条</div>
            {!doc?.is_real_place && <div>本图为开发测试数据</div>}
          </div>
        </details>
        <details className="src-more">
          <summary>数据边界说明</summary>
          <div className="small">
            空间边界与候选连接由图纸推导，不代表现场墙体或实际通行；未现场核验的连接一律记为「未知」。
          </div>
        </details>
      </div>
    </div>
  );
}

export default function ProWorkbench({
  mapId,
  doc,
  topo,
  summary,
  stage,
  mode3d,
  onStage,
  onDoc,
  onTopo,
  onStatus,
  onBusy,
  onError,
  onImported,
  onRefreshMaps,
  accProfile,
  accProfiles,
  onAccProfile,
  busy,
  error,
  status,
}: Props) {
  const [selection, setSelection] = useState<Selection | null>(null);
  const [draft, setDraft] = useState<{
    type: "space" | "wall" | "opening";
    id: string;
    points: Point[];
  } | null>(null);
  const [nameDraft, setNameDraft] = useState("");
  const [kindDraft, setKindDraft] = useState("");
  const [rtab, setRTab] = useState<RTab>("prop");
  const [highlight, setHighlight] = useState<MapHighlight>({});
  const [showAdjacentOnly, setShowAdjacentOnly] = useState(true);
  const [layers, setLayers] = useState<LayerState>(defaultLayerState);

  const sourceImage = mapId ? sourceImageUrl(mapId) : null;
  const selectedSpaceId = selection?.type === "space" ? selection.id : null;

  /** 换地图或换阶段：清空与几何相关的临时状态，避免把上一个空间的选中带过来。 */
  useEffect(() => {
    setSelection(null);
    setDraft(null);
    setHighlight({});
  }, [mapId]);
  useEffect(() => {
    setDraft(null);
  }, [stage]);

  const onDraft = useCallback((sel: Selection, points: Point[]) => {
    if (sel.type === "connector" || sel.type === "facility") return;
    setDraft({ type: sel.type, id: sel.id, points });
  }, []);

  const runCorrection = useCallback(
    async (fields: Record<string, unknown>, okMsg: string) => {
      if (!mapId || !selection) return;
      onBusy(true);
      onError(null);
      try {
        const [d] = await Promise.all([postCorrection(mapId, selection, fields as never)]);
        onDoc(d);
        onTopo(await fetchTopology(mapId));
        onStatus(okMsg);
        setDraft(null);
        await onRefreshMaps();
      } catch (e) {
        onError(String(e));
      } finally {
        onBusy(false);
      }
    },
    [mapId, selection, onBusy, onError, onDoc, onTopo, onStatus, onRefreshMaps],
  );

  const commitName = () => {
    if (!selection) return;
    void runCorrection({ name: nameDraft.trim() }, `已提交名称纠错 ${selection.id}`);
  };
  const commitKind = () => {
    if (!selection) return;
    void runCorrection({ kind: kindDraft }, `已提交类别纠错 ${selection.id}`);
  };
  const commitGeometry = () => {
    if (!draft) return;
    setSelection({ type: draft.type, id: draft.id });
    void runCorrection(
      { geometry: { kind: "polygon", points: draft.points } },
      `已提交几何纠错 ${draft.id}`,
    );
  };
  const commitTraversable = (value: boolean | null) => {
    void runCorrection(
      { traversable: value },
      `已人工核验连接体真实通行属性 ${selection?.id ?? ""}（${
        value === true ? "可通行" : value === false ? "不可通行" : "未知"
      }）`,
    );
  };
  const commitAccessible = (value: boolean | null) => {
    void runCorrection({ accessible: value }, `已标记连接体无障碍条件 ${selection?.id ?? ""}`);
  };

  const revert = useCallback(async () => {
    if (!mapId) return;
    onBusy(true);
    onError(null);
    try {
      const d = await revertCorrection(mapId);
      onDoc(d);
      onTopo(await fetchTopology(mapId));
      setDraft(null);
      onStatus("已撤销最近一次纠错");
      await onRefreshMaps();
    } catch (e) {
      onError(String(e));
    } finally {
      onBusy(false);
    }
  }, [mapId, onBusy, onError, onDoc, onTopo, onStatus, onRefreshMaps]);

  /** 选中要素 → 二维/拓扑视图共同强调其连接体与门洞。 */
  const linkedHighlight = useMemo<MapHighlight>(() => {
    const h: MapHighlight = { ...highlight };
    if (selection?.type === "space") {
      const edges = (topo?.edges ?? []).filter(
        (e) => e.from === selection.id || e.to === selection.id,
      );
      h.connectorIds = Array.from(
        new Set([...(h.connectorIds ?? []), ...edges.map((e) => e.id)]),
      );
      h.openingIds = Array.from(
        new Set([
          ...(h.openingIds ?? []),
          ...edges.map((e) => (e.id.startsWith("conn_") ? e.id.slice(5) : e.id)),
        ]),
      );
      h.spaceIds = Array.from(
        new Set([
          ...(h.spaceIds ?? []),
          selection.id,
          ...edges.flatMap((e) => [e.from, e.to]),
        ]),
      );
    }
    if (selection?.type === "connector") {
      const c = doc?.connectors.find((x) => x.id === selection.id);
      if (c) {
        h.connectorIds = Array.from(new Set([...(h.connectorIds ?? []), c.id]));
        h.openingIds = Array.from(
          new Set([...(h.openingIds ?? []), c.id.startsWith("conn_") ? c.id.slice(5) : c.id]),
        );
        h.spaceIds = Array.from(new Set([...(h.spaceIds ?? []), c.from_space_id, c.to_space_id]));
      }
    }
    if (selection?.type === "opening") {
      const c = doc?.connectors.find((x) => x.id === `conn_${selection.id}`);
      if (c) {
        h.connectorIds = Array.from(new Set([...(h.connectorIds ?? []), c.id]));
        h.spaceIds = Array.from(new Set([...(h.spaceIds ?? []), c.from_space_id, c.to_space_id]));
      }
      h.openingIds = Array.from(new Set([...(h.openingIds ?? []), selection.id]));
    }
    return h;
  }, [highlight, selection, topo, doc]);

  if (stage === "preview" && doc && mapId) {
    return (
      <SensoryExplore
        mapId={mapId}
        doc={doc}
        building={summary?.building}
        floorName={summary?.floor_name}
        onStatus={onStatus}
        exitLabel="返回工作台"
        onExit={() => onStage("edit")}
      />
    );
  }

  const view2d = stage === "edit" && !mode3d;
  const showTabs = stage === "edit" || stage === "relation" || stage === "generate";

  return (
    <div className={stage === "import" ? "shell shell-p01" : "shell"}>
      <header className="zone-top">
        <div className="brand">万图可感</div>
        {/* F10：无障碍用户端直达入口（原生链接，纯键盘/读屏可一步进入；URL 可收藏分享） */}
        <a className="acc-entry" href="#sensory">
          进入空间探索
        </a>
        <nav className="nav" aria-label="地图生产流程">
          {PRO_STAGES.map((s) => (
            <button
              key={s.id}
              className={s.id === stage ? "active" : ""}
              aria-current={s.id === stage ? "page" : undefined}
              onClick={() => onStage(s.id)}
            >
              <Glyph name={s.id} />{s.label}
            </button>
          ))}
        </nav>
        <div className="top-right">
          <ThemeToggle />
          <a className="small" href={libraryHref()}>
            更换空间
          </a>
          <a className="small" href={userHref(mapId)}>
            返回用户端
          </a>
          {busy && <span className="spin" />}
        </div>
      </header>

      {stage !== "import" && (
        <aside className="zone-left">
          <LayersPanel
            doc={doc}
            layers={layers}
            onLayers={setLayers}
            selection={selection}
            onSelect={setSelection}
            hasSourceImage={mapId !== ""}
            topoNodeCount={topo?.nodes.length ?? null}
          />
        </aside>
      )}

      <main className="zone-center">
        {showTabs && (
          <div className="ws-tabs">
            {stage === "edit" && (
              <div className="seg" role="group" aria-label="空间模型视图">
                <button
                  className={!mode3d ? "on" : ""}
                  aria-pressed={!mode3d}
                  onClick={() => onStage("edit", false)}
                >
                  二维
                </button>
                <button
                  className={mode3d ? "on" : ""}
                  aria-pressed={mode3d}
                  onClick={() => onStage("edit", true)}
                >
                  三维
                </button>
              </div>
            )}
            {stage === "generate" && (
              <div className="acc-profiles" role="radiogroup" aria-label="无障碍表达">
                {(accProfiles.length > 0
                  ? accProfiles
                  : (
                      [
                        { id: "standard", label: "标准", description: "" },
                        { id: "high_contrast", label: "高对比", description: "" },
                        { id: "large_print", label: "大字号", description: "" },
                        { id: "simplified", label: "简化", description: "" },
                        { id: "tactile", label: "触觉", description: "" },
                      ] as AccessibleProfileMeta[]
                    )
                ).map((p) => (
                  <button
                    key={p.id}
                    role="radio"
                    aria-checked={accProfile === p.id}
                    className={accProfile === p.id ? "chip active" : "chip"}
                    title={p.description}
                    onClick={() => onAccProfile(p.id)}
                  >
                    {PROFILE_SHORT[p.id] ?? p.label}
                  </button>
                ))}
              </div>
            )}
            {(stage === "relation" || (view2d && layers.topoOverlay)) && (
              <label className="layer-row inline">
                <input
                  type="checkbox"
                  checked={showAdjacentOnly}
                  onChange={(e) => setShowAdjacentOnly(e.target.checked)}
                />
                <span>显示共墙相邻（不可通行）</span>
              </label>
            )}
            {stage === "edit" && (
              <a className="small" href={proHref("relation", mapId)}>
                下一步：关系核查
              </a>
            )}
          </div>
        )}
        <div className="ws-body">
          {stage === "import" ? (
            <ParseWorkbench
              onImported={(id) => {
                void onRefreshMaps();
                onImported(id);
              }}
              onStatus={onStatus}
            />
          ) : !doc ? (
            <div style={{ padding: 40, color: "var(--text-2)" }}>
              {error ? <span className="err">{error}</span> : "正在加载地图数据…"}
            </div>
          ) : stage === "relation" ? (
            <TopologyView
              doc={doc}
              topo={topo}
              selection={selection}
              onSelect={setSelection}
              pathSpaces={linkedHighlight.spaceIds ?? []}
              pathConnectors={linkedHighlight.pathConnectorIds ?? []}
              showAdjacentOnly={showAdjacentOnly}
            />
          ) : stage === "generate" ? (
            <AccessibleMap
              mapId={mapId}
              profile={accProfile}
              referenceSpaceId={selectedSpaceId}
              selectedSpaceId={selectedSpaceId}
              onSelectSpace={(id) => setSelection(id ? { type: "space", id } : null)}
            />
          ) : mode3d ? (
            <Map3D doc={doc} selection={selection} onSelect={setSelection} />
          ) : (
            <Map2D
              doc={doc}
              layers={layers}
              selection={selection}
              onSelect={setSelection}
              draft={draft}
              onDraft={onDraft}
              sourceImage={sourceImage}
              highlight={linkedHighlight}
              topo={topo}
              showAdjacentOnly={showAdjacentOnly}
            />
          )}
        </div>
      </main>

      {stage !== "import" && (
        <aside className="zone-right">
          <div className="rtabs" role="tablist" aria-label="右侧面板">
            {(
              [
                ["prop", "属性"],
                ["analysis", "分析"],
                ["source", "来源"],
              ] as [RTab, string][]
            ).map(([id, label]) => (
              <button
                key={id}
                role="tab"
                id={`rtab-${id}`}
                aria-selected={rtab === id}
                aria-controls="rtab-body"
                className={rtab === id ? "on" : ""}
                onClick={() => setRTab(id)}
              >
                {label}
              </button>
            ))}
          </div>
          <div className="rtab-body" id="rtab-body" role="tabpanel" aria-labelledby={`rtab-${rtab}`}>
            {rtab === "prop" && (
              <PropertiesPanel
                doc={doc}
                selection={selection}
                draft={draft}
                nameDraft={nameDraft}
                kindDraft={kindDraft}
                onNameDraft={setNameDraft}
                onKindDraft={setKindDraft}
                onCommitName={commitName}
                onCommitKind={commitKind}
                onCommitGeometry={commitGeometry}
                onCommitTraversable={commitTraversable}
                onCommitAccessible={commitAccessible}
                onResetDraft={() => setDraft(null)}
                onRevert={revert}
                busy={busy}
                correctionCount={summary?.corrections ?? 0}
              />
            )}
            {rtab === "analysis" && doc && mapId && (
              <AnalysisPanel
                mapId={mapId}
                doc={doc}
                topo={topo}
                selectedSpaceId={selectedSpaceId}
                onHighlight={(h) =>
                  setHighlight({
                    spaceIds: h.spaces,
                    connectorIds: h.connectors,
                    openingIds: h.openings,
                    pathConnectorIds: h.connectors,
                  })
                }
                onStatus={onStatus}
              />
            )}
            {rtab === "source" && <SourcePanel doc={doc} summary={summary} />}
          </div>
          {/* G04/G05：授权与核验状态常驻，不随页签切换隐藏 */}
          <div className="rsafety">
            <span className="badge warn">通行未核验</span>
            <span>比例尺未知</span>
            <span>图纸使用授权待确认</span>
          </div>
        </aside>
      )}

      <footer className="zone-bottom">
        <StatusBar summary={summary} doc={doc} status={status} error={error} busy={busy} />
      </footer>
    </div>
  );
}
