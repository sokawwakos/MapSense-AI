import Glyph from "./Glyph";
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  MapSummary,
  SearchCapabilities,
  SearchCandidate,
  SearchResponse,
} from "../lib/types";
import {
  NO_FLOOR,
  exampleGroups,
  groupSpaces,
  matchQuery,
  pickDefault,
  spaceLabel,
  type BuildingGroup,
} from "../lib/spaces";
import { addHref, libraryHref, userHref } from "../lib/nav";
import {
  fetchSearchCapabilities,
  importSearchCandidate,
  searchSpaces,
} from "../lib/api";
import { useVoiceInput } from "../lib/useVoiceInput";
import { TopBar } from "./TopBar";
import SearchResults from "./SearchResults";

/**
 * 产品首页（S2-09 §3）。
 *
 * 首页不是工作台，也不是数据看板：它只回答「我要做什么」。
 * 因此这里没有图层、几何、日志、指标，也没有 P01—P05 编号。
 */

interface Props {
  maps: MapSummary[];
  mapsLoading: boolean;
  mapsError: string | null;
  onRefreshMaps: () => void;
}

export function Home({ maps, mapsLoading, mapsError, onRefreshMaps }: Props) {
  const [q, setQ] = useState("");
  const [web, setWeb] = useState(true);
  const [searching, setSearching] = useState(false);
  const [resp, setResp] = useState<SearchResponse | null>(null);
  const [importingId, setImportingId] = useState<string | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [caps, setCaps] = useState<SearchCapabilities | null>(null);
  const inputRef = useRef<HTMLInputElement>(null);

  const groups = useMemo(() => exampleGroups(groupSpaces(maps)), [maps]);
  const results = useMemo(() => matchQuery(maps, q), [maps, q]);
  const voice = useVoiceInput(setQ);

  // 联网检索来源真实可用性（Wikimedia 无需密钥；Brave/Tavily 需后端配置密钥）。
  useEffect(() => {
    fetchSearchCapabilities()
      .then(setCaps)
      .catch(() => setCaps(null));
  }, []);

  const openSpace = (mapId: string) => {
    location.hash = userHref(mapId);
  };

  const submit = async (forceWeb?: boolean) => {
    setLoadErr(null);
    const kw = q.trim();
    if (!kw) {
      setResp(null);
      location.hash = libraryHref(q);
      return;
    }
    const useWeb = forceWeb ?? web;
    setSearching(true);
    try {
      const r = await searchSpaces(kw, useWeb);
      setResp(r);
      // 本地模式命中空间库时直接进入（快速路径）
      if (!useWeb && r.local_matches.length > 0) {
        openSpace(r.local_matches[0].map_id);
      }
    } catch (e) {
      setResp(null);
      setLoadErr(`检索失败：${e}`);
    } finally {
      setSearching(false);
    }
  };

  const importCandidate = async (c: SearchCandidate) => {
    setLoadErr(null);
    setImportingId(c.id);
    try {
      const job = await importSearchCandidate({
        download_url: c.original_url,
        title: c.title,
        building: c.building,
        floor: c.floor,
        floor_level: c.floor_level,
        license_name: c.license,
        source_url: c.original_url,
        source_site: c.source_site,
        source_kind: "third_party",
      });
      // 进入「添加新空间」并自动选中该解析任务
      location.hash = addHref(job.map_id);
    } catch (e) {
      setLoadErr(`导入失败：${e}`);
      setImportingId(null);
    }
  };

  const enableWeb = () => {
    setWeb(true);
    void submit(true);
  };

  const createMap = () => {
    const def = pickDefault(maps);
    if (def) location.hash = `#/pro/generate?m=${encodeURIComponent(def.id)}`;
    else location.hash = "#/add";
  };

  return (
    <div className="page">
      <TopBar />
      <div className="page-scroll">
        <div className="home">
          <h1 className="home-title">想探索哪里？</h1>

          <form
            className="home-search"
            onSubmit={(e) => {
              e.preventDefault();
              void submit();
            }}
          >
            <div className="search-bar" role="search">
              <input
                ref={inputRef}
                className="home-input"
                aria-label="建筑、场馆或想完成的事情"
                placeholder="搜索场所或描述需求"
                value={q}
                onChange={(e) => {
                  setQ(e.target.value);
                  setResp(null);
                  setLoadErr(null);
                }}
              />
              <div className="search-tools">
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="上传平面图"
                  title="上传平面图"
                  onClick={() => (location.hash = "#/add")}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                    <path d="M4 16v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2M12 4v12m0-12-4 4m4-4 4 4" />
                  </svg>
                </button>
                <button
                  type="button"
                  className={`toggle-btn${web ? " on" : ""}`}
                  aria-pressed={web}
                  aria-label="联网搜索"
                  title={web ? "联网搜索已开启" : "联网搜索已关闭，仅搜索本地空间库"}
                  onClick={() => setWeb((v) => !v)}
                >
                  <span className="toggle-dot" aria-hidden="true" />
                  <span>联网</span>
                </button>
                <button
                  type="button"
                  className="icon-btn"
                  aria-label="语音输入"
                  aria-pressed={voice.listening}
                  title={
                    voice.supported
                      ? "用语音说出建筑或场馆名称"
                      : "当前浏览器不支持语音输入"
                  }
                  onClick={() => {
                    if (voice.listening) voice.stop();
                    else voice.start();
                    setLoadErr(null);
                  }}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                    <rect x="9" y="2" width="6" height="12" rx="3" />
                    <path d="M5 10v1a7 7 0 0 0 14 0v-1M12 18v4" />
                  </svg>
                </button>
                <button
                  type="submit"
                  className="send-btn"
                  aria-label="发送检索"
                  disabled={searching}
                >
                  <svg viewBox="0 0 24 24" aria-hidden="true" focusable="false">
                    <path d="M3 11l18-8-8 18-2-8-8-2z" />
                  </svg>
                </button>
              </div>
            </div>
          </form>

          <p className="ms-hidden" role="status">
            {web
              ? `联网搜索已开启${
                  caps
                    ? `（${caps.deepseek ? "DeepSeek Search · " : ""}Wikimedia · Openverse${caps.bocha ? " · 博查" : ""}${caps.brave ? " · Brave" : ""}${caps.tavily ? " · Tavily" : ""}）`
                    : ""
                }`
              : "联网搜索已关闭：仅搜索本地空间库"}
          </p>

          {voice.listening && (
            <p className="home-voice-live" role="status">
              正在聆听，请说出建筑或场馆名称{voice.transcript ? `：${voice.transcript}` : ""}
            </p>
          )}
          {voice.error && (
            <p className="err" role="alert">
              语音输入不可用：{voice.error}
            </p>
          )}
          {!voice.supported && (
            <p className="home-hint">
              当前浏览器不支持语音识别，可直接输入，或使用「上传平面图」。
            </p>
          )}

          {searching && (
            <p className="home-hint" role="status">
              <span className="spin" /> 正在检索本地空间库
              {web ? "与互联网公开平面图…" : "…"}
            </p>
          )}

          {!searching && !resp && results.length > 0 && (
            <ul className="sr-local sr-inline" aria-label="本地空间建议">
              {results.slice(0, 5).map((m) => (
                <li key={m.id}>
                  <button className="sr-suggest" onClick={() => openSpace(m.id)}>
                    {spaceLabel(m)}
                  </button>
                </li>
              ))}
            </ul>
          )}

          {mapsError && (
            <p className="err" role="alert">
              空间列表读取失败：{mapsError}
              <button className="small" onClick={onRefreshMaps}>
                重试
              </button>
            </p>
          )}
          {loadErr && (
            <p className="err" role="alert">
              {loadErr}
            </p>
          )}

          {resp && (
            <SearchResults
              resp={resp}
              web={web}
              importingId={importingId}
              onOpenMap={openSpace}
              onImport={importCandidate}
              onEnableWeb={enableWeb}
            />
          )}

          <div className="home-entry">
            <a className="entry-card" href={libraryHref()}>
              <Glyph name="explore"/><span className="entry-title">探索空间</span>
            </a>
            <button className="entry-card" onClick={createMap}>
              <Glyph name="pro"/><span className="entry-title">创建无障碍地图</span>
            </button>
          </div>

          <section className="home-section" aria-label="示例空间">
            <h2>示例空间</h2>
            {mapsLoading && !groups.length ? <p role="status">正在加载空间…</p> : groups.length === 0 ? (
              <p className="home-hint">
                空间库还是空的。
                <button className="small" onClick={onRefreshMaps}>
                  重新加载
                </button>
                或
                <button className="small" onClick={() => (location.hash = "#/add")}>
                  上传平面图
                </button>
              </p>
            ) : (
              <div className="example-grid">
                {groups.map((g) => (
                  <ExampleCard key={g.key} group={g} onOpen={openSpace} />
                ))}
              </div>
            )}
          </section>

          <section className="home-section home-retrieval" aria-label="查找其他建筑">
            <details><summary>找不到建筑？</summary><p>请上传已获授权的平面图（PNG、JPG、SVG 或 PDF）。</p></details>
          </section>
        </div>
      </div>
    </div>
  );
}

function ExampleCard({ group, onOpen }: { group: BuildingGroup; onOpen: (mapId: string) => void }) {
  const first = group.items[0];
  const multi = group.items.length > 1;
  return (
    <div className="example-card">
      <div className="example-name">{group.name}</div>
      {multi ? (
        <ul className="example-floors">
          {group.items.map((it) => (
            <li key={it.map.id}>
              <button className="example-floor" onClick={() => onOpen(it.map.id)}>
                {it.floorLabel === NO_FLOOR ? spaceLabel(it.map) : it.floorLabel}
              </button>
            </li>
          ))}
        </ul>
      ) : (
        <>
          <p className="example-desc">
            {first.floorLabel === NO_FLOOR ? spaceLabel(first.map) : first.floorLabel}
            {` · ${first.map.counts.spaces} 个空间`}
          </p>
          <button className="primary example-open" onClick={() => onOpen(first.map.id)}>
            开始探索
          </button>
        </>
      )}
    </div>
  );
}
