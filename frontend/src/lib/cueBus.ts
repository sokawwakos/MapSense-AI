/**
 * 空间提示音事件总线（S2-05 P05）。
 *
 * 目的：让「听到的」和「看到的」严格同源。二维同步图与三维观察者视角
 * 不在 Web Audio 之外另造一套动画时钟，而是订阅真实发声事件——
 * 只有 playCue() 真正排入一个振荡器，视觉侧才会生成对应波纹。
 */

export interface CueEvent {
  /** 相对观察者的方位角：0 = 正前，90 = 正右，180 = 正后，270 = 正左 */
  relativeDeg: number;
  freq: number;
  /** 发声对象的空间/设施 id（可空：纯转向提示音没有对象） */
  subjectId?: string | null;
  /** 是否已核验可通行（决定波纹颜色口径，与图例一致） */
  verified?: boolean;
  /** 是否被阻止（不可通行/未知） */
  blocked?: boolean;
  /** 事件序号：同一对象连续发声时用于重启动画 */
  seq: number;
}

type Listener = (e: CueEvent) => void;

const listeners = new Set<Listener>();
let seq = 0;

export function emitCue(
  e: Omit<CueEvent, "seq">,
): void {
  seq += 1;
  const evt: CueEvent = { ...e, seq };
  for (const l of listeners) {
    try {
      l(evt);
    } catch {
      /* 视觉侧异常不得影响发声 */
    }
  }
}

export function subscribeCue(l: Listener): () => void {
  listeners.add(l);
  return () => listeners.delete(l);
}
