import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { MapDocument, SensoryAnswer, SensoryPerception } from "../lib/types";
import { sensoryAsk, sensoryPerceive } from "../lib/api";
import type { SensoryStatePayload } from "../lib/api";
import { buildSpaceLabels, labelOf } from "../lib/labels";
import { speak, speechSupported, stopSpeech } from "../lib/speech";
import { useVoiceInput } from "../lib/useVoiceInput";

/**
 * AI 空间助手（S2-09 §5，普通用户端第四个任务）。
 *
 * 关键约束（沿用 S2-04 F01 的结论）：
 * - 必须区分「我在这里」与「我要去的目标」，所以先确定观察者位置再提问；
 * - 目标不明确时后端返回澄清语，界面原样播报，不替用户猜；
 * - AI 不可用时如实说明，不编造回答；
 * - 回答必须能朗读，并且能随时停止。
 */

interface Props {
  mapId: string;
  doc: MapDocument;
  onStatus?: (msg: string) => void;
  /** 用户端「沉浸式探索」入口，用于把预演意图交给 P05。 */
  onHandoff?: (goalId: string) => void;
}

const QUICK: { label: string; q: string }[] = [
  { label: "我现在在哪里？", q: "我现在在哪里？" },
  { label: "这层有哪些设施？", q: "这一层有哪些设施？" },
  { label: "最近的无障碍卫生间", q: "最近的无障碍卫生间在哪里？" },
  { label: "怎么从这里到出口", q: "怎么从这里走到出口？" },
];

export default function SpaceAssistant({ mapId, doc, onStatus, onHandoff }: Props) {
  const [perception, setPerception] = useState<SensoryPerception | null>(null);
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<SensoryAnswer | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [voiceOn, setVoiceOn] = useState(true);
  const [handoffGoal, setHandoffGoal] = useState<string | null>(null);
  const genRef = useRef(0);
  const inputRef = useRef<HTMLInputElement>(null);

  const labels = useMemo(() => buildSpaceLabels(doc.spaces), [doc.spaces]);

  const isStale = useCallback((gen: number) => gen !== genRef.current, []);

  useEffect(() => {
    const gen = (genRef.current += 1);
    setPerception(null);
    setAnswer(null);
    setError(null);
    setHandoffGoal(null);
    void (async () => {
      try {
        const p = await sensoryPerceive(mapId, {});
        if (isStale(gen)) return;
        setPerception(p);
      } catch (e) {
        if (!isStale(gen)) setError(String(e));
      }
    })();
    return () => {
      genRef.current += 1;
      stopSpeech();
    };
  }, [mapId, isStale]);

  const ask = useCallback(
    async (text: string) => {
      const q = text.trim();
      if (!q || busy) return;
      setBusy(true);
      setError(null);
      const gen = genRef.current;
      try {
        const base = perception ?? (await sensoryPerceive(mapId, {}));
        if (isStale(gen)) return;
        if (!perception) setPerception(base);
        const st: SensoryStatePayload = {
          space_id: base.observer.space_id,
          heading_deg: base.observer.heading_deg,
        };
        const res = await sensoryAsk(mapId, st, q);
        if (isStale(gen)) return;
        setAnswer(res);
        if (res.perception) setPerception(res.perception);
        const goal = res.focus_space_id;
        setHandoffGoal(goal && goal !== base.observer.space_id ? goal : null);
        speak(res.speech, voiceOn);
        onStatus?.(res.grounded ? `助手：${res.intent}` : `助手未能落地：${res.reason ?? "未知原因"}`);
      } catch (e) {
        if (!isStale(gen)) setError(String(e));
      } finally {
        if (!isStale(gen)) setBusy(false);
      }
    },
    [busy, isStale, mapId, onStatus, perception, voiceOn],
  );

  const voice = useVoiceInput((t) => {
    setQuestion(t);
    void ask(t);
  });

  const stopAll = useCallback(() => {
    genRef.current += 1;
    stopSpeech();
    voice.cancel();
    setBusy(false);
  }, [voice]);

  const focusName = answer?.focus_space_id
    ? labelOf(labels, answer.focus_space_id, doc.spaces.find((s) => s.id === answer.focus_space_id)?.name)
    : null;
  const rehearsal = answer?.rehearsal;
  const rehearsalSteps = rehearsal?.script ?? [];

  return (
    <div className="assistant">
      <div className="assistant-where" role="status">
        {perception ? (
          <>
            <span className="assistant-where-k">你的位置</span>
            <span className="assistant-where-v">
              {perception.observer.space_name}（{perception.observer.space_kind_label}）
            </span>
            <button
              className="small"
              onClick={() => speak(perception.observer.statement, true)}
              disabled={!speechSupported()}
            >
              播报位置
            </button>
          </>
        ) : (
          <span>正在确定你的位置…</span>
        )}
      </div>

      <form
        className="assistant-ask"
        onSubmit={(e) => {
          e.preventDefault();
          void ask(question);
        }}
      >
        <input
          ref={inputRef}
          aria-label="向空间助手提问"
          placeholder="例如：从入口到服务台怎么走？"
          value={question}
          onChange={(e) => setQuestion(e.target.value)}
        />
        <button type="submit" className="primary" disabled={busy || !question.trim()}>
          提问
        </button>
        <button
          type="button"
          aria-pressed={voice.listening}
          title={voice.supported ? "语音提问" : "当前浏览器不支持语音识别"}
          onClick={() => (voice.listening ? voice.stop() : voice.start())}
        >
          {voice.listening ? "正在聆听…" : "语音提问"}
        </button>
        <button
          type="button"
          aria-pressed={voiceOn}
          onClick={() => {
            if (voiceOn) {
              setVoiceOn(false);
              stopSpeech();
            } else {
              setVoiceOn(true);
            }
          }}
        >
          朗读回答
        </button>
        <button type="button" onClick={stopAll}>
          停止
        </button>
      </form>
      {voice.error && (
        <p className="err" role="alert">
          语音输入不可用：{voice.error}
        </p>
      )}

      <div className="assistant-quick" role="group" aria-label="常用问题">
        {QUICK.map((q) => (
          <button key={q.q} className="chip" disabled={busy} onClick={() => void ask(q.q)}>
            {q.label}
          </button>
        ))}
      </div>

      {error && (
        <p className="err" role="alert">
          助手暂时不可用：{error}
        </p>
      )}
      {busy && (
        <p className="assistant-thinking">
          <span className="spin" /> 正在结合地图数据思考…
        </p>
      )}

      {answer && (
        <div className="assistant-answer" aria-live="polite">
          <p className="assistant-speech">{answer.speech}</p>
          <div className="assistant-meta">
            <span className={`badge ${answer.grounded ? "ok" : "err"}`}>
              {answer.grounded ? "依据地图数据" : "未能确认"}
            </span>
            {answer.perspective === "self" ? <span className="badge">描述你所在位置</span> : null}
            {answer.perspective === "target" && focusName ? (
              <span className="badge">目标：{focusName}</span>
            ) : null}
            {answer.ai_available === false ? (
              <span className="badge err">AI 服务不可用（{answer.ai_status ?? "未知原因"}）</span>
            ) : null}
            {perception && !perception.has_scale ? (
              <span className="badge">无比例尺，不提供真实距离</span>
            ) : null}
          </div>
          {answer.reason && <p className="home-hint">原因：{answer.reason}</p>}
          {rehearsal && (
            <div className="assistant-rehearsal">
              <p className="badge">
                {rehearsal.possible
                  ? `可行前方案 · ${rehearsal.hops} 步（已核实 ${rehearsal.verified_hops ?? 0} 段）`
                  : `暂不可行：${rehearsal.unreachable_label ?? rehearsal.reason ?? "未找到连通路线"}`}
              </p>
              <p className="home-hint">{rehearsal.disclaimer}</p>
              {rehearsalSteps.length > 0 && (
                <ol className="assistant-steps">
                  {rehearsalSteps.map((s) => (
                    <li key={s.step}>{s.text}</li>
                  ))}
                </ol>
              )}
            </div>
          )}
          {handoffGoal && (
            <div className="assistant-handoff">
              <button className="primary" onClick={() => onHandoff?.(handoffGoal)}>
                去沉浸式探索走一遍
              </button>
              <span className="home-hint">目标：{focusName}</span>
            </div>
          )}
          {answer.path_space_ids?.length > 0 && (
            <p className="home-hint">
              路线经过：{answer.path_space_ids.map((id) => labelOf(labels, id)).join(" → ")}
            </p>
          )}
        </div>
      )}
    </div>
  );
}
