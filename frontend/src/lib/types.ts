/**
 * 与后端 `backend/app/spatial/model.py` 及 P03 分析端点对齐的类型定义。
 * 枚举值必须与后端 StrEnum/Enum 完全一致，否则配色与图标查表会静默失效。
 */

export type GeometryKind = "polygon" | "polyline" | "point";

export type SpaceKind =
  | "room"
  | "corridor"
  | "stairwell"
  | "elevator"
  | "entrance_hall"
  | "restroom"
  | "outdoor"
  | "unknown";

export type OpeningKind = "door" | "window" | "opening" | "unknown";

export type ConnectorKind = "door" | "opening" | "stair" | "elevator" | "ramp";

export type FacilityKind =
  | "elevator"
  | "stair"
  | "ramp"
  | "toilet"
  | "accessible_toilet"
  | "service_desk"
  | "entrance"
  | "exit"
  | "seat"
  | "unknown";

export type VerificationStatus = "verified" | "ai_proposed" | "manual" | "unknown";

export type SourceKind =
  | "official_document"
  | "third_party"
  | "synthetic"
  | "ai_inference"
  | "field_survey";

export interface Point {
  x: number;
  y: number;
}

export interface Geometry {
  kind: GeometryKind;
  points: Point[];
}

export interface Provenance {
  kind: SourceKind;
  source_url?: string | null;
  retrieved_at?: string | null;
  license?: string | null;
  note?: string | null;
}

export interface CoordinateSystem {
  kind: "image_pixel" | "local_cartesian" | "geographic";
  unit: "px" | "m" | "deg";
  meters_per_unit?: number | null;
  y_axis: "up" | "down";
  /** 北向基准：只有 true_north 才允许使用东南西北等地理罗盘方位 */
  north_reference?: "true_north" | "map_up" | "unknown";
  origin_note?: string | null;
}

export interface Floor {
  id: string;
  name: string;
  level: number;
  elevation_m?: number | null;
  provenance: Provenance;
  verification: VerificationStatus;
}

export interface SpaceUnit {
  id: string;
  name?: string | null;
  kind: SpaceKind;
  floor_id: string;
  /** S2-05 F09：人工判定为伪空间（图标/文字色块）后抑制。
   *  后端已在推导拓扑前剔除，正常不会出现在文档里；保留字段以对齐 schema。 */
  suppressed?: boolean;
  geometry: Geometry;
  provenance: Provenance;
  verification: VerificationStatus;
  /** 已人工核验的字段（F06：只改名不会让整个空间变成人工确认） */
  verified_fields?: string[];
}

export interface Wall {
  id: string;
  name?: string | null;
  floor_id: string;
  geometry: Geometry;
  provenance: Provenance;
  verification: VerificationStatus;
  verified_fields?: string[];
}

export interface Opening {
  id: string;
  name?: string | null;
  kind: OpeningKind;
  floor_id: string;
  geometry: Geometry;
  wall_id?: string | null;
  provenance: Provenance;
  verification: VerificationStatus;
  verified_fields?: string[];
}

/** 连接体：由门洞按几何证据推导，id 约定为 `conn_{opening_id}`，用于二维↔拓扑联动。 */
export interface Connector {
  id: string;
  kind: ConnectorKind;
  floor_id: string;
  from_space_id: string;
  to_space_id: string;
  position: Point | null;
  width_m: number | null;
  /** 图纸候选连通：门洞几何证据成立，可用于模拟探索，不代表真实可通行。 */
  candidate_connected?: boolean;
  /** 真实通行属性：只有人工核验后才写 true/false，否则为 null（未知）。 */
  traversable: boolean | null;
  accessible: boolean | null;
  provenance: Provenance;
  verification: VerificationStatus;
  verified_fields?: string[];
}

export interface Facility {
  id: string;
  name?: string | null;
  kind: FacilityKind;
  floor_id: string;
  position: Point;
  accessible?: boolean | null;
  space_id?: string | null;
  provenance: Provenance;
  verification: VerificationStatus;
  verified_fields?: string[];
}

export interface MapDocument {
  schema_version: string;
  id: string;
  name: string;
  is_real_place: boolean;
  coordinate_system: CoordinateSystem;
  floors: Floor[];
  spaces: SpaceUnit[];
  walls: Wall[];
  openings: Opening[];
  facilities: Facility[];
  connectors: Connector[];
  provenance: Provenance;
}

export interface MapSummary {
  id: string;
  title: string;
  name: string;
  is_real_place: boolean;
  /** 已人工核对的建筑归属；未登记为 null（不推测）。 */
  building?: string | null;
  /** 已人工核对的楼层序号；未登记为 null。 */
  level?: number | null;
  floor_name?: string | null;
  /** 跨层通行条件是否已核验：恒为 false（无楼梯/电梯证据）。 */
  cross_floor_verified?: boolean;
  /** 正式参赛主案例。 */
  is_primary?: boolean;
  /** S2-09 空间库分组（后端判定）：official=正式案例，upload=我的上传，test=专业测试。 */
  space_group?: "official" | "upload" | "test" | string;
  /** 来源类型（provenance.kind）。 */
  source_kind?: string | null;
  /** 原始许可记录；未知为 "unknown" 或 null。 */
  license?: string | null;
  counts: {
    spaces: number;
    walls: number;
    openings: number;
    facilities: number;
    connectors: number;
  };
  corrections: number;
}

/** 坐标系是否带比例尺（无比例尺时禁止显示米制距离）。 */
export function hasScale(doc: MapDocument): boolean {
  const m = doc.coordinate_system.meters_per_unit;
  return typeof m === "number" && m > 0;
}

/* ==================== P03 空间语义与拓扑 ==================== */

export type TargetType = "space" | "wall" | "opening" | "connector" | "facility";

export interface Selection {
  type: TargetType;
  id: string;
}

export interface CorrectionTarget {
  type: TargetType;
  id: string;
}

export interface CorrectionFields {
  name?: string;
  kind?: string;
  geometry?: Geometry;
  traversable?: boolean | null;
  accessible?: boolean | null;
}

export interface TopologyNode {
  id: string;
  name: string | null;
  kind: SpaceKind;
  floor_id: string;
  verification: VerificationStatus;
  centroid: Point;
  area_units: number;
  degree: number;
}

export interface TopologyEdge {
  id: string;
  kind: ConnectorKind;
  floor_id: string;
  from: string;
  to: string;
  position: Point | null;
  traversable: boolean | null;
  /** 图纸候选连通：驱动候选拓扑，不代表真实可通行。 */
  candidate_connected?: boolean;
  /** 真实通行属性且有人工核验记录。 */
  traversable_confirmed?: boolean;
  accessible: boolean | null;
  verification: VerificationStatus;
  width_m: number | null;
  note: string;
}

export interface AdjacencyPair {
  from: string;
  to: string;
  shared_boundary: number;
  adjacent: boolean;
  connector_ids: string[];
  relation: "connected" | "adjacent_only" | "separated";
  traversable: boolean | null;
  candidate_connected?: boolean;
  note: string;
}

export interface AdjacencyFloor {
  floor_id: string;
  summary: Record<string, number>;
  pairs: AdjacencyPair[];
}

/** 孤立空间：后端返回带名称的对象，前端不得只展示 id。 */
export interface IsolatedSpace {
  id: string;
  name: string | null;
  floor_id: string;
}

export interface TopologyPayload {
  nodes: TopologyNode[];
  edges: TopologyEdge[];
  isolated_spaces: IsolatedSpace[];
  has_scale: boolean;
  adjacency: AdjacencyFloor[];
}

/** `GET /api/maps/{id}/adjacency` 的响应（与 topology 内的邻接片段同构）。 */
export interface AdjacencyPayload {
  has_scale: boolean;
  floors: AdjacencyFloor[];
}

export type DiagnosisCode =
  | "WINDOW_EXCLUDED"
  | "NOT_A_DOOR"
  | "NO_WALL"
  | "SIDE_AMBIGUOUS"
  | "SIDE_UNKNOWN"
  | "SELF_LOOP";

export interface ConnectorDiagnosis {
  opening_id: string;
  code: DiagnosisCode;
  message: string;
  from_space_id: string | null;
  to_space_id: string | null;
}

export interface DiagnosisPayload {
  connector_count: number;
  derived_count: number;
  diagnoses: ConnectorDiagnosis[];
  window_count: number;
  unresolved_count: number;
}

/** 路径步骤：首步只有空间信息，后续步骤附带进入该空间所用的连接体。 */
export interface PathStep {
  space_id: string;
  space_name: string | null;
  space_kind: SpaceKind;
  via_connector_id?: string;
  via_kind?: ConnectorKind;
  via_traversable?: boolean | null;
  via_candidate_connected?: boolean;
  via_traversable_confirmed?: boolean;
  via_accessible?: boolean | null;
  via_verification?: VerificationStatus;
  via_position?: Point | null;
}

/** 不可达原因分类（与后端 topology.UNREACHABLE_LABELS 一致，S2-04 审查报告 F02） */
export type UnreachableKind =
  | "no_verified_path"
  | "no_candidate_path"
  | "confirmed_impassable"
  | "no_connector_link"
  | "missing_node";

export const UNREACHABLE_LABEL_CN: Record<string, string> = {
  no_verified_path: "没有已核验路径",
  no_candidate_path: "候选连通图中未找到路径",
  confirmed_impassable: "存在明确不可通行的连接体阻断",
  no_connector_link: "两空间之间没有任何登记连接体",
  missing_node: "起点或终点不存在",
};

/** 连接体语义统计（候选连通 ≠ 已核验通行） */
export interface EdgeStates {
  verified: number;
  candidate_only: number;
  unknown: number;
  impassable: number;
}

export interface PathReport {
  found: boolean;
  confidence: "verified" | "unverified" | "none";
  start_id: string;
  goal_id: string;
  hops: number;
  verified_hops?: number;
  unverified_hops?: number;
  space_ids: string[];
  connector_ids: string[];
  steps: PathStep[];
  reason: string | null;
  unreachable_kind?: UnreachableKind | null;
  unreachable_label?: string | null;
  edge_states?: EdgeStates | null;
  note: string;
  require_accessible: boolean;
}

export interface SpatialRelation {
  from_id: string;
  to_id: string;
  straight_distance: number | null;
  straight_distance_m: number | null;
  bearing: number | null;
  compass: string | null;
  /** 方位基准：true_north=地理罗盘；map_up=仅图纸相对方位 */
  direction_reference?: "true_north" | "map_up";
  adjacent: boolean;
  shared_boundary: number;
  connected: boolean;
  path_hops: number | null;
  note: string;
}

export interface ConsistencyIssue {
  code: string;
  severity: "error" | "warning";
  message: string;
  refs: string[];
}

export interface IssuesPayload {
  issue_count: number;
  errors: number;
  warnings: number;
  issues: ConsistencyIssue[];
}

/* ==================== P04 无障碍地图转换 ==================== */

export type AccessibleProfile =
  | "standard"
  | "high_contrast"
  | "large_print"
  | "simplified"
  | "tactile";

export interface AccessibleProfileMeta {
  id: AccessibleProfile;
  label: string;
  description: string;
}

export interface AccessibleElement {
  type: "space" | "wall" | "opening" | "connector" | "facility" | "label";
  id: string;
  kind?: string;
  name?: string;
  verification?: string;
  points?: Point[];
  centroid?: Point;
  center?: Point;
  x?: number;
  y?: number;
  area_units?: number;
  area_m2?: number | null;
  fill?: string;
  stroke?: string;
  color?: string;
  stroke_width?: number;
  shape?: string;
  hatch?: string;
  symbol?: string;
  size_ratio?: number;
  font_size?: number;
  weight?: number;
  text?: string;
  target_id?: string;
  from?: string;
  to?: string;
  state?: "verified" | "unverified" | "unknown";
  traversable?: boolean | null;
  candidate_connected?: boolean;
  accessible?: boolean | null;
  width_m?: number | null;
  tactile_line_mm?: number | null;
  braille?: string | null;
  braille_supported?: boolean;
  braille_note?: string | null;
}

export interface AccessibleLegendItem {
  key: string;
  text: string;
  color: string | null;
  symbol: string | null;
}

export interface AccessibleConnection {
  connector_id: string;
  other_space_id: string;
  other_space_name: string | null;
  kind: string;
  traversable: boolean | null;
  candidate_connected?: boolean;
  accessible: boolean | null;
  verification: string;
  width_m: number | null;
  statement: string;
}

export interface AccessibleNonvisualItem {
  space_id: string;
  name: string;
  kind: string;
  verification: string;
  area_units: number;
  area_m2: number | null;
  bearing_from_reference: number | null;
  compass_from_reference: string | null;
  direction_reference?: string | null;
  reference_space_id: string | null;
  reference_space_name: string | null;
  connections: AccessibleConnection[];
  isolated: boolean;
  facilities: { id: string; kind: string; name: string; accessible: boolean | null }[];
  statement: string;
}

export interface AccessibleTactileSpec {
  sheet: { width_mm: number; height_mm: number; margin_mm: number };
  units: string;
  scale_mm_per_unit: number;
  scale_is_real: boolean;
  scale_note: string;
  min_feature: Record<string, unknown>;
  line_weights_mm: Record<string, number>;
  hatch_patterns: string[];
  braille_cells: { space_id: string; text: string; braille: string | null }[];
  braille_unsupported_labels: string[];
}

export interface AccessiblePlan {
  profile: AccessibleProfile;
  label: string;
  map_id: string;
  map_name: string;
  is_real_place: boolean;
  has_scale: boolean;
  meters_per_unit: number | null;
  bbox: { x0: number; y0: number; x1: number; y1: number };
  elements: AccessibleElement[];
  legend: AccessibleLegendItem[];
  notes: string[];
  dropped: string[];
  nonvisual: AccessibleNonvisualItem[];
  tactile: AccessibleTactileSpec | null;
  counts: Record<string, number>;
}

/* ==================== P05 多感官空间探索 ==================== */

export interface SensoryObserverState {
  space_id: string;
  space_name: string;
  space_kind: string;
  space_kind_label: string;
  verification: string;
  statement: string;
  area_units: number | null;
  area_m2: number | null;
  centroid: { x: number; y: number };
  heading_deg: number;
  heading_compass: string;
  heading_reference?: "true_north" | "map_up";
  trail: string[];
}

export interface SensoryLandmark {
  connector_id: string;
  space_id: string;
  space_name: string;
  space_kind: string;
  space_kind_label: string;
  connector_kind: string;
  connector_kind_label: string;
  verification: string;
  connection_state: "verified" | "unverified" | "unknown";
  statement: string;
  traversable: boolean | null;
  /** 图纸候选连通（不代表真实可通行）。 */
  candidate_connected?: boolean;
  accessible: boolean | null;
  width_m: number | null;
  movable: boolean;
  bearing_deg: number;
  compass: string;
  direction_reference?: "true_north" | "map_up";
  relative_deg: number;
  sector: string;
  pan: number;
  distance_units: number;
  distance_m: number | null;
  position: { x: number; y: number };
}

export interface SensoryFacility {
  id: string;
  name: string;
  kind: string;
  kind_label: string;
  accessible: boolean | null;
  verification: string;
  bearing_deg: number;
  compass: string;
  direction_reference?: "true_north" | "map_up";
  relative_deg: number;
  sector: string;
  pan: number;
  distance_units: number;
  distance_m: number | null;
  position: { x: number; y: number };
}

export interface SensoryPerception {
  map_id: string;
  map_name: string;
  is_real_place: boolean;
  has_scale: boolean;
  meters_per_unit: number | null;
  north_reference?: "true_north" | "map_up" | "unknown";
  has_north?: boolean;
  floor_id: string | null;
  observer: SensoryObserverState;
  landmarks: SensoryLandmark[];
  facilities: SensoryFacility[];
  adjacent_not_traversable: {
    space_id: string;
    space_name: string;
    shared_boundary: number;
    note: string;
  }[];
  available_directions: Record<"forward" | "right" | "back" | "left", string | null>;
  warnings: string[];
  disclaimer: string;
  speech?: string;
}

export type SensoryActionKind =
  | "forward"
  | "right"
  | "back"
  | "left"
  | "turn_left"
  | "turn_right"
  | "turn_back"
  | "goto";

export interface SensoryActionResult {
  moved?: boolean;
  turned?: boolean;
  heading_deg?: number;
  reason?: string;
  connector_id?: string;
  to_space_id?: string;
}

export interface SensoryActionResultPayload {
  action: SensoryActionResult;
  perception: SensoryPerception;
}

/* ==================== P01 AI 地图解析工作台 ==================== */

export type ParseStatus = "cancelled" | "building" | "uploaded" | "parsing" | "parsed" | "imported" | "failed";

export interface ParseStage {
  stage: string;
  at: string;
}

export interface ParseJobMeta {
  map_id: string;
  title: string;
  is_real_place: boolean;
  source_kind: SourceKind;
  source_url?: string | null;
  license_name?: string | null;
  retrieved_at?: string | null;
  note?: string | null;
}

export interface ParseProblem {
  code: string;
  message: string;
  refs: string[];
}

export interface ParsePaletteEntry {
  index: number;
  hex: string;
  share: number;
}

/** 几何解析结果：统计 + 调色板 + 问题清单（未知项显式列出，不虚构）。 */
export interface ParseResultPayload {
  width: number;
  height: number;
  stats: Record<string, number>;
  palette: ParsePaletteEntry[];
  problems: ParseProblem[];
}

/** 解析输入处置记录（S2-10C）：降采样是显式、可回溯的变换，不是偷偷做的。 */
export interface ParseInputRecord {
  original_path: string;
  original_width: number;
  original_height: number;
  original_pixels: number;
  max_parse_pixels: number;
  downscaled: boolean;
  scale: number;
  interpolation: string | null;
  parse_path: string;
  parse_width: number;
  parse_height: number;
  parse_pixels: number;
  coordinate_note: string;
}

export interface ParseJob {
  map_id: string;
  title: string;
  status: ParseStatus;
  stages: ParseStage[];
  created_at: string;
  meta: ParseJobMeta;
  width?: number;
  height?: number;
  stats?: Record<string, number>;
  problems?: ParseProblem[];
  previews?: Record<string, string>;
  document?: string | null;
  imported?: boolean;
  /** true 表示 0 个有效空间、仅按诊断用途登记，不是导入成功。 */
  diagnostic_only?: boolean;
  /** 输入处置（原图尺寸、是否降采样、坐标回映射口径）。 */
  input?: ParseInputRecord | null;
  error?: string | null;
}

export interface ParseJobSummary {
  map_id: string;
  title: string;
  status: ParseStatus;
  created_at: string;
  imported: boolean;
  error?: string | null;
}

export interface ParseDocumentResult {
  map_id?: string;
  title?: string;
  /** true 表示 0 个有效空间、仅按诊断用途登记，不是导入成功。 */
  diagnostic_only?: boolean;
  counts: {
    spaces: number;
    walls: number;
    openings: number;
    facilities: number;
    connectors: number;
  };
  stats?: Record<string, number>;
  problems?: ParseProblem[];
}

export interface SensorySummary {
  map_id: string;
  map_name: string;
  is_real_place: boolean;
  has_scale: boolean;
  space_count: number;
  connector_count: number;
  verified_connectors: number;
  unverified_connectors: number;
  unknown_connectors: number;
  isolated_spaces: string[];
  start_space_id: string;
  start_speech: string;
  disclaimer: string;
}

export interface SensoryRehearsalStep {
  step: number;
  kind: string;
  space_id: string | null;
  /** 该步的空间内部代表点（与二维/三维幽灵标记同一落点，非真实质心） */
  point?: { x: number; y: number } | null;
  bearing_deg: number | null;
  compass: string | null;
  connection_state: string | null;
  text: string;
}

export interface SensoryRehearsal {
  possible: boolean;
  confidence: "verified" | "unverified" | "none";
  hops: number;
  verified_hops?: number;
  unverified_hops?: number;
  space_ids: string[];
  connector_ids: string[];
  /** 与 space_ids 一一对应的内部代表点序列 */
  points?: { x: number; y: number }[];
  script: SensoryRehearsalStep[];
  speech: string;
  note: string | null;
  reason?: string;
  /** 不可达原因分类（S2-04 审查报告 F02） */
  unreachable_kind?: UnreachableKind | null;
  unreachable_label?: string | null;
  edge_states?: EdgeStates | null;
  has_scale: boolean;
  start_name?: string;
  goal_name?: string;
  disclaimer: string;
}

export interface SensoryAnswer {
  grounded: boolean;
  intent: string;
  speech: string;
  reason?: string;
  focus_space_id: string | null;
  focus_connector_ids: string[];
  path_space_ids: string[];
  rehearsal?: SensoryRehearsal;
  perception?: SensoryPerception | null;
  /** "self"=描述观察者所在位置；"target"=描述被查询的目标空间（S2-04 审查报告 F01） */
  perspective?: "self" | "target";
  observer_space_id?: string | null;
  ai_available?: boolean;
  /** AI 失败原因分类（F12）：服务侧问题不能显示成"数据不足" */
  ai_status?: "answered" | "insufficient_data" | "unconfigured" | "request_failed" | "bad_model_output" | "unavailable";
  model?: string;
  elapsed_ms?: number;
  parsed_intent?: Record<string, unknown>;
  question?: string;
}

/* ==================== S2-10 真实互联网空间检索 ==================== */

export interface SearchIntent {
  building: string | null;
  floor: string | null;
  floor_level: number | null;
  search_terms: string[];
  /** 中文检索词（多语言扩展后的最终列表）。 */
  terms_zh: string[];
  /** 英文检索词（多语言扩展后的最终列表）。 */
  terms_en: string[];
  source: "ai" | "heuristic";
}

export interface SearchLocalMatch {
  map_id: string;
  title: string;
  building: string | null;
  floor_name: string | null;
  level: number | null;
}

/** 一条互联网候选平面图。许可/楼层/建筑无法确认时均为 null/unknown，绝不编造。 */
export interface SearchCandidate {
  id: string;
  title: string;
  building: string | null;
  floor: string | null;
  floor_level: number | null;
  thumb_url: string | null;
  original_url: string;
  source_site: string;
  license: string | null;
  license_url: string | null;
  license_known: boolean;
  mime: string | null;
  original_mime: string | null;
  format_supported: boolean;
  /** 格式是否由来源元数据确认；false 表示仅按链接后缀推断。 */
  format_confirmed: boolean;
  /** 来源未声明格式时的后缀提示（如 "jpg"）。 */
  format_hint: string | null;
  width: number | null;
  height: number | null;
  size_bytes: number | null;
  relevance: number;
  note: string | null;

  /* ---- S2-10B 多源增强字段 ---- */
  /** 命中来源：wikimedia / openverse / brave / tavily / bocha / page_extract。 */
  provider: string;
  /** 结果所在网页地址。 */
  page_url: string | null;
  /** 结果本身是图片还是网页。 */
  hit_kind: "image" | "page" | string;
  /** 来源域名类别（official / government / venue / design / news / open_media / unknown）。 */
  source_category: string;
  /** 图片/资料类型（floor_plan / site_plan / guide_map / location_map / exterior_photo / interior_photo / document / unknown）。 */
  image_type: string;
  /** 类型判定依据：keyword = 有关键词依据；unknown = 无法判定（不猜）。 */
  image_type_confidence: string;
  image_type_matched: string | null;
  /** 是否已核实「确实指向目标建筑」；false 时不得进入空间解析。 */
  relevance_verified: boolean;
  relevance_basis: string | null;
  /** A/B/C 分组。 */
  group: "A" | "B" | "C" | string;
  /** 来源真实提供的摘要片段（有依据的信息介绍），无则 null。 */
  snippet: string | null;
  published: string | null;
  /** 该图是否由「进页面提取」得到。 */
  from_page_extraction: boolean;
  extracted_from: string | null;
}

/** C 类：有可信来源的场所信息条目（只承载来源真实提供的文本）。 */
export interface SearchInfoItem {
  title: string;
  url: string;
  source_site: string;
  source_category: string;
  snippet: string | null;
  published: string | null;
  provider: string;
  /** DeepSeek Fetch 取回的网页正文摘要（第三方原文，已去格式并截断）；无则 null。 */
  content?: string | null;
  content_title?: string | null;
  /** 正文读取方式（当前仅 `deepseek_fetch`），用于如实标注来源链路。 */
  content_reader?: string | null;
}

/** 单个检索来源的启用状态与调用结果。 */
export interface SearchProviderStat {
  provider: string;
  enabled: boolean;
  queried: boolean;
  succeeded: boolean;
  elapsed_ms: number | null;
  /** 本次检索对该来源实际发出的 HTTP 请求次数（付费来源的成本口径）。 */
  calls?: number;
  hits: number;
  image_hits: number;
  page_hits: number;
  downloadable: number;
  usable_for_parse: number;
  extracted_hits: number;
  error: string | null;
  note: string | null;
}

export interface SearchResponse {
  query: string;
  intent: SearchIntent;
  providers_queried: string[];
  providers_available: Record<string, boolean>;
  local_matches: SearchLocalMatch[];
  results: SearchCandidate[];
  warnings: string[];
  error: string | null;

  /* ---- S2-10B 多源增强字段 ---- */
  provider_stats: SearchProviderStat[];
  info_items: SearchInfoItem[];
  /** 语音播报文本（仅由真实来源摘要拼成；无依据时为 null，不编造）。 */
  broadcast_text: string | null;
  /** 是否存在可用于空间解析的几何依据（A 类非空）。 */
  geometry_available: boolean;
  /** 几何依据结论说明。 */
  geometry_note: string;
  /** 本次检索总耗时（毫秒）。 */
  elapsed_ms: number;
  /** 实际使用的检索词。 */
  terms_used: string[];
}

export interface SearchCapabilities {
  wikimedia: boolean;
  openverse: boolean;
  /** S2-10C DeepSeek 官方 Search/Fetch（主要通用互联网检索来源）。 */
  deepseek: boolean;
  bocha: boolean;
  brave: boolean;
  tavily: boolean;
  ai_intent: boolean;
}

export interface SearchImportRequest {
  download_url: string;
  title: string;
  building?: string | null;
  floor?: string | null;
  floor_level?: number | null;
  license_name?: string | null;
  source_url: string;
  source_site: string;
  source_kind: string;
}

