import { useCallback, useEffect, useRef, useState } from "react";
import ParseCompare from "./ParseCompare";
import {
  buildParseDocument,
  cancelParse,
  fetchParseJobs,
  fetchParseResult,
  fetchParseStatus,
  importParsedMap,
  parseOriginalUrl,
  parsePreviewUrl,
  uploadAndParse,
} from "../lib/api";
import type {
  ParseDocumentResult,
  ParseJob,
  ParseJobSummary,
  ParseResultPayload,
  SourceKind,
} from "../lib/types";

interface Props {
  /** 导入成功后回调：父级刷新地图列表并切到二维视图。 */
  onImported: (mapId: string) => void;
  onStatus: (msg: string) => void;
  /** 进入工作台时优先选中的解析任务（如互联网检索导入的候选图）。 */
  initialJobId?: string | null;
}

const STATUS_LABEL: Record<string, string> = {
  cancelled: "已取消",
  building: "生成草案中",
  uploaded: "已上传",
  parsing: "解析中",
  parsed: "几何解析完成",
  imported: "已导入",
  failed: "解析失败",
};

const STAGE_LABEL: Record<string, string> = {
  cancelled: "用户取消",
  uploaded: "上传落盘",
  parsing: "几何解析",
  parsed: "解析完成",
  document_built: "生成地图草案",
  imported: "导入工作台",
  failed: "解析失败",
};

/** 与后端 settings.max_parse_pixels 一致的提示值（后端为权威，实际降采样以 job.input 为准）。 */
const MAX_PARSE_PIXELS_M = 4;

const SOURCE_KINDS: [SourceKind, string][] = [
  ["official_document", "官方文件（必须填写来源 URL）"],
  ["third_party", "第三方资料"],
  ["field_survey", "实地采集"],
  ["synthetic", "合成/演示数据（非真实场所）"],
  ["ai_inference", "AI 推断"],
];

const PREVIEW_TABS: [string, string][] = [
  ["original", "原图"],
  ["regions", "色块 / 墙体 / 开口叠加"],
  ["separators", "分隔带（墙体候选）"],
  ["page", "图幅范围"],
];

const STAT_ROWS: [string, string][] = [
  ["palette_colors", "主色数量"],
  ["page_px", "图幅像素"],
  ["region_count", "识别色块（空间候选）"],
  ["region_area_px", "色块面积（px）"],
  ["wall_count", "墙体数"],
  ["wall_area_px", "墙体面积（px）"],
  ["opening_count", "门洞数"],
  ["hatch_candidate_count", "填充纹理候选"],
  ["unclassified_ratio", "未归类像素占比"],
  ["max_approx_deviation_px", "多边形最大拟合偏差（px）"],
  ["rejected_geometry", "被拒绝的几何"],
  ["rejected_openings", "被拒绝的开口"],
];

export default function ParseWorkbench({ onImported, onStatus, initialJobId }: Props) {
  const [jobs, setJobs] = useState<ParseJobSummary[]>([]);
  const [jobId, setJobId] = useState("");
  const [job, setJob] = useState<ParseJob | null>(null);
  const [result, setResult] = useState<ParseResultPayload | null>(null);
  const [preview, setPreview] = useState("original");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [docResult, setDocResult] = useState<ParseDocumentResult | null>(null);
  const [importBlocked, setImportBlocked] = useState<string | null>(null);
  const pollRef = useRef<number | null>(null);

  const [form, setForm] = useState({
    title: "",
    map_id: "",
    is_real_place: true,
    source_kind: "official_document" as SourceKind,
    source_url: "",
    license_name: "",
    retrieved_at: "",
    note: "通过 P01 工作台上传，来源与许可由上传者声明",
    level: "",
    floor_name: "",
    building: "",
  });
  const [file, setFile] = useState<File | null>(null);

  const refreshJobs = useCallback(async () => {
    try {
      setJobs(await fetchParseJobs());
    } catch (e) {
      setError(String(e));
    }
  }, []);

  useEffect(() => {
    void refreshJobs();
  }, [refreshJobs]);

  const loadJob = useCallback(async (id: string) => {
    if (!id) return;
    setError(null);
    try {
      const j = await fetchParseStatus(id);
      setJob(j);
      setDocResult(null);
      setResult(j.status === "parsed" || j.status === "imported" ? await fetchParseResult(id) : null);
    } catch (e) {
      setError(String(e));
      setJob(null);
      setResult(null);
    }
  }, []);

  /** 进入工作台自动选中任务：优先 initialJobId，其次第一个任务。 */
  useEffect(() => {
    if (jobId || jobs.length === 0) return;
    const target = jobs.find((j) => j.map_id === initialJobId) ?? jobs[0];
    setJobId(target.map_id);
    void loadJob(target.map_id);
  }, [jobs, jobId, loadJob, initialJobId]);

  /** 解析中每 800ms 轮询一次状态，完成后自动拉取结果。 */
  useEffect(() => {
    if (pollRef.current) {
      window.clearTimeout(pollRef.current);
      pollRef.current = null;
    }
    if (!job || (job.status !== "parsing" && job.status !== "building" && job.status !== "uploaded")) return;
    pollRef.current = window.setTimeout(async () => {
      await loadJob(job.map_id);
      await refreshJobs();
    }, 800);
    return () => {
      if (pollRef.current) window.clearTimeout(pollRef.current);
    };
  }, [job, loadJob, refreshJobs]);

  const submit = async () => {
    if (!file) {
      setError("请先选择平面图图片（png/jpg/jpeg/bmp/webp）");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const j = await uploadAndParse({
        file,
        title: form.title.trim(),
        map_id: form.map_id.trim(),
        is_real_place: form.is_real_place,
        source_kind: form.source_kind,
        source_url: form.source_url.trim() || undefined,
        license_name: form.license_name.trim() || undefined,
        retrieved_at: form.retrieved_at.trim() || undefined,
        note: form.note.trim() || undefined,
        level: form.level.trim(),
        floor_name: form.floor_name.trim(),
        building: form.building.trim(),
      });
      setJobId(j.map_id);
      setJob(j);
      setResult(null);
      setDocResult(null);
      setPreview("original");
      onStatus(`已上传 ${j.map_id}，正在后台几何解析…`);
      await refreshJobs();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const buildDoc = async () => {
    if (!job) return;
    setBusy(true);
    setError(null);
    try {
      const r = await buildParseDocument(job.map_id);
      setDocResult(r);
      setResult(await fetchParseResult(job.map_id));
      setJob(await fetchParseStatus(job.map_id));
      onStatus(
        `已生成地图草案：${r.counts.spaces} 空间 / ${r.counts.walls} 墙 / ${r.counts.openings} 开口`,
      );
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const doImport = async (allowEmpty = false) => {
    if (!job) return;
    setBusy(true);
    setError(null);
    try {
      const r = await importParsedMap(job.map_id, allowEmpty);
      setDocResult(r);
      setJob(await fetchParseStatus(job.map_id));
      await refreshJobs();
      if (r.diagnostic_only) {
        setError(
          `已按「诊断用途」登记：${job.title} 解析得到 0 个有效空间，` +
            "该地图不能用于 P02—P05 的空间分析，仅用于查看失败原因。",
        );
        onStatus(`诊断用途登记 ${job.map_id}（0 个有效空间，未视为导入成功）`);
      } else {
        onStatus(`已导入：${job.title}`);
        onImported(job.map_id);
      }
    } catch (e) {
      const msg = String(e);
      if (msg.includes("IMPORT_BLOCKED_NO_SPACES")) {
        setImportBlocked(
          "解析未得到任何有效空间单元，已阻止导入（不报告成功）。" +
            "草案与问题清单已保留，可作为失败诊断任务查看。",
        );
        onStatus("导入被阻止：解析结果为 0 个有效空间");
      } else {
        setError(msg);
      }
    } finally {
      setBusy(false);
    }
  };

  const stats = result?.stats ?? job?.stats ?? null;
  const problems = result?.problems ?? job?.problems ?? [];
  const previews = job?.previews ?? {};
  const previewUrl =
    preview === "original"
      ? job
        ? parseOriginalUrl(job.map_id)
        : null
      : job && previews[preview]
        ? parsePreviewUrl(job.map_id, preview)
        : null;

  return (
    <div className="p01">
      {job && (
        <div className="p01-compare">
          <ParseCompare job={job} />
        </div>
      )}
      <div className="p01-col">
        <div className="panel">
          <h3>上传平面图</h3>
          <div className="panel-body">
            <label className="kv">
              图片文件
              <input
                type="file"
                accept=".png,.jpg,.jpeg,.bmp,.webp"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
              />
            </label>
            <p className="note" role="note">
              当前解析引擎按<strong>色块连通域</strong>识别空间：需要不同房间用不同颜色填充的
              彩色平面图（如官方彩色楼层图）。<strong>黑白线稿、单色 CAD 出图、照片与实景截图
              不在支持范围内</strong>，解析会得到 0 个空间并如实报失败，系统不会用推测结果填充。
              超过 {MAX_PARSE_PIXELS_M} 像素的图纸会等比例降采样后再解析，原图完整保留，
              坐标换算口径在解析对照中标注。
            </p>
            <label className="kv">
              地图标题
              <input
                value={form.title}
                placeholder="如：武汉大学图书馆 A1 层"
                onChange={(e) => setForm({ ...form, title: e.target.value })}
              />
            </label>
            <label className="kv">
              地图编号（自动生成，可修改）
              <input
                value={form.map_id}
                placeholder="3~32 位字母数字 / - / _"
                onChange={(e) => setForm({ ...form, map_id: e.target.value })}
              />
            </label>
            <label className="kv">
              来源类型
              <select
                value={form.source_kind}
                onChange={(e) => setForm({ ...form, source_kind: e.target.value as SourceKind })}
              >
                {SOURCE_KINDS.map(([k, l]) => (
                  <option key={k} value={k}>
                    {l}
                  </option>
                ))}
              </select>
            </label>
            <label className="kv">
              来源 URL
              {form.source_kind === "official_document" && !form.source_url.trim() ? (
                <span className="err">官方文件必须填写来源 URL</span>
              ) : null}
              <input
                value={form.source_url}
                placeholder="https://…"
                onChange={(e) => setForm({ ...form, source_url: e.target.value })}
              />
            </label>
            <div className="row">
              <label className="kv" style={{ flex: 1 }}>
                许可证
                <input
                  value={form.license_name}
                  placeholder="如：版权所有，仅竞赛内部使用"
                  onChange={(e) => setForm({ ...form, license_name: e.target.value })}
                />
              </label>
              <label className="kv" style={{ flex: 1 }}>
                获取日期
                <input
                  value={form.retrieved_at}
                  placeholder="2026-11-27"
                  onChange={(e) => setForm({ ...form, retrieved_at: e.target.value })}
                />
              </label>
            </div>
            <label className="kv">
              来源与使用备注
              <textarea rows={3} value={form.note} onChange={(e) => setForm({ ...form, note: e.target.value })} />
            </label>
            <div className="row">
              <label className="kv" style={{ flex: 1 }}>
                楼层序号
                <input
                  value={form.level}
                  inputMode="numeric"
                  placeholder="如 3（留空=未知）"
                  onChange={(e) => setForm({ ...form, level: e.target.value })}
                />
              </label>
              <label className="kv" style={{ flex: 1 }}>
                楼层名称
                <input
                  value={form.floor_name}
                  placeholder="如 三层"
                  onChange={(e) => setForm({ ...form, floor_name: e.target.value })}
                />
              </label>
            </div>
            <label className="kv">
              建筑归属
              <input
                value={form.building}
                placeholder="如 武汉大学图书馆总馆"
                onChange={(e) => setForm({ ...form, building: e.target.value })}
              />
            </label>
            <label className="layer-row">
              <input
                type="checkbox"
                checked={form.is_real_place}
                onChange={(e) => setForm({ ...form, is_real_place: e.target.checked })}
              />
              <span>真实场所（合成演示数据请取消勾选）</span>
            </label>
            <div className="row" style={{ marginTop: 8 }}>
              <button className="primary" disabled={busy || !file} onClick={() => void submit()}>
                上传并解析
              </button>
              {busy && <span className="spin" />}
            </div>
            <div className="note">提取空间、墙体和开口候选；名称与用途需人工确认。</div>
          </div>
        </div>

        <div className="panel">
          <h3>解析任务</h3>
          <div className="el-list">
            {jobs.length === 0 && <div className="panel-body muted">暂无任务</div>}
            {jobs.map((j) => (
              <div
                key={j.map_id}
                className={`el-item${jobId === j.map_id ? " sel" : ""}`}
                onClick={() => {
                  setJobId(j.map_id);
                  void loadJob(j.map_id);
                }}
              >
                <span
                  className="swatch"
                  style={{
                    background:
                      j.status === "failed"
                        ? "#ef4444"
                        : j.status === "imported"
                          ? "#22c55e"
                          : j.status === "parsed"
                            ? "#3b82f6"
                            : "#fbbf24",
                  }}
                />
                <span className="nm">
                  {j.title} · {STATUS_LABEL[j.status] ?? j.status}
                </span>
                <span className="id">{j.map_id}</span>
              </div>
            ))}
          </div>
        </div>
      </div>

      <div className="p01-col">
        <div className="panel">
          <h3>预览</h3>
          <div className="panel-body">
            {!job ? (
              <div className="muted">上传或选择一个解析任务</div>
            ) : (
              <>
                <div className="p01-tabs">
                  {PREVIEW_TABS.map(([k, label]) => (
                    <button
                      key={k}
                      className={preview === k ? "primary" : ""}
                      disabled={k !== "original" && !previews[k]}
                      onClick={() => setPreview(k)}
                    >
                      {label}
                    </button>
                  ))}
                </div>
                {previewUrl ? (
                  <img className="p01-img" src={previewUrl} alt={`${job.map_id} ${preview}`} />
                ) : (
                  <div className="muted">该任务没有此预览图</div>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      <div className="p01-col">
        {error && (
          <div className="panel">
            <h3>错误</h3>
            <div className="panel-body err">{error}</div>
          </div>
        )}

        <div className="panel">
          <h3>解析状态</h3>
          <div className="panel-body">
            {!job ? (
              <div className="muted">未选择任务</div>
            ) : (
              <>
                <div className="row">
                  <span className={`badge ${job.status === "failed" ? "unknown" : "verified"}`}>
                    {STATUS_LABEL[job.status] ?? job.status}
                  </span>
                  <span className="muted mono">{job.map_id}</span>
                </div>
                {(job.status === "parsing" || job.status === "building" || busy && job.status === "parsed") && (
                  <button onClick={async () => {
                    try { setJob(await cancelParse(job.map_id)); await refreshJobs(); }
                    catch (e) { setError(String(e)); }
                  }}>取消当前解析</button>
                )}
                {job.error && <div className="err mt6">{job.error}</div>}
                {job.error?.includes("TOO_FEW_REGIONS") && (
                  <p className="note mt6">
                    该失败通常因为图纸没有可区分的颜色分区（黑白线稿、单色 CAD 出图、
                    实景照片等）。当前解析引擎不支持这类输入，也不会用推测补齐空间；
                    请改用不同房间以不同颜色填充的彩色楼层平面图。
                  </p>
                )}
                {job.error?.includes("PARSE_TIMEOUT") && (
                  <p className="note mt6">
                    解析超过后端允许的最长时长被判定为失败。原图仍然保留，
                    计算进程已释放，可重新上传或改用分辨率更低的图纸。
                  </p>
                )}
                <ul className="steps">
                  {job.stages.map((s, i) => (
                    <li key={`${s.stage}-${i}`}>
                      <span className="nm">{STAGE_LABEL[s.stage] ?? s.stage}</span>
                      <span className="muted mono"> {s.at}</span>
                    </li>
                  ))}
                </ul>
                <div className="row" style={{ marginTop: 8 }}>
                  <button disabled={busy || job.status !== "parsed"} onClick={() => void buildDoc()}>
                    生成地图草案
                  </button>
                  <button
                    className="primary"
                    disabled={busy || !job.document || job.status !== "parsed"}
                    onClick={() => void doImport()}
                  >
                    导入工作台
                  </button>
                </div>
                {importBlocked && (
                  <div className="prob err mt6" role="alert">
                    <div>
                      <span className="badge err">导入已阻止</span> {importBlocked}
                    </div>
                    <div className="row mt6">
                      <button disabled={busy} onClick={() => void doImport(true)}>
                        仅登记为诊断用途（不视为导入成功）
                      </button>
                    </div>
                  </div>
                )}
                {job.status === "imported" && !job.diagnostic_only && (
                  <div className="ok mt6">
                    已导入，可在空间模型中查看与校正。
                  </div>
                )}
                {job.status === "imported" && job.diagnostic_only && (
                  <div className="prob mt6">
                    <span className="badge warn">诊断用途</span> {job.title} 只有{" "}
                    {docResult?.counts.spaces ?? 0} 个有效空间，未进入正式地图列表，
                    不能用于 P02—P05 空间分析。
                  </div>
                )}
              </>
            )}
          </div>
        </div>

        {docResult && (
          <div className="panel">
            <h3>MapDocument 草案</h3>
            <div className="panel-body">
              <table className="tbl">
                <tbody>
                  {(
                    [
                      ["空间", docResult.counts.spaces],
                      ["墙体", docResult.counts.walls],
                      ["开口", docResult.counts.openings],
                      ["连接体", docResult.counts.connectors],
                      ["设施", docResult.counts.facilities],
                    ] as [string, number][]
                  ).map(([k, v]) => (
                    <tr key={k}>
                      <td>{k}</td>
                      <td className="mono">{v}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <div className="note">
                草案中名称与类型均未确认；无比例尺时不输出米制距离，无指北针时不标注方向。
              </div>
            </div>
          </div>
        )}

        <div className="panel">
          <h3>几何统计</h3>
          <div className="panel-body">
            {!stats ? (
              <div className="muted">解析完成后显示统计</div>
            ) : (
              <table className="tbl">
                <tbody>
                  {job?.width ? (
                    <tr>
                      <td>图片尺寸</td>
                      <td className="mono">
                        {job.width} × {job.height}
                      </td>
                    </tr>
                  ) : null}
                  {STAT_ROWS.filter(([k]) => stats[k] !== undefined).map(([k, label]) => (
                    <tr key={k}>
                      <td>{label}</td>
                      <td className="mono">
                        {k === "unclassified_ratio"
                          ? `${(Number(stats[k]) * 100).toFixed(2)}%`
                          : String(stats[k])}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>

        <div className="panel">
          <h3>问题清单（{problems.length}）</h3>
          <div className="panel-body">
            {problems.length === 0 ? (
              <div className="muted">无告警</div>
            ) : (
              problems.map((p, i) => (
                <div className="warn-box" key={`${p.code}-${i}`}>
                  <span className="mono">{p.code}</span> — {p.message}
                  {p.refs.length > 0 && <div className="muted mono">refs: {p.refs.join(", ")}</div>}
                </div>
              ))
            )}
          </div>
        </div>

        {result && result.palette.length > 0 && (
          <div className="panel">
            <h3>主色板（{result.palette.length} 色）</h3>
            <div className="panel-body">
              {result.palette.map((c) => (
                <div className="layer-row" key={c.index}>
                  <span className="swatch" style={{ background: c.hex }} />
                  <span className="mono">
                    #{c.index} {c.hex}
                  </span>
                  <span className="count">{(c.share * 100).toFixed(1)}%</span>
                </div>
              ))}
              <div className="note">
                结构色（图外底色与分隔带）由墨色占比、连通域形态等证据自动判定，
                不写死调色板序号。本次判定结果：
                {(() => {
                  const si = (stats as Record<string, unknown> | null)?.structure_indices;
                  return Array.isArray(si) && si.length > 0
                    ? ` 索引 ${(si as number[]).join("/")} 视为结构色，其余色块才是空间候选。`
                    : " 本次未判定出结构色，全部色块均作为空间候选（需人工确认）。";
                })()}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
