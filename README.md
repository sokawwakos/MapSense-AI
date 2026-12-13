# 万图可感 · MapSense AI

面向视障用户与地图设计师的室内空间无障碍平台。武汉大学数智马拉松个人参赛作品，公开源码版。

- **听图探索**　使用键盘或悬浮向导查找空间、听取方位提示、预演室内移动。支持二维与三维视图、语音播报和空间音频。
- **制作无障碍地图**　导入有权使用的平面图，解析空间轮廓、核查连接关系，切换标准、高对比、大字号、简化和触觉表达。

## 三分钟体验

启动后打开 [本地首页](http://127.0.0.1:5173/)，选择「模拟图书馆」。也可以按 **Alt + Shift + V** 输入「模拟图书馆」，按回车选择楼层。进入探索后，方向键转向或前进，空格重播，Esc 停止。再次打开向导，试试「帮我找图书借阅区」或「换成高对比地图」。语音输入取决于浏览器支持和麦克风权限，键盘操作无需语音服务。

该示例由四个合成房间、三条模拟连接组成，仅供功能演示。参赛演示使用的武汉大学图书馆等真实场所图纸及解析数据未随仓库发布。系统用于行前了解空间，推断的通行关系须现场核实。

## 本地运行

推荐 Python 3.13、Node.js 22 和 npm。首次使用在仓库根目录运行以下 Windows 命令。

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r backend/requirements.txt
npm.cmd --prefix frontend ci
& ".\一键启动MapSense AI.cmd"
```

也可以在安装依赖后，从仓库根目录用两个终端分别运行以下命令。先激活 Python 虚拟环境，并确认 8000 和 5173 端口空闲。

```sh
python -m uvicorn app.main:app --app-dir backend --host 127.0.0.1 --port 8000
npm --prefix frontend run dev -- --host 127.0.0.1 --port 5173
```

[本地接口文档](http://127.0.0.1:8000/docs) · 启动脚本只供本地开发演示。不要将服务直接暴露到公网。

## 验证

```sh
python -m pytest backend/tests -q -rs
npm --prefix frontend run build
```

公开版测试包含模拟图书馆接口、地图转换、几何、拓扑与感官探索。依赖未分发案例的测试会跳过。上传和修订保存在本机 data 目录。

## 数据与 AI 使用

本地地图演示无需 API 密钥。联网搜索会向第三方发送搜索词，可在首页关闭。可选的模型接口用于意图识别、工具选择和地图问答，须另行配置并遵守服务及赛事规则。未提供私有凭据或历史调用记录。请勿上传敏感图纸或将密钥提交到版本库。

参赛者主导选题、产品设计、技术决策与迭代。ChatGPT、VS Code Agent 和 Work / Codex 辅助方案讨论、编码、调试、测试和文档制作。

## 代码与依赖

- frontend/src 使用 [React](https://react.dev/)、[Three.js](https://threejs.org/) 和 [Vite](https://vite.dev/)。
- backend/app 使用 [FastAPI](https://fastapi.tiangolo.com/)、[OpenCV](https://opencv.org/)、[Shapely](https://shapely.readthedocs.io/) 和 [NetworkX](https://networkx.org/)。
- examples/library.json 为合成数据。第三方依赖遵循各自许可，完整清单见 frontend/package-lock.json 和 backend/requirements.txt。

## 云端运行

Docker 镜像包含同源前端和 FastAPI 后端。构建后运行单进程 app.site，默认端口 10000。Render 可使用 render.yaml 创建免费服务。不要把密钥写入镜像、Git 或前端。

每位访客使用签名 Cookie 隔离上传和纠错。免费实例的文件系统会重置，请只使用可公开且允许上传的图纸并自行保留原件。需要跨重启保存时，请为 MAPSENSE_STORAGE 配置独立可写持久卷，并稳定保管 SESSION_SECRET。建议设置 PARSE_MAX_CONCURRENCY=1、MAX_PARSE_PIXELS=500000、PARSE_TIMEOUT_SECONDS=180。

默认只使用地图规则问答和免密钥搜索源。示例图书馆中的三条连接仅为模拟通行。外部模型需确认赛事许可并配置服务端额度保护后再开启。
