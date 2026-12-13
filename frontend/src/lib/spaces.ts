/**
 * S2-09：空间库数据模型。
 *
 * 建筑 / 楼层 / 我的上传完全来自后端 `/api/maps` 的真实字段
 * （space_group、building、level、floor_name、is_primary、is_real_place、
 * source_kind、license），前端不硬编码地图数量，也不为缺失字段编造名称。
 */

import type { MapSummary } from "./types";

/** 后端未提供建筑归属时的中性分组名（不编造建筑名）。 */
export const UNGROUPED = "未标注建筑";
/** 后端未提供楼层名时的中性标签。 */
export const NO_FLOOR = "未标注楼层";

export interface SpaceItem {
  map: MapSummary;
  /** 楼层显示名（floor_name 缺失时退化为「N 层」或「未标注楼层」）。 */
  floorLabel: string;
  /** 排序用楼层序号；后端为 null 时这里是 null，不猜测。 */
  level: number | null;
  /** 属于「我的上传」（本机空间）。 */
  isUpload: boolean;
  /** 专业测试数据（A01）。 */
  isTest: boolean;
}

export interface BuildingGroup {
  key: string;
  name: string;
  items: SpaceItem[];
  isUploadGroup: boolean;
  isTestGroup: boolean;
}

/** 分组判定：优先用后端 space_group，缺失时按 is_real_place 保守退化。 */
export function describeItem(map: MapSummary): SpaceItem {
  const level = map.level ?? null;
  const floorLabel = map.floor_name ?? (level !== null ? `${level} 层` : NO_FLOOR);
  const group = map.space_group;
  const isTest = group === "test" || (group === undefined && map.is_real_place === false);
  return {
    map,
    floorLabel,
    level,
    isUpload: group === "upload",
    isTest,
  };
}

const byLevel = (a: SpaceItem, b: SpaceItem): number => {
  if (a.level === null && b.level === null) return a.map.id.localeCompare(b.map.id);
  if (a.level === null) return 1;
  if (b.level === null) return -1;
  return a.level - b.level || a.map.id.localeCompare(b.map.id);
};

/**
 * 按建筑分组；「我的上传」「专业测试」各自独立成分组。
 *
 * @param opts.includeTest 专业侧显示测试数据（A01），普通用户侧隐藏
 */
export function groupSpaces(
  maps: MapSummary[],
  opts: { includeTest?: boolean } = {},
): BuildingGroup[] {
  const items = maps.map(describeItem).filter((it) => opts.includeTest || !it.isTest);

  const uploads: SpaceItem[] = [];
  const tests: SpaceItem[] = [];
  const buildings = new Map<string, SpaceItem[]>();
  for (const it of items) {
    if (it.isTest) {
      tests.push(it);
      continue;
    }
    if (it.isUpload) {
      uploads.push(it);
      continue;
    }
    const name = it.map.building ?? UNGROUPED;
    const arr = buildings.get(name);
    if (arr) arr.push(it);
    else buildings.set(name, [it]);
  }

  const groups: BuildingGroup[] = [...buildings.entries()]
    .map(([name, list]) => ({
      key: `b:${name}`,
      name,
      items: list.sort(byLevel),
      isUploadGroup: false,
      isTestGroup: false,
    }))
    .sort((a, b) => {
      // 主案例所在建筑排在最前，其余按名称
      const ap = a.items.some((i) => i.map.is_primary) ? 0 : 1;
      const bp = b.items.some((i) => i.map.is_primary) ? 0 : 1;
      return ap - bp || a.name.localeCompare(b.name, "zh-Hans-CN");
    });

  if (uploads.length > 0) {
    groups.push({
      key: "u:mine",
      name: "我的上传",
      items: uploads.sort((a, b) => b.map.id.localeCompare(a.map.id)),
      isUploadGroup: true,
      isTestGroup: false,
    });
  }
  if (tests.length > 0) {
    groups.push({
      key: "t:test",
      name: "专业测试数据",
      items: tests.sort((a, b) => a.map.id.localeCompare(b.map.id)),
      isUploadGroup: false,
      isTestGroup: true,
    });
  }
  return groups;
}

/** 单个条目是否命中关键词：建筑名、楼层名、标题、地图编号、来源许可。 */
export function matchesQuery(it: SpaceItem, q: string): boolean {
  const s = q.trim().toLowerCase();
  if (!s) return true;
  const hay = [
    it.map.building ?? "",
    it.map.floor_name ?? "",
    it.map.title ?? "",
    it.map.name ?? "",
    it.map.id,
    it.map.license ?? "",
  ]
    .join(" ")
    .toLowerCase();
  return s.split(/\s+/).every((part) => hay.includes(part));
}

/** 搜索命中列表（专业测试数据不参与普通搜索）。 */
export function matchQuery(maps: MapSummary[], q: string): MapSummary[] {
  const kw = q.trim();
  if (!kw) return [];
  return maps
    .map(describeItem)
    .filter((it) => !it.isTest && matchesQuery(it, kw))
    .map((it) => it.map);
}

/** 空间全称，例如「武汉大学图书馆总馆 · 二层」。 */
export function spaceLabel(it: SpaceItem | MapSummary | null | undefined): string {
  const item = it && "map" in it ? (it as SpaceItem) : it ? describeItem(it as MapSummary) : null;
  if (!item) return "未选择空间";
  const b = item.map.building;
  const parts = [b, item.floorLabel].filter((x) => x && x !== NO_FLOOR);
  return parts.join(" · ") || item.map.title || item.map.id;
}

/** 来源说明：个人上传显示「个人上传 · 许可」，正式案例显示「正式案例」。 */
export function sourceLabel(it: SpaceItem | null | undefined): string {
  if (!it) return "";
  if (it.isTest) return "专业测试数据";
  if (it.isUpload) {
    const lic = it.map.license;
    return lic && lic !== "unknown" ? `个人上传 · ${lic}` : "个人上传";
  }
  return "正式案例";
}

/** 主案例（后端 is_primary），否则第一个可用空间；都没有则 null。 */
export function pickDefault(maps: MapSummary[]): MapSummary | null {
  const usable = maps.map(describeItem).filter((it) => !it.isTest);
  return (usable.find((it) => it.map.is_primary) ?? usable[0])?.map ?? null;
}

/** 首页示例空间：主案例建筑（全部楼层）+ 一个备用建筑。 */
export function exampleGroups(groups: BuildingGroup[]): BuildingGroup[] {
  const real = groups.filter((g) => !g.isUploadGroup && !g.isTestGroup);
  const demo = groups.flatMap(g => g.items).find(it => it.map.id === "DEMO01");
  if (demo && !real.length) return [{key:"demo",name:"模拟图书馆（合成示例）",items:[demo],isUploadGroup:true,isTestGroup:false}];
  const primary = real.find((g) => g.items.some((i) => i.map.is_primary));
  const others = real.filter((g) => g !== primary);
  return [primary, others[0]].filter((g): g is BuildingGroup => Boolean(g));
}

/** 在分组中找到指定 mapId 所属建筑分组。 */
export function groupOfMap(groups: BuildingGroup[], mapId: string): BuildingGroup | null {
  return groups.find((g) => g.items.some((i) => i.map.id === mapId)) ?? null;
}
