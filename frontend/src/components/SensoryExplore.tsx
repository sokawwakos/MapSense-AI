import Glyph from "./Glyph";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  fetchSensorySummary,
  sensoryAction,
  sensoryAsk,
  sensoryPerceive,
  sensoryRehearse,
} from "../lib/api";
import { emitCue, subscribeCue, type CueEvent } from "../lib/cueBus";
import type {
  MapDocument,
  SensoryActionKind,
  SensoryAnswer,
  SensoryLandmark,
  SensoryPerception,
  SensoryRehearsal,
  SensorySummary,
} from "../lib/types";
import { UNREACHABLE_LABEL_CN } from "../lib/types";
import { buildRouteVertices } from "../lib/route";
import { representativePoint } from "../lib/geometry";
import { buildSpaceLabels, labelOf } from "../lib/labels";
import ThemeToggle from "./ThemeToggle";
import KbdHelp, { type KbdGroup } from "./KbdHelp";
import Sensory3D, { type SensoryCameraMode } from "./Sensory3D";

interface Props {
  mapId: string;
  doc: MapDocument;
  /** 建筑与楼层（来自地图清单，已人工核对；未登记时不显示）。 */
  building?: string | null;
  floorName?: string | null;
  onStatus?: (msg: string) => void;
  onExit: () => void;
  /** S2-09：AI 空间助手把已确认的目标交给探索（一次性注入，之后仍可手改）。 */
  initialGoalId?: string | null;
  /** 退出按钮文案：专业工作台返回工作台，用户端返回任务页。 */
  exitLabel?: string;
}

/** 键盘映射：方向键/WASD 转向与前进，Q/E 侧移，B 后转，空格重新播报。 */
const KEY_MAP: Record<string, SensoryActionKind> = {
  ArrowUp: "forward",
  w: "forward",
  W: "forward",
  ArrowDown: "back",
  s: "back",
  S: "back",
  ArrowLeft: "turn_left",
  a: "turn_left",
  A: "turn_left",
  ArrowRight: "turn_right",
  d: "turn_right",
  D: "turn_right",
  q: "left",
  Q: "left",
  e: "right",
  E: "right",
  b: "turn_back",
  B: "turn_back",
};

/** 快捷键与触控说明：收进「操作说明」按需展开，不再常驻界面。 */
const SENS_KBD_GROUPS: KbdGroup[] = [
  {
    title: "移动（键盘）",
    items: [
      { keys: "↑ / W", desc: "向前模拟移动，只沿已登记连接" },
      { keys: "↓ / S", desc: "向后模拟移动" },
      { keys: "Q / E", desc: "向左 / 向右模拟移动" },
      { keys: "← / →", desc: "原地左转 / 右转 45°" },
      { keys: "B", desc: "原地后转" },
    ],
  },
  {
    title: "播报",
    items: [
      { keys: "空格", desc: "重播当前位置" },
      { keys: "Esc", desc: "停止全部" },
    ],
  },
  {
    title: "触屏",
    items: [
      { keys: "点选", desc: "选择空间，或设为目的地" },
      { keys: "拖动", desc: "平移地图" },
      { keys: "双指", desc: "缩放地图" },
    ],
  },
];

/** 方向基准文案（F04）：北向未知时不使用"方向"这类地理暗示措辞。 */
function directionText(item: { compass: string; direction_reference?: string }) {
  return item.direction_reference === "true_north"
    ? `${item.compass}方向`
    : item.compass;
}

/** F12：AI 不可用的原因分类，前端据此区分展示，不再统一显示"数据不足"。 */
const AI_STATUS_TEXT: Record<NonNullable<SensoryAnswer["ai_status"]>, string> = {
  unconfigured: "AI 未配置：未设置模型密钥",
  request_failed: "AI 请求失败：模型服务超时或不可达",
  bad_model_output: "AI 返回异常：模型输出无法解析",
  unavailable: "AI 不可用",
  answered: "AI 问答：已依据地图数据作答",
  insufficient_data: "AI 问答：数据不足，已拒答",
};

const STATE_CN: Record<string, string> = {
  verified: "已核验可通行",
  unverified: "候选连通·未经人工核验",
  unknown: "通行条件未知",
};

/* ------------------------------------------------------------------ */
/* Web Audio 空间音频：观察者位于原点，声源按 relative_deg 真实定位     */
/* ------------------------------------------------------------------ */

interface AudioEngine {
  ctx: AudioContext;
  master: GainNode;
  /** 正在发声/已排队的振荡器，用于"立即停止"（F05） */
  active: Set<OscillatorNode>;
  /** 声景扫描的排队定时器 */
  timers: Set<number>;
  /** 扫描令牌：置 false 后排队中的 cue 不再发声 */
  scanning: { current: boolean };
}

let engine: AudioEngine | null = null;

function ensureAudio(): AudioEngine | null {
  const Ctor: typeof AudioContext | undefined =
    window.AudioContext ??
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  if (!Ctor) return null;
  if (!engine) {
    const ctx = new Ctor();
    const master = ctx.createGain();
    master.gain.value = 0.35;
    master.connect(ctx.destination);
    engine = { ctx, master, active: new Set(), timers: new Set(), scanning: { current: false } };
  }
  if (engine.ctx.state === "suspended") void engine.ctx.resume();
  return engine;
}

/**
 * 立即停止全部空间音频：取消排队 cue、停掉正在发声的振荡器（F05）。
 * 不关闭 AudioContext，避免下次开启时要重新等待解锁。
 */
function stopAllCues() {
  if (!engine) return;
  engine.scanning.current = false;
  for (const t of engine.timers) window.clearTimeout(t);
  engine.timers.clear();
  for (const osc of engine.active) {
    try {
      osc.stop();
    } catch {
      /* 尚未 start 或已结束的节点忽略 */
    }
  }
  engine.active.clear();
}

/**
 * 按相对方位角发声：x = sin(rel)，z = -cos(rel)（Web Audio 观察者朝 -Z）。
 * 因此 rel=0 在正前方、90 在正右、180 在正后、270 在正左，与后端 pan 一致。
 *
 * 每次真实发声都会向 cueBus 广播事件，视觉侧（二维波纹、三维声源）
 * 只订阅该事件，不另建动画时钟，保证「听到的 = 看到的」。
 */
function playCue(
  relativeDeg: number,
  freq = 660,
  duration = 0.22,
  volume = 1,
  subject?: { id?: string | null; verified?: boolean; blocked?: boolean },
): boolean {
  const eng = ensureAudio();
  if (!eng) return false;
  const { ctx, master } = eng;
  const t0 = ctx.currentTime;
  const rad = (relativeDeg * Math.PI) / 180;
  const panner = ctx.createPanner();
  panner.panningModel = "HRTF";
  panner.distanceModel = "inverse";
  panner.refDistance = 1;
  panner.maxDistance = 20;
  panner.rolloffFactor = 0.6;
  const x = Math.sin(rad);
  const z = -Math.cos(rad);
  if (panner.positionX) {
    panner.positionX.value = x * 2;
    panner.positionY.value = 0;
    panner.positionZ.value = z * 2;
  } else {
    panner.setPosition(x * 2, 0, z * 2);
  }
  const osc = ctx.createOscillator();
  osc.type = "sine";
  osc.frequency.value = freq;
  const gain = ctx.createGain();
  gain.gain.setValueAtTime(0, t0);
  gain.gain.linearRampToValueAtTime(volume, t0 + 0.02);
  gain.gain.exponentialRampToValueAtTime(0.0001, t0 + duration);
  osc.connect(gain);
  gain.connect(panner);
  panner.connect(master);
  eng.active.add(osc);
  osc.onended = () => eng?.active.delete(osc);
  osc.start(t0);
  osc.stop(t0 + duration + 0.02);
  emitCue({
    relativeDeg,
    freq,
    subjectId: subject?.id ?? null,
    verified: subject?.verified,
    blocked: subject?.blocked,
  });
  return true;
}

/** 声景扫描：按方位依次发声，闭眼也能听到周边空间分布；可被 stopAllCues 中断。 */
async function soundscape(items: { relative_deg: number; freq: number; id?: string | null }[]) {
  const eng = ensureAudio();
  if (!eng) return;
  eng.scanning.current = true;
  const token = eng.scanning;
  for (const it of items) {
    if (!token.current) return;
    playCue(it.relative_deg, it.freq, 0.26, 0.9, { id: it.id, verified: false });
    await new Promise<void>((r) => {
      const id = window.setTimeout(() => {
        eng?.timers.delete(id);
        r();
      }, 320);
      eng?.timers.add(id);
    });
  }
}

function speak(text: string, rate: number, enabled: boolean) {
  if (!enabled) return;
  const s = typeof window !== "undefined" ? window.speechSynthesis : undefined;
  if (!s) return;
  s.cancel();
  const u = new SpeechSynthesisUtterance(text.replace(/\s+/g, " "));
  u.lang = "zh-CN";
  u.rate = rate;
  s.speak(u);
}

/** 立即停止语音播报（F05）：关开关、退出页面、按停止键都要调用。 */
function stopSpeech() {
  const s = typeof window !== "undefined" ? window.speechSynthesis : undefined;
  if (s) s.cancel();
}
/* ------------------------------------------------------------------ */
/* 同步可视化：空间底图 + 观察者三角（朝向）+ 音源点（声像位置）        */
/* ------------------------------------------------------------------ */

interface SyncMapProps {
  doc: MapDocument;
  perception: SensoryPerception;
  focusSpaceId: string | null;
  pathSpaceIds: string[];
  soundSpaceId: string | null;
  /** 逐步预演：路径中已走到的位置（-1 表示未开始预演） */
  pathStepIdx?: number;
  /** 候选路径经过的连接体 id（长度 = pathSpaceIds.length - 1），用于取真实门洞锚点 */
  pathConnectorIds?: string[];
  /** 后端预演脚本给出的逐步落点（与 pathSpaceIds 一一对应），保证语音与幽灵标记同源 */
  pathPoints?: { x: number; y: number }[] | null;
  /** 当前步骤的落点（直接取脚本该步的 point，不在渲染端做索引换算） */
  pathGhostPoint?: { x: number; y: number } | null;
  onPickSpace: (id: string) => void;
}

/* 候选路径顶点见 lib/route.ts —— 必须是「空间内部代表点 → 真实门洞锚点 → 内部代表点」，
   不能把代表点之间的直线当成行走轨迹；缺少门洞锚点的段落单独弱化并说明。 */

/* F14：注记避让。按优先级贪心放置，冲突时按候选偏移重试，并限制在画布内。 */

interface Box {
  x: number;
  y: number;
  w: number;
  h: number;
}

function textWidth(text: string, fontSize: number) {
  let w = 0;
  for (const ch of text) w += ch.charCodeAt(0) > 0x2e80 ? fontSize : fontSize * 0.56;
  return w;
}

function overlaps(a: Box, b: Box) {
  return a.x < b.x + b.w && a.x + a.w > b.x && a.y < b.y + b.h && a.y + a.h > b.y;
}

interface PlacedLabel {
  x: number;
  y: number;
  text: string;
  fontSize: number;
  moved: boolean;
}

function placeLabel(
  cx: number,
  cy: number,
  text: string,
  fontSize: number,
  taken: Box[],
  bounds: { x0: number; y0: number; x1: number; y1: number },
): PlacedLabel {
  const w = textWidth(text, fontSize);
  const h = fontSize * 1.15;
  // 候选偏移（字号倍数）：原位 → 上下 → 左右 → 对角，越靠后越远
  const steps = [0, -1.4, 1.4, -2.8, 2.8];
  const candidates: [number, number][] = [];
  for (const dy of steps) {
    for (const dx of steps) candidates.push([dx * fontSize, dy * fontSize]);
  }
  for (let i = 0; i < candidates.length; i++) {
    const [dx, dy] = candidates[i];
    let x = cx + dx - w / 2;
    let y = cy + dy - h / 2;
    // 限制在画布内（F09/F14：注记不被边界裁切）
    x = Math.min(Math.max(x, bounds.x0), Math.max(bounds.x0, bounds.x1 - w));
    y = Math.min(Math.max(y, bounds.y0), Math.max(bounds.y0, bounds.y1 - h));
    const box: Box = { x, y, w, h };
    if (!taken.some((b) => overlaps(box, b))) {
      return { x: x + w / 2, y: y + h / 2, text, fontSize, moved: i > 0 };
    }
  }
  return { x: cx, y: cy, text, fontSize, moved: false };
}

/** 一次真实发声对应的视觉波纹。 */
interface Ripple {
  key: number;
  x: number;
  y: number;
  state: "verified" | "unverified" | "blocked";
}

/** 目标质心相对观察者的方位角（0=正前，顺时针），无法计算时返回 null。 */
function bearingFromObserver(
  doc: MapDocument,
  p: SensoryPerception,
  spaceId: string,
): number | null {
  const s = doc.spaces.find((x) => x.id === spaceId);
  const pts = s?.geometry.points ?? [];
  if (pts.length === 0) return null;
  // 与步骤落点同一套「内部代表点」，不用顶点均值（凹空间均值可能在多边形外）
  const { x: cx, y: cy } = representativePoint(pts);
  const dx = cx - p.observer.centroid.x;
  const dy = cy - p.observer.centroid.y;
  if (Math.abs(dx) < 1e-9 && Math.abs(dy) < 1e-9) return null;
  const abs = (Math.atan2(dx, -dy) * 180) / Math.PI; // 图纸上方为 0，顺时针
  return (((abs - p.observer.heading_deg) % 360) + 360) % 360;
}

function SyncMap({
  doc,
  perception,
  focusSpaceId,
  pathSpaceIds,
  soundSpaceId,
  pathStepIdx = -1,
  pathConnectorIds = [],
  pathPoints = null,
  pathGhostPoint = null,
  onPickSpace,
}: SyncMapProps) {
  const spaces = doc.spaces;
  const bbox = useMemo(() => {
    let x0 = Infinity;
    let y0 = Infinity;
    let x1 = -Infinity;
    let y1 = -Infinity;
    for (const s of spaces) {
      for (const pt of s.geometry.points ?? []) {
        x0 = Math.min(x0, pt.x);
        y0 = Math.min(y0, pt.y);
        x1 = Math.max(x1, pt.x);
        y1 = Math.max(y1, pt.y);
      }
    }
    for (const l of perception.landmarks) {
      x0 = Math.min(x0, l.position.x);
      y0 = Math.min(y0, l.position.y);
      x1 = Math.max(x1, l.position.x);
      y1 = Math.max(y1, l.position.y);
    }
    if (!Number.isFinite(x0)) return { x0: 0, y0: 0, x1: 100, y1: 100 };
    const pad = Math.max(x1 - x0, y1 - y0) * 0.06 || 10;
    return { x0: x0 - pad, y0: y0 - pad, x1: x1 + pad, y1: y1 + pad };
  }, [spaces, perception]);

  const diag = Math.hypot(bbox.x1 - bbox.x0, bbox.y1 - bbox.y0) || 100;

  /* 触控（08 规范 T01/T02）：单指拖动画布、双指捏合缩放；点选仍走 onClick。
     原生监听挂在 svg 上，先于 React 根容器委托，不受要素 stopPropagation 影响。 */
  const svgRef = useRef<SVGSVGElement | null>(null);
  const [zoom, setZoom] = useState(1);
  const [center, setCenter] = useState<{ x: number; y: number } | null>(null);
  const viewRef = useRef({ zoom: 1, center: null as { x: number; y: number } | null });
  viewRef.current = { zoom, center };
  const pointersRef = useRef(new Map<number, { x: number; y: number }>());
  const pinchRef = useRef<{ dist: number; zoom: number } | null>(null);
  const dragRef = useRef<{ start: { x: number; y: number }; center: { x: number; y: number } } | null>(null);
  /** 拖动超过阈值后抑制点选，避免拖动画布误选空间。 */
  const suppressClickRef = useRef(false);

  const bw = (bbox.x1 - bbox.x0) / zoom;
  const bh = (bbox.y1 - bbox.y0) / zoom;
  const ccx = center?.x ?? (bbox.x0 + bbox.x1) / 2;
  const ccy = center?.y ?? (bbox.y0 + bbox.y1) / 2;
  const vb = `${ccx - bw / 2} ${ccy - bh / 2} ${bw} ${bh}`;

  const zoomAt = useCallback((factor: number) => {
    setZoom((z) => Math.min(Math.max(z * factor, 1), 12));
  }, []);

  useEffect(() => {
    const svg = svgRef.current;
    if (!svg) return;
    const dist = (a: { x: number; y: number }, b: { x: number; y: number }) =>
      Math.hypot(a.x - b.x, a.y - b.y);
    const worldPerPx = () => {
      const r = svg.getBoundingClientRect();
      const v = viewRef.current;
      const w = (bbox.x1 - bbox.x0) / v.zoom;
      return r.width > 0 ? w / r.width : 1;
    };
    const onWheel = (e: WheelEvent) => {
      e.preventDefault();
      zoomAt(Math.exp(-e.deltaY * 0.0015));
    };
    const onDown = (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      if (pointersRef.current.size === 2) {
        dragRef.current = null;
        const [p, q] = [...pointersRef.current.values()];
        pinchRef.current = { dist: dist(p, q), zoom: viewRef.current.zoom };
      } else {
        const c = viewRef.current.center ?? { x: (bbox.x0 + bbox.x1) / 2, y: (bbox.y0 + bbox.y1) / 2 };
        dragRef.current = { start: { x: e.clientX, y: e.clientY }, center: c };
        suppressClickRef.current = false;
      }
    };
    const onMove = (e: PointerEvent) => {
      if (e.pointerType !== "touch") return;
      if (!pointersRef.current.has(e.pointerId)) return;
      pointersRef.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
      const pin = pinchRef.current;
      if (pin && pointersRef.current.size >= 2) {
        const [p, q] = [...pointersRef.current.values()];
        setZoom(Math.min(Math.max((pin.zoom * dist(p, q)) / (pin.dist || 1), 1), 12));
        return;
      }
      const d = dragRef.current;
      if (!d) return;
      const dx = e.clientX - d.start.x;
      const dy = e.clientY - d.start.y;
      if (Math.hypot(dx, dy) > 7) suppressClickRef.current = true;
      const k = worldPerPx();
      setCenter({ x: d.center.x - dx * k, y: d.center.y - dy * k });
    };
    const onUp = (e: PointerEvent) => {
      pointersRef.current.delete(e.pointerId);
      if (pointersRef.current.size < 2) pinchRef.current = null;
      if (pointersRef.current.size === 0) dragRef.current = null;
    };
    svg.addEventListener("wheel", onWheel, { passive: false });
    svg.addEventListener("pointerdown", onDown);
    window.addEventListener("pointermove", onMove);
    window.addEventListener("pointerup", onUp);
    window.addEventListener("pointercancel", onUp);
    return () => {
      svg.removeEventListener("wheel", onWheel);
      svg.removeEventListener("pointerdown", onDown);
      window.removeEventListener("pointermove", onMove);
      window.removeEventListener("pointerup", onUp);
      window.removeEventListener("pointercancel", onUp);
    };
  }, [bbox, zoomAt]);

  /** 复位视图：回到全图。 */
  const resetView = useCallback(() => {
    setZoom(1);
    setCenter(null);
  }, []);

  const pickSpace = (id: string) => {
    if (suppressClickRef.current) return;
    onPickSpace(id);
  };

  const obs = perception.observer;
  const heading = obs.heading_deg;
  const here = spaces.find((s) => s.id === obs.space_id);
  const hereCentroid = here ? representativePoint(here.geometry.points ?? []) : { x: obs.centroid.x, y: obs.centroid.y };
  const trailSet = new Set(obs.trail);
  const pathSet = new Set(pathSpaceIds);
  // F14：观察者与声源标记按画布尺寸约束，不再压过空间名
  const marker = diag * 0.008;
  const obsMarker = diag * 0.011;

  /** 空间注记落点：与候选路径步骤落点同一套「内部代表点」，凹空间不再压到墙外。 */
  const centroidOf = (s: (typeof spaces)[number]) => representativePoint(s.geometry.points ?? []);

  /** 候选路径顶点（含真实门洞锚点）与仅空间代表点序列（用于步骤定位）。 */
  const route = useMemo(
    () => buildRouteVertices(doc, pathSpaceIds, pathConnectorIds, pathPoints),
    [doc, pathSpaceIds, pathConnectorIds, pathPoints],
  );
  const spacePts = useMemo(() => route.pts.filter((p) => p.isSpace), [route]);

  /* ---------------------------------------------------------------- *
   * 动态声源波纹：只由真实发声事件驱动（cueBus），不另建动画时钟。
   * 有对象 id 时波纹落在该对象的真实几何位置；纯转向提示音没有对象，
   * 就按「朝向角 + 相对方位角」在观察者前方固定半径处发声波纹。
   * ---------------------------------------------------------------- */
  const [ripples, setRipples] = useState<Ripple[]>([]);
  const geomRef = useRef({ obs: obs.centroid, heading, landmarks: perception.landmarks, facilities: perception.facilities });
  geomRef.current = { obs: obs.centroid, heading, landmarks: perception.landmarks, facilities: perception.facilities };

  useEffect(() => {
    return subscribeCue((e: CueEvent) => {
      const g = geomRef.current;
      let x: number;
      let y: number;
      if (e.subjectId) {
        const lm = g.landmarks.find((l) => l.space_id === e.subjectId || l.connector_id === e.subjectId);
        const fc = g.facilities.find((f) => f.id === e.subjectId);
        const at = lm?.position ?? fc?.position ?? null;
        if (at) {
          x = at.x;
          y = at.y;
        } else {
          const b = ((g.heading + e.relativeDeg) * Math.PI) / 180;
          const r = diag * 0.09;
          x = g.obs.x + Math.sin(b) * r;
          y = g.obs.y - Math.cos(b) * r;
        }
      } else {
        const b = ((g.heading + e.relativeDeg) * Math.PI) / 180;
        const r = diag * 0.09;
        x = g.obs.x + Math.sin(b) * r;
        y = g.obs.y - Math.cos(b) * r;
      }
      const state: Ripple["state"] = e.blocked
        ? "blocked"
        : e.verified
          ? "verified"
          : "unverified";
      const key = e.seq;
      setRipples((prev) => [...prev.slice(-7), { key, x, y, state }]);
      window.setTimeout(() => setRipples((prev) => prev.filter((r) => r.key !== key)), 1200);
    });
  }, [diag]);

  /* F10：可读标签（重名「庭院」追加稳定短号，无名空间不暴露裸 id）。 */
  const spaceLabels = useMemo(() => buildSpaceLabels(doc.spaces), [doc]);

  /* F14：统一注记避让。优先级：当前空间 > 可行动方向 > 路径空间 > 其它空间 > 设施。 */
  const labels = useMemo(() => {
    const taken: Box[] = [];
    const out: { key: string; cls: string; label: PlacedLabel }[] = [];
    const fs = diag * 0.019;
    const push = (key: string, cls: string, cx: number, cy: number, text: string, size: number) => {
      const label = placeLabel(cx, cy, text, size, taken, bbox);
      taken.push({
        x: label.x - textWidth(text, size) / 2,
        y: label.y - (size * 1.15) / 2,
        w: textWidth(text, size),
        h: size * 1.15,
      });
      out.push({ key, cls, label });
    };
    const sorted = [...spaces].sort((a, b) => {
      const rank = (s: (typeof spaces)[number]) =>
        s.id === obs.space_id ? 0 : pathSet.has(s.id) ? 2 : trailSet.has(s.id) ? 3 : 4;
      return rank(a) - rank(b);
    });
    for (const s of sorted) {
      const c = centroidOf(s);
      push(`sp-${s.id}`, "sens-space-label", c.x, c.y, labelOf(spaceLabels, s.id, s.name), s.id === obs.space_id ? fs * 1.15 : fs);
    }
    // 观察者标记占位：让空间名避开三角
    taken.push({
      x: obs.centroid.x - obsMarker * 2,
      y: obs.centroid.y - obsMarker * 2.4,
      w: obsMarker * 4,
      h: obsMarker * 4.4,
    });
    for (const l of perception.landmarks) {
      push(
        `lm-${l.connector_id}`,
        "sens-sound-label" + (l.movable ? "" : " blocked"),
        l.position.x,
        l.position.y - marker * 2.4,
        `${l.sector} · ${l.space_name}`,
        fs * 0.92,
      );
    }
    for (const f of perception.facilities) {
      push(`fc-${f.id}`, "sens-facility-label", f.position.x, f.position.y + marker * 2.6, f.kind_label, fs * 0.85);
    }
    return out;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [spaces, perception, pathSpaceIds, soundSpaceId, diag]);

  return (
    <div className="sens-mapwrap">
      <MapZoomControls onZoom={zoomAt} onReset={resetView} />
      <svg
        ref={svgRef}
        className="sens-map"
        viewBox={vb}
        role="img"
        aria-label="空间位置同步图"
        style={{ touchAction: "none" }}
      >
      {spaces.map((s) => {
        const isHere = s.id === obs.space_id;
        const isPath = pathSet.has(s.id);
        const isTrail = trailSet.has(s.id) && !isHere;
        const pts = (s.geometry.points ?? []).map((p) => `${p.x},${p.y}`).join(" ");
        return (
          <g key={s.id} onClick={() => pickSpace(s.id)} className="sens-space">
            <polygon
              points={pts}
              className={
                "sens-poly" +
                (isHere ? " here" : "") +
                (isPath ? " path" : "") +
                (isTrail ? " trail" : "") +
                (focusSpaceId === s.id ? " focus" : "")
              }
            />
          </g>
        );
      })}

      {/* 观察者视野扇形：把「朝向」画成可听范围的几何表达（±60°） */}
      <g transform={`translate(${obs.centroid.x} ${obs.centroid.y}) rotate(${heading})`} pointerEvents="none">
        <path
          d={`M0 0 L${-obsMarker * 5 * Math.sin(Math.PI / 3)},${-obsMarker * 5 * Math.cos(Math.PI / 3)} A${obsMarker * 5} ${obsMarker * 5} 0 0 1 ${obsMarker * 5 * Math.sin(Math.PI / 3)},${-obsMarker * 5 * Math.cos(Math.PI / 3)} Z`}
          className="sens-fov"
        />
      </g>

      {/* 动态声源波纹：与 Web Audio 发声事件一一对应 */}
      <g pointerEvents="none">
        {ripples.map((r) => (
          <g key={r.key} className={`sens-ripple ${r.state}`}>
            <circle cx={r.x} cy={r.y} r={marker * 1.2} />
            <circle cx={r.x} cy={r.y} r={marker * 1.2} className="ring2" />
          </g>
        ))}
      </g>

      {perception.landmarks.map((l) => (
        <g key={l.connector_id}>
          <line
            x1={hereCentroid.x}
            y1={hereCentroid.y}
            x2={l.position.x}
            y2={l.position.y}
            className={"sens-ray" + (l.movable ? "" : " blocked")}
            strokeWidth={diag * 0.004}
          />
          <circle
            cx={l.position.x}
            cy={l.position.y}
            r={marker * (soundSpaceId === l.space_id ? 1.7 : 1)}
            className={"sens-sound" + (l.movable ? "" : " blocked") + (soundSpaceId === l.space_id ? " active" : "")}
          />
        </g>
      ))}

      {perception.facilities.map((f) => (
        <rect
          key={f.id}
          x={f.position.x - marker * 0.7}
          y={f.position.y - marker * 0.7}
          width={marker * 1.4}
          height={marker * 1.4}
          className="sens-facility"
        />
      ))}

      {/* 注记层：统一避让后一次绘制 */}
      {labels.map(({ key, cls, label }) => (
        <text key={key} x={label.x} y={label.y} className={cls} style={{ fontSize: label.fontSize }}>
          {label.text}
        </text>
      ))}

      {/* 观察者：三角指向朝向角（屏幕 y 向下，图纸上方 0°） */}
      <g
        transform={`translate(${obs.centroid.x} ${obs.centroid.y}) rotate(${heading})`}
        className="sens-observer"
      >
        <polygon
          points={`0,${-obsMarker * 2.4} ${-obsMarker * 1.5},${obsMarker * 1.6} ${obsMarker * 1.5},${obsMarker * 1.6}`}
        />
      </g>
      <circle cx={obs.centroid.x} cy={obs.centroid.y} r={obsMarker * 0.6} className="sens-observer-dot" />

      {/* 逐步预演：候选路径 = 质心 → 真实门洞锚点 → 质心；无锚点段单独标注 */}
      {pathSpaceIds.length > 1 &&
        (() => {
          const { pts, segments } = route;
          if (pts.length < 2) return null;
          // 当前步骤落点：直接取脚本该步的 point（arrive 步也有），不按数组下标换算
          const cur = pathGhostPoint ?? (pathStepIdx >= 0 ? spacePts[Math.min(pathStepIdx, spacePts.length - 1)] : null);
          return (
            <g pointerEvents="none">
              <title>
                候选路径：顶点取自真实连接体（门洞）位置；未经核验的段落不代表现场可通行，
                也不是实际行走轨迹。
              </title>
              {segments.map((seg, i) => (
                <polyline
                  key={i}
                  points={`${seg.a.x},${seg.a.y} ${seg.b.x},${seg.b.y}`}
                  className={
                    "sens-pathline" + (seg.anchored ? " anchored" : " unanchored")
                  }
                  strokeWidth={diag * 0.006}
                />
              ))}
              {pts.map((p, i) =>
                p.isSpace ? (
                  <circle
                    key={`n${i}`}
                    cx={p.x}
                    cy={p.y}
                    r={marker * (p.stepIdx === pathStepIdx ? 1.9 : 1.1)}
                    className={"sens-pathnode" + (p.stepIdx === pathStepIdx ? " current" : "")}
                  />
                ) : (
                  <rect
                    key={`n${i}`}
                    x={p.x - marker * 0.9}
                    y={p.y - marker * 0.9}
                    width={marker * 1.8}
                    height={marker * 1.8}
                    className="sens-pathdoor"
                    transform={`rotate(45 ${p.x} ${p.y})`}
                  />
                ),
              )}
              {cur && (
                <circle
                  cx={cur.x}
                  cy={cur.y}
                  r={marker * 3.1}
                  className="sens-ghost"
                  strokeWidth={diag * 0.0035}
                />
              )}
            </g>
          );
        })()}
      {pathSpaceIds.length > 1 && (
        <text
          x={bbox.x0 + diag * 0.012}
          y={bbox.y1 - diag * 0.012}
          className="sens-pathcap"
          fontSize={diag * 0.017}
        >
          琥珀短划线：有图纸门洞位置，连接未核验 · 灰色点划线：无门洞位置，仅表示顺序，不代表可通行
        </text>
      )}
      </svg>
    </div>
  );
}

/** 二维同步图缩放控件：与工具栏同口径，触控优先。 */
function MapZoomControls({ onZoom, onReset }: { onZoom: (f: number) => void; onReset: () => void }) {
  return (
    <div className="map-tools sens-map-tools" role="group" aria-label="二维图缩放">
      <button onClick={() => onZoom(1.25)} aria-label="放大">
        ＋
      </button>
      <button onClick={() => onZoom(1 / 1.25)} aria-label="缩小">
        －
      </button>
      <button onClick={onReset}>复位</button>
    </div>
  );
}
/* ------------------------------------------------------------------ */
/* P05 独立无障碍视图                                                   */
/* ------------------------------------------------------------------ */

import { guide } from "../lib/guide";
export default function SensoryExplore({
  mapId,
  doc,
  building,
  floorName,
  onStatus,
  onExit,
  initialGoalId = null,
  exitLabel = "返回工作台",
}: Props) {
  const [perception, setPerception] = useState<SensoryPerception | null>(null);
  const [summary, setSummary] = useState<SensorySummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [log, setLog] = useState<string[]>([]);
  const [soundOn, setSoundOn] = useState(true);
  const [voiceOn, setVoiceOn] = useState(true);
  const [rate, setRate] = useState(1.0);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<SensoryAnswer | null>(null);
  const [goalId, setGoalId] = useState("");
  // S2-09：助手交接的目标只注入一次，之后用户可在下拉框里手改。
  useEffect(() => {
    if (initialGoalId) setGoalId(initialGoalId);
  }, [initialGoalId]);
  const [rehearsal, setRehearsal] = useState<SensoryRehearsal | null>(null);
  const [soundSpaceId, setSoundSpaceId] = useState<string | null>(null);
  const [focusSpaceId, setFocusSpaceId] = useState<string | null>(null);
  /** 舞台视图：二维同步图 / 三维观察者视角 / 双视图并排 */
  const [stageMode, setStageMode] = useState<"2d" | "3d" | "split">("split");
  const [cameraMode, setCameraMode] = useState<SensoryCameraMode>("follow");
  const focusRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    if (!perception || perception.map_id !== mapId) return;
    guide.observer = perception;
    const receive = () => {
      const plan = guide.preview;
      if (!plan || plan.map !== mapId) return;
      guide.preview = undefined;
      if (plan.result.space_ids[0] !== perception.observer.space_id) return;
      setPlaying(false);
      setGoalId(plan.target);
      setRehearsal(plan.result);
      setStepIdx(0);
      setFocusSpaceId(plan.target);
      speak(plan.result.speech || "已生成任务预演",rate,voiceOn);
    };
    receive();
    window.addEventListener("guide-preview", receive);
    return () => {
      window.removeEventListener("guide-preview", receive);
      if (guide.observer === perception) guide.observer = undefined;
    };
  }, [mapId, perception]);
  const soundTimer = useRef<number | null>(null);
  const [helpOpen, setHelpOpen] = useState(false);

  /** 标题只显示建筑与楼层，不显示整串文档名。 */
  const sensTitle = useMemo(
    () => ["空间探索", building ?? doc.name, floorName].filter(Boolean).join(" · "),
    [building, floorName, doc.name],
  );


  /* ---------------- P05 逐步预演播放器状态 ---------------- *
   * 声明在 stopEverything 之前，保证「立即停止」能直接持有并取消
   * 自动推进计时器，而不是只改按钮外观。 */
  const [stepIdx, setStepIdx] = useState(0);
  const [playing, setPlaying] = useState(false);
  const playTimer = useRef<number | null>(null);
  /** 声景扫描的逐个高亮计时器，停止时必须一并取消 */
  const scanTimers = useRef<Set<number>>(new Set());

  /* P05：操作代号。立即停止 / 换图 / 退出时递增，
   * 停止之前已发出但尚未返回的异步请求回来后一律丢弃，
   * 不得再改写感知、预演、发声或高亮状态。 */
  const genRef = useRef(0);
  const isStale = useCallback((gen: number) => gen !== genRef.current, []);

  /* F10：任务选择器使用可读标签（重名「庭院」追加稳定短号，无名空间不暴露裸 id）。 */
  const spaceLabels = useMemo(() => buildSpaceLabels(doc.spaces), [doc]);

  /** 当前位置 / 目的地的可读名称（无名空间显示「未知空间 rXXX」）。 */
  const hereLabel = useMemo(() => {
    const id = perception?.observer.space_id;
    if (!id) return "正在载入…";
    const sp = doc.spaces.find((s) => s.id === id);
    return labelOf(spaceLabels, id, sp?.name);
  }, [perception, doc, spaceLabels]);
  const goalLabel = useMemo(() => {
    if (!goalId) return "未选择";
    const sp = doc.spaces.find((s) => s.id === goalId);
    return labelOf(spaceLabels, goalId, sp?.name);
  }, [goalId, doc, spaceLabels]);

  const state = useMemo(
    () =>
      perception
        ? { space_id: perception.observer.space_id, heading_deg: perception.observer.heading_deg }
        : {},
    [perception],
  );

  const pushLog = useCallback((line: string) => {
    setLog((prev) => [line, ...prev].slice(0, 40));
  }, []);

  const flashSound = useCallback((spaceId: string | null) => {
    setSoundSpaceId(spaceId);
    if (soundTimer.current) window.clearTimeout(soundTimer.current);
    soundTimer.current = window.setTimeout(() => setSoundSpaceId(null), 900);
  }, []);

  /** 取消所有待执行计时器（自动推进、声景扫描逐个高亮、发声高亮复位）。 */
  const clearAllTimers = useCallback(() => {
    if (playTimer.current) window.clearTimeout(playTimer.current);
    playTimer.current = null;
    for (const t of scanTimers.current) window.clearTimeout(t);
    scanTimers.current.clear();
    if (soundTimer.current) window.clearTimeout(soundTimer.current);
    soundTimer.current = null;
  }, []);

  const announce = useCallback(
    (text: string) => {
      pushLog(text);
      speak(text, rate, voiceOn);
    },
    [pushLog, rate, voiceOn],
  );

  /** F05/P05：立即停止——语音、空间音频、预演自动推进、待执行计时器、
   * 幽灵标记推进，以及停止前已触发但尚未返回的异步操作对状态的改写。
   * 停止后不会自行恢复；重新启动预演必须由用户主动点击。 */
  const stopEverything = useCallback(() => {
    genRef.current += 1;
    setPlaying(false);
    clearAllTimers();
    stopSpeech();
    stopAllCues();
    setSoundSpaceId(null);
    setBusy(false);
    pushLog("已停止全部。当前步骤已保留。");
    onStatus?.("已停止全部");
  }, [pushLog, clearAllTimers, onStatus]);

  /* F05：关闭语音开关立刻掐断正在进行的播报 */
  useEffect(() => {
    if (!voiceOn) stopSpeech();
  }, [voiceOn]);

  /* F05：关闭空间音频立刻取消发声与排队 cue */
  useEffect(() => {
    if (!soundOn) stopAllCues();
  }, [soundOn]);

  /* F05/P05：离开探索页（卸载、换任务、换图）时同样彻底清理 */
  useEffect(
    () => () => {
      genRef.current += 1;
      if (playTimer.current) window.clearTimeout(playTimer.current);
      playTimer.current = null;
      stopSpeech();
      stopAllCues();
    },
    [],
  );

  /* 首次进入 / 换图：取默认起点并播报。换图时代号递增，
   * 上一张图尚未返回的异步结果不得写入当前状态。 */
  useEffect(() => {
    genRef.current += 1;
    const gen = genRef.current;
    setError(null);
    setAnswer(null);
    setRehearsal(null);
    setPerception(null);
    setPlaying(false);
    setStepIdx(0);
    setFocusSpaceId(null);
    void (async () => {
      try {
        const [s, p] = await Promise.all([
          fetchSensorySummary(mapId),
          sensoryPerceive(mapId, guide.preview?.map===mapId ? {space_id:guide.preview.result.space_ids[0]} : {}),
        ]);
        if (isStale(gen)) return;
        setSummary(s);
        setPerception(p);
        pushLog(p.speech ?? "");
        speak(p.speech ?? "", rate, voiceOn);
        focusRef.current?.focus();
      } catch (e) {
        if (!isStale(gen)) setError(String(e));
      }
    })();
    return () => {
      genRef.current += 1;
      if (playTimer.current) window.clearTimeout(playTimer.current);
      playTimer.current = null;
      if (soundTimer.current) window.clearTimeout(soundTimer.current);
      soundTimer.current = null;
      stopSpeech();
      stopAllCues();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [mapId]);

  const applyResult = useCallback(
    (res: { action: { reason?: string; moved?: boolean; to_space_id?: string }; perception: SensoryPerception }) => {
      setPerception(res.perception);
      const speech = res.perception.speech ?? "";
      if (res.action.reason) {
        announce(`未模拟移动：${res.action.reason}`);
      } else {
        announce(speech);
      }
      if (res.action.moved && res.action.to_space_id) flashSound(res.action.to_space_id);
      onStatus?.(
        res.action.moved
          ? `模拟移动到 ${res.perception.observer.space_name}`
          : res.action.reason
            ? `模拟移动被阻止：${res.action.reason}`
            : "已转向",
      );
    },
    [announce, flashSound, onStatus],
  );

  const doAction = useCallback(
    async (action: SensoryActionKind, target?: string) => {
      if (!perception || busy) return;
      const gen = genRef.current;
      setBusy(true);
      try {
        const prev = perception;
        const res = await sensoryAction(mapId, state, action, target);
        if (isStale(gen)) return;
        applyResult(res);
        if (soundOn) {
          // 移动后目的地已不是新感知的地标，用移动前的相对方位发声（即前进方向）
          const lm = prev.landmarks.find((l) => l.space_id === res.action.to_space_id);
          playCue(lm ? lm.relative_deg : 0, res.action.moved ? 520 : 300, 0.25, 1, {
            id: res.action.to_space_id ?? null,
            verified: lm?.connection_state === "verified",
            blocked: lm ? !lm.movable : false,
          });
        }
      } catch (e) {
        setError(String(e));
      } finally {
        setBusy(false);
      }
    },
    [perception, busy, mapId, state, applyResult, soundOn, isStale],
  );

  /* P05：Esc 立即停止——挂在 window 上且位于「输入框保护」之前，
   * 因此在提问输入框里按 Esc 同样立即停止；其它快捷键仍不干扰输入。 */
  useEffect(() => {
    const onKey = (ev: KeyboardEvent) => {
      if (ev.key !== "Escape") return;
      ev.preventDefault();
      stopEverything();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [stopEverything]);

  /* 键盘空间探索 */
  useEffect(() => {
    const el = focusRef.current;
    if (!el) return;
    const onKey = (ev: KeyboardEvent) => {
      if (ev.target instanceof HTMLInputElement || ev.target instanceof HTMLTextAreaElement) return;
      if (ev.key === "Escape") {
        ev.preventDefault();
        stopEverything();
        return;
      }
      if (ev.key === " " || ev.key === "Spacebar") {
        ev.preventDefault();
        if (perception) announce(perception.speech ?? "");
        return;
      }
      const action = KEY_MAP[ev.key];
      if (!action) return;
      ev.preventDefault();
      void doAction(action);
    };
    el.addEventListener("keydown", onKey);
    return () => el.removeEventListener("keydown", onKey);
  }, [perception, announce, doAction, stopEverything]);

  const locateLandmark = useCallback(
    (lm: SensoryLandmark) => {
      setFocusSpaceId(lm.space_id);
      flashSound(lm.space_id);
      if (soundOn) {
        playCue(lm.relative_deg, lm.movable ? 720 : 260, 0.3, 1, {
          id: lm.space_id,
          verified: lm.connection_state === "verified",
          blocked: !lm.movable,
        });
      }
      announce(
        `${lm.space_name}，${lm.connector_kind_label}，在你${directionText(lm)}，` +
          `图上距离 ${lm.distance_units} 单位` +
          (lm.distance_m != null ? `，约 ${lm.distance_m} 米` : "（无比例尺，不是米）") +
          `。${lm.statement}`,
      );
    },
    [announce, flashSound, soundOn],
  );

  const scan = useCallback(() => {
    if (!perception) return;
    const movable = perception.landmarks.filter((l) => l.movable);
    if (movable.length === 0) {
      announce("当前没有已核验的可通行方向，候选方向也为空。");
      return;
    }
    announce(
      `声景扫描，按方位依次提示 ${movable.length} 个候选连通方向` +
        (movable.some((l) => l.connection_state !== "verified")
          ? "，其中未经人工核验的方向不能确认现场可通行。"
          : "。"),
    );
    if (soundOn) {
      void soundscape(
        movable.map((l, i) => ({
          relative_deg: l.relative_deg,
          freq: 520 + i * 90,
          id: l.space_id,
        })),
      );
    }
    movable.forEach((l, i) => {
      const id = window.setTimeout(() => {
        scanTimers.current.delete(id);
        flashSound(l.space_id);
      }, i * 320);
      scanTimers.current.add(id);
    });
  }, [perception, announce, soundOn, flashSound]);

  const ask = useCallback(async () => {
    const q = question.trim();
    if (!q || !perception || busy) return;
    const gen = genRef.current;
    setBusy(true);
    setError(null);
    try {
      const res = await sensoryAsk(mapId, state, q);
      if (isStale(gen)) return;
      setAnswer(res);
      setFocusSpaceId(res.focus_space_id);
      if (res.rehearsal?.possible) setRehearsal(res.rehearsal);
      announce(res.speech);
      if (soundOn && res.focus_space_id) {
        const lm = perception.landmarks.find((l) => l.space_id === res.focus_space_id);
        if (lm) {
          playCue(lm.relative_deg, res.grounded ? 760 : 240, 0.3, 1, {
            id: lm.space_id,
            verified: lm.connection_state === "verified",
            blocked: !lm.movable,
          });
          flashSound(res.focus_space_id);
        } else {
          // 目标不在当前地标里：按目标真实几何相对观察者的方位发声
          const rel = bearingFromObserver(doc, perception, res.focus_space_id);
          if (rel != null) {
            playCue(rel, res.grounded ? 760 : 240, 0.3, 1, { id: res.focus_space_id, verified: false });
            flashSound(res.focus_space_id);
          }
        }
      }
      onStatus?.(
        res.ai_status
          ? AI_STATUS_TEXT[res.ai_status]
          : res.grounded
            ? "AI 问答：已依据地图数据作答"
            : "AI 问答：数据不足，已拒答",
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }, [question, perception, busy, mapId, state, announce, soundOn, flashSound, onStatus, doc, isStale]);

  const rehearse = useCallback(async () => {
    if (!perception || !goalId || busy) return;
    const gen = genRef.current;
    setBusy(true);
    setError(null);
    try {
      const rep = await sensoryRehearse(mapId, perception.observer.space_id, goalId);
      if (isStale(gen)) return;
      setRehearsal(rep);
      setStepIdx(0);
      setPlaying(false);
      setFocusSpaceId(rep.possible ? goalId : null);
      announce(
        rep.possible
          ? rep.speech
          : `无法预演：${UNREACHABLE_LABEL_CN[rep.unreachable_kind ?? ""] ?? "不可达"}。${rep.reason ?? ""}`,
      );
      if (soundOn && rep.possible && rep.space_ids.length > 1) {
        const first = perception.landmarks.find((l) => l.space_id === rep.space_ids[1]);
        if (first) {
          playCue(first.relative_deg, 700, 0.3, 1, {
            id: first.space_id,
            verified: first.connection_state === "verified",
            blocked: !first.movable,
          });
          flashSound(rep.space_ids[1]);
        }
      }
      onStatus?.(
        rep.possible
          ? `任务预演：${rep.hops} 跳（已核验 ${rep.verified_hops ?? 0}）`
          : `任务预演：不可达（${UNREACHABLE_LABEL_CN[rep.unreachable_kind ?? ""] ?? "原因未分类"}）`,
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  }, [perception, goalId, busy, mapId, announce, soundOn, flashSound, onStatus, isStale]);

  /* ---------------- 逐步任务预演播放器 ---------------- *
   * 预演结果本身是一次性返回的整段脚本；播放器只推进「当前步骤」，
   * 每步用该步真实 space_id / bearing_deg 发声并移动预演幽灵标记，
   * 不伪造新的空间事实，也不把未核验步骤说成可通行。
   * stepIdx / playing / playTimer 声明在组件顶部，由 stopEverything 统一取消。
   */
  const steps = rehearsal?.possible ? rehearsal.script : [];

  /** 当前步骤落点：直接取脚本该步的 point，二维/三维/语音共用，不做下标换算。 */
  const ghostPoint = rehearsal?.possible ? steps[stepIdx]?.point ?? null : null;

  const gotoStep = useCallback(
    (i: number) => {
      const st = steps[i];
      if (!st || !perception) return;
      setStepIdx(i);
      if (st.space_id) {
        setFocusSpaceId(st.space_id);
        flashSound(st.space_id);
        if (soundOn) {
          const rel = bearingFromObserver(doc, perception, st.space_id);
          if (rel != null) {
            playCue(rel, st.connection_state === "verified" ? 780 : 620, 0.3, 1, {
              id: st.space_id,
              verified: st.connection_state === "verified",
            });
          }
        }
      }
      speak(st.text, rate, voiceOn);
      pushLog(`预演第 ${st.step} 步：${st.text}`);
    },
    [steps, perception, doc, soundOn, flashSound, rate, voiceOn, pushLog],
  );

  useEffect(() => {
    if (!playing) {
      if (playTimer.current) window.clearTimeout(playTimer.current);
      playTimer.current = null;
      return;
    }
    const st = steps[stepIdx];
    if (!st) {
      setPlaying(false);
      return;
    }
    const dur = Math.max(2600, st.text.length * 190);
    const gen = genRef.current;
    playTimer.current = window.setTimeout(() => {
      playTimer.current = null;
      // 立即停止后（代号已变）绝不再推进到下一步
      if (genRef.current !== gen) return;
      if (stepIdx + 1 < steps.length) setStepIdx((v) => v + 1);
      else setPlaying(false);
    }, dur);
    return () => {
      if (playTimer.current) window.clearTimeout(playTimer.current);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, stepIdx, steps.length]);

  /* 推进到某一步时同步发声（含自动播放推进） */
  useEffect(() => {
    if (!playing) return;
    gotoStep(stepIdx);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, stepIdx]);

  const p = perception;
  const movable = p?.landmarks.filter((l) => l.movable) ?? [];
  const blocked = p?.landmarks.filter((l) => !l.movable) ?? [];
  return (
    <div className="sens-root">
      <div className="sens-bar">
        <button className="primary" onClick={onExit}>
          {exitLabel}
        </button>
        <span className="sens-title">{sensTitle}</span>
        <button onClick={scan} disabled={!p}>
          听周围
        </button>
        <button onClick={() => p && announce(p.speech ?? "")} disabled={!p}>
          <Glyph name="repeat"/>重播当前位置
        </button>
        <button onClick={() => stopEverything()} title="快捷键 Esc" aria-keyshortcuts="Escape">
          <Glyph name="stop"/>停止全部
        </button>
        <button
          aria-expanded={helpOpen}
          onClick={() => setHelpOpen((v) => !v)}
        >
          操作说明
        </button>
        <details className="sens-more">
          <summary>播报与视图</summary>
          <div className="sens-more-body">
            <label className="sens-toggle">
              <input type="checkbox" checked={voiceOn} onChange={(e) => setVoiceOn(e.target.checked)} />
              <span>语音播报</span>
            </label>
            <label className="sens-toggle">
              <input type="checkbox" checked={soundOn} onChange={(e) => setSoundOn(e.target.checked)} />
              <span>空间音频</span>
            </label>
            <label className="sens-rate">
              语速
              <input
                type="range"
                min={0.6}
                max={1.6}
                step={0.1}
                value={rate}
                onChange={(e) => setRate(Number(e.target.value))}
              />
              <span className="mono">{rate.toFixed(1)}×</span>
            </label>
            <div className="sens-stagemode" role="radiogroup" aria-label="舞台视图">
              {(
                [
                  ["2d", "二维"],
                  ["split", "二维+三维"],
                  ["3d", "三维"],
                ] as const
              ).map(([mode, label]) => (
                <button
                  key={mode}
                  role="radio"
                  aria-checked={stageMode === mode}
                  className={stageMode === mode ? "active" : ""}
                  onClick={() => setStageMode(mode)}
                >
                  {label}
                </button>
              ))}
            </div>
            {stageMode !== "2d" && (
              <div className="sens-stagemode" role="radiogroup" aria-label="三维相机">
                {(
                  [
                    ["follow", "跟随"],
                    ["orbit", "环绕"],
                  ] as const
                ).map(([mode, label]) => (
                  <button
                    key={mode}
                    role="radio"
                    aria-checked={cameraMode === mode}
                    className={cameraMode === mode ? "active" : ""}
                    onClick={() => setCameraMode(mode)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
            <ThemeToggle />
          </div>
        </details>
        {busy && <span className="spin" />}
      </div>
      {helpOpen && <KbdHelp groups={SENS_KBD_GROUPS} onClose={() => setHelpOpen(false)} />}

      <div className="sens-body">
        <section
          className="sens-stage"
          ref={focusRef}
          tabIndex={0}
          aria-label="键盘空间探索区域，使用方向键移动与转向"
        >
          {error && <div className="sens-error">{error}</div>}
          {!p && !error && <div className="sens-loading">正在建立观察者视角…</div>}
          <div className={`sens-views mode-${stageMode}`}>
            {stageMode !== "3d" && p && (
              <div className="sens-view" data-view="2d">
                <div className="sens-view-cap">二维</div>
                <SyncMap
                  doc={doc}
                  perception={p}
                  focusSpaceId={focusSpaceId}
                  pathSpaceIds={rehearsal?.possible ? rehearsal.space_ids : answer?.path_space_ids ?? []}
                  pathStepIdx={rehearsal?.possible ? stepIdx : -1}
                  pathConnectorIds={rehearsal?.possible ? rehearsal.connector_ids : answer?.focus_connector_ids ?? []}
                  pathPoints={rehearsal?.possible ? rehearsal.points ?? null : null}
                  pathGhostPoint={ghostPoint}
                  soundSpaceId={soundSpaceId}
                  onPickSpace={(id) => {
                    if (id === p.observer.space_id) {
                      announce(p.speech ?? "");
                      return;
                    }
                    const lm = p.landmarks.find((l) => l.space_id === id);
                    if (lm) locateLandmark(lm);
                    else announce(`${id} 与当前空间之间没有登记的连接体，不能直接过去。`);
                  }}
                />
              </div>
            )}
            {stageMode !== "2d" && p && (
              <div className="sens-view" data-view="3d">
                <div className="sens-view-cap">
                  三维 · {cameraMode === "follow" ? "跟随" : "环绕"}
                </div>
                <Sensory3D
                  doc={doc}
                  perception={p}
                  focusSpaceId={focusSpaceId}
                  pathSpaceIds={rehearsal?.possible ? rehearsal.space_ids : answer?.path_space_ids ?? []}
                  pathStepIdx={rehearsal?.possible ? stepIdx : -1}
                  pathConnectorIds={rehearsal?.possible ? rehearsal.connector_ids : answer?.focus_connector_ids ?? []}
                  pathPoints={rehearsal?.possible ? rehearsal.points ?? null : null}
                  pathGhostPoint={ghostPoint}
                  soundSpaceId={soundSpaceId}
                  cameraMode={cameraMode}
                  onPickSpace={(id) => {
                    if (id === p.observer.space_id) {
                      announce(p.speech ?? "");
                      return;
                    }
                    const lm = p.landmarks.find((l) => l.space_id === id);
                    if (lm) locateLandmark(lm);
                    else announce(`${id} 与当前空间之间没有登记的连接体，不能直接过去。`);
                  }}
                />
              </div>
            )}
          </div>
          <div className="sens-hud">
          <div className="sens-compass" aria-hidden>
            <svg viewBox="-50 -50 100 100">
              <circle r="46" className="c-ring" />
              <line x1="0" y1="-46" x2="0" y2="46" className="c-axis" />
              <line x1="-46" y1="0" x2="46" y2="0" className="c-axis" />
              {p?.has_north ? (
                <text y="-34" className="c-n">
                  N
                </text>
              ) : (
                <text y="-32" className="c-mapup">
                  图上上方
                </text>
              )}
              <g transform={`rotate(${p?.observer.heading_deg ?? 0})`}>
                <polygon points="0,-30 -8,14 8,14" className="c-needle" />
              </g>
            </svg>
            <div className="c-cap">
              朝向 {p?.observer.heading_compass ?? "-"} {p?.observer.heading_deg.toFixed(0) ?? "0"}°
            </div>
            <div className="c-ref">
              {p?.has_north ? "方向基准：图纸正北" : "方向以图的上方为准；地理北向未知。"}
            </div>
          </div>
        </div>
        </section>

        <aside className="sens-side">
          <div className="sens-live">
            <h3>当前播报</h3>
            <span className="ms-hidden" aria-live="assertive" aria-atomic="true">{p?.speech ?? "正在载入…"}</span>
            {p?.speech && p.speech.length > 65 ? (
              <div className="ms-speech">
                <p aria-hidden="true">{p.speech.slice(0,65)}…</p>
                <details>
                <summary>完整播报</summary>
                  <p>{p.speech}</p>
                </details>
              </div>
            ) : <p aria-hidden="true">{p?.speech ?? "正在载入…"}</p>}
          </div>

          <div className="sens-card sens-hero">
            <div className="sens-hero-item">
              <h3>当前位置</h3>
              <p className="sens-hero-name">{hereLabel}</p>
              <p className="sens-hero-meta">
                {p ? `${p.observer.space_kind_label} · ${p.observer.statement}` : "正在载入…"}
              </p>
              {p && (
                <details className="acc-explain">
                  <summary>详细空间信息</summary>
                  <p>
                    面积{" "}
                    {p.observer.area_m2 != null
                      ? `约 ${p.observer.area_m2} 平方米`
                      : `${p.observer.area_units?.toFixed(0) ?? "-"} 图上单位²；真实面积未知。`}
                  </p>
                  <p>移动轨迹：{p.observer.trail.join(" → ")}</p>
                </details>
              )}
            </div>
            <div className="sens-hero-item">
              <h3>目的地</h3>
              <p className="sens-hero-name">{goalLabel}</p>
              <p className="sens-hero-meta">
                {rehearsal?.possible
                  ? `行前模拟 ${stepIdx + 1}/${steps.length} 步 · 连接未核验`
                  : "选定目的地后开始行前模拟。"}
              </p>
            </div>
          </div>

          <div className="sens-card">
            <h3>
              方向与相邻空间（候选连通 {movable.length} · 无候选连接体 {blocked.length}）
            </h3>
            <ul className="sens-list">
              {movable.map((l) => (
                <li key={l.connector_id}>
                  <button className="sens-item" onClick={() => locateLandmark(l)}>
                    <span className={"sens-badge " + l.connection_state}>
                      {STATE_CN[l.connection_state]}
                    </span>
                    <b>
                      {l.sector} → {l.space_name}
                    </b>
                    <span className="sens-meta">
                      {l.connector_kind_label} · {directionText(l)} · 图上 {l.distance_units}
                      {l.distance_m != null ? ` ≈ ${l.distance_m} m` : "（无米制）"}
                      {l.accessible === true ? " · 已标注无障碍" : l.accessible === false ? " · 未标注无障碍" : ""}
                    </span>
                  </button>
                  <button
                    className="sens-go"
                    title="模拟移动：只在图上移动观察者，不代表真能走通"
                    onClick={() => void doAction("goto", l.space_id)}
                  >
                    模拟移动
                  </button>
                </li>
              ))}
              {blocked.map((l) => (
                <li key={l.connector_id} className="blocked">
                  <span className="sens-badge unknown">不可模拟移动</span>
                  <b>
                    {l.sector} → {l.space_name}
                  </b>
                  <span className="sens-meta">{l.statement}</span>
                </li>
              ))}
              {p?.adjacent_not_traversable.map((a) => (
                <li key={a.space_id} className="blocked">
                  <span className="sens-badge adjacent">共墙相邻</span>
                  <b>{a.space_name}</b>
                  <span className="sens-meta">{a.note}</span>
                </li>
              ))}
              {p && movable.length === 0 && blocked.length === 0 && p.adjacent_not_traversable.length === 0 && (
                <li className="muted">该空间没有任何连接体，也没有共墙相邻空间。</li>
              )}
            </ul>
          </div>

          {p && p.facilities.length > 0 && (
            <div className="sens-card">
              <h3>本空间设施（{p.facilities.length}）</h3>
              <ul className="sens-list tight">
                {p.facilities.map((f) => (
                  <li key={f.id}>
                    <button
                      className="sens-item"
                      onClick={() => {
                        flashSound(f.id);
                        if (soundOn) playCue(f.relative_deg, 880, 0.22);
                        announce(
                          `${f.name}，在你${directionText(f)}，图上 ${f.distance_units} 单位` +
                            (f.distance_m != null ? `，约 ${f.distance_m} 米` : "") +
                            `。无障碍条件：${f.accessible == null ? "未知" : f.accessible ? "已标注无障碍" : "未标注无障碍"}`,
                        );
                      }}
                    >
                      <b>{f.name}</b>
                      <span className="sens-meta">
                        {f.sector} · {directionText(f)} · 图上 {f.distance_units}
                        {f.accessible == null ? " · 无障碍条件未知" : f.accessible ? " · 已标注无障碍" : " · 未标注无障碍"}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            </div>
          )}

          <div className="sens-card">
            <h3>AI 空间问答</h3>
            <div className="sens-ask">
              <input
                value={question}
                placeholder="例：这层楼哪里有无障碍卫生间？"
                onChange={(e) => setQuestion(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === "Enter") void ask();
                }}
              />
              <button className="primary" onClick={() => void ask()} disabled={busy || !question.trim()}>
                提问
              </button>
            </div>
            {answer && (
              <div className={"sens-answer" + (answer.grounded ? "" : " refused")}>
                <div className="sens-answer-head">
                  <span className={"sens-badge " + (answer.grounded ? "verified" : "unknown")}>
                    {answer.ai_status
                      ? AI_STATUS_TEXT[answer.ai_status]
                      : answer.grounded
                        ? "依据地图数据"
                        : "数据不足，已拒答"}
                  </span>
                  <span className="muted">
                    意图 {answer.intent}
                    {answer.perspective === "target"
                      ? " · 视角：目标空间（不是你的当前位置）"
                      : answer.perspective === "self"
                        ? " · 视角：你的当前位置"
                        : ""}
                    {answer.ai_available === false
                      ? " · 未调用大模型"
                      : answer.model
                        ? ` · ${answer.model}`
                        : ""}
                  </span>
                </div>
                <p>{answer.speech}</p>
              </div>
            )}
          </div>

          <div className="sens-card">
            <h3>行前模拟</h3>
            <div className="sens-ask">
              <label className="sens-goal-label" htmlFor="sens-goal-select">
                目的地
              </label>
              <select
                id="sens-goal-select"
                value={goalId}
                onChange={(e) => setGoalId(e.target.value)}
                aria-describedby="sens-goal-note"
              >
                <option value="">选择目的地…</option>
                {doc.spaces.map((s) => (
                  <option key={s.id} value={s.id}>
                    {labelOf(spaceLabels, s.id, s.name)}
                  </option>
                ))}
              </select>
              <button className="primary" onClick={() => void rehearse()} disabled={busy || !goalId}>
                预演
              </button>
              <p id="sens-goal-note" className="sens-hint">
                选定目的地后开始行前模拟。
              </p>
            </div>
            {rehearsal && (
              <div className={"sens-answer" + (rehearsal.possible ? "" : " refused")}>
                <div className="sens-answer-head">
                  <span className={"sens-badge " + (rehearsal.confidence === "verified" ? "verified" : "unverified")}>
                    {rehearsal.possible
                      ? `${rehearsal.hops} 跳 · ${STATE_CN[rehearsal.confidence] ?? rehearsal.confidence}` +
                        (rehearsal.confidence === "unverified"
                          ? ` · 已核验 ${rehearsal.verified_hops ?? 0}/${rehearsal.hops}`
                          : "")
                      : `不可达 · ${UNREACHABLE_LABEL_CN[rehearsal.unreachable_kind ?? ""] ?? "原因未分类"}`}
                  </span>
                </div>
                {rehearsal.possible ? (
                  <>
                    <div className="sens-stepper" role="group" aria-label="逐步预演控制">
                      <button
                        onClick={() => gotoStep(Math.max(0, stepIdx - 1))}
                        disabled={stepIdx <= 0}
                      >
                        上一步
                      </button>
                      <button
                        className="primary"
                        onClick={() => setPlaying((v) => !v)}
                        aria-pressed={playing}
                      >
                        {playing ? "暂停" : "逐步播放"}
                      </button>
                      <button
                        onClick={() => gotoStep(Math.min(steps.length - 1, stepIdx + 1))}
                        disabled={stepIdx >= steps.length - 1}
                      >
                        下一步
                      </button>
                      <span className="mono">
                        第 {stepIdx + 1} / {steps.length} 步
                      </span>
                    </div>
                    {/* 预演推进（含幽灵标记移动）始终是模拟探索，不是现场导航 */}
                    <p className="muted sens-rehearsal-cap">
                      候选连接的行前模拟，不代表现场可通行。
                    </p>
                    <ol className="sens-script">
                      {rehearsal.script.map((s) => (
                        <li
                          key={s.step}
                          className={
                            (s.step === stepIdx ? "current " : "") +
                            (s.connection_state ?? "")
                          }
                        >
                          <button
                            type="button"
                            className="sens-script-jump"
                            onClick={() => gotoStep(s.step)}
                            aria-current={s.step === stepIdx ? "step" : undefined}
                          >
                            {s.text}
                          </button>
                        </li>
                      ))}
                    </ol>
                  </>
                ) : (
                  <p>{rehearsal.reason}</p>
                )}
                {rehearsal.note && <p className="muted">{rehearsal.note}</p>}
              </div>
            )}
          </div>

          {p && p.warnings.length > 0 && (
            <div className="sens-card warn">
              <h3>风险</h3>
              <ul className="sens-warn">
                {p.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            </div>
          )}

          {summary && (
            <details className="sens-card">
              <summary>地图数据详情</summary>
              <div className="muted">
                空间 {summary.space_count} 个 · 连接体 {summary.connector_count} 条（已核验{" "}
                {summary.verified_connectors} / 未核验 {summary.unverified_connectors} / 未知{" "}
                {summary.unknown_connectors}）
                {summary.isolated_spaces.length > 0 && <> · 孤立空间 {summary.isolated_spaces.join("、")}</>}
              </div>
            </details>
          )}

          <details className="sens-card">
            <summary>播报记录</summary>
            <button onClick={() => p && announce(p.speech ?? "")} disabled={!p}>
              <Glyph name="repeat"/>重播当前位置
            </button>
            <ul className="sens-log">
              {log.map((l, i) => (
                <li key={`${i}-${l.slice(0, 12)}`}>{l}</li>
              ))}
            </ul>
          </details>

          <div className="sens-disclaimer">
            行前模拟，不能用于现场导航。
            <details className="acc-explain">
              <summary>完整说明</summary>
              <p>{p?.disclaimer ?? summary?.disclaimer}</p>
            </details>
          </div>
        </aside>
      </div>
    </div>
  );
}