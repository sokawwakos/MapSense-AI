import type {
  AccessiblePlan,
  AccessibleProfile,
  AccessibleProfileMeta,
  AdjacencyPayload,
  CorrectionFields,
  CorrectionTarget,
  DiagnosisPayload,
  IssuesPayload,
  MapDocument,
  MapSummary,
  ParseDocumentResult,
  ParseJob,
  ParseJobSummary,
  ParseResultPayload,
  PathReport,
  SearchCapabilities,
  SearchImportRequest,
  SearchResponse,
  SensoryActionKind,
  SensoryActionResultPayload,
  SensoryAnswer,
  SensoryPerception,
  SensoryRehearsal,
  SensorySummary,
  SpatialRelation,
  TopologyPayload,
} from "./types";

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = body.detail ?? JSON.stringify(body);
    } catch {
      /* ignore */
    }
    throw new Error(`${res.status}: ${detail}`);
  }
  return res.json() as Promise<T>;
}

const enc = encodeURIComponent;

export async function fetchMaps(): Promise<MapSummary[]> {
  return json(await fetch("/api/maps"));
}

export async function fetchMap(id: string): Promise<MapDocument> {
  return json(await fetch(`/api/maps/${enc(id)}`));
}

export async function postCorrection(
  id: string,
  target: CorrectionTarget,
  fields: CorrectionFields,
): Promise<MapDocument> {
  return json(
    await fetch(`/api/maps/${enc(id)}/corrections`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ target, fields }),
    }),
  );
}

export async function revertCorrection(id: string): Promise<MapDocument> {
  return json(
    await fetch(`/api/maps/${enc(id)}/corrections/revert`, {
      method: "POST",
    }),
  );
}

/* ==================== P03 空间语义与拓扑 ==================== */

export async function fetchTopology(id: string): Promise<TopologyPayload> {
  return json(await fetch(`/api/maps/${enc(id)}/topology`));
}

export async function fetchDiagnosis(id: string): Promise<DiagnosisPayload> {
  return json(await fetch(`/api/maps/${enc(id)}/connectivity-diagnosis`));
}

export async function fetchAdjacency(id: string, floorId?: string): Promise<AdjacencyPayload> {
  const q = floorId ? `?floor_id=${enc(floorId)}` : "";
  return json(await fetch(`/api/maps/${enc(id)}/adjacency${q}`));
}

export async function fetchPath(
  id: string,
  fromId: string,
  toId: string,
  requireAccessible = false,
): Promise<PathReport> {
  const q = `?from_id=${enc(fromId)}&to_id=${enc(toId)}&require_accessible=${requireAccessible}`;
  return json(await fetch(`/api/maps/${enc(id)}/path${q}`));
}

export async function fetchRelation(
  id: string,
  fromId: string,
  toId: string,
): Promise<SpatialRelation> {
  const q = `?from_id=${enc(fromId)}&to_id=${enc(toId)}`;
  return json(await fetch(`/api/maps/${enc(id)}/relation${q}`));
}

export async function fetchIssues(id: string): Promise<IssuesPayload> {
  return json(await fetch(`/api/maps/${enc(id)}/issues`));
}

/** 原图地址（二维地图叠加比对用）。后端无原图时返回 404。 */
export function sourceImageUrl(id: string): string {
  return `/api/maps/${enc(id)}/source-image`;
}

/* ==================== P01 AI 地图解析工作台 ==================== */

export async function fetchParseJobs(): Promise<ParseJobSummary[]> {
  return json(await fetch("/api/maps/parse"));
}

export interface ParseUploadPayload {
  file: File;
  title: string;
  map_id: string;
  is_real_place: boolean;
  source_kind: string;
  source_url?: string;
  license_name?: string;
  retrieved_at?: string;
  note?: string;
  /** 人工核对的真实楼层归属（S2-05 F08）；留空表示未知，后端不推测。 */
  level?: string;
  floor_name?: string;
  building?: string;
}

/** 上传平面图并启动后台几何解析（后端立即返回状态，不阻塞）。 */
export async function uploadAndParse(p: ParseUploadPayload): Promise<ParseJob> {
  const form = new FormData();
  form.append("file", p.file);
  form.append("title", p.title);
  form.append("map_id", p.map_id);
  form.append("is_real_place", String(p.is_real_place));
  form.append("source_kind", p.source_kind);
  if (p.source_url) form.append("source_url", p.source_url);
  if (p.license_name) form.append("license_name", p.license_name);
  if (p.retrieved_at) form.append("retrieved_at", p.retrieved_at);
  if (p.note) form.append("note", p.note);
  if (p.level && p.level.trim()) form.append("level", p.level.trim());
  if (p.floor_name) form.append("floor_name", p.floor_name);
  if (p.building) form.append("building", p.building);
  return json(await fetch("/api/maps/parse", { method: "POST", body: form }));
}

export async function fetchParseStatus(id: string): Promise<ParseJob> {
  return json(await fetch(`/api/maps/parse/${enc(id)}`));
}

export async function fetchParseResult(id: string): Promise<ParseResultPayload> {
  return json(await fetch(`/api/maps/parse/${enc(id)}/result`));
}

export async function buildParseDocument(id: string): Promise<ParseDocumentResult> {
  return json(await fetch(`/api/maps/parse/${enc(id)}/document`, { method: "POST" }));
}

export async function importParsedMap(
  id: string,
  allowEmpty = false,
): Promise<ParseDocumentResult> {
  const q = allowEmpty ? "?allow_empty=true" : "";
  return json(await fetch(`/api/maps/parse/${enc(id)}/import${q}`, { method: "POST" }));
}

/** 上传原图预览地址。 */
export function parseOriginalUrl(id: string): string {
  return `/api/maps/parse/${enc(id)}/original`;
}

/** 几何结果预览图地址：regions / separators / page。 */
export function parsePreviewUrl(id: string, name: string): string {
  return `/api/maps/parse/${enc(id)}/preview/${enc(name)}`;
}

/* ==================== P04 无障碍地图转换 ==================== */

export async function fetchAccessibleProfiles(id: string): Promise<AccessibleProfileMeta[]> {
  const body = await json<{ profiles: AccessibleProfileMeta[] }>(
    await fetch(`/api/maps/${enc(id)}/accessible/profiles`),
  );
  return body.profiles;
}

export async function fetchAccessiblePlan(
  id: string,
  profile: AccessibleProfile,
  floorId?: string,
  referenceSpaceId?: string,
): Promise<AccessiblePlan> {
  const q = new URLSearchParams({ profile });
  if (floorId) q.set("floor_id", floorId);
  if (referenceSpaceId) q.set("reference_space_id", referenceSpaceId);
  return json(await fetch(`/api/maps/${enc(id)}/accessible?${q.toString()}`));
}

/** 触觉地图 SVG（毫米制版尺寸，可下载导入触觉打印机驱动）。 */
export function tactileSvgUrl(id: string, floorId?: string): string {
  const q = floorId ? `?floor_id=${enc(floorId)}` : "";
  return `/api/maps/${enc(id)}/accessible/tactile.svg${q}`;
}

/** 触觉地图 STL（示意实体模型）。 */
export function tactileStlUrl(id: string, floorId?: string): string {
  const q = floorId ? `?floor_id=${enc(floorId)}` : "";
  return `/api/maps/${enc(id)}/accessible/tactile.stl${q}`;
}

/** 触觉 STL 几何有效性预检结果（下载前查询，不传输模型本体）。 */
export interface TactileValidity {
  map_id: string;
  floor_id?: string | null;
  mesh_valid: boolean;
  validity_blockers: string[];
  triangle_count: number;
  vertex_count: number;
  open_edges: number | null;
  over_shared_edges: number | null;
  winding_consistent: boolean | null;
  degenerate_triangles: number | null;
  isolated_vertices: number | null;
  connected_components: number | null;
  watertight: string;
  self_intersection: string;
  printable: string;
  scale_is_real: boolean;
  bounding_box_mm: number[];
  fallback_svg: string;
}

export async function fetchTactileValidity(
  id: string,
  floorId?: string,
): Promise<TactileValidity> {
  const q = floorId ? `?floor_id=${enc(floorId)}` : "";
  return json(
    await fetch(`/api/maps/${enc(id)}/accessible/tactile.stl/validity${q}`),
  );
}

/* ==================== P05 多感官空间探索 ==================== */

export interface SensoryStatePayload {
  space_id?: string;
  heading_deg?: number;
  floor_id?: string;
}

export async function fetchSensorySummary(id: string): Promise<SensorySummary> {
  return json(await fetch(`/api/maps/${enc(id)}/sensory/summary`));
}

export async function sensoryPerceive(
  id: string,
  state: SensoryStatePayload,
): Promise<SensoryPerception> {
  return json(
    await fetch(`/api/maps/${enc(id)}/sensory/perceive`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(state),
    }),
  );
}

export async function sensoryAction(
  id: string,
  state: SensoryStatePayload,
  action: SensoryActionKind,
  targetSpaceId?: string,
): Promise<SensoryActionResultPayload> {
  return json(
    await fetch(`/api/maps/${enc(id)}/sensory/action`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...state, action, target_space_id: targetSpaceId ?? null }),
    }),
  );
}

export async function sensoryRehearse(
  id: string,
  fromId: string,
  toId: string,
  requireAccessible = false,
): Promise<SensoryRehearsal> {
  const q = new URLSearchParams({ from_id: fromId, to_id: toId });
  if (requireAccessible) q.set("require_accessible", "true");
  return json(await fetch(`/api/maps/${enc(id)}/sensory/rehearse?${q.toString()}`, { method: "POST" }));
}

export async function sensoryAsk(
  id: string,
  state: SensoryStatePayload,
  question: string,
): Promise<SensoryAnswer> {
  return json(
    await fetch(`/api/maps/${enc(id)}/sensory/ask`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...state, question }),
    }),
  );
}

/* ==================== S2-10 真实互联网空间检索 ==================== */

export async function fetchSearchCapabilities(): Promise<SearchCapabilities> {
  return json(await fetch("/api/search/capabilities"));
}

/** 联网/本地空间检索。`web=true` 时无本地命中也会发起互联网检索。 */
export async function searchSpaces(
  query: string,
  web: boolean,
): Promise<SearchResponse> {
  return json(
    await fetch("/api/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ q: query, web }),
    }),
  );
}

/** 候选缩略图代理地址（SSRF 安全代理，不直接引用外部域名）。 */
export function searchThumbUrl(thumbUrl: string | null): string | null {
  if (!thumbUrl) return null;
  return `/api/search/thumb?url=${enc(thumbUrl)}`;
}

/** 将用户确认的候选平面图导入 P01 解析链路（后端下载并登记解析任务）。 */
export async function importSearchCandidate(
  payload: SearchImportRequest,
): Promise<ParseJob> {
  return json(
    await fetch("/api/search/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  );
}

export async function cancelParse(id: string): Promise<ParseJob> {
  return json(await fetch(`/api/maps/parse/${enc(id)}/cancel`, { method: "POST" }));
}
