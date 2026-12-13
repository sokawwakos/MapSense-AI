/**
 * S2-09：产品信息架构路由（hash 路由，无额外依赖）。
 *
 * 新站点结构：
 * - `#/`                     产品首页（首次进入即首页）
 * - `#/library`              空间库
 * - `#/add`                  添加新空间（真实上传解析）
 * - `#/space/:mapId/:task`   普通用户端（四个任务）
 * - `#/pro/:stage`           专业地图工作台（地图生产流程）
 *
 * 兼容 S2-08 及更早的深链（F10 无障碍直达入口、回归脚本、用户收藏）：
 * `#p01 #2d #3d #topo #accessible #sensory` 一律解析到专业工作台对应阶段。
 */

export type UserTask = "know" | "accessible" | "explore" | "assistant";
export type ProStage = "import" | "edit" | "relation" | "generate" | "preview";

export type Route =
  | { name: "home" }
  | { name: "library"; query: string }
  | { name: "add"; jobId: string | null }
  | { name: "user"; mapId: string; task: UserTask }
  | { name: "pro"; stage: ProStage; mapId: string | null; mode3d: boolean };

export const USER_TASKS: { id: UserTask; label: string; desc: string }[] = [
  { id: "know", label: "认识空间", desc: "先看这一层有哪些房间、门和通道" },
  { id: "accessible", label: "无障碍地图", desc: "高对比、大字号、简化与触觉表达" },
  { id: "explore", label: "沉浸式探索", desc: "语音、空间音频与行前逐步预演" },
  { id: "assistant", label: "AI 空间助手", desc: "用自然语言问位置、路线和设施" },
];

export const PRO_STAGES: { id: ProStage; label: string }[] = [
  { id: "import", label: "导入与解析" },
  { id: "edit", label: "地图编辑" },
  { id: "relation", label: "关系核查" },
  { id: "generate", label: "无障碍生成" },
  { id: "preview", label: "用户端预览" },
];

const LEGACY: Record<string, { stage: ProStage; mode3d?: boolean }> = {
  p01: { stage: "import" },
  "2d": { stage: "edit" },
  "3d": { stage: "edit", mode3d: true },
  topo: { stage: "relation" },
  accessible: { stage: "generate" },
  sensory: { stage: "preview" },
};

const USER_TASK_SET = new Set<string>(USER_TASKS.map((t) => t.id));
const PRO_STAGE_SET = new Set<string>(PRO_STAGES.map((s) => s.id));

/** 专业工作台阶段 → 旧 hash（用于保持可分享、可收藏的短链）。 */
export const STAGE_LEGACY_HASH: Record<ProStage, string> = {
  import: "p01",
  edit: "2d",
  relation: "topo",
  generate: "accessible",
  preview: "sensory",
};

export function parseRoute(rawHash: string): Route {
  const h = (rawHash ?? "").replace(/^#/, "").trim();
  if (!h) return { name: "home" };

  // 旧深链优先：#2d / #sensory 等（无斜杠、单段）
  const legacy = LEGACY[h.toLowerCase()];
  if (legacy) {
    return { name: "pro", stage: legacy.stage, mapId: null, mode3d: Boolean(legacy.mode3d) };
  }

  const [pathPart, queryPart] = h.split("?");
  const params = new URLSearchParams(queryPart ?? "");
  const segs = pathPart.split("/").filter(Boolean);

  if (segs[0] === "library") return { name: "library", query: params.get("q") ?? "" };
  if (segs[0] === "add") {
    const jobId = params.get("job");
    return { name: "add", jobId: jobId ? decodeURIComponent(jobId) : null };
  }

  if (segs[0] === "space") {
    const mapId = decodeURIComponent(segs[1] ?? "");
    const task = (segs[2] ?? "know") as UserTask;
    if (!mapId) return { name: "library", query: "" };
    return { name: "user", mapId, task: USER_TASK_SET.has(task) ? task : "know" };
  }

  if (segs[0] === "pro") {
    const stage = (segs[1] ?? "edit") as ProStage;
    const m = params.get("m");
    return {
      name: "pro",
      stage: PRO_STAGE_SET.has(stage) ? stage : "edit",
      mapId: m ? decodeURIComponent(m) : null,
      mode3d: params.get("mode") === "3d",
    };
  }

  return { name: "home" };
}

export function homeHref(): string {
  return "#/";
}
export function libraryHref(q?: string): string {
  const kw = (q ?? "").trim();
  return kw ? `#/library?q=${encodeURIComponent(kw)}` : "#/library";
}
export function addHref(jobId?: string | null): string {
  return jobId ? `#/add?job=${encodeURIComponent(jobId)}` : "#/add";
}
export function userHref(mapId: string, task: UserTask = "know"): string {
  return `#/space/${encodeURIComponent(mapId)}/${task}`;
}
export function proHref(stage: ProStage, mapId?: string | null, mode3d = false): string {
  const q = new URLSearchParams();
  if (mapId) q.set("m", mapId);
  if (mode3d) q.set("mode", "3d");
  const s = q.toString();
  return `#/pro/${stage}${s ? `?${s}` : ""}`;
}
