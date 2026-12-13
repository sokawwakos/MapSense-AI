/**
 * 共享语音播报（S2-09）。
 *
 * 平台里有两个使用方：P05 沉浸式探索（自带一整套播报/停止逻辑）与新的
 * 「AI 空间助手」。助手必须能真正朗读回答，也必须能立即停止，
 * 所以把最小能力抽出来共用，避免两处各写一套、停止行为不一致。
 */

let current: SpeechSynthesisUtterance | null = null;

export function speechSupported(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window;
}

/** 立即停止所有朗读（与 P05「立即停止」同一口径）。 */
export function stopSpeech(): void {
  if (!speechSupported()) return;
  try {
    window.speechSynthesis.cancel();
  } catch {
    /* 忽略 */
  }
  current = null;
}

/** 朗读一段文本；先取消上一段，保证「问一句听一句」不会叠音。 */
export function speak(text: string, enabled = true, rate = 1): void {
  if (!enabled || !speechSupported() || !text.trim()) return;
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = "zh-CN";
    u.rate = rate;
    u.onend = () => {
      if (current === u) current = null;
    };
    u.onerror = () => {
      if (current === u) current = null;
    };
    current = u;
    window.speechSynthesis.speak(u);
  } catch {
    /* 忽略 */
  }
}

export function isSpeaking(): boolean {
  if (!speechSupported()) return false;
  try {
    return window.speechSynthesis.speaking || current !== null;
  } catch {
    return false;
  }
}
