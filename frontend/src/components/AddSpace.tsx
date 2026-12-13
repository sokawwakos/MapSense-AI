import { useState } from "react";
import ParseWorkbench from "./ParseWorkbench";
import { TopBar } from "./TopBar";
import { libraryHref, proHref, userHref } from "../lib/nav";

/**
 * 添加新空间（S2-09 §7.1，P0）。
 *
 * 复用 P01 的真实上传 / 解析 / 确认 / 导入链路，不重新实现算法；
 * 导入成功后直接给出「开始探索」与「进入工作台核查」两条出口。
 */

interface Props {
  onImported: (mapId: string) => void;
  onStatus: (msg: string) => void;
  /** 互联网检索导入的解析任务 ID：进入后直接选中该任务。 */
  initialJobId?: string | null;
}

export function AddSpace({ onImported, onStatus, initialJobId }: Props) {
  const [done, setDone] = useState<string | null>(null);

  return (
    <div className="page">
      <TopBar section="add" />
      <div className="page-scroll">
        <div className="add">
          <div className="lib-head">
            <div>
              <h1 className="page-title">添加新空间</h1>
              <p className="page-sub">
                上传建筑平面图（PNG / JPG / SVG / PDF），平台解析几何并生成可探索空间。
                来源与授权由你确认后才写入空间库。
              </p>
            </div>
            <a className="small" href={libraryHref()}>
              返回空间库
            </a>
          </div>

          {done && (
            <div className="add-done" role="status">
              <p>已保存到空间库。</p>
              <a className="primary" href={userHref(done)}>
                开始探索
              </a>
              <a href={proHref("import", done)}>进入工作台核查</a>
              <button className="small" onClick={() => setDone(null)}>
                继续添加
              </button>
            </div>
          )}

          <div className="add-body">
            <ParseWorkbench
              initialJobId={initialJobId}
              onImported={(id) => {
                setDone(id);
                onImported(id);
              }}
              onStatus={onStatus}
            />
          </div>

          <p className="home-hint">
            上传的属于你的空间保存在本机空间库（本机空间），不会自动同步到云端。
            平台不会根据建筑名称虚构内部结构；解析结果需经核查后才作为正式地图使用。
          </p>
        </div>
      </div>
    </div>
  );
}
