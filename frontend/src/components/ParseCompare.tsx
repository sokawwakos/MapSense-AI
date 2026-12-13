import { useEffect, useState } from "react";
import { fetchMap, parseOriginalUrl, parsePreviewUrl } from "../lib/api";
import { kindCn } from "../lib/labels";
import type { MapDocument, ParseJob } from "../lib/types";

/**
 * P01 四栏对照：原图 → 解析结果 → 几何提取 → 语义结果。
 *
 * 四栏全部来自后端真实产物，不做任何模拟：
 * - 原图：上传落盘的原始图片（/parse/{id}/original）
 * - 解析：色块（空间候选）叠加图（/parse/{id}/preview/regions）
 * - 几何：分隔带→墙体候选图（/parse/{id}/preview/separators）
 * - 语义：已导入的 MapDocument 真实语义统计（名称/类型/核验状态分布）
 *
 * 语义栏在地图未导入时明确写「尚未导入」，不伪造识别过程。
 */

interface Props {
  job: ParseJob;
}

const VERIFY_CN: Record<string, string> = {
  verified: "已核验",
  manual: "人工确认",
  ai_proposed: "AI 提案（未核验）",
  unknown: "未知",
};

/** 来源类别中文（与 ParseWorkbench 的枚举一致，仅用于展示）。 */
const SOURCE_KIND_CN: Record<string, string> = {
  official_document: "官方文件",
  third_party: "第三方图纸",
  field_survey: "实地采集",
  synthetic: "合成/演示数据",
  ai_inference: "AI 推断",
};

function countBy<T>(items: T[], key: (t: T) => string): Record<string, number> {
  const out: Record<string, number> = {};
  for (const it of items) {
    const k = key(it);
    out[k] = (out[k] ?? 0) + 1;
  }
  return out;
}

function Dist({ title, dist, cn }: { title: string; dist: Record<string, number>; cn: (k: string) => string }) {
  const entries = Object.entries(dist).sort((a, b) => b[1] - a[1]);
  if (entries.length === 0) return null;
  return (
    <div className="p01c-dist">
      <div className="p01c-dist-h">{title}</div>
      {entries.map(([k, v]) => (
        <div className="p01c-dist-row" key={k}>
          <span>{cn(k)}</span>
          <span className="mono">{v}</span>
        </div>
      ))}
    </div>
  );
}

export default function ParseCompare({ job }: Props) {
  const [doc, setDoc] = useState<MapDocument | null>(null);
  const [docError, setDocError] = useState<string | null>(null);
  const [failed, setFailed] = useState<Record<string, boolean>>({});

  const imported = job.status === "imported" && !job.diagnostic_only;

  useEffect(() => {
    setDoc(null);
    setDocError(null);
    setFailed({});
    if (!imported) return;
    let alive = true;
    fetchMap(job.map_id)
      .then((d) => {
        if (alive) setDoc(d);
      })
      .catch((e) => {
        if (alive) setDocError(String(e));
      });
    return () => {
      alive = false;
    };
  }, [job.map_id, imported]);

  const img = (name: string, url: string | null, alt: string) => {
    if (!url || failed[name]) {
      return <div className="muted p01c-empty">该任务没有此产物（未生成或解析未产出）</div>;
    }
    return (
      <img
        className="p01-img"
        src={url}
        alt={alt}
        onError={() => setFailed((f) => ({ ...f, [name]: true }))}
      />
    );
  };

  const previews = job.previews ?? {};
  const stats = job.stats ?? {};
  const input = job.input ?? null;

  return (
    <div className="panel">
      <div className="panel-body">
        <div className="p01c-grid">
          <div className="p01c-col">
            <div className="p01c-h">
              1 原图
            </div>
            {img("original", parseOriginalUrl(job.map_id), `${job.map_id} 原图`)}
            <div className="p01c-cap">
              {job.width && job.height ? (
                <>
                  <span className="mono">{job.width} × {job.height}</span> 像素
                </>
              ) : null}
              {" · "}
              <span title={job.meta.source_url ? `来源 URL 已登记：${job.meta.source_url}` : "未登记来源 URL"}>
                {SOURCE_KIND_CN[job.meta.source_kind] ?? job.meta.source_kind}
              </span>
              {input?.downscaled && (
                <>
                  <br />
                  <span className="mono">
                    原图 {input.original_width} × {input.original_height}
                  </span>
                  ，解析图{" "}
                  <span className="mono">
                    {input.parse_width} × {input.parse_height}
                  </span>
                  （等比例 {input.scale.toFixed(4)}，{input.interpolation}）。原图完整保留，
                  解析坐标为解析图像素坐标，回原图需除以该比例；降采样不产生比例尺。
                </>
              )}
            </div>
          </div>

          <div className="p01c-col">
            <div className="p01c-h">
              2 解析结果 <span className="muted mono">色块 = 空间候选</span>
            </div>
            {img("regions", previews.regions ? parsePreviewUrl(job.map_id, "regions") : null, `${job.map_id} 色块叠加`)}
            <div className="p01c-cap">
              识别色块 <span className="mono">{stats.region_count ?? "—"}</span> 个；主色{" "}
              <span className="mono">{stats.palette_colors ?? "—"}</span> 色；未归类像素{" "}
              {stats.unclassified_ratio !== undefined ? (
                <span className="mono">{(Number(stats.unclassified_ratio) * 100).toFixed(2)}%</span>
              ) : (
                <span className="mono">—</span>
              )}
            </div>
          </div>

          <div className="p01c-col">
            <div className="p01c-h">
              3 几何提取 <span className="muted mono">墙体与开口候选</span>
            </div>
            {img(
              "separators",
              previews.separators ? parsePreviewUrl(job.map_id, "separators") : null,
              `${job.map_id} 墙体候选`,
            )}
            <div className="p01c-cap">
              墙体 <span className="mono">{stats.wall_count ?? "—"}</span> 段；门洞候选{" "}
              <span className="mono">{stats.opening_count ?? "—"}</span> 处；被拒几何{" "}
              <span className="mono">{stats.rejected_geometry ?? 0}</span>
            </div>
          </div>

          <div className="p01c-col">
            <div className="p01c-h">
              4 语义结果 <span className="muted mono">当前地图数据</span>
            </div>
            {!imported ? (
              <div className="p01c-sem">
                <div className="muted">
                  尚未导入工作台，语义层为空。名称与用途需人工逐项确认。
                </div>
              </div>
            ) : docError ? (
              <div className="err">{docError}</div>
            ) : !doc ? (
              <div className="muted p01c-empty">正在读取地图数据…</div>
            ) : (
              <div className="p01c-sem">
                <div className="p01c-sem-head">
                  <span className="mono">{doc.id}</span>
                  <span>
                    空间 {doc.spaces.length} · 墙 {doc.walls.length} · 开口 {doc.openings.length} · 连接{" "}
                    {doc.connectors.length} · 设施 {doc.facilities.length}
                  </span>
                </div>
                <Dist
                  title="名称登记"
                  cn={(k) => (k === "named" ? "已命名" : "名称待补充")}
                  dist={countBy(doc.spaces, (s) => (s.name && s.name.trim() ? "named" : "unnamed"))}
                />
                <Dist
                  title="空间类型"
                  cn={(k) => kindCn(k)}
                  dist={countBy(doc.spaces, (s) => s.kind)}
                />
                <Dist
                  title="空间核验状态"
                  cn={(k) => VERIFY_CN[k] ?? k}
                  dist={countBy(doc.spaces, (s) => s.verification)}
                />
                <Dist
                  title="连接体核验状态"
                  cn={(k) => VERIFY_CN[k] ?? k}
                  dist={countBy(doc.connectors, (c) => c.verification)}
                />
                <div className="note">
                  当前地图：{doc.spaces.length}个空间，{doc.connectors.length}条候选连接；现场通行均未核验。
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
    </div>
  );
}
