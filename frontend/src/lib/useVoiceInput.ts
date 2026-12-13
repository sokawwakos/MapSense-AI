/**
 * S2-09 P1：真实语音输入（浏览器 Web Speech API）。
 *
 * 红线：
 * - 只使用浏览器原生 SpeechRecognition，不伪造识别结果；
 * - 能力不可用时如实返回 supported=false，由界面降级为文本输入；
 * - 识别文本必须回到输入框由用户确认后才提交，不静默发送；
 * - 语音输入与语音播报（speechSynthesis）是两套能力，互不替代。
 */

import { useCallback, useEffect, useRef, useState } from "react";

type AnyWindow = Window & {
  SpeechRecognition?: new () => any;
  webkitSpeechRecognition?: new () => any;
};

export interface VoiceInputState {
  /** 当前浏览器是否提供语音识别能力。 */
  supported: boolean;
  listening: boolean;
  /** 引擎返回的原始/中间识别文本（未提交）。 */
  transcript: string;
  /** 错误与降级提示（中文，面向用户）。 */
  error: string | null;
  start: () => void;
  stop: () => void;
  cancel: () => void;
  clear: () => void;
}

export function speechRecognitionSupported(): boolean {
  if (typeof window === "undefined") return false;
  const w = window as AnyWindow;
  return Boolean(w.SpeechRecognition ?? w.webkitSpeechRecognition);
}

export function useVoiceInput(onText: (text: string) => void): VoiceInputState {
  const supported = speechRecognitionSupported();
  const [listening, setListening] = useState(false);
  const [transcript, setTranscript] = useState("");
  const [error, setError] = useState<string | null>(null);
  const recRef = useRef<any>(null);
  const textRef = useRef("");
  const onTextRef = useRef(onText);
  onTextRef.current = onText;

  const stop = useCallback(() => {
    const rec = recRef.current;
    if (rec) {
      try {
        rec.stop();
      } catch {
        /* 引擎已停止 */
      }
    }
    setListening(false);
  }, []);

  const cancel = useCallback(() => {
    const rec = recRef.current;
    if (rec) {
      try {
        rec.abort();
      } catch {
        /* 引擎已停止 */
      }
    }
    textRef.current = "";
    setTranscript("");
    setListening(false);
  }, []);

  const start = useCallback(() => {
    if (!supported) {
      setError("当前浏览器不支持语音识别，请使用文本输入。");
      return;
    }
    if (recRef.current) return;
    const w = window as AnyWindow;
    const Ctor = w.SpeechRecognition ?? w.webkitSpeechRecognition;
    if (!Ctor) {
      setError("当前浏览器不支持语音识别，请使用文本输入。");
      return;
    }
    let rec: any;
    try {
      rec = new Ctor();
    } catch {
      setError("语音识别引擎启动失败，请使用文本输入。");
      return;
    }
    rec.lang = "zh-CN";
    rec.continuous = true;
    rec.interimResults = true;
    rec.onstart = () => {
      setError(null);
      setListening(true);
    };
    rec.onresult = (ev: any) => {
      let finalText = textRef.current;
      let interim = "";
      for (let i = ev.resultIndex; i < ev.results.length; i += 1) {
        const r = ev.results[i];
        const t = r[0]?.transcript ?? "";
        if (r.isFinal) finalText = (finalText + t).trim();
        else interim += t;
      }
      textRef.current = finalText;
      const shown = (finalText + (interim ? ` ${interim}` : "")).trim();
      setTranscript(shown);
      // 识别结果同步写入输入框，由用户确认后再提交
      if (shown) onTextRef.current(shown);
    };
    rec.onerror = (ev: any) => {
      const code = String(ev?.error ?? "");
      const map: Record<string, string> = {
        "not-allowed": "麦克风权限被拒绝，请允许麦克风权限或改用文本输入。",
        "service-not-allowed": "浏览器未允许使用语音服务，请改用文本输入。",
        "no-speech": "没有听到语音，请重试或改用文本输入。",
        "audio-capture": "未检测到麦克风，请改用文本输入。",
        network: "语音识别服务不可用，请改用文本输入。",
        aborted: "",
      };
      setError(map[code] ?? `语音识别失败（${code || "unknown"}），请改用文本输入。`);
      setListening(false);
    };
    rec.onend = () => {
      recRef.current = null;
      setListening(false);
    };
    recRef.current = rec;
    try {
      rec.start();
    } catch {
      recRef.current = null;
      setError("语音识别启动被拒绝，请重试或改用文本输入。");
    }
  }, [supported]);

  const clear = useCallback(() => {
    textRef.current = "";
    setTranscript("");
    setError(null);
  }, []);

  useEffect(
    () => () => {
      const rec = recRef.current;
      if (rec) {
        try {
          rec.abort();
        } catch {
          /* 已停止 */
        }
      }
      recRef.current = null;
    },
    [],
  );

  return { supported, listening, transcript, error, start, stop, cancel, clear };
}
