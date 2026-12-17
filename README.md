# package_watch_ha

> **Vibecoding 项目**：本项目由人与 AI Agent 协作（Vibe Coding）完成，各版本变更及参与开发的 Agent / Model 详见 [`CHANGELOG.md`](CHANGELOG.md)。

## 当前部署的 QQ 通知

保留 HA 原 shell_command 接口。将 notify_router.sh 安装到 /config/scripts/discord_notify.sh，qq_notify.py 安装到同目录。包裹到了、包裹已收走、儿童房夜间提醒发送到指定 QQ 群，其他标题继续走原 Discord 脚本。手机与厨房小爱不变。

/config/.qq_notify.json 仅 root 可读，字段 app、secret、group、gate 对应 QQ AppID、Secret、群 openid、儿童房服务授权密钥。不要提交此文件。发送结果记录于 /config/.qq_notify.log。只使用 60 秒内的门口快照，儿童房只领取触发帧。无照片或上传失败时尝试纯文字，主动消息受平台额度限制。回退时恢复 HA 上的 discord_notify.sh.preqq。


用摄像头做**固定机位门口包裹检测**：自动判断「包裹到了 / 包裹已收走」，并通过 Home Assistant 手机 App + Discord 双渠道推送（带现场快照图）。

一个纯家庭局域网方案：画面不出内网，判定跑在软路由上，通知走 HA。对实时性要求不高（允许几十秒延迟），换取稳定、低误报。

> **新接手？** 先读 [`HANDOFF.md`](HANDOFF.md) —— 里面有真实部署拓扑、文件位置、凭据所在、连接与部署命令、GitHub 同步流程，读完即可继续工作，无需翻对话历史。

## 特点

- **不依赖云端 AI**：用传统图像差分 + ROI 掩膜 + 形状过滤判断，无需 GPU、无需大模型、无隐私外传。
- **昼夜双基准**：白天/夜视各维护一套背景基准，灯亮灯灭（motion sensor 触发）自动切换，不会因切夜视误报「包裹已收走」。
- **收走判定审慎**：昼夜均可确认。默认要求连续 5 帧空置且跨度至少 120 秒。画面失效、切换模式或抓帧间隔超过正常周期的 1.6 倍会中断计时。
- **双渠道推送**：HA 手机 App（含图）+ Discord bot（带图 embed），两路并行、互不影响。
- **全内网流转**：抓帧 → 判定 → 推送都在局域网完成，只有最终通知经 Discord API 出网。

## 工作原理

```
门口摄像头 (TP-Link IPC43AN)
        │  RTSP，绑定在群晖 Surveillance Station
        ▼
Home Assistant（树莓派）
        │  每 30s camera.snapshot → /config/www/door_watch.jpg
        ▼
软路由（iStoreOS，Docker 容器 doorwatch）
        │  SSH 读图 → 昼夜基准差分 → ROI/排除区 → 连通域形状过滤
        │  位置静止验证（到达）+ 历史窗口确认（收走）状态机
        ▼  webhook (doorwatch_parcel_event)
Home Assistant
        ├─► notify.family_all      手机 App 推送（带图）
        └─► shell_command → Discord bot 推送（带图）
```

正式版 v1.2.6 在有同模式参照时，要求新增确认窗口内每帧得分比到达时高至少 0.6。靠块数增加判定时，面积还须至少增加 400 像素且增长 15%。完全重叠或很小的新增件可能漏报。

多包裹检测按昼夜分别保存已确认的变化面积和块数（`pile_by_mode`）。感应灯熄灭后会沿用此前的夜视参照。新增包裹在切换后默认暂停 150 秒，再采集至少 90 秒的稳定画面。收走判定可在暂停期间累计清晰、无变化块且得分低于到达阈值 30% 的空帧，暂停结束后才允许发出通知。若某种模式没有可用参照，首次稳定画面仅用于建立参照。

状态机对「到达」和「收走」分别防抖；「收走」额外要求历史窗口内有足够多的可用帧、跨越一定时长，且近期没有昼夜模式切换，满足条件才触发，解决了门口感应灯熄灭导致夜视切换误报的问题。

## 目录结构

```
package_watch_ha/
├── README.md                     本说明（项目介绍 + 部署 + 安全）
├── HANDOFF.md                    ⭐ 交接文档（换 agent/接手必读：拓扑、文件位置、凭据、部署与同步命令）
├── CHANGELOG.md                  变更日志（语义化版本）
├── .gitignore                    排除凭据、状态、日志、图片、缓存
├── .gitattributes                统一 LF 换行
├── config.example.json           doorwatch 配置模板（内网 IP 用占位符）
├── doorwatch.py                  检测主程序（在软路由容器里跑）
├── ha/
│   ├── configuration.yaml.example  HA 配置片段（shell_command / 通知组）
│   └── automations.yaml.example    HA 自动化（抓帧 + webhook 事件推送）
└── discord/
    ├── discord_notify.py          Discord 推送（Python 标准库，无第三方依赖）
    ├── discord_notify.sh          wrapper：定位 python3 并调用主脚本
    └── config.example.json        推送配置模板（频道 ID / token 占位）
```

## 部署步骤

### 1. 准备摄像头与抓帧
1. 摄像头接入群晖 Surveillance Station，拿到 RTSP 流。
2. 在 HA 里配置对应摄像头实体；`automations.yaml.example` 里用的是每 30 秒 `camera.snapshot` 写到 `/config/www/door_watch.jpg`。
3. 把示例自动化并入你的 `/config/automations.yaml`。

### 2. doorwatch 检测服务（软路由）
1. 复制 `config.example.json` 为 `config.json`，按实际填写（重点是 `ha_host`、`ha_www`、ROI 多边形、排除区）。
2. RTSP 地址通过环境变量 `DOORCAM_RTSP` 传入（**不要写进 config.json 提交**）。
3. 准备能 SSH 到 HA 的私钥，容器挂载到 `/app/.ssh/ha_key`，用于读取抓帧图片。
4. 用 Python 3 + `opencv-python` / `numpy` / `imageio-ffmpeg` / `paramiko` 运行 `doorwatch.py`（建议容器化，`--network host`）。
5. 服务暴露 `/state`、`/snapshot.jpg`、`/debug.jpg`，便于检查判定状态。

### 3. HA 事件与通知
1. `configuration.yaml.example` 里的 `shell_command.discord_notify`、`notify` 组按实际情况并入 `/config/configuration.yaml`。
2. `automations.yaml.example` 里的 webhook 自动化会在事件为 `arrived` / `taken` 时推送；静音开关 `input_boolean.door_package_mute` 打开时不推送。

### 4. Discord 推送
1. Discord 开发者后台建应用 → Bot，拿到 token；把 bot 邀请进服务器，授予目标频道的「发送消息 / 附加文件」权限。
2. 把 `discord/` 两个脚本放到 HA 的 `/config/scripts/`（`chmod 755`）。
3. 复制 `discord/config.example.json` 为 `config.json`，填 `channel_id`；token 推荐放 `/config/.discord_token`（`chmod 600`）并在 config 里设 `token_file`。
4. 测试：`/config/scripts/discord_notify.sh "测试" "链路自检"`。

embed 颜色：到达=绿 `0x2ECC71`，收走=蓝 `0x3498DB`，默认=橙 `0xE67E22`。推送结果写入日志（默认 `/config/.discord_notify.log`），不记录 token。

## 安全须知

- 仓库**不含**任何真实 token、私钥、摄像头密码、真实内网 IP 或频道 ID；这些全部通过示例占位符 + 本地 `config.json`（已被 gitignore）提供。
- 提交前请确认没有把 `config.json`、`.discord_token`、`ha_key` 或基准/抓帧图片（可能含家庭画面）加进版本库。
- 摄像头 RTSP 凭据用环境变量注入，切勿硬编码。
- token 若担心泄露，在 Discord 后台 Reset 后更新本地 token 文件即可，无需改代码。

## 主要配置说明（config.example.json）

| 字段 | 含义 |
|---|---|
| `ha_host` / `ha_ssh_port` / `ha_www` | HA 地址、SSH 端口、抓帧目录 |
| `grab_interval_s` | 抓帧间隔（秒） |
| `roi_polygon` / `exclude_rects` / `weight_zones` | 检测区域、常年不动物体排除区、重点加权区（归一化坐标） |
| `diff_threshold` / `min_area` / `min_extent` | 差分灵敏度与变化块形状过滤 |
| `candidate_score` / `n_present` / `n_absent` | 判定为有/无包裹的分数阈值与连续帧数 |
| `mode_freeze_s` | 昼夜模式切换后的冻结时长 |
| `arrived_lookback_s` / `arrived_min_cand` / `arrived_max_drift` / `arrived_min_span_s` | 到达判定的历史窗口、最少候选帧数、中心点最大漂移（px）、最小时间跨度 —— 用"位置静止"验证物体是真包裹而非路过的人 |
| `more_window_s` / `more_min_samples` / `more_min_ratio` / `more_min_abs_area` / `more_min_blob_gain` / `more_max_samples` | 多包裹判定：面积跟踪窗口、最少样本数、面积增大比例阈值、绝对增量阈值（px）、块数增益阈值、样本缓冲上限 —— 面积与块数两信号互补，覆盖平摊与叠放两种新增包裹 |
| `taken_lookback_s` / `taken_min_usable` / `taken_min_span_s` / `taken_day_proof` | 收走判定的历史窗口、连续空帧数、跨度、彩色帧数（升级时设为 0，允许纯夜视） |
| `sill_zone` | 时间戳下方的门槛小件特例。480×270 下要求至少 260 像素、得分 0.36、高度 12 像素，并检查轮廓填充率和宽高比。其他机位可省略。 |
| `small_min_score` / `small_min_area` | 总分至少 1.0 且最大变化块至少 400 像素，填充率至少 42%，宽高比 0.5～2。仍需连续静止确认 |
| `night_hold_score` | 夜视下仍有有效变化块且得分 ≥ 1.0 时暂停收走判定 |
| `exclude_polygons` | 归一化顶点坐标，示例遮住左侧门框，其他机位需按现场调整 |
| `more_min_samples` / `more_min_span_s` | 新增包裹至少 4 帧、90 秒。块数一致、面积最大值不超过最小值的 1.35 倍、最大块中心稳定 |
| `history_max_frames` | 历史缓冲上限 |

## 版本管理与变更约定

- 版本号遵循语义化版本（SemVer）：`主版本.次版本.修订号`。
- 每次功能改动请先更新 `CHANGELOG.md` 的 `[Unreleased]` 段落，再随代码一起提交；发布时把该段落归入新版本并打 Git tag（如 `v1.0.1`）。
- 每条版本记录末尾附「开发信息」字段：`Agent`（执行开发的智能体，如 WorkBuddy）与 `Model`（所用大模型，按会话实际情况大致记录即可）。
- 本仓库与实际运行环境分离：仓库只提交代码与脱敏示例，真实 `config.json`、token、私钥、抓帧图片一律不入库。

## 声明：Vibe Coding

> 本项目由人提出需求与验收，借助 AI 辅助（vibe coding）完成设计与实现，过程中人参与关键决策与测试确认。代码以实用、可维护、无外部依赖泄漏为目标，仅供个人/家庭场景参考使用，不提供任何担保。

「Vibe coding」指以自然语言描述意图、由 AI 生成与迭代代码、人负责审阅与把关的协作式开发方式。本项目即为这种方式的产物：需求沟通、架构取舍、排错与文档均由人与 AI 协作完成。若你基于本项目二次开发，请自行评估安全性并妥善保管自己的凭据。

## v1.3.0-rc.1 双逻辑试跑

正式判定和通知仍由 v1.2.5 负责。独立容器 doorwatch-shadow130 只读挂载 /app，使用已有 RTSP 配置每 10 秒抓一张图，/trial/comparison.jsonl 记录双方状态、正式事件序号及时间、试验判定、得分和耗时，不存图。试验从 /trial/start 起计 72 小时，连续失败 12 次提前退出，不会自动接管推送。可用 docker stop doorwatch-shadow130 提前停止。

试验容器内运行 /app/.venv/bin/python -B /app/replay_shadow.py 可离线检查模拟序列。对比时按正式事件的 live_ts 去重，勿将磁盘状态的读取时间当作通知时间。action 为 arrived、more、taken 时表示试验版判定事件。两路图源和采样时刻不同，存在偏差。需对照实际放置和取走记录复核漏报和误报，两版一致不能证明正确。
