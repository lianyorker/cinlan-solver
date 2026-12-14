# cinlan-solver

统一本地验证码求解服务（MIT 开源、免费自用）。调用方给一个挑战
（页面 URL + sitekey，或图片 + 题面），服务自动分类 → 本地引擎优先 →
LLM/外部 API 兜底 → 返回结果；LLM 解出的样本自动落学习库，下次本地直接命中。

配套项目：[cinlan-browser](https://github.com/lianyorker/cinlan-browser)——
指纹浏览器调用层，窗内 CDP 验证码 watcher 开箱即与本服务桥接。

## 支持的类型与路由

| type | 本地路径（自研，默认启用） | fallback（可选，不配 key 自动跳过） |
|---|---|---|
| `turnstile` | 进程内 Camoufox/patchright 浏览器池 | 外部 API |
| `recaptcha_v2` | 浏览器流程 + 九宫格识别（phash→kNN→YOLO-World） | 外部 API |
| `recaptcha_v3` | route-fulfill 干净页 + `grecaptcha.execute`（meta.enterprise=1 走 enterprise） | 外部 API |
| `cf_clearance` | 浏览器过 5 秒盾/managed challenge → 回 `cf_clearance` cookie + userAgent | 外部 API |
| `hcaptcha` | widget-render + 点选挑战（grid/LLM 管线） | 外部 API |
| `geetest` / `geetest_v4` | initGeetest4 → slide_match 对位 + 拟人拖动 → 五元组 | 外部 API |
| `funcaptcha` / `datadome` / `aws_waf` / `tendi` / `yidun` / `binance` / `imperva` / `prosopo` / `mtcaptcha` / `altcha` / `basilisk` / `akamai` / `kasada` / `lemin` | — | 外部 API（meta 透传厂商参数） |
| `capy` / `cutcaptcha` / `cybersiara` / `atbcaptcha` / `procaptcha` / `captchafox` / `vk` / `temu` / `hunt` / `tspd` / `alibaba` / `yandex` / `friendly` | — | 外部 API |
| `text` / `coordinates` / `rotate` / `boundingbox` / `drawaround` / `dragdrop` / `audio` | — | 外部 API |
| `grid`（通用九宫格） | phash 精确 → CLIP embedding kNN → YOLO-World | LLM 视觉（结果自动落库） |
| `image_text` | ddddocr（中文验证码专用 ONNX） | LLM |
| `slide` | ddddocr slide_match 缺口定位 | LLM |
| `qr` | cv2.QRCodeDetector | — |
| `manual` | 人工队列占位 | — |
| `auto` | detect 分类后走上面路由 | — |

外部兜底支持五家：CapSolver / CapMonster / ez-captcha / YesCaptcha（四家同为
AntiCaptcha createTask 协议，CapSolver 任务名 ProxyLess 拼写自动修正，含
AntiCloudflare/AntiAkamai/AntiKasada 独家任务）+ 2Captcha。厂商专属参数走
`meta` 透传（`pageAction`/`min_score`/`subdomain`/`gt`/`challenge`/
`captcha_id`/`captcha_url`/`user_agent`/`app_id`/`context`/`iv`/`enterprise` 等），
`meta.proxy` 传了自动切带代理任务并注入 proxy* 字段。

**全部为自研本地实现，不依赖任何外部服务**：fallback 列都是可选项——
`CS_LLM_*`、`CS_YESCAPTCHA_KEY`、`CS_2CAPTCHA_KEY` 不配置时对应 backend
自动从路由链摘除，服务完全离线运行。也可 `CS_DISABLE_BACKENDS=external,llm`
显式关掉兜底。

## 学习回环

```
LLM 解格 → (题面→label 归一化入库) + (tile→embedding+answer 入库)
下次同题：
  tile phash 精确命中 → 直接用
  否则 embedding kNN ≥0.88 → 直接用
  否则 YOLO-World 检测（label 作文本 prompt，零训练接新类）
  否则 → LLM，结果再入库
```

`GET /v1/stats` 看样本量与命中率。

## API

```http
POST /v1/solve    Authorization: Bearer <token>
  {"type":"grid","images":["<b64整图>"],"prompt":"Select all squares with traffic lights","grid":{"rows":3,"cols":3}}
  {"type":"turnstile","page_url":"https://...","sitekey":"0x..."}
  {"type":"recaptcha_v3","page_url":"https://...","sitekey":"6L...","action":"login"}
  {"type":"cf_clearance","page_url":"https://...","meta":{"proxy":{"server":"http://h:p"}}}
  {"type":"geetest","page_url":"https://...","meta":{"captcha_id":"<gt id>"}}
  {"type":"image_text","images":["<b64>"]}
  {"type":"qr","images":["<b64>"]}
  {"type":"slide","images":["<b64滑块>","<b64背景>"]}
→ {"errorId":0,"taskId":"..."}

GET /v1/result?id=...   → processing | ready(solution+engine) | 失败
POST /v1/detect {url} 或 {html} → {type,sitekey}
GET /v1/health · /v1/stats
```

`callbackUrl`（请求体或 `meta.callback_url`）：任务完成后向该 URL POST 结果
（同 getTaskResult 形体，3 次重试）。

**AntiCaptcha 兼容端点**：`POST /createTask` + `POST /getTaskResult` +
`POST /getBalance` + `POST /reportCorrect` + `POST /reportIncorrect`——
`clientKey` 即本服务 Bearer token，`task.type` 自动映射（60+ 任务名含
CapMonster/YesCaptcha/CapSolver 三种拼写，proxyType/Address/Port/Login/Password
自动转 `meta.proxy`）。`getBalance` 返回本地哨兵余额 + 各家外部余额聚合；
`report*` 反馈落 `data/feedback.jsonl` 供学习管线用。第三方客户端
（puppeteer-recaptcha / n8n 节点 / 2captcha 兼容库）直接把 API base 指过来即可。

兼容经典 solver API 形状：`GET /turnstile?url=&sitekey=` + `GET /result?id=`——
支持 taskId 提交 + 轮询结果的客户端可直接接入。

## 启动

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate   Linux: source .venv/bin/activate
pip install -r requirements.txt
python scripts/download_models.py        # yolo + clip，~200MB
python -m solver.main                    # http://127.0.0.1:8890
```

Token：env `CS_TOKEN`；不设置则首启生成并持久化到 `data/.solver_token`。

## 配置（CS_* env）

| 变量 | 默认 | 说明 |
|---|---|---|
| `CS_HOST`/`CS_PORT` | 127.0.0.1:8890 | 绑定（保持 loopback） |
| `CS_TOKEN` | 自动生成 | Bearer token |
| `CS_MAX_PENDING` | 16 | 并发任务上限（满→429） |
| `CS_BROWSER` | camoufox | camoufox / chromium / chrome / msedge |
| `CS_BROWSER_EXE` | 空 | 自定义浏览器可执行路径（优先于 CS_BROWSER）。推荐指向 ungoogled-chromium 等自研指纹浏览器 |
| `CS_BROWSER_POOL` | 1 | 浏览器池大小 |
| `CS_HEADLESS` | 1 | 0=有头调试 |
| `CS_LLM_BASE_URL`/`CS_LLM_API_KEY`/`CS_LLM_MODEL` | 空 | OpenAI 兼容 vision 端点 |
| `CS_CAPSOLVER_KEY`/`CS_CAPMONSTER_KEY`/`CS_EZCAPTCHA_KEY`/`CS_YESCAPTCHA_KEY`/`CS_2CAPTCHA_KEY` | 空 | 外部 API 兜底（五家按序尝试） |
| `CS_EXTERNAL_POLL_MAX` | 60 | 外部平台轮询上限（次×3s） |
| `CS_CALLBACK_TIMEOUT` | 10 | callbackUrl 推送超时（s） |
| `CS_KNN_THRESHOLD` | 0.88 | embedding kNN 命中阈值 |
| `CS_YOLO_CONF` | 0.10 | YOLO-World 置信度（格命中按 IoU 映射，低阈值合适） |
| `CS_DISABLE_BACKENDS` | 空 | 逗号分隔停用 backend 名 |

## 依赖

onnxruntime（不装 torch，全套 ONNX）· ddddocr · opencv-headless ·
camoufox/patchright · fastapi · httpx · tokenizers。

模型来源：`scripts/download_models.py` 从 HF 拉
`Instemic/yolo-world-onnx`（YOLO-World v2 动态 prompt 版）与
`Xenova/clip-vit-base-patch32`（CLIP 双塔 ONNX + tokenizer）。

## 与 cinlan-browser 桥接

[cinlan-browser](https://github.com/lianyorker/cinlan-browser) 的窗内 solver
（`CB_SOLVER=1`）自包含：reCAPTCHA anchor 勾选、九宫格截图、LLM 选格、
真鼠标点击全在浏览器进程内完成，**不依赖本服务**。配上本服务后体验升级——
九宫格优先走本地 phash/kNN/YOLO 命中（零 LLM 成本），未命中走服务侧 LLM
且结果自动落学习库：

```bash
# cinlan-browser 侧
set CB_SOLVER_API=http://127.0.0.1:8890
set CB_SOLVER_TOKEN=<本服务 data/.solver_token 内容>
# 或 set CB_SOLVER_TOKEN_FILE=<data/.solver_token 路径>
```

browser 截图会自动裁到九宫格表格区（本地管线按 rows×cols 等分切片，
图必须对齐网格）；服务不可达时自动回落 browser 侧 LLM 直连，功能无断层。

## 实测：Turnstile 协议链路

端到端验证：求解返回 token → 协议侧 POST 登录接口 → 服务端 siteverify 通过。

关键做法：

- **route-fulfill 干净页**：不跑真实页面，`page.route` 把 URL 拦截替换为
  只含 widget 的最小 HTML。token 仍绑定真实域名+sitekey，但完全绕开站点
  JS（SPA 懒加载、submit 触发、页面检测全部跳过）。
- **浏览器指纹**：系统 Edge/Chrome + patchright 会被 Cloudflare 判失败
  （Tracking Prevention + 指纹）。`CS_BROWSER_EXE` 指向 ungoogled-chromium
  一次通过。camoufox 同样可行，但需先 `camoufox fetch`。
- **sitekey 动态获取**：站点公开设置接口通常直接吐 `turnstile_site_key`，
  协议侧无需写死；`POST /v1/detect` 也能从 URL/HTML 自动提取。

## 实测：自建验证码实验室 8 关全通

`scripts/captcha_lab_probe.py` + `dev/captcha_lab_app.js`——自建验证码沙盒
8 关全自动化通关，验证"碰到哪种都能解"的解链覆盖：

| 关 | 类型 | 解法 | 实测 |
|---|---|---|---|
| L1 | 扭曲文字 | canvas→ddddocr OCR，兜底 fillText hook | ✅ |
| L2 | 数学运算 | DOM 文本直算 | ✅ |
| L3 | 滑块拼图 | bg canvas `destination-out` 透明洞检测→mouse 拖到洞位 | ✅ |
| L4 | 九宫格 | 程序化生图按**精确 hex 色签名**分类（无需模型） | ✅ |
| L5 | 文字点选 | fillText hook 记录(字,x,y)→按序真实点击 | ✅ |
| L6 | 旋转对齐 | 色带质心测角→设 range+input 事件 | ✅ |
| L7 | 空间推理 | 4 色 blob 面积最大=最近 | ✅ |
| L8 | 行为验证 | 变速贝塞尔 mouse.move（速度 CV>0.3、角度方差达标）→humanScore 95% | ✅ |

## 工具脚本

| 脚本 | 用途 |
|---|---|
| `scripts/download_models.py` | 拉取 YOLO-World + CLIP ONNX 模型 |
| `scripts/bench.py` | 端到端基准：公开 demo 页 detect→solve→轮询，出通过率 |
| `scripts/captcha_lab_probe.py` | 自建实验室 8 关自动化（见上） |
| `dev/captcha_lab_app.js` | 实验室本体（Node 单文件，自部署） |
| `scripts/diag_*.py` | 各厂商 widget 诊断探针（geetest/hcaptcha/mtcaptcha/v2/v3） |
| `scripts/probe_demos.py` | 公开 demo 页 sitekey 静态可提取性扫描 |
| `scripts/cloudflare_loading_solver.py` | Cloudflare 懒加载挑战渲染诊断 |
| `scripts/_peek_cdp.py` / `_click_peek.py` | CDP 窥窗/点击调试小工具 |

## 已知边界

- recaptcha 浏览器流程是 v0：动态 4×4 刷新重判已实现；音频挑战未接；
  Google 对裸 IP 高频会限频，实战要配代理（`meta.proxy`）。
- LLM 兜底目前只接 grid/image_text；slide 的 LLM 路径是占位。
- manual 队列仅占位，未接 UI。
- 九宫格"边露一点点算不算"的判定靠 IoU 阈值，个别题会和 Google 判分歧——
  允许重试，外部 API 兜底。

## 免责

本项目面向安全研究、自动化测试与自有系统的无障碍接入。使用前请确认
符合目标站点条款与当地法规，作者不承担滥用责任。
