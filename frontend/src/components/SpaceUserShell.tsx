import Glyph from "./Glyph";
import { useMemo, useState, type ReactNode } from "react";
import type {
  AccessibleProfile,
  AccessibleProfileMeta,
  MapDocument,
  MapSummary,
  Selection,
} from "../lib/types";
import Map2D, { type MapHighlight } from "./Map2D";
import Map3D from "./Map3D";
import AccessibleMap from "./AccessibleMap";
import SensoryExplore from "./SensoryExplore";
import SpaceAssistant from "./SpaceAssistant";
import ThemeToggle from "./ThemeToggle";
import { defaultLayerState } from "./LayersPanel";
import { buildSpaceLabels, kindCn } from "../lib/labels";
import { USER_TASKS, type UserTask } from "../lib/nav";

/**
 * 普通用户端（S2-09 §5）。
 *
 * 按用户任务组织，不出现 P01—P05、图层开关、几何编辑、日志与指标。
 * 复用已有的二维/三维、无障碍表达、多感官探索与 AI 问答能力。
 */

interface Props {
  mapId: string;
  doc: MapDocument;
  summary: MapSummary | null;
  task: UserTask;
  accProfile: AccessibleProfile;
  accProfiles: AccessibleProfileMeta[];
  onAccProfile: (p: AccessibleProfile) => void;
  onTask: (t: UserTask) => void;
  onStatus?: (msg: string) => void;
  /** 顶栏右侧附加操作（更换空间、进入专业工作台）。 */
  extra?: ReactNode;
}

const PROFILE_SHORT: Record<string, string> = {
  standard: "标准",
  high_contrast: "高对比",
  large_print: "大字号",
  simplified: "简化",
  tactile: "触觉",
};

const FALLBACK_PROFILES: AccessibleProfileMeta[] = [
  { id: "standard", label: "标准", description: "" },
  { id: "high_contrast", label: "高对比", description: "" },
  { id: "large_print", label: "大字号", description: "" },
  { id: "simplified", label: "简化", description: "" },
  { id: "tactile", label: "触觉", description: "" },
];

import { guide } from "../lib/guide";
import { useEffect as useGuideEffect } from "react";
export default function SpaceUserShell({
  mapId,
  doc,
  summary,
  task,
  accProfile,
  accProfiles,
  onAccProfile,
  onTask,
  onStatus,
  extra,
}: Props) {
  const [selection, setSelection] = useState<Selection | null>(null);
  useGuideEffect(() => {
    const select = () => {
      const target = guide.selection;
      if (task !== "know" || target?.map !== mapId || !doc.spaces.some(s=>s.id===target.room)) return;
      setSelection({type:"space",id:target.room});
      guide.selection = undefined;
    };
    select();
    window.addEventListener("guide-select", select);
    return ()=>window.removeEventListener("guide-select", select);
  }, [mapId,task,doc]);
  const [knowMode, setKnowMode] = useState<"2d" | "3d">("2d");
  const [goalId, setGoalId] = useState("");

  const building = summary?.building ?? doc.name;
  const floorName = summary?.floor_name ?? null;
  const selectedSpaceId = selection?.type === "space" ? selection.id : null;

  return (
    <div className="shell shell-user">
      <UserTaskBar
        building={building}
        floorName={floorName}
        task={task}
        onTask={onTask}
        extra={extra}
      />
      <div className="user-body">
        {task === "know" && (
          <KnowSpace
            doc={doc}
            summary={summary}
            mode={knowMode}
            onMode={setKnowMode}
            selection={selection}
            onSelect={setSelection}
          />
        )}
        {task === "accessible" && (
          <div className="user-acc">
            <div className="acc-profiles" role="radiogroup" aria-label="无障碍表达">
              {(accProfiles.length > 0 ? accProfiles : FALLBACK_PROFILES).map((p) => (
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
            <div className="user-acc-body">
              <AccessibleMap
                mapId={mapId}
                profile={accProfile}
                referenceSpaceId={selectedSpaceId}
                selectedSpaceId={selectedSpaceId}
                onSelectSpace={(id) => setSelection(id ? { type: "space", id } : null)}
              />
            </div>
          </div>
        )}
        {task === "explore" && (
          <SensoryExplore
            mapId={mapId}
            doc={doc}
            building={building}
            floorName={floorName}
            initialGoalId={goalId || null}
            exitLabel="返回任务页"
            onStatus={onStatus}
            onExit={() => onTask("know")}
          />
        )}
        {task === "assistant" && (
          <SpaceAssistant
            mapId={mapId}
            doc={doc}
            onStatus={onStatus}
            onHandoff={(id) => {
              setGoalId(id);
              onTask("explore");
            }}
          />
        )}
      </div>
      <footer className="user-risk">模拟探索，不代表现场实际通行</footer>
    </div>
  );
}

function UserTaskBar({
  building,
  floorName,
  task,
  onTask,
  extra,
}: {
  building: string;
  floorName: string | null;
  task: UserTask;
  onTask: (t: UserTask) => void;
  extra?: ReactNode;
}) {
  return (
    <header className="user-top">
      <div className="user-where">
        <span className="user-building">{building}</span>
        {floorName && <span className="user-floor">{floorName}</span>}
      </div>
      <nav className="user-tabs" aria-label="用户任务">
        {USER_TASKS.map((t) => (
          <button
            key={t.id}
            className={task === t.id ? "on" : ""}
            aria-current={task === t.id ? "page" : undefined}
            title={t.desc}
            onClick={() => onTask(t.id)}
          >
            <Glyph name={t.id} />{t.label}
          </button>
        ))}
      </nav>
      <div className="top-right">
        <ThemeToggle />
        {extra}
      </div>
    </header>
  );
}

/** 认识空间：只读二维/三维 + 这一层有什么（不出现内部 id、图层开关、编辑与统计）。 */
function KnowSpace({
  doc,
  summary,
  mode,
  onMode,
  selection,
  onSelect,
}: {
  doc: MapDocument;
  summary: MapSummary | null;
  mode: "2d" | "3d";
  onMode: (m: "2d" | "3d") => void;
  selection: Selection | null;
  onSelect: (s: Selection | null) => void;
}) {
  const labels = useMemo(() => buildSpaceLabels(doc.spaces), [doc.spaces]);
  const highlight: MapHighlight = useMemo(
    () => (selection?.type === "space" ? { spaceIds: [selection.id] } : {}),
    [selection],
  );
  const kinds = useMemo(() => {
    const m = new Map<string, number>();
    for (const s of doc.spaces) {
      const k = kindCn(s.kind);
      m.set(k, (m.get(k) ?? 0) + 1);
    }
    return [...m.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0], "zh-Hans-CN"));
  }, [doc.spaces]);

  const selSpace = selection?.type === "space" ? doc.spaces.find((s) => s.id === selection.id) : null;
  const floorNames = doc.floors.map((f) => f.name).join("、");

  return (
    <div className="user-know">
      <div className="user-know-side">
        <h2 className="user-h2">这一层有什么</h2>
        <p className="home-hint">
          {summary?.building ?? doc.name}
          {floorNames ? ` · ${floorNames}` : ""}
        </p>
        <ul className="user-kinds">
          {kinds.map(([k, n]) => (
            <li key={k}>
              <span>{k}</span>
              <span className="mono">{n}</span>
            </li>
          ))}
        </ul>
        {selSpace ? (
          <p className="user-sel">
            已选：{labels[selSpace.id]}（{kindCn(selSpace.kind)}）
            <button className="small" onClick={() => onSelect(null)}>
              取消选择
            </button>
          </p>
        ) : (
          <p className="home-hint">在图上点选任意区域，即可了解它是什么。</p>
        )}
      </div>
      <div className="user-know-main">
        <div className="ws-tabs">
          <div className="seg" role="group" aria-label="空间模型视图">
            <button
              className={mode === "2d" ? "on" : ""}
              aria-pressed={mode === "2d"}
              onClick={() => onMode("2d")}
            >
              二维
            </button>
            <button
              className={mode === "3d" ? "on" : ""}
              aria-pressed={mode === "3d"}
              onClick={() => onMode("3d")}
            >
              三维
            </button>
          </div>
        </div>
        <div className="ws-body">
          {mode === "2d" ? (
            <Map2D
              doc={doc}
              layers={defaultLayerState()}
              selection={selection}
              onSelect={onSelect}
              draft={null}
              onDraft={() => {}}
              sourceImage={null}
              highlight={highlight}
              readOnly
            />
          ) : (
            <Map3D doc={doc} selection={selection} onSelect={onSelect} />
          )}
        </div>
      </div>
    </div>
  );
}
