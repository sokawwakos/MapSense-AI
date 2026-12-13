import Glyph from "./Glyph";
import type { ReactNode } from "react";
import ThemeToggle from "./ThemeToggle";
import { homeHref, libraryHref, proHref } from "../lib/nav";

/**
 * 全局顶栏（S2-09 §3.1）。
 *
 * 只保留：品牌、首页、空间库、专业工作台、帮助、主题。
 * 不再出现 P01—P05，也不放图层、几何、日志、指标。
 */

export type TopSection = "home" | "library" | "pro" | "user" | "add";

interface Props {
  section?: TopSection;
  /** 顶栏右侧附加内容（如「更换空间」「进入沉浸式探索」）。 */
  extra?: ReactNode;
}

const LINKS: { key: TopSection; label: string; href: string }[] = [
  { key: "home", label: "首页", href: homeHref() },
  { key: "library", label: "空间库", href: libraryHref() },
  { key: "pro", label: "专业工作台", href: proHref("edit") },
];

export function TopBar({ section, extra }: Props) {
  return (
    <header className="page-top">
      <a className="brand" href={homeHref()}>
        <span className="brand-mark">MapSense AI</span>
        <span className="brand-sub">空间信息无障碍平台</span>
      </a>
      <nav className="page-nav" aria-label="主导航">
        {LINKS.map((l) => (
          <a
            key={l.key}
            href={l.href}
            className={section === l.key ? "on" : undefined}
            aria-current={section === l.key ? "page" : undefined}
          >
            <Glyph name={l.key} />{l.label}
          </a>
        ))}
        <a href="#help" onClick={openHelp}>
          帮助
        </a>
      </nav>
      <div className="top-right">
        {extra}
        <ThemeToggle />
      </div>
    </header>
  );
}

/** 帮助：新窗口打开快捷键与使用说明，不覆盖当前工作区。 */
function openHelp(e: React.MouseEvent) {
  e.preventDefault();
  const html = HELP_HTML;
  const w = window.open("", "_blank", "width=760,height=820");
  if (!w) return;
  w.document.open();
  w.document.write(html);
  w.document.close();
}

const HELP_HTML = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>MapSense AI 使用说明</title>
<style>body{font:15px/1.7 system-ui,"Microsoft YaHei",sans-serif;margin:32px;max-width:62ch;color:#111}
h1{font-size:20px}h2{font-size:16px;margin-top:26px}li{margin:6px 0}kbd{border:1px solid #bbb;border-bottom-width:2px;border-radius:4px;padding:1px 6px;font:13px ui-monospace,monospace}
@media(prefers-color-scheme:dark){body{background:#111;color:#eee}kbd{border-color:#555}}</style></head><body>
<h1>MapSense AI 使用说明</h1>
<h2>这个平台做什么</h2>
<p>把建筑平面图转换成可以提前了解的空间信息：布局、设施、通行条件、活动流程。</p>
<h2>普通用户端（四个任务）</h2>
<ul>
<li><b>认识空间</b>：先看这一层有什么、我在哪里。</li>
<li><b>无障碍地图</b>：选择阅读方式（标准、高对比、大字号、简化、触觉）。</li>
<li><b>沉浸式探索</b>：用第一人称声音和语音提示模拟行走。</li>
<li><b>AI 空间助手</b>：用一句话问布局、设施或活动流程。</li>
</ul>
<h2>键盘</h2>
<ul>
<li><kbd>Tab</kbd> / <kbd>Shift</kbd>+<kbd>Tab</kbd> 在控件间移动，焦点始终有可见轮廓。</li>
<li><kbd>↑↓←→</kbd> 平移地图，<kbd>+</kbd> / <kbd>-</kbd> 缩放。</li>
<li><kbd>Enter</kbd> 确认，<kbd>Esc</kbd> 关闭弹层或退出当前视图。</li>
<li>沉浸式探索中 <kbd>空格</kbd> 播报当前位置，任意时刻可「停止全部」。</li>
</ul>
<h2>数据真实性</h2>
<ul>
<li>没有比例尺时不输出真实米制距离；未知信息标记为未知，不做猜测。</li>
<li>模拟探索不代表现场实际通行；正式地图数据不会被界面操作改写。</li>
<li>平台不会根据建筑名称虚构内部结构，找不到就请你上传平面图。</li>
</ul>
</body></html>`;
