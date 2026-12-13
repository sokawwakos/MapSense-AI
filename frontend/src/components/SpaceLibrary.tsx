import Glyph from "./Glyph";
import { useMemo, useState } from "react";
import type { MapSummary } from "../lib/types";
import {
  NO_FLOOR,
  UNGROUPED,
  groupSpaces,
  matchQuery,
  sourceLabel,
  type BuildingGroup,
  type SpaceItem,
} from "../lib/spaces";
import { addHref, libraryHref, proHref, userHref } from "../lib/nav";
import { useVoiceInput } from "../lib/useVoiceInput";
import { TopBar } from "./TopBar";

/**
 * 空间库（S2-09 §4）。
 *
 * 替换原来把建筑、楼层、测试案例混在一个下拉框里的做法：
 * 建筑 → 楼层两级组织，个人上传与专业测试数据分区，
 * 「我的上传」明确标注为本机空间，不做虚假云同步。
 */

interface Props {
  maps: MapSummary[];
  mapsLoading: boolean;
  mapsError: string | null;
  onRefreshMaps: () => void;
  initialQuery?: string;
}

export function SpaceLibrary({ maps, mapsLoading, mapsError, onRefreshMaps, initialQuery }: Props) {
  const [q, setQ] = useState(initialQuery ?? "");
  const [showTest, setShowTest] = useState(false);
  const voice = useVoiceInput(setQ);

  const groups = useMemo(() => groupSpaces(maps, { includeTest: showTest }), [maps, showTest]);
  const kw = q.trim();
  const filtered = useMemo(() => {
    if (!kw) return groups;
    const ids = new Set(matchQuery(maps, kw).map((m) => m.id));
    return groups
      .map((g) => ({ ...g, items: g.items.filter((it) => ids.has(it.map.id)) }))
      .filter((g) => g.items.length > 0);
  }, [groups, maps, kw]);

  const totalShown = filtered.reduce((n, g) => n + g.items.length, 0);

  return (
    <div className="page">
      <TopBar section="library" />
      <div className="page-scroll">
        <div className="lib">
          <div className="lib-head">
            <div>
              <h1 className="page-title">空间库</h1>
            </div>
            <a className="primary lib-add" href={addHref()}>
              添加新空间
            </a>
          </div>

          <div className="lib-tools">
            <input
              className="lib-search"
              aria-label="搜索建筑或楼层"
              placeholder="搜索建筑或楼层…"
              value={q}
              onChange={(e) => setQ(e.target.value)}
            />
            <button
              type="button"
              aria-pressed={voice.listening}
              onClick={() => (voice.listening ? voice.stop() : voice.start())}
              title={voice.supported ? "语音搜索" : "当前浏览器不支持语音识别"}
            >
              {voice.listening ? "正在聆听…" : "语音搜索"}
            </button>
            <label className="lib-test">
              <input
                type="checkbox"
                checked={showTest}
                onChange={(e) => setShowTest(e.target.checked)}
              />
              显示专业测试数据
            </label>
            <span className="lib-count">
              {mapsLoading ? "加载中…" : `${totalShown} 个空间`}
            </span>
            <button className="small" onClick={onRefreshMaps}>
              刷新
            </button>
          </div>
          {voice.error && (
            <p className="err" role="alert">
              语音输入不可用：{voice.error}
            </p>
          )}
          {mapsError && (
            <p className="err" role="alert">
              空间列表读取失败：{mapsError}
            </p>
          )}

          {!mapsLoading && maps.length === 0 && !mapsError && (
            <div className="lib-empty">
              <p>空间库中还没有可用空间。</p>
              <a className="primary" href={addHref()}>
                上传平面图
              </a>
            </div>
          )}

          {kw && totalShown === 0 && !mapsLoading && (
            <div className="lib-empty">
              <p>
                没有找到与「{kw}」匹配的空间。平台不会根据名称生成建筑内部结构。
              </p>
              <a className="primary" href={addHref()}>
                上传该建筑的平面图
              </a>
            </div>
          )}

          {filtered.map((g) => (
            <BuildingBlock key={g.key} group={g} />
          ))}

          <p className="lib-foot">
            <a href={libraryHref()}>清空筛选</a>
          </p>
        </div>
      </div>
    </div>
  );
}

function BuildingBlock({ group }: { group: BuildingGroup }) {
  const tag = group.isUploadGroup ? "本机空间" : group.isTestGroup ? "专业测试数据" : "真实空间";
  return (
    <section className="lib-group" aria-label={group.name}>
      <div className="lib-group-head">
        <h2>{group.name === UNGROUPED ? "未标注建筑" : group.name}</h2>
        <span className="badge">{tag}</span>
      </div>
      <div className="lib-floors">
        {group.items.map((it) => (
          <SpaceCard key={it.map.id} item={it} />
        ))}
      </div>
    </section>
  );
}

function SpaceCard({ item }: { item: SpaceItem }) {
  const m = item.map;
  const floor = m.floor_name ?? (item.floorLabel === NO_FLOOR ? "未标注楼层" : item.floorLabel);
  const src = sourceLabel(item);
  return (
    <div className="space-card">
      <div className="space-card-name">{floor}</div>
      <div className="space-card-meta">
        
        {item.isUpload && m.title+" · "}
        {`${m.counts.spaces} 个空间 / ${m.counts.connectors} 条候选连接`}
      </div>
      <details className="space-card-meta"><summary>图纸来源</summary>{m.title} · {src}</details>
      <div className="space-card-actions">
        <a className="primary small" href={userHref(m.id)}>
          <Glyph name="explore"/>开始探索
        </a>
        <a className="small" href={proHref("import", m.id)}>
          <Glyph name="pro"/>专业工作台
        </a>
      </div>
    </div>
  );
}
