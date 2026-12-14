# HANDOFF.md — 交接文档（给下一个接手的 Agent 看）

> 目的：无论谁（人或 AI）接手本项目，读完本文档 + README + CHANGELOG 即可**不翻对话历史**继续工作。
> 当前维护基线：**v1.2.7**（30 秒采样，支持纯夜视收走判定）。

---

## 1. 一句话现状

门口摄像头 → HA 每 30s 抓帧 → 软路由 Docker 容器 `doorwatch` 差分判定「包裹到了 / 收走」→ webhook 回 HA → 手机 App + Discord 双路带图推送。**已上线运行中。**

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
| Discord 脚本 | HA `/config/scripts/discord_notify.{py,sh}` | 推送 |
| Discord token | HA `/config/.discord_token`（600） | 脚本读取 |
| Discord 配置 | HA `/config/scripts/config.json` | channel_id/token_file |

### 3.2 本地（工作区，Git 仓库）

- 仓库根：`C:\Users\DEC\WorkBuddy\spaces\2026_12_10_21-34-32\package_watch_ha\`
- **仓库只提交代码 + 脱敏示例**；真实 `config.json`、token、私钥、抓帧图一律不入库（`.gitignore` 已设防）。
- 父目录 `C:\Users\DEC\WorkBuddy\spaces\` 下还有**真实运行配置副本**：`doorwatch_config.json`、`ha_automations.yaml`、`ha_configuration.yaml`、`ha_ssh_key`（这些是部署用的真实文件，**不在 Git 仓库内**）。

## 4. 凭据都在哪（重要，勿泄露）

| 凭据 | 位置 | 用途 |
|---|---|---|
| 4 项密码源头 | `C:\Users\DEC\WorkBuddy\spaces\password.yaml`（**父目录**） | 键：`istoreos` / `HAssh` / `doorcam` / `discordbottoken` |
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
4. HA 侧若动自动化/配置，改 `ha_automations.yaml` 上传 `/config/automations.yaml` + 重启 Core。
5. 验证 `/state` 与 `docker logs`。

## 6. GitHub 同步流程（每次改动必做）

1. 同步代码到仓库 `package_watch_ha/`（注意：仓库目录与真实运行文件分离，别把真实 config 塞进来）。
2. 更新 `CHANGELOG.md`：改动先记 `[Unreleased]`；发布时归入新版本 + 每条附「开发信息」Agent/Model。
3. 版本号 SemVer 递增（功能→次版本如 v1.1.0，修复→修订如 v1.0.1），`git add -A && git commit && git tag -a vX.Y.Z`。
4. 推送：`git push origin main && git push origin vX.Y.Z`。
5. **Remote**：`https://github.com/decilem/package_watch_ha.git`（分支 main）。

## 7. 关键设计要点（改代码前先理解）

- **到达判定** `confirm_arrived(history, now)`：位置静止验证。窗口内 ≥4 帧候选 + 中心漂移 ≤24px + 跨度 ≥90s。参数：`arrived_*`。
- **多包裹判定** `confirm_more(area_samples, baseline, nb_baseline, now)`：present 状态下跟踪包裹堆，两个互补信号任一命中即触发（返回 `confirmed, new_baseline, new_nb_baseline, reason`）：
  - **面积增长**：`total_area` 峰值 ratio ≥1.6 且 +≥800px（平摊新包裹）；
  - **块数增长**：`blobs` 数量上升 ≥`more_min_blob_gain`（默认 1，叠放/靠放导致轮廓重排或新连通块）。
  参数：`more_*`；state 字段 `area_baseline` / `nb_baseline` / `area_samples`（样本为 `(ts, total_area, nblobs)`）。
- **收走判定** `confirm_taken(history, now)`：连续空置至少 120 秒，taken_day_proof=0，夜视有变化块且得分达到 night_hold_score 时中断。参数：`taken_*`。根因是 motion sensor 灯灭切夜视会让 score 从 2.5 掉到 1.4 跨阈值。
- **昼夜切换**：`sat_threshold=12` 判 day/night，切换后 `mode_freeze_s=150` 冻结。
- **状态机**：`absent ↔ present`，`event_min_interval_s=240` 冷却防重复推送。
- **抓帧频率**：30s（HA 自动化 `seconds: "/30"` 与 `grab_interval_s` 需同步，否则判定节奏错乱）。

## 8. 已知边界与待观察

- **纯差分不区分"包裹"与"其他新出现的静止物体"**（如新放的卷筒纸也算）。若要语义识别需上 VLM（软路由 NVMe 466G 已够装 Ollama，此前因 overlay 只有 2G 搁置）。
- 门口常年物（扫把等）靠 `exclude_rects` 排除；新增常年物需手动加排除区。
- 收走判定依赖"拿包裹的人触发 motion sensor 灯亮"，若未触发灯，收走会延迟到下次灯亮。
- 多包裹：`confirm_more` 用"面积增长 + 块数增长"两信号互补判断。面积覆盖平摊、块数覆盖叠放；
  但若新包裹**完全盖住**旧包裹且轮廓不超出旧边界，俯视图上两者均无变化，2D 差分无法检出
  （需深度/3D 或语义识别）。参数 `more_min_ratio` / `more_min_abs_area` / `more_min_blob_gain` 可调。
- 目前参数基于观察，若偶发误报/漏报可调 `arrived_max_drift` / `arrived_min_cand` / `candidate_score` / `more_*`。
