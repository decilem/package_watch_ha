# Changelog

本文件记录本项目所有值得注意的变更。

格式参考 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [语义化版本 Semantic Versioning](https://semver.org/lang/zh-CN/spec/v2.0.0.html)。

每个版本记录末尾附「开发信息」：`Agent`（执行开发的智能体）与 `Model`（所用大模型，
按会话实际情况记录，大致即可）。新增/调整此元数据约定时同步更新 README 的版本管理章节。

## [Unreleased]

### Changed
- `CHANGELOG.md` 增加 `Agent` / `Model` 开发信息字段，用于记录每次变更由哪个智能体、哪个模型完成。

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
