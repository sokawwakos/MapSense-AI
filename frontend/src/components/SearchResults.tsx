/**
 * S2-10 / S2-10B 互联网检索结果面板。
 *
 * 诚实性要求（与后端一致）：
 * - 许可未知必须显式标「许可未知」，不得显示为可自由使用；
 * - 建筑 / 楼层无法确认时标「未核实」，不得显示猜测值；
 * - 只有 A 类（有几何依据的候选平面图）可以进入空间解析；
 * - 没有 A 类时明确说明「不生成二维/三维地图、拓扑关系与通行路径」，
 *   同时给出有来源依据的场所信息与语音播报。
 */
import { useEffect, useMemo, useRef, useState } from "react";
import type {
  SearchCandidate,
  SearchInfoItem,
  SearchProviderStat,
  SearchResponse,
} from "../lib/types";
import { speak, speechSupported, stopSpeech } from "../lib/speech";

const PROVIDER_LABELS: Record<string, string> = {
  wikimedia: "Wikimedia Commons",
  openverse: "Openverse",
  deepseek: "DeepSeek Search",
  deepseek_fetch: "DeepSeek Fetch",
  bocha: "博查 Web Search",
  brave: "Brave Search",
  tavily: "Tavily",
  page_extract: "网页内提取",
};

const CATEGORY_LABELS: Record<string, string> = {
  official: "官方网站",
  government: "政府/公共服务",
  venue: "场馆/机构",
  design: "建筑设计",
  news: "新闻媒体",
  open_media: "开放图片库",
  unknown: "来源未分类",
};

const IMAGE_TYPE_LABELS: Record<string, string> = {
  floor_plan: "楼层平面图",
  site_plan: "总平面图",
  guide_map: "导览图",
  location_map: "位置地图",
  exterior_photo: "建筑外观照片",
  interior_photo: "室内实景照片",
  document: "文档资料",
  unknown: "类型未判定",
};

const GROUP_META: Record<string, { title: string; hint: string }> = {
  A: {
    title: "A 可用于空间解析的候选平面图",
    hint:
      "已判定为平面图/总平面且与目标建筑相关，可导入做空间解析。" +
      "注意：解析引擎按色块连通域识别空间，只支持不同房间用不同颜色填充的彩色平面图；" +
      "黑白线稿、单色 CAD 出图即使被判为 A 类也会解析失败，系统如实报错、不生成虚假空间。",
  },
  B: {
    title: "B 需核查的场所导览图",
    hint: "可能是导览/布局图，但几何依据或相关性不足，需人工核查后再解析。",
  },
  C: {
    title: "C 有来源依据的场所信息",
    hint: "外观照片、位置地图、服务指南等：可作为信息依据，但不能作为几何依据。",
  },
};

function providerLabel(p: string): string {
  if (p === "ai_intent") return "WHU AI 意图解析";
  return PROVIDER_LABELS[p] ?? p;
}

function licenseLabel(item: SearchCandidate): string {
  if (!item.license_known) return "许可未知";
  return item.license ?? "许可未知";
}

/** 许可是否允许进入后续使用（未知或 All rights reserved 一律不放行）。 */
function licenseOk(item: SearchCandidate): boolean {
  const lic = (item.license ?? "").toLowerCase();
  return item.license_known && lic !== "" && !lic.includes("reserved");
}

function relevanceLabel(item: SearchCandidate): string {
  if (item.relevance_verified) {
    return item.relevance_basis ? `已核实：${item.relevance_basis}` : "已核实相关";
  }
  return "相关性未核实";
}

function CandidateCard({
  item,
  webEnabled,
  importingId,
  onImport,
  onEnableWeb,
}: {
  item: SearchCandidate;
  webEnabled: boolean;
  importingId: string | null;
  onImport: (item: SearchCandidate) => Promise<void>;
  onEnableWeb: () => void;
}) {
  const busy = importingId === item.id;
  const importable = item.group === "A";
  const licOk = licenseOk(item);

  return (
    <li className={`s210-card s210-g-${item.group}${licOk ? "" : " s210-lic-unknown"}`}>
      <div className="s210-thumb">
        {item.thumb_url ? (
          <img src={item.thumb_url} alt={item.title} loading="lazy" />
        ) : (
          <div className="s210-noimg" role="img" aria-label="无预览图">
            无预览图
          </div>
        )}
      </div>
      <div className="s210-body">
        <div className="s210-title">{item.title}</div>
        <div className="s210-tags">
          <span className={`s210-tag s210-type-${item.image_type}`}>
            {IMAGE_TYPE_LABELS[item.image_type] ?? item.image_type}
            {item.image_type_confidence === "unknown" ? "（未判定）" : ""}
          </span>
          <span className="s210-tag">
            {CATEGORY_LABELS[item.source_category] ?? item.source_category}
          </span>
          <span className="s210-tag">{providerLabel(item.provider)}</span>
          {item.from_page_extraction && <span className="s210-tag">网页内提取</span>}
          <span className={`s210-tag ${item.relevance_verified ? "ok" : "warn"}`}>
            {relevanceLabel(item)}
          </span>
          <span className={`s210-tag ${licOk ? "ok" : "warn"}`}>{licenseLabel(item)}</span>
          {item.width && item.height ? (
            <span className="s210-tag">
              {item.width}×{item.height}
            </span>
          ) : (
            <span className="s210-tag">尺寸未知</span>
          )}
        </div>
        {item.snippet && <p className="s210-snippet">{item.snippet}</p>}
        <div className="s210-meta">
          <span>来源：{item.source_site}</span>
          <span>建筑：{item.building ?? "未核实"}</span>
          <span>楼层：{item.floor ?? "未核实"}</span>
          {item.published && <span>发布：{item.published}</span>}
        </div>
        <div className="s210-actions">
          <a className="s210-link" href={item.original_url} target="_blank" rel="noreferrer noopener">
            查看原始来源
          </a>
          {item.page_url && item.page_url !== item.original_url && (
            <a className="s210-link" href={item.page_url} target="_blank" rel="noreferrer noopener">
              所在网页
            </a>
          )}
          {item.license_url && (
            <a className="s210-link" href={item.license_url} target="_blank" rel="noreferrer noopener">
              许可详情
            </a>
          )}
          {importable ? (
            <button
              className="primary small"
              disabled={busy || !webEnabled}
              onClick={() => void onImport(item)}
            >
              {busy ? "解析中…" : "导入并解析"}
            </button>
          ) : (
            <span className="s210-hint-inline" title="只有 A 类候选平面图可进入空间解析">
              不可直接解析
            </span>
          )}
          {!webEnabled && importable && (
            <button className="small" onClick={onEnableWeb}>
              允许访问互联网后导入
            </button>
          )}
        </div>
        {item.note && <p className="s210-note">{item.note}</p>}
      </div>
    </li>
  );
}

function InfoCard({ item }: { item: SearchInfoItem }) {
  return (
    <li className="s210-info">
      <div className="s210-title">{item.title}</div>
      <div className="s210-tags">
        <span className="s210-tag">
          {CATEGORY_LABELS[item.source_category] ?? item.source_category}
        </span>
        <span className="s210-tag">{providerLabel(item.provider)}</span>
        {item.published && <span className="s210-tag">{item.published}</span>}
      </div>
      {item.snippet && <p className="s210-snippet">{item.snippet}</p>}
      {item.content && (
        <details className="s210-content">
          <summary>
            网页正文摘要{item.content_title ? `：${item.content_title}` : ""}
            {item.content_reader === "deepseek_fetch" ? "（DeepSeek Fetch 读取）" : ""}
          </summary>
          <p className="s210-content-text">{item.content}</p>
          <p className="s210-content-note">
            正文由第三方抓取服务读取并去格式截断，非本项目原创内容；仅作信息参考。
          </p>
        </details>
      )}
      <a className="s210-link" href={item.url} target="_blank" rel="noreferrer noopener">
        查看来源：{item.source_site}
      </a>
    </li>
  );
}

function ProviderTable({ stats }: { stats: SearchProviderStat[] }) {
  if (stats.length === 0) return null;
  return (
    <details className="s210-providers" open>
      <summary>检索来源状态（{stats.length} 个来源）</summary>
      <table>
        <thead>
          <tr>
            <th>来源</th>
            <th>状态</th>
            <th>请求次数</th>
            <th>耗时</th>
            <th>图片</th>
            <th>网页</th>
            <th>可下载</th>
            <th>可解析</th>
            <th>网页内提取</th>
            <th>说明</th>
          </tr>
        </thead>
        <tbody>
          {stats.map((s) => (
            <tr key={s.provider}>
              <td>{providerLabel(s.provider)}</td>
              <td>
                {!s.enabled ? "未启用" : s.succeeded ? "成功" : s.queried ? "失败" : "未调用"}
              </td>
              <td>{s.calls ?? 0}</td>
              <td>{s.elapsed_ms == null ? "—" : `${s.elapsed_ms}ms`}</td>
              <td>{s.image_hits}</td>
              <td>{s.page_hits}</td>
              <td>{s.downloadable}</td>
              <td>{s.usable_for_parse}</td>
              <td>{s.extracted_hits}</td>
              <td className="s210-prov-note">{s.error ?? s.note ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}

export default function SearchResults({
  resp,
  web,
  importingId,
  onOpenMap,
  onImport,
  onEnableWeb,
}: {
  resp: SearchResponse;
  /** 是否允许访问互联网（后端联网开关状态）。 */
  web: boolean;
  importingId: string | null;
  onOpenMap: (mapId: string) => void;
  onImport: (item: SearchCandidate) => Promise<void>;
  onEnableWeb: () => void;
}) {
  const [speaking, setSpeaking] = useState(false);
  const broadcastRef = useRef<string | null>(resp.broadcast_text);

  const groups = useMemo(() => {
    const g: Record<string, SearchCandidate[]> = { A: [], B: [], C: [] };
    for (const r of resp.results) {
      const bucket = g[r.group] ?? g.C;
      bucket.push(r);
    }
    return g;
  }, [resp.results]);

  // 新结果到达时重置朗读状态（不自动朗读，避免未经用户操作就发声）。
  useEffect(() => {
    broadcastRef.current = resp.broadcast_text;
    setSpeaking(false);
  }, [resp]);

  function toggleSpeak() {
    const text = broadcastRef.current ?? "";
    if (speaking) {
      stopSpeech();
      setSpeaking(false);
      return;
    }
    speak(text, true, 1);
    setSpeaking(true);
  }

  const webEnabled = web;
  const unavailable = Object.entries(resp.providers_available ?? {})
    .filter(([, ok]) => !ok)
    .map(([k]) => providerLabel(k));
  const terms = [...(resp.intent.terms_zh ?? []), ...(resp.intent.terms_en ?? [])];

  return (
    <section className="s210-panel" aria-label="互联网检索结果">
      <div className="s210-head">
        <h2>互联网检索：{resp.query}</h2>
        <span className="s210-meta-inline">
          耗时 {resp.elapsed_ms}ms · 命中 {resp.results.length} 条 · 来源{" "}
          {resp.providers_queried.length > 0
            ? resp.providers_queried.map(providerLabel).join("、")
            : "无"}
        </span>
      </div>

      {terms.length > 0 && (
        <p className="s210-terms">
          检索词（{resp.intent.source === "ai" ? "AI 多语言扩展" : "规则扩展"}）：{terms.join(" / ")}
        </p>
      )}

      {resp.error && (
        <p className="err" role="alert">
          {resp.error}
        </p>
      )}

      {!resp.geometry_available && (
        <p className="s210-geo-note" role="status">
          {resp.geometry_note}
        </p>
      )}

      {resp.broadcast_text && (
        <div className="s210-broadcast">
          <p className="s210-broadcast-text">{resp.broadcast_text}</p>
          <button className="small" onClick={toggleSpeak} disabled={!speechSupported()}>
            {speaking ? "停止播报" : "语音播报"}
          </button>
        </div>
      )}

      {unavailable.length > 0 && (
        <p className="s210-hint">
          未启用的来源：{unavailable.join("、")}。在 .env 配置对应密钥后重启后端即可启用；
          系统不会用模拟结果冒充真实检索。
        </p>
      )}

      {!webEnabled && (
        <p className="s210-hint">
          当前未允许访问互联网，无法下载图片做空间解析。
          <button className="small" onClick={onEnableWeb}>
            允许访问互联网
          </button>
        </p>
      )}

      <ProviderTable stats={resp.provider_stats} />

      {resp.local_matches.length > 0 && (
        <div className="s210-local">
          <h3>本地已有空间</h3>
          <ul>
            {resp.local_matches.map((m) => (
              <li key={m.map_id}>
                <button className="sr-suggest" onClick={() => onOpenMap(m.map_id)}>
                  {m.title}
                  {m.floor_name ? ` · ${m.floor_name}` : ""}
                </button>
              </li>
            ))}
          </ul>
        </div>
      )}

      {(["A", "B", "C"] as const).map((g) => {
        const items = groups[g] ?? [];
        const meta = GROUP_META[g];
        if (items.length === 0 && g !== "A") return null;
        return (
          <div className="s210-group" key={g}>
            <h3>
              {meta.title}（{items.length}）
            </h3>
            <p className="s210-group-hint">{meta.hint}</p>
            {items.length === 0 ? (
              <p className="s210-empty">
                没有可核实的候选平面图。缺少几何依据时系统不生成地图、拓扑与通行路径。
              </p>
            ) : (
              <ul className="s210-grid">
                {items.map((item) => (
                  <CandidateCard
                    key={item.id}
                    item={item}
                    webEnabled={webEnabled}
                    importingId={importingId}
                    onImport={onImport}
                    onEnableWeb={onEnableWeb}
                  />
                ))}
              </ul>
            )}
          </div>
        );
      })}

      {resp.info_items.length > 0 && (
        <div className="s210-group">
          <h3>有来源依据的场所信息（{resp.info_items.length} 条）</h3>
          <p className="s210-group-hint">
            以下内容由来源站点真实提供，仅作信息参考；不含几何依据，不据此生成地图或路径。
          </p>
          <ul className="s210-info-list">
            {resp.info_items.map((it) => (
              <InfoCard key={it.url} item={it} />
            ))}
          </ul>
        </div>
      )}

      {resp.warnings.length > 0 && (
        <ul className="s210-warns">
          {resp.warnings.map((w, i) => (
            <li key={i}>{w}</li>
          ))}
        </ul>
      )}
    </section>
  );
}
