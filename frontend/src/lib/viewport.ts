/**
 * F10：窄屏判定。
 *
 * 390 宽实测：二维图例展开高约 276px，会越出地图区遮挡内容；
 * 因此窄屏下地图/拓扑图例默认收起，展开后自身限高可独立滚动。
 */
export const NARROW_BREAKPOINT_PX = 560;

export function isNarrowViewport(): boolean {
  return typeof window !== "undefined" && window.innerWidth <= NARROW_BREAKPOINT_PX;
}
