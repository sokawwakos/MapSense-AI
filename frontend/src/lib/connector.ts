/**
 * 连接体两层语义（S2-07 F02）。
 *
 * 后端把「图纸候选连通」与「真实通行属性」拆成两个字段：
 * - `candidate_connected`：门洞几何证据成立，可用于候选拓扑与模拟探索；
 * - `traversable`：真实通行属性，只有人工核验后才写 true/false，否则为 null。
 *
 * 前端任何展示都必须走这里的判定，不得再用 `traversable !== false`
 * 或 `verification === "verified"` 单独推断「可通行」——那正是 F02 的根因。
 */

export interface ConnectorSemantics {
  candidate_connected?: boolean;
  traversable: boolean | null;
  verification?: string;
  verified_fields?: string[];
  /** 后端已算好的判定结果（拓扑边、无障碍图等直接下发），优先采用。 */
  traversable_confirmed?: boolean;
}

/** 真实通行属性是否有人工核验记录支撑（与后端 Connector.traversable_confirmed 一致）。 */
export function traversableConfirmed(c: ConnectorSemantics): boolean {
  if (c.traversable !== true) return false;
  if (c.traversable_confirmed !== undefined) return c.traversable_confirmed;
  if (c.verification === "verified" || c.verification === "manual") return true;
  return (c.verified_fields ?? []).includes("traversable");
}

export type ConnectorDisplayState = "verified" | "candidate" | "impassable" | "unknown";

/** 展示口径：已核验可通行 / 候选未核验 / 明确不可通行 / 未知。 */
export function connectorDisplayState(c: ConnectorSemantics): ConnectorDisplayState {
  if (traversableConfirmed(c)) return "verified";
  if (c.traversable === false) return "impassable";
  if (c.candidate_connected || c.traversable === true) return "candidate";
  return "unknown";
}

export const CONNECTOR_STATE_CN: Record<ConnectorDisplayState, string> = {
  verified: "已核验可通行",
  candidate: "候选连通·未经人工核验",
  impassable: "明确不可通行",
  unknown: "通行条件未知",
};

export const CONNECTOR_STATE_HINT: Record<ConnectorDisplayState, string> = {
  verified: "已人工核验，可作为通行依据。",
  candidate: "仅由门洞几何推导，用于标识明确的模拟探索，不得当作真实通行依据。",
  impassable: "人工判定为不可通行。",
  unknown: "没有可依据的证据，真实通行条件未知。",
};

/** 三态选择器读数：未判定时必须落在「未知」，不得默认「可通行」。 */
export function traversableSelectValue(c: ConnectorSemantics): "true" | "false" | "null" {
  if (c.traversable === true) return "true";
  if (c.traversable === false) return "false";
  return "null";
}

/**
 * 与二维/三维/无障碍图共用的配色：候选连通一律不用「已核验绿」。
 * 取 CSS token（SVG 呈现属性可解析 var()），白天/深色主题自动跟随。
 */
export const CONNECTOR_STATE_COLORS: Record<ConnectorDisplayState, string> = {
  verified: "var(--map-connectors)",
  candidate: "var(--map-openings)",
  impassable: "var(--map-impassable)",
  unknown: "var(--map-unknown)",
};

export const CONNECTOR_STATE_COLORS_3D: Record<ConnectorDisplayState, number> = {
  verified: 0x00e676,
  candidate: 0xfbbf24,
  impassable: 0x64748b,
  unknown: 0x94a3b8,
};
