# Changelog

本文件记录本项目所有值得注意的变更。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本 Semantic Versioning](https://semver.org/lang/zh-CN/spec/v2.0.0.html)。

每个版本记录末尾附「开发信息」：`Agent`（执行开发的智能体）与 `Model`（所用大模型，
按会话实际情况记录，大致即可）。新增/调整此元数据约定时同步更新 README 的版本管理章节。

## [Unreleased]

## [1.4.2] - 2026-12-29

- 为「包裹已取走 (`taken`)」事件同样接入视觉模型二次复核（`vlm_verify_parcel(..., "taken")`）：当 VLM 判定地面仍有包裹（`has_parcel: true`）时拦截误报并保持 `present` 状态，进入 600 秒防刷冷却；仅在 VLM 确认地面清空（或全部模型不可用且 `vlm_fail_open`）时放行推送。
- `confirm_taken()` 新增本地高分底线保护：即使 `blobs == 0`，若 `score >= taken_max_empty_score`（默认 `1.5`）且原包裹框未清空（`not parcel_cleared`），不再误判为空帧。
- 新增 `test_taken_high_score_floor` 与 `taken` VLM 复核测试，全部 15 项单元测试通过。
- Agent: Antigravity
- Model: Gemini

## [1.4.1] - 2026-12-27

- 修复带思考链模型（`ds-fast` / `ds-pro`）因 `max_tokens: 120` 被 `reasoning_content` 占满导致最终 `content` 为空（`bad_json`）的问题：将默认 `vlm_max_tokens` 提升至 `1024`（支持在 `config.json` 配置），确保兜底模型稳定返回严格 JSON。
- Agent: Antigravity
- Model: Gemini

## [1.4.0] - 2026-12-27

- 新增视觉大模型二次复核（`vlm_verify_parcel`）：平时仍由低成本传统差分运行，仅在确认 `arrived` / `more` 推送前调用 `ai-gateway` 视觉模型二次核验地面是否存在真实包裹（严格排除阳光亮斑与阴影）。
- 支持有序模型兜底链（默认 `gemini-4-hydrogen` → `ds-fast` → `ds-pro`），单模型不可用或返回非法 JSON 时自动切换；全部不可用时按 `vlm_fail_open` 优雅回退原差分通知。
- 新增误报拦截防刷冷却（`vlm_reject_cooldown_s`，默认 600 秒）以控制 Token 消耗；凭据通过 `DOORWATCH_AI_KEY` 环境变量或 600 权限的 `.ai_gateway_key`（已加入 `.gitignore`）注入；`/state` 新增 `vlm_last` 状态字段。
- 新增 `test_vlm_parser_and_fallback` 单元测试，全部 14 项单元测试通过。
- Agent: Antigravity
- Model: Gemini

## [1.3.2] - 2026-12-24

- 新增白天局部光影/阳光斑块物理过滤（`is_illumination_blob`）：对白天候选连通域计算与背景的局部归一化互相关（NCC）及膨胀区域新增 Canny 边缘密度（`new_edges` / 周长）；保留原有地砖纹理的高相关亮斑（`NCC >= 0.82` 且边缘比 `< 0.25`）及平滑柔边阴影（边缘比 `< 0.08` 且内部标准差 `< 12`）直接剔除并从 `changed` / `score` 中扣除；真实纸箱与纯色快递袋均正常保留，夜视模式逻辑不变。
- 新增 `test_illumination_blob_filter` 单元测试覆盖阳光亮斑、柔边阴影、纹理纸箱与纯色快递袋 4 种场景，全部 13 项单元测试通过。
- Agent: Antigravity
- Model: Gemini

## [1.3.1] - 2026-12-17

- 修复白天收走误报与随后重报到达：`confirm_taken()` 改为昼夜统一保护，只要画面仍有有效轮廓且已记录包裹框未清空（或残留得分 ≥ `hold_score`），不再因临界形状抖动误判为已取走；同时将 `sill_zone` 宽高比上限由 `2.1` 放宽至 `2.5`。
- 修复上午自然光慢漂引发的到达及重复追加误报：在 `present` 稳定非增长期让 `score_by_mode` 同步跟踪环境光慢漂（`0.9 * old + 0.1 * cur`），并将非门槛区 `small_min_score` 由 `1.0` 提高至 `1.35`。
- 新增 2 组回归测试覆盖上述 4 次真实误报样本，全部 12 项单元测试通过。
- Agent: Antigravity
- Model: Gemini

## [1.3.0] - 2026-12-15

- 合并 72 小时并行试验验证成功的 10 秒直连 RTSP 抓帧（`grab_source: "rtsp"`），保留 HA 快照通道作失败自动回退；`/state` 新增 `grab_source` 字段。
- 完整保留 v1.2.6~v1.2.8 的全部防误报与追踪逻辑（得分增量防分裂、门槛小件 `sill_zone`、原包裹区域清空追踪），将 10 秒采样下的防抖窗口调整为：到达 ≥5 帧/≥50s、追加 ≥6 帧/≥60s、收走 ≥6 帧/≥60s、`baseline_alpha=0.008`。
- `config.example.json` 补充右下角 OSD 遮罩 `[0.50, 0.88, 1.0, 1.0]`，单元测试全部适配 10 秒采样周期并通过（10/10）。
- Agent: Antigravity
- Model: Gemini

## [1.2.8] - 2026-12-15

- 收走判定增加「已确认包裹区域清空」追踪（`parcel_boxes_by_mode` + `parcel_cleared`）：到达/追加确认时记录包裹边界框，当所有已确认包裹框内前景残留均低于 `parcel_clear_ratio`（默认 0.12）并持续满足收走窗口（连续 5 帧、跨度 ≥120s）时，即使画面其他角落有光影干扰也能正常确认收走；部分取走仍有包裹残留时不会误报。
- 补充 4 组区域清空及端到端状态机单元测试（共 10 项通过）。
- Agent: Antigravity
- Model: Gemini

## [1.2.7] - 2026-12-14

- 缩小门槛附近的时间戳遮罩，在 sill_zone 内增加紧凑小件检测，保留原有连续静止确认。升级时同步 config.example.json 中的 sill_zone 和前三个 exclude_rects。
- 包含 QQ 通知路由和发送脚本。
- Agent: Codex
- Model: GPT-6

## [1.2.6] - 2026-12-13

- 修复同一批投递因轮廓分裂再次通知的问题。记录各模式的到达得分，保留真实分批投递测试。
- Agent: Codex
- Model: GPT-6

## [1.3.0-rc.1] - 2026-12-12

- 新增 72 小时只记录结果的独立试验和事件回放。正式版仍为 v1.2.5。
- 稳定场景到达、追加、取走分别尝试 40、50、50 秒确认。画面不稳定时延长等待。

### 开发信息
- Agent: Codex
- Model: GPT-6

## [1.2.5] - 2026-12-12

### Fixed
- 昼夜切换后的暂停期与空置计时可重叠。仅计入清晰、无变化块且低分的背景帧。切换帧、过期帧或可疑变化打断累计，暂停结束前仍禁止触发。
- 增加双包裹取走后夜视空帧序列及中断条件测试。

### 开发信息
- Agent: Codex
- Model: GPT-6

## [1.2.4] - 2026-12-12

### Fixed
- 修复感应灯亮灭导致新增包裹漏报。昼夜分别保存面积和块数，切换时只清空待确认的样本。首次到达即保存参照，新增到达后使另一模式的旧参照失效，全部取走后清空。
- 升级时若已有确认的包裹但缺少参照，尝试读取最近事件图。文件时间与事件相差超过 30 秒或图像检测不合格时跳过。
- 新增灯光切换、重启和第二个包裹只触发一次的回放测试。

### 开发信息
- Agent: Codex
- Model: GPT-6

## [1.2.3] - 2026-12-12

### Fixed
- 小包裹即使总分不足 2.0，也可通过紧凑变化块检测。到达证据必须连续、同模式且位置稳定。
- 旧版遗留的有包裹状态需要再次确认。若直接观察到持续空置，仅纠正状态，不发取走通知。新版确认标记随状态持久化。
- 增加小包裹、升级后空置、到达后取走的回放测试。

### 开发信息
- Agent: Codex
- Model: GPT-6

## [1.2.2] - 2026-12-12

### Fixed
- 支持多边形遮罩，示例配置排除左侧门框的夜视反光。
- 收走判定改为至少 5 帧连续空置，跨度至少 120 秒。默认允许纯夜视，保留弱信号保护。收走可在到达冷却期内触发。
- 新增包裹需要至少 4 帧、90 秒的稳定证据，过滤单帧面积或块数峰值。重启清空采样，保留包裹状态和事件序号。
- 升级时需同步配置，旧配置中的 taken_day_proof=2 仍会要求彩色帧。

### 开发信息
- Agent: Codex
- Model: GPT-6

## [1.2.1] - 2026-12-12

### Changed
- **多包裹判据升级为多信号联合**：叠放的新包裹俯视面积几乎不变（甚至被遮挡变小），
  单靠 `total_area` 面积增长会漏报。`confirm_more()` 现同时看两个互补信号，任一命中即触发：
  - **面积增长**：变化块总面积显著增大（平摊新包裹）；
  - **块数量增长**：`blobs` 数量上升（叠放/靠放导致轮廓重排或产生新连通块），
    新增 `more_min_blob_gain`（块数增益阈值，默认 1）做迟滞，避免单块边缘噪声误触发。
  `analyze()` 新增返回 `blob_centroids`（各块质心列表）；`state.json` 新增 `nb_baseline`
  （块数基线），与 `area_baseline` 一起在 arrived/taken 时复位。

### 已知边界
- 若新包裹**完全盖住**旧包裹且轮廓不超出旧包裹边界，俯视图上面积、块数、位置均无变化，
  任何基于 2D 差分的算法都无法检出，需上深度/3D 或语义识别。

### 开发信息
- Agent: WorkBuddy
- Model: 腾讯混元 Hunyuan（Tencent Hunyuan Hy）

## [1.2.0] - 2026-12-12

多包裹支持（面积判据版）。

### Added
- **多包裹支持**：`present` 状态下跟踪包裹堆的变化面积（`total_area`），新增 `confirm_more()`
  检测"包裹堆面积显著增大"——新包裹加到已有包裹旁时也能再推一条 `arrived` 提醒，
  不再因为状态已是 `present` 而漏报。新增配置键 `more_window_s` / `more_min_samples` /
  `more_min_ratio` / `more_min_abs_area` / `more_max_samples`。
- `analyze()` 返回 `total_area`（变化块总面积，包裹规模度量）；`state.json` 新增
  `area_baseline` / `area_samples` 字段（`/state` 端点隐藏 area_samples）。

### 开发信息
- Agent: WorkBuddy
- Model: 腾讯混元 Hunyuan（Tencent Hunyuan Hy）

## [1.1.1] - 2026-12-12

新增交接文档，保证换 agent 可无缝接续。

### Added
- **HANDOFF.md 交接文档**：真实部署拓扑、文件位置（本地 + 远程）、凭据所在、连接与部署命令、
  GitHub 同步流程、关键设计要点与已知边界，供换 agent 接手时无缝接续。
- README 修正过时的抓帧频率描述（10s → 30s），目录结构与顶部新增 HANDOFF.md 引用。

### 开发信息
- Agent: WorkBuddy
- Model: 腾讯混元 Hunyuan（Tencent Hunyuan Hy）

## [1.1.0] - 2026-12-12

到达判定改为「位置静止验证」，修复「人路过」误报；拍照频率 10s → 30s。

### Changed
- **拍照频率 10s → 30s**：HA 抓帧自动化 `seconds` 由 `/10` 改 `/30`；`config` 的 `grab_interval_s` 同步改 30。
- **到达判定重写**：新增 `confirm_arrived(history, now)`，用"位置静止"取代"连续高分"——
  滑动窗口内需 ≥ `arrived_min_cand`（4）帧候选、候选块中心点漂移 ≤ `arrived_max_drift`（24px）、
  且跨越 ≥ `arrived_min_span_s`（90s），三者同时满足才算包裹到达，杜绝人路过（位置会移动）造成的误报。
- **`analyze()` 输出变化块中心点**：`blobs` 增加 `(cx, cy)`，并返回最大变化块的 `centroid`；
  帧历史 `history` 记录新增 `centroid` 字段，供静止判定使用。
- 新增配置键：`arrived_lookback_s`、`arrived_min_cand`、`arrived_max_drift`、`arrived_min_span_s`。

### 开发信息
- Agent: WorkBuddy
- Model: 腾讯混元 Hunyuan（Tencent Hunyuan Hy）

## [1.0.0] - 2026-12-12

首个正式版本：门口包裹检测 + 双渠道通知，完成脱敏整理并开源准备。

### Added
- **doorwatch.py**：固定机位包裹检测主程序。昼夜双基准差分、ROI 掩膜 + 排除区 +
  连通域形状过滤，驱动 `absent → present → absent` 防抖状态机；HTTP 暴露
  `/state`、`/snapshot.jpg`、`/debug.jpg`，并通过 SSH 把快照镜像到 HA 的 `/config/www`。
- **收走判定优化**：基于历史窗口 + 白天亮灯证据确认包裹确实消失，且要求近期无昼夜
  模式切换，解决门口感应灯熄灭切夜视导致误报「包裹已收走」的问题。
- **HA 自动化示例**（`ha/`）：每 10 秒抓帧写 `/config/www/door_watch.jpg`；webhook
  `doorwatch_parcel_event` 收到事件后同步状态并推送。
- **Discord 推送**（`discord/`）：Python 标准库实现，multipart 上传现场快照，embed
  颜色区分到达 / 收走；作为 `shell_command` 与手机 App 推送并行触发，互不影响。
- **配置模板与安全脱敏**：`config.example.json`、`discord/config.example.json` 用占位符
  替代真实内网 IP / 频道 ID；token 走本地 `config.json` / token 文件，不进版本库。
- **README.md**：项目介绍、架构图、目录说明、部署步骤、安全须知与配置字段表。
- **Vibe Coding 声明**：说明本项目的 AI 辅助开发方式（见 README 对应章节）。
- **.gitignore / .gitattributes**：排除凭据、状态、日志、抓帧图片与缓存，统一 LF 换行。

### 开发信息
- Agent: WorkBuddy
- Model: 腾讯混元 Hunyuan（Tencent Hunyuan Hy）
