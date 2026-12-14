# HANDOFF.md — 交接文档（给下一个接手的 Agent 看）

> 目的：无论谁（人或 AI）接手本项目，读完本文档 + README + CHANGELOG 即可**不翻对话历史**继续工作。
> 当前维护基线：**v1.2.7**（30 秒采样，支持纯夜视收走判定）。

---

## 1. 一句话现状

门口摄像头 → HA 每 30s 抓帧 → 软路由 Docker 容器 `doorwatch` 差分判定「包裹到了 / 收走」→ webhook 回 HA → 手机 App + QQ 群双路带图推送。**已上线运行中。**

## 2. 运行环境拓扑（真实部署，非示例）

| 节点 | 地址 | 角色 | 说明 |
|---|---|---|---|
| Home Assistant | `10.0.0.88` | 抓帧 + 通知中心 | 树莓派，HA OS；前端端口 **80**（非 8123）；SSH 端口 **22** |
| 软路由 | `10.0.0.1` | 判定服务 | iStoreOS x86，Docker 容器 `doorwatch`（`--network host`，端口 8765） |
| 门口摄像头 | `10.0.0.188` | 取流源 | TP-Link IPC43AN，绑定群晖 Surveillance Station，HA 实体 `camera.ke_ting_tpcam_door` |
| 群晖 | `10.0.0.123` | Surveillance Station 录像/取流 | DS420+ |

## 3. 关键文件位置

### 3.1 远程（实际运行）

| 文件 | 位置 | 作用 |
|---|---|---|
| 判定主程序 | 软路由 `/overlay/upper/opt/doorwatch/doorwatch.py`（挂载到容器 `/app`） | 差分 + 状态机 |
| 判定配置 | 软路由 `/overlay/upper/opt/doorwatch/config.json` | 含真实 `ha_host=10.0.0.88` |
| 运行状态 | 软路由 `/overlay/upper/opt/doorwatch/state.json` | 状态机进度（含 history） |
| 昼夜基准 | 软路由 `/overlay/upper/opt/doorwatch/baselines/{day,night}.jpg` | 背景基准 |
| SSH 私钥(→HA) | 软路由 `/overlay/upper/opt/doorwatch/.ssh/` | 容器读图用 |
| HA 自动化 | HA `/config/automations.yaml` | 抓帧 + webhook 推送 |
| HA 配置 | HA `/config/configuration.yaml` | shell_command + notify 组 |
| 抓帧输出 | HA `/config/www/door_watch.jpg` | 每 30s 覆盖写 |
| 通知图片 | HA `/config/www/door_package_last.jpg` | 事件时覆盖写 |
| QQ 通知 | HA `/config/scripts/qq_notify.py`、`/config/.qq_notify.json`（600）、`/config/.qq_notify.log` | 包裹到达、收走与儿童房走动。shell_command.discord_notify 名字沿用，实际由 notify_router.sh 安装为 discord_notify.sh 分流。其他标题走 Discord |
| Discord 脚本 | HA `/config/scripts/discord_notify.{py,sh}` | 推送 |
| Discord token | HA `/config/.discord_token`（600） | 脚本读取 |
| Discord 配置 | HA `/config/scripts/config.json` | channel_id/token_file |

### 3.2 本地（工作区，Git 仓库）

- 仓库根：`C:\Users\DEC\WorkBuddy\spaces\2026_12_10_21-34-32\package_watch_ha\`
- **仓库只提交代码 + 脱敏示例**；真实 `config.json`、token、私钥、抓帧图一律不入库（`.gitignore` 已设防）。
- 工作区根目录还有**真实运行配置副本**：`doorwatch_config.json`、`ha_automations.yaml`、`ha_configuration.yaml`、`ha_ssh_key`（在工作区根目录，可能过时，禁止整份覆盖线上 HA 配置）。

## 4. 凭据都在哪（重要，勿泄露）

| 凭据 | 位置 | 用途 |
|---|---|---|
| 本机凭据源 | `C:\Users\DEC\WorkBuddy\spaces\password.yaml`（**父目录**） | 键：`istoreos` / `HAssh` / `doorcam` / `discordbottoken` |
| HA SSH 私钥 | 本机 `ha_ssh_key`（+HA 加载项已配公钥） | 我 SSH 进 HA |
| 软路由登录 | password.yaml 的 `istoreos`，**密码认证**（无密钥），用 plink/pscp 传密码 | 连软路由 |
| Discord token | password.yaml `discordbottoken` + HA `/config/.discord_token` | 推送 |

> ⚠️ 密码值永远不进日志、不进仓库、不硬编码。需要时从 `password.yaml` 读入 shell 变量。

## 5. 连接与部署命令（备忘）

### 连 HA（密钥认证）
```bash
ssh -i ha_ssh_key -o StrictHostKeyChecking=no -o UserKnownHostsFile=./.ha_known_hosts -p 22 root@10.0.0.88 '<cmd>'
```
- HA 前端端口是 **80**，Core API 用 `http://10.0.0.88/...`（不是 8123、也不是 SSH 容器里的 127.0.0.1）。
- 重启 Core：`curl -X POST -H "Authorization: Bearer $SUPERVISOR_TOKEN" http://supervisor/core/restart`（`ha core reload` 有时不生效，直接用 restart）。

### 连软路由（密码认证，PuTTY 工具）
```bash
export PW=$(grep '^istoreos:' ../password.yaml | cut -d: -f2- | tr -d '\r\n' | sed 's/^[[:space:]]*//')
echo "$PW" | plink -ssh -batch -pw "$(cat)" root@10.0.0.1 '<cmd>'
# 传文件用 pscp：
"/c/Program Files/PuTTY/pscp" -batch -pw "$PW" 本地文件 root@10.0.0.1:/overlay/upper/opt/doorwatch/
```
> ⚠️ 大 base64 内容别放 plink 命令行（会 Argument list too long），用 pscp 传文件。

### 改完判定代码后的标准流程
1. 本地改 `package_watch_ha/doorwatch.py`（或 config），语法/逻辑自测。
2. 同步真实配置副本（`doorwatch_config.json` 等）。
3. 软路由备份 + pscp 上传 + `docker restart doorwatch`。
4. HA 侧先读取并备份在线配置，保留儿童房联动。增量合并后 ha core check，按需要重载或安排重启。
5. 验证 `/state` 与 `docker logs`。

## 6. GitHub 同步流程（每次改动必做）

1. 同步代码到仓库 `package_watch_ha/`（注意：仓库目录与真实运行文件分离，别把真实 config 塞进来）。
2. 更新 `CHANGELOG.md`：改动先记 `[Unreleased]`；发布时归入新版本 + 每条附「开发信息」Agent/Model。
3. 版本号 SemVer 递增（功能→次版本如 v1.1.0，修复→修订如 v1.0.1），`git add -A && git commit && git tag -a vX.Y.Z`。
4. 推送：`git push origin main && git push origin vX.Y.Z`。
5. **Remote**：`https://github.com/decilem/package_watch_ha.git`（分支 main）。

## 7. 关键设计要点（改代码前先理解）

- **到达判定** `confirm_arrived(history, now)`：位置静止验证。窗口内 ≥4 帧候选 + 中心漂移 ≤24px + 跨度 ≥90s。参数：`arrived_*`。
- 新增包裹按昼夜分别记住 pile_by_mode、score_by_mode。取至少 4 帧、跨度 ≥90 秒的稳定窗口，按最小面积判定。面积增长 ≥60% 且 ≥800 px，或轮廓数增加且面积增长 ≥15% 和 ≥400 px。有得分参照时还要求每帧提高至少 0.6。240 秒冷却用于到达和追加，不阻止收走。
- 收走默认允许纯夜视，连续 ≥5 个空帧、跨度 ≥120 秒。模式切换后冻结 150 秒，可靠空帧可同时累计。未验证的旧版占用只静默纠正。
- 采样 30 秒。小件与门槛区域有特殊判断。差分法可能漏掉完全重叠的新增件，也可能将其他静物误认成包裹。

## 8. 2026-12-14 现场记录和待办

- 12 月 13 日 14:12 三件同时投递，14:19 轮廓分裂误报，v1.2.6 增加面积和得分约束。14 日 16:16 门槛小件两版均漏检。v1.2.7 缩小遮罩并增加 sill_zone，当日 16:37:51 补报，QQ 图片成功，17:41:21 已收走。
- 14 日 16:43 摄像头 timeOSD 已由左上移至右下，ONVIF 自定义坐标 (0.05,-0.86)，相机直连和 HA 抓帧均已核对。未改程序版本。工作区 .timeOSD.before.xml 是原设置，.osd.py 和 .move_osd.py 是本机辅助脚本。旧背景和遮罩尚保留。后续确认门口空置后，分别采集真实昼夜空背景，备份并离线验证新旧遮罩与基准，再考虑 v1.2.8。不可将有包裹画面学为背景。
- 并行试验容器 doorwatch-shadow130 从 12 月 12 日 20:56:52 起运行 72 小时，预计 15 日 20:57 停止，连续失败 12 次可提前退出。只读直连 RTSP，每 10 秒采样，无通知。日志在软路由 /overlay/upper/opt/doorwatch/trial130/comparison.jsonl。按 seq 去重，用 live_ts 对齐 action 为 arrived/more/taken 的记录。正式版期间有升级，试验进程仍使用启动时加载的代码；不要直接重启覆盖对照条件。
- 截至 14 日 16:32，粗配对 12 次中试验版 11 次更早，但存在分歧。复核 13 日 11:38、14 日 14:50、16:16 等样本。不要当成准确率或自动切换依据。试验结束后需另行分析。
- 关联项目 night_watch_ha 是本地独立仓库，依赖此项目的 Python 环境及 HA 通知路由。旧模板不是完整生产配置。
