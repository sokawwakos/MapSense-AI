import { useEffect, useMemo, useState, type ReactNode } from "react";
import {
  fetchAccessiblePlan,
  fetchTactileValidity,
  tactileSvgUrl,
  tactileStlUrl,
  type TactileValidity,
} from "../lib/api";
import type { AccessibleElement, AccessiblePlan, AccessibleProfile } from "../lib/types";
import { kindCn, shortId } from "../lib/labels";

interface Props {
  mapId: string;
  profile: AccessibleProfile;
  floorId?: string;
  referenceSpaceId?: string | null;
  onSelectSpace?: (spaceId: string | null) => void;
  selectedSpaceId?: string | null;
}

function ptsStr(points: { x: number; y: number }[] | undefined): string {
  return (points ?? []).map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
}

const PROFILE_ORDER: AccessibleProfile[] = [
  "standard",
  "high_contrast",
  "large_print",
  "simplified",
  "tactile",
];

type Ink = "ink" | "light";

/**
 * 非色彩编码（S2-05 视觉专项）：高对比、大字号、触觉三种表达必须在不依赖颜色的
 * 前提下也能分辨空间类别，因此按后端下发的 shape / hatch 字段叠加纹理。
 * 标准图与简化图不做纹理，保留色彩与色块表达。
 */
function spaceTexture(el: AccessibleElement, profile: AccessibleProfile): string | null {
  if (profile === "tactile") {
    const h = el.hatch;
    return h && h !== "none" && h !== "solid" ? `url(#acc_${h}_ink)` : null;
  }
  if (profile !== "high_contrast" && profile !== "large_print") return null;
  const byShape: Record<string, string> = {
    band: "hatch_h",
    block_cross: "cross",
    block_striped: "hatch_v",
    block_open: "dots",
  };
  const p = byShape[el.shape ?? "block"];
  return p ? `url(#acc_${p}_${profile === "high_contrast" ? "light" : "ink"})` : null;
}

/** 注记描边光晕：低视力表达在复杂底图上仍要能读出线稿。 */
function labelHalo(profile: AccessibleProfile): { stroke: string; strokeWidth: number } | null {
  if (profile === "high_contrast") return { stroke: "#000000", strokeWidth: 4 };
  if (profile === "large_print") return { stroke: "#ffffff", strokeWidth: 5 };
  return null;
}

/**
 * 触觉制版预览：直接显示后端 `tactile.svg` 导出成果本身（毫米真实制版尺寸、
 * 图头、触觉图例、盲文凸点都在里面），而不是前端另画一套"看起来像"的效果图。
 * 因此预览所见与下载所得逐字节一致。
 */
function PlatePreview({ plan, floorId }: { plan: AccessiblePlan; floorId?: string }) {
  const spec = plan.tactile;
  const w = spec?.sheet.width_mm ?? 210;
  const h = spec?.sheet.height_mm ?? 297;
  return (
    <div className="acc-plate">
      <div
        className="acc-plate-sheet"
        style={{ aspectRatio: `${w} / ${h}` }}
        role="img"
        aria-label={`触觉制版预览：${w}×${h} mm 幅面，与下载的 SVG 制版文件一致`}
      >
        <img src={tactileSvgUrl(plan.map_id, floorId)} alt="触觉地图制版 SVG 预览" />
      </div>
      <div className="acc-plate-cap">
        制版预览：{w}×{h} mm 幅面，缩放 {spec?.scale_mm_per_unit ?? "—"} mm/单位。
        预览即导出文件本体（同一接口），未额外绘制。
        {spec && !spec.scale_is_real ? " 无比例尺，尺寸为等比示意。" : ""}
      </div>
    </div>
  );
}

/** 形状编码：高对比/大字号/触觉表达不依赖颜色也能区分类别。 */
function ShapeMark({ shape, color, size }: { shape?: string; color: string; size: number }) {
  const h = size;
  switch (shape) {
    case "band":
      return <rect x={-h * 1.4} y={-h * 0.35} width={h * 2.8} height={h * 0.7} fill={color} />;
    case "block_cross":
      return (
        <g stroke={color} strokeWidth={h * 0.28} fill="none">
          <rect x={-h * 0.8} y={-h * 0.8} width={h * 1.6} height={h * 1.6} />
          <line x1={-h * 0.8} y1={-h * 0.8} x2={h * 0.8} y2={h * 0.8} />
          <line x1={h * 0.8} y1={-h * 0.8} x2={-h * 0.8} y2={h * 0.8} />
        </g>
      );
    case "block_striped":
      return (
        <g>
          <rect
            x={-h * 0.8}
            y={-h * 0.8}
            width={h * 1.6}
            height={h * 1.6}
            fill="none"
            stroke={color}
            strokeWidth={h * 0.2}
          />
          <line x1={-h * 0.8} y1={0} x2={h * 0.8} y2={0} stroke={color} strokeWidth={h * 0.16} />
        </g>
      );
    case "block_solid":
      return <rect x={-h * 0.8} y={-h * 0.8} width={h * 1.6} height={h * 1.6} fill={color} />;
    case "block_open":
      return (
        <rect
          x={-h * 0.8}
          y={-h * 0.8}
          width={h * 1.6}
          height={h * 1.6}
          fill="none"
          stroke={color}
          strokeWidth={h * 0.22}
        />
      );
    default:
      return <circle cx={0} cy={0} r={h * 0.85} fill={color} />;
  }
}

function ConnectorMark({ el }: { el: AccessibleElement }) {
  const r = (el.size_ratio ?? 0.02) * 260;
  const cx = el.center?.x ?? 0;
  const cy = el.center?.y ?? 0;
  const dash = el.state === "verified" ? undefined : el.state === "unverified" ? "4,3" : "1.5,3";
  if (el.symbol === "circle_dash") {
    return (
      <circle cx={cx} cy={cy} r={r} fill="none" stroke={el.color} strokeWidth={2} strokeDasharray={dash} />
    );
  }
  const d = `M ${cx} ${cy - r} L ${cx + r} ${cy} L ${cx} ${cy + r} L ${cx - r} ${cy} Z`;
  return (
    <path
      d={d}
      fill={el.symbol === "diamond_solid" ? el.color : "none"}
      stroke={el.color}
      strokeWidth={2.4}
      strokeDasharray={dash}
    />
  );
}
/** 图例符号：与地图上真实画法一致，而不是一个色块。 */
function LegendMark({ symbol, color }: { symbol: string | null; color: string }) {
  const W = 26;
  const H = 14;
  const common = { stroke: color, fill: "none" as const };
  let inner: ReactNode;
  switch (symbol ?? "") {
    case "line_thick":
      inner = <line x1="1" y1={H / 2} x2={W - 1} y2={H / 2} {...common} strokeWidth={3.4} />;
      break;
    case "line_dash":
      inner = (
        <line x1="1" y1={H / 2} x2={W - 1} y2={H / 2} {...common} strokeWidth={2} strokeDasharray="5 3" />
      );
      break;
    case "dot":
      inner = (
        <>
          <line x1="1" y1={H / 2} x2="9" y2={H / 2} {...common} strokeWidth={3} />
          <line x1="17" y1={H / 2} x2={W - 1} y2={H / 2} {...common} strokeWidth={3} />
          <circle cx="13" cy={H / 2} r="3" fill={color} />
        </>
      );
      break;
    case "hatch_h":
    case "hatch_v":
    case "dots":
    case "cross":
    case "shape":
    case "block": {
      const fill =
        symbol === "hatch_h"
          ? "url(#acc_hatch_h_ink)"
          : symbol === "hatch_v"
            ? "url(#acc_hatch_v_ink)"
            : symbol === "dots"
              ? "url(#acc_dots_ink)"
              : symbol === "cross"
                ? "url(#acc_cross_ink)"
                : symbol === "block"
                  ? color
                  : "transparent";
      inner = <rect x="2" y="1.5" width={W - 4} height={H - 3} fill={fill} stroke={color} strokeWidth={1.6} />;
      break;
    }
    case "braille":
      inner = (
        <>
          <circle cx="7" cy="4" r="1.9" fill={color} />
          <circle cx="7" cy="10" r="1.9" fill={color} />
          <circle cx="14" cy="4" r="1.9" fill={color} />
          <circle cx="20" cy="10" r="1.9" fill={color} />
        </>
      );
      break;
    case "window_hatch":
      inner = (
        <>
          <line x1="1" y1={H / 2} x2={W - 1} y2={H / 2} {...common} strokeWidth={1.6} />
          <line x1="1" y1={H / 2 - 3} x2={W - 1} y2={H / 2 - 3} {...common} strokeWidth={1.2} />
          <line x1="1" y1={H / 2 + 3} x2={W - 1} y2={H / 2 + 3} {...common} strokeWidth={1.2} />
        </>
      );
      break;
    case "diamond_solid":
    case "diamond_open":
      inner = (
        <path
          d={`M ${W / 2} 1 L ${W - 3} ${H / 2} L ${W / 2} ${H - 1} L 3 ${H / 2} Z`}
          fill={symbol === "diamond_solid" ? color : "none"}
          stroke={color}
          strokeWidth={1.8}
        />
      );
      break;
    default:
      inner = <rect x="3" y="2.5" width={W - 6} height={H - 5} fill={color} stroke={color} strokeWidth={1.4} />;
  }
  return (
    <svg className="acc-swatch" width={W} height={H} aria-hidden="true">
      {inner}
    </svg>
  );
}

/**
 * F07：触觉 STL 有效性的四态。
 * `null` 同时表示「加载中」和「读取失败」是不合格的——用户看不出区别，
 * 界面就可能在状态未知时给出下载入口。这里把四态显式分开，
 * 只有确认 valid（后端几何校验通过）才允许下载 STL。
 */
type StlValidityState =
  | { phase: "loading" }
  | { phase: "error"; message: string }
  | { phase: "invalid"; data: TactileValidity }
  | { phase: "valid"; data: TactileValidity };

export default function AccessibleMap({
  mapId,
  profile,
  floorId,
  referenceSpaceId,
  onSelectSpace,
  selectedSpaceId,
}: Props) {
  const [plan, setPlan] = useState<AccessiblePlan | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [showText, setShowText] = useState(true);
  const [stlState, setStlState] = useState<StlValidityState>({ phase: "loading" });
  /* 触觉制版预览：按导出 SVG 的 A4 幅面（210×297mm）+ 图头/页脚留白显示实际占位，
     让用户看到「这张图落到纸上是什么样子」，而不是只看一屏矢量线。 */
  const [plateMode, setPlateMode] = useState(false);
  /* 五种表达的要素数量对照：真实来自后端各表达的 AccessiblePlan，用来说明
     差异是要素裁剪与符号体系，不是换配色。null = 加载中。 */
  const [compareProfiles, setCompareProfiles] = useState(false);
  const [profileStats, setProfileStats] = useState<
    | { profile: AccessibleProfile; label: string; counts: Record<string, number> }[]
    | null
  >(null);

  useEffect(() => {
    if (profile !== "tactile") return;
    let alive = true;
    setStlState({ phase: "loading" });
    fetchTactileValidity(mapId, floorId)
      .then((v) => {
        if (!alive) return;
        // 后端 409 闸门仍在：这里只是将结果分态呈现，valid 才开放下载。
        setStlState(v.mesh_valid ? { phase: "valid", data: v } : { phase: "invalid", data: v });
      })
      .catch((e) => {
        if (alive) setStlState({ phase: "error", message: String(e) });
      });
    return () => {
      alive = false;
    };
  }, [mapId, profile, floorId]);

  useEffect(() => {
    let alive = true;
    setError(null);
    fetchAccessiblePlan(mapId, profile, floorId, referenceSpaceId ?? undefined)
      .then((p) => {
        if (alive) setPlan(p);
      })
      .catch((e) => {
        if (alive) setError(String(e));
      });
    return () => {
      alive = false;
    };
  }, [mapId, profile, floorId, referenceSpaceId]);

  /* 五种表达的要素数量对照：只在用户展开对照表时按需拉取，
     全部来自后端真实 AccessiblePlan，不做任何前端估算。 */
  useEffect(() => {
    if (!compareProfiles) {
      setProfileStats([]);
      return;
    }
    let alive = true;
    setProfileStats(null);
    Promise.all(
      PROFILE_ORDER.map((p) => fetchAccessiblePlan(mapId, p, floorId, referenceSpaceId ?? undefined)),
    )
      .then((plans) => {
        if (!alive) return;
        setProfileStats(
          plans.map((pl) => ({ profile: pl.profile, label: pl.label, counts: pl.counts ?? {} })),
        );
      })
      .catch(() => {
        if (alive) setProfileStats([]);
      });
    return () => {
      alive = false;
    };
  }, [compareProfiles, mapId, floorId, referenceSpaceId]);

  const view = useMemo(() => {
    if (!plan) return null;
    const bb = plan.bbox;
    const w = Math.max(bb.x1 - bb.x0, 1);
    const h = Math.max(bb.y1 - bb.y0, 1);
    /* F09：注记以质心居中绘制，长文字会超出视野左/右边界被裁掉，
       因此按注记长度与字号预留边距（大字号模式留更多）。 */
    const fontScale = profile === "large_print" ? 2.2 : 1.0;
    const longest = (plan.elements ?? [])
      .filter((el) => el.type === "label" && el.text)
      .reduce((m, el) => Math.max(m, (el.text ?? "").length), 0);
    const pad = Math.max(Math.max(w, h) * 0.04, longest * fontScale * 3);
    return { x: bb.x0 - pad, y: bb.y0 - pad, w: w + pad * 2, h: h + pad * 2 };
  }, [plan, profile]);

  if (error) {
    return <div className="acc-error err">无障碍表达加载失败：{error}</div>;
  }
  if (!plan || !view) {
    return <div className="acc-canvas">正在生成无障碍表达…</div>;
  }

  const isTactile = plan.profile === "tactile";
  /* 画布底色跟随各表达自己的调色板（后端 PALETTES.bg），
     否则高对比/大字号在深色底上等于没换表达。 */
  const lightBg = plan.profile === "tactile" || plan.profile === "large_print";
  const bg = isTactile
    ? plateMode
      ? "#3a4152"
      : "#f5f5f5"
    : plan.profile === "high_contrast"
      ? "#000000"
      : plan.profile === "large_print"
        ? "#ffffff"
        : "#0b1220";

  return (
    <div className="acc-wrap">
      {/* 纹理定义放在文档级隐藏 SVG 中：地图 SVG 与图例小 SVG 共用同一套 pattern。 */}
      <svg width="0" height="0" className="acc-defs" aria-hidden="true" focusable="false">
        <defs>
          {(["ink", "light"] as Ink[]).map((ink) => {
            const c = ink === "ink" ? "#000" : "#fff";
            return (
              <g key={ink}>
                <pattern id={`acc_hatch_h_${ink}`} width="8" height="8" patternUnits="userSpaceOnUse">
                  <line x1="0" y1="4" x2="8" y2="4" stroke={c} strokeWidth="1.2" />
                </pattern>
                <pattern id={`acc_hatch_v_${ink}`} width="8" height="8" patternUnits="userSpaceOnUse">
                  <line x1="4" y1="0" x2="4" y2="8" stroke={c} strokeWidth="1.2" />
                </pattern>
                <pattern id={`acc_dots_${ink}`} width="10" height="10" patternUnits="userSpaceOnUse">
                  <circle cx="5" cy="5" r="1.6" fill={c} />
                </pattern>
                <pattern id={`acc_cross_${ink}`} width="10" height="10" patternUnits="userSpaceOnUse">
                  <path d="M0 0 L10 10 M10 0 L0 10" stroke={c} strokeWidth="1.1" />
                </pattern>
              </g>
            );
          })}
        </defs>
      </svg>
      <div className={`acc-canvas${lightBg ? " acc-canvas-light" : ""}`} style={{ background: bg }}>
        {isTactile && plateMode ? (
          <PlatePreview plan={plan} floorId={floorId} />
        ) : (
        <svg
          viewBox={`${view.x} ${view.y} ${view.w} ${view.h}`}
          preserveAspectRatio="xMidYMid meet"
          className="acc-svg"
          role="img"
          aria-label={`${plan.label}：${plan.counts.spaces ?? 0} 个空间、${plan.counts.connectors ?? 0} 条连接关系`}
        >
          <defs />

          {plan.elements.map((el) => {
            const key = `${el.type}:${el.id}`;
            if (el.type === "space") {
              const texture = spaceTexture(el, plan.profile);
              const fill = texture ?? el.fill;
              const active = selectedSpaceId === el.id;
              return (
                <polygon
                  key={key}
                  points={ptsStr(el.points)}
                  fill={fill}
                  fillOpacity={lightBg ? 1 : 0.85}
                  stroke={el.stroke}
                  strokeWidth={active ? (el.stroke_width ?? 2) * 2.4 : el.stroke_width}
                  strokeLinejoin="round"
                  className="acc-space"
                  onClick={() => onSelectSpace?.(active ? null : el.id)}
                >
                  <title>
                    {el.name}（{kindCn(el.kind)}）·{" "}
                    {el.verification === "verified" ? "已核验" : "AI 解析，未人工核验"}
                  </title>
                </polygon>
              );
            }
            if (el.type === "wall") {
              // 只描边不填充：区域多边形（分隔区/结构区）填充后会变成整块黑色建筑实体，
              // 把空间与门洞全部盖住（S2-04 审查报告 F05）。触觉图同样以凸线表达墙。
              return (
                <polygon
                  key={key}
                  points={ptsStr(el.points)}
                  fill="none"
                  stroke={el.stroke}
                  strokeWidth={el.stroke_width ?? 3}
                  strokeLinejoin="round"
                />
              );
            }
            if (el.type === "opening") {
              const size = (el.size_ratio ?? 0.02) * 220;
              if (el.symbol === "window_hatch") {
                return (
                  <g key={key}>
                    <polygon points={ptsStr(el.points)} fill="none" stroke={el.color} strokeWidth={2} />
                    <line
                      x1={el.center!.x - size}
                      y1={el.center!.y - size}
                      x2={el.center!.x + size}
                      y2={el.center!.y + size}
                      stroke={el.color}
                      strokeWidth={2}
                    />
                  </g>
                );
              }
              return (
                <g key={key}>
                  <circle cx={el.center!.x} cy={el.center!.y} r={size * 0.6} fill={el.color} />
                  <title>门洞 {el.id}（AI 解析，未核验）</title>
                </g>
              );
            }
            if (el.type === "connector") {
              return (
                <g key={key} className="acc-conn">
                  <ConnectorMark el={el} />
                  <title>
                    {`连接体 ${el.id}：${el.from} ↔ ${el.to} · `}
                    {el.state === "verified"
                      ? "已核验可通行"
                      : el.state === "unverified"
                        ? "图纸候选连通、未经人工核验，不作为通行承诺"
                        : "通行性未知"}
                  </title>
                </g>
              );
            }
            if (el.type === "facility") {
              const size = (el.size_ratio ?? 0.02) * 220;
              return (
                <g key={key} transform={`translate(${el.center!.x} ${el.center!.y})`}>
                  <ShapeMark shape="circle" color={el.color ?? "#ffffff"} size={size} />
                  <title>
                    {el.name}（{kindCn(el.kind)}）
                    {el.accessible === true
                      ? " · 已确认无障碍"
                      : el.accessible === null
                        ? " · 无障碍条件未知"
                        : ""}
                  </title>
                </g>
              );
            }
            return null;
          })}

          {showText &&
            plan.elements
              .filter((el) => el.type === "label")
              .map((el) => {
                const halo = labelHalo(plan.profile);
                return (
                  <g key={`lbl:${el.id}`}>
                    <text
                      x={el.x}
                      y={el.y}
                      fill={el.color}
                      fontSize={el.font_size}
                      fontWeight={el.weight ?? 600}
                      textAnchor="middle"
                      className="acc-label"
                      /* 低视力表达的注记光晕必须与底色一致（高对比=黑底白字用深色描边，
                         大字号=白底黑字用浅色描边），不能沿用标准图的半透明黑描边。 */
                      style={halo ? { stroke: halo.stroke, strokeWidth: halo.strokeWidth } : undefined}
                    >
                      {el.text}
                    </text>
                    {isTactile && el.braille_supported && el.braille && (
                      <text
                        x={el.x}
                        y={(el.y ?? 0) + (el.font_size ?? 12) * 1.6}
                        fill={el.color}
                        fontSize={(el.font_size ?? 12) * 0.9}
                        textAnchor="middle"
                        className="acc-braille"
                      >
                        {el.braille}
                      </text>
                    )}
                  </g>
                );
              })}
        </svg>
        )}

        <div className="acc-legend">
          <div className="acc-legend-title">{plan.label} · 图例</div>
          <div className="acc-legend-body">
            {plan.legend.map((l) => (
              <div key={l.key} className="acc-legend-row">
                <LegendMark symbol={l.symbol} color={l.color ?? (lightBg ? "#000" : "#fff")} />
                <span>{l.text}</span>
              </div>
            ))}
            <label className="acc-legend-row acc-toggle">
              <input type="checkbox" checked={showText} onChange={(e) => setShowText(e.target.checked)} />
              <span>显示注记</span>
            </label>
            {isTactile && (
              <label className="acc-legend-row acc-toggle">
                <input
                  type="checkbox"
                  checked={plateMode}
                  onChange={(e) => setPlateMode(e.target.checked)}
                />
                <span>制版预览（A4 幅面 + 图头图例）</span>
              </label>
            )}
          </div>
        </div>
      </div>

      <div className="acc-side">
        <div className="panel">
          <details className="acc-explain">
            <summary>表达说明</summary>
            <div className="panel-body">
              <ul className="acc-list">
                {plan.notes.map((n) => (
                  <li key={n} className="acc-note">
                    {n}
                  </li>
                ))}
                {plan.dropped.map((d) => (
                  <li key={d} className="acc-drop">
                    {d}
                  </li>
                ))}
              </ul>
            <label className="acc-legend-row acc-toggle">
              <input
                type="checkbox"
                checked={compareProfiles}
                onChange={(e) => setCompareProfiles(e.target.checked)}
              />
              <span>五种表达要素数量对照</span>
            </label>
            {compareProfiles && (
              <table className="acc-compare">
                <caption className="muted">
                  同一楼层、同一套空间数据，各表达实际下发的要素数量（来自后端真实载荷）
                </caption>
                <thead>
                  <tr>
                    <th>表达</th>
                    <th>空间</th>
                    <th>墙体</th>
                    <th>门窗</th>
                    <th>连接</th>
                    <th>设施</th>
                    <th>注记</th>
                  </tr>
                </thead>
                <tbody>
                  {(profileStats ?? []).map((s) => (
                    <tr key={s.profile} className={s.profile === profile ? "active" : undefined}>
                      <th scope="row">{s.label}</th>
                      <td>{s.counts.spaces ?? 0}</td>
                      <td>{s.counts.walls ?? 0}</td>
                      <td>{s.counts.openings ?? 0}</td>
                      <td>{s.counts.connectors ?? 0}</td>
                      <td>{s.counts.facilities ?? 0}</td>
                      <td>{s.counts.labels ?? 0}</td>
                    </tr>
                  ))}
                  {profileStats === null && (
                    <tr>
                      <td colSpan={7} className="muted">
                        正在读取五种表达的真实载荷…
                      </td>
                    </tr>
                  )}
                  {profileStats !== null && profileStats.length === 0 && (
                    <tr>
                      <td colSpan={7} className="muted">
                        对照数据读取失败
                      </td>
                    </tr>
                  )}
                </tbody>
              </table>
            )}
            </div>
          </details>
        </div>

        {plan.tactile && (
          <div className="panel">
            <h3>触觉制版规格</h3>
            <div className="panel-body muted">
              <div>
                幅面 {plan.tactile.sheet.width_mm}×{plan.tactile.sheet.height_mm} mm，页边距{" "}
                {plan.tactile.sheet.margin_mm} mm
              </div>
              <div>
                缩放 {plan.tactile.scale_mm_per_unit} mm/单位 ·{" "}
                {plan.tactile.scale_is_real ? "可按真实米制换算" : "等比示意，非真实米制"}
              </div>
              <div>凸线分级 {Object.values(plan.tactile.line_weights_mm).join(" / ")} mm</div>
              <div className="acc-warn">{plan.tactile.scale_note}</div>
              <div className="acc-actions">
                <a className="btn" href={tactileSvgUrl(mapId, floorId)} download>
                  下载触觉 SVG
                </a>
                {/* F07：只有确认 valid 才给出 STL 下载入口；
                    loading / error / invalid 三态一律禁用并说明原因，SVG 始终可用。 */}
                {stlState.phase === "valid" ? (
                  <a className="btn" href={tactileStlUrl(mapId, floorId)} download>
                    下载触觉 STL
                  </a>
                ) : (
                  <button
                    className="btn"
                    type="button"
                    disabled
                    aria-disabled="true"
                    aria-describedby="stl-validity-status"
                  >
                    {stlState.phase === "loading"
                      ? "下载触觉 STL（正在校验几何有效性…）"
                      : stlState.phase === "invalid"
                        ? "下载触觉 STL（几何校验未通过，已阻止）"
                        : "下载触觉 STL（有效性未知，已阻止）"}
                  </button>
                )}
              </div>
              {/* F07：四态可见反馈，读屏可播报；未取得有效结果前不暗示可打印。 */}
              <div
                id="stl-validity-status"
                className={
                  stlState.phase === "valid"
                    ? "acc-ok"
                    : stlState.phase === "loading"
                      ? "acc-warn"
                      : "acc-error err"
                }
                role="status"
                aria-live="polite"
                data-stl-phase={stlState.phase}
              >
                {stlState.phase === "loading" && "正在校验模型，STL 暂不可下载。可先下载 SVG。"}
                {stlState.phase === "error" && (
                  <>
                    模型校验失败，STL 暂不可下载。请下载 SVG 或重试。
                    <details className="src-more">
                      <summary>技术详情</summary>
                      <div className="mono small">{stlState.message}</div>
                    </details>
                  </>
                )}
                {stlState.phase === "invalid" && (
                  <>
                    模型校验未通过，STL 暂不可下载。请下载 SVG 制版文件。
                    <details className="src-more">
                      <summary>几何详情</summary>
                      <div className="small">
                        <div>阻止原因：{stlState.data.validity_blockers.join("；")}</div>
                        <div className="mono">
                          面片 {stlState.data.triangle_count} / 顶点 {stlState.data.vertex_count}，
                          开边 {stlState.data.open_edges ?? "未知"}，连通分量{" "}
                          {stlState.data.connected_components ?? "未知"}，封闭性{" "}
                          {stlState.data.watertight}，可打印性 {stlState.data.printable}
                        </div>
                      </div>
                    </details>
                  </>
                )}
                {stlState.phase === "valid" && (
                  <>
                    模型校验通过，可下载 STL；实际打印与触读尚未验证。
                    <details className="src-more">
                      <summary>几何详情</summary>
                      <div className="mono small">
                        {stlState.data.triangle_count} 面片 / {stlState.data.vertex_count} 顶点，
                        开边 {stlState.data.open_edges ?? "未知"}，连通分量{" "}
                        {stlState.data.connected_components ?? "未知"}，封闭性{" "}
                        {stlState.data.watertight}；自交与切片器验证未实现，可打印性{" "}
                        {stlState.data.printable}
                      </div>
                    </details>
                  </>
                )}
              </div>
              {plan.tactile.braille_unsupported_labels.length > 0 && (
                <div className="acc-warn">
                  以下名称无法用国际盲文转写，已保留文字且不虚构点位：
                  {plan.tactile.braille_unsupported_labels.join("、")}
                </div>
              )}
            </div>
          </div>
        )}

        <div className="panel">
          <h3>结构化非视觉描述</h3>
          <div className="panel-body acc-nv">
            {plan.nonvisual.map((n) => (
              <div
                key={n.space_id}
                className={`acc-nv-item${selectedSpaceId === n.space_id ? " active" : ""}`}
                onClick={() => onSelectSpace?.(selectedSpaceId === n.space_id ? null : n.space_id)}
              >
                <div className="acc-nv-head">
                  {n.name}
                  <small>
                    {kindCn(n.kind)} · {n.statement}
                  </small>
                </div>
                <div className="acc-nv-body">
                  {n.compass_from_reference
                    ? `位于参考空间「${n.reference_space_name ?? n.reference_space_id}」的${
                        n.direction_reference === "true_north"
                          ? `${n.compass_from_reference}方向`
                          : n.compass_from_reference
                      }；`
                    : ""}
                  {n.area_m2 != null ? `面积约 ${n.area_m2} m²；` : "真实面积未知；"}
                  {n.isolated
                    ? "未登记连接，现场通行情况未知"
                    : n.connections
                        .map(
                          (c) =>
                            `经${kindCn(c.kind)}连接${
                              c.other_space_name ?? `未知空间 ${shortId(c.other_space_id)}`
                            }（${c.statement}）`,
                        )
                        .join("；")}
                  {n.facilities.length > 0
                    ? `；设施：${n.facilities.map((f) => f.name || kindCn(f.kind)).join("、")}`
                    : ""}
                </div>
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
