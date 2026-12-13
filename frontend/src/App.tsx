import { useCallback, useEffect, useMemo, useState } from "react";
import {
  fetchAccessibleProfiles,
  fetchMap,
  fetchMaps,
  fetchTopology,
} from "./lib/api";
import type {
  AccessibleProfile,
  AccessibleProfileMeta,
  MapDocument,
  MapSummary,
  TopologyPayload,
} from "./lib/types";
import {
  parseRoute,
  proHref,
  userHref,
  type ProStage,
  type Route,
  type UserTask,
} from "./lib/nav";
import { pickDefault } from "./lib/spaces";
import { Home } from "./components/Home";
import { SpaceLibrary } from "./components/SpaceLibrary";
import { AddSpace } from "./components/AddSpace";
import SpaceUserShell from "./components/SpaceUserShell";
import ProWorkbench from "./components/ProWorkbench";

/**
 * 应用外壳（S2-09 产品信息架构重组）。
 *
 * 这里只做三件事：
 * 1. hash 路由 → 页面（首页 / 空间库 / 添加空间 / 普通用户端 / 专业工作台）；
 * 2. 当前空间的文档与拓扑生命周期：切换空间时彻底重置，避免上一个空间的
 *    选中项、分析高亮与统计串到当前空间（S2-05 F04 的教训）；
 * 3. 跨页面共享的无障碍表达模式。
 *
 * 界面与算法都在 components/ 下，本文件不承载业务逻辑。
 */

function currentRoute(): Route {
  return parseRoute(typeof window === "undefined" ? "" : window.location.hash);
}

export default function App() {
  const [route, setRoute] = useState<Route>(currentRoute);
  const [maps, setMaps] = useState<MapSummary[]>([]);
  const [mapsLoading, setMapsLoading] = useState(true);
  const [mapsError, setMapsError] = useState<string | null>(null);

  /** 路由未显式指定空间时，记住上一次浏览的空间。 */
  const [lastMapId, setLastMapId] = useState("");
  const [doc, setDoc] = useState<MapDocument | null>(null);
  const [topo, setTopo] = useState<TopologyPayload | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [status, setStatus] = useState("就绪");
  const [accProfile, setAccProfile] = useState<AccessibleProfile>("high_contrast");
  const [accProfiles, setAccProfiles] = useState<AccessibleProfileMeta[]>([]);

  useEffect(()=>{
    const profile = (e:Event) => {
      const value = (e as CustomEvent).detail;
      if (["standard","high_contrast","large_print","simplified","tactile"].includes(value)) setAccProfile(value);
    };
    window.addEventListener("guide-profile",profile);
    return ()=>window.removeEventListener("guide-profile",profile);
  },[]);
  const routeMapId =
    route.name === "user" ? route.mapId : route.name === "pro" ? route.mapId : null;

  const mapId = useMemo(() => {
    if (routeMapId) return routeMapId;
    if (lastMapId) return lastMapId;
    return mapsLoading ? "" : (pickDefault(maps)?.id ?? "");
  }, [routeMapId, lastMapId, maps, mapsLoading]);

  const summary = maps.find((m) => m.id === mapId) ?? null;

  /* ---------- 路由 ---------- */
  useEffect(() => {
    const onHash = () => setRoute(currentRoute());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);

  useEffect(() => {
    if (routeMapId) setLastMapId(routeMapId);
  }, [routeMapId]);

  /* ---------- 空间清单 ---------- */
  const refreshMaps = useCallback(async () => {
    try {
      setMaps(await fetchMaps());
      setMapsError(null);
    } catch (e) {
      setMapsError(String(e));
    } finally {
      setMapsLoading(false);
    }
  }, []);

  useEffect(() => {
    void refreshMaps();
  }, [refreshMaps]);

  /* ---------- 当前空间的文档、拓扑与无障碍表达清单 ---------- */
  useEffect(() => {
    setDoc(null);
    setTopo(null);
    setError(null);
    setAccProfiles([]);
    if (!mapId) return;
    let cancelled = false;
    setBusy(true);
    void (async () => {
      try {
        const [d, t] = await Promise.all([fetchMap(mapId), fetchTopology(mapId)]);
        if (cancelled) return;
        setDoc(d);
        setTopo(t);
        const iso = t.isolated_spaces.length;
        setStatus(
          `已加载 ${d.name} · 候选连接 ${d.connectors.length} 条${
            iso > 0 ? ` · 未登记连接 ${iso} 个空间` : ""
          }`,
        );
      } catch (e) {
        if (!cancelled) setError(String(e));
      } finally {
        if (!cancelled) setBusy(false);
      }
    })();
    fetchAccessibleProfiles(mapId)
      .then((p) => {
        if (!cancelled) setAccProfiles(p);
      })
      .catch(() => {
        if (!cancelled) setAccProfiles([]);
      });
    return () => {
      cancelled = true;
    };
  }, [mapId]);

  /* ---------- 导航 ---------- */
  const goTask = useCallback(
    (task: UserTask) => {
      window.location.hash = userHref(mapId, task);
    },
    [mapId],
  );

  const goStage = useCallback(
    (stage: ProStage, mode3d = false) => {
      window.location.hash = proHref(stage, mapId || null, mode3d);
    },
    [mapId],
  );

  /* ---------- 页面 ---------- */
  if (route.name === "library") {
    return (
      <SpaceLibrary
        maps={maps}
        mapsLoading={mapsLoading}
        mapsError={mapsError}
        onRefreshMaps={refreshMaps}
        initialQuery={route.query}
      />
    );
  }

  if (route.name === "add") {
    return (
      <AddSpace
        initialJobId={route.jobId}
        onImported={(id) => {
          setLastMapId(id);
          // 导入后必须刷新空间清单，否则从「添加新空间」跳回空间库时看不到新空间
          void refreshMaps();
        }}
        onStatus={setStatus}
      />
    );
  }

  if (route.name === "user") {
    if (!doc) {
      return (
        <LoadingPage
          label={
            mapsLoading || busy
              ? "正在加载空间数据…"
              : "该空间暂无可用地图数据，请返回空间库选择其他空间"
          }
          error={error}
          onRetry={refreshMaps}
        />
      );
    }
    return (
      <SpaceUserShell
        key={`${mapId}:${route.task}`}
        mapId={mapId}
        doc={doc}
        summary={summary}
        task={route.task}
        accProfile={accProfile}
        accProfiles={accProfiles}
        onAccProfile={setAccProfile}
        onTask={goTask}
        onStatus={setStatus}
        extra={<UserExtra mapId={mapId} />}
      />
    );
  }

  if (route.name === "pro") {
    return (
      <ProWorkbench
        key={mapId}
        stage={route.stage}
        mode3d={route.mode3d}
        topo={topo}
        onStage={goStage}
        onDoc={setDoc}
        onTopo={setTopo}
        onImported={(id) => {
          setLastMapId(id);
          window.location.hash = proHref("edit", id);
        }}
        onRefreshMaps={refreshMaps}
        accProfile={accProfile}
        accProfiles={accProfiles}
        onAccProfile={setAccProfile}
        busy={busy}
        error={error}
        status={status}
        mapId={mapId}
        doc={doc}
        summary={summary}
        onStatus={setStatus}
        onBusy={setBusy}
        onError={setError}
      />
    );
  }

  return (
    <Home
      maps={maps}
      mapsLoading={mapsLoading}
      mapsError={mapsError}
      onRefreshMaps={refreshMaps}
    />
  );
}

/** 用户端顶栏附加操作：无障碍直达入口、更换空间、进入专业工作台。 */
function UserExtra({ mapId }: { mapId: string }) {
  return (
    <>
      <a className="acc-entry" href="#sensory">
        进入空间探索
      </a>
      <a className="small" href="#/library">
        更换空间
      </a>
      <a className="small" href={proHref("edit", mapId)}>
        专业工作台
      </a>
    </>
  );
}

function LoadingPage({
  label,
  error,
  onRetry,
}: {
  label: string;
  error: string | null;
  onRetry: () => void;
}) {
  return (
    <div className="page">
      <div className="page-scroll">
        <div className="lib">
          <h1 className="page-title">空间</h1>
          {error ? (
            <p className="err" role="alert">
              空间数据加载失败：{error}
              <button className="small" onClick={onRetry}>
                重试
              </button>
            </p>
          ) : (
            <p className="home-hint">
              <span className="spin" /> {label}
            </p>
          )}
        </div>
      </div>
    </div>
  );
}
