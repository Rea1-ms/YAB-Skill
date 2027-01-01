---
name: yab
description: >
  在 YAB（原 BAAS，blue_archive_auto_script，蔚蓝档案自动化脚本）中开发、排查、审查和测试，
  核对活动公告、复刻、周检与上游同步，处理设备、调度、识别、配置、商店、WebUI、通知、
  容器、Electron 发行、NSIS 安装器、工作区整理和本技能维护。普通游戏攻略及其他项目不适用。
---

# YAB

主开发分支 `dev`。从最接近的实现和实图入手；遇到旧问题，可按症状查相关提交、`docs/develop_doc/` 和已有回归。以下命令从产品仓库根目录执行。

## 发版要求

正式发版只能使用 Forgejo（构建服务）流水线为发行标签对应提交生成并校验通过的产物。本机打包仅用于验证，不上传到发行草稿、补传缺件或用于正式发布。流水线失败、产物不全或来源无法核实时，说明原因，修复后重跑流水线。详见[远程构建与发行草稿](references/desktop-packaging.md#远程构建与发行草稿)。

## 常用入口

| 任务 | 工具与位置 |
| --- | --- |
| 启动 | `uv sync --python 3.11`，`uv run python -m server --open`，默认本机 `22267`。无网页入口 `main.py`。远程访问用 `BAAS_WEBUI_TOKEN`。 |
| 活动周检与复刻 | [公告、接口与项目支持](references/activity-news.md)。先比三服日历，再核官方公告。按服比对 `current_game_activity`、`module/activities`、关卡和语言素材。游戏内确认更替后更新当期，保留历史。 |
| 实机周检 | 用 `device-lock` 管串号。在技能目录运行 `python -B scripts/weekly_scheduler.py --port 22267` 查看状态。已授权临停和恢复用 [weekly 上下文](references/activity-news.md#已授权周检的临停与恢复)。[工具源码](scripts/weekly_scheduler.py) · [隔离回归](scripts/test_weekly_scheduler.py)。 |
| 识别和回放 | `uv run python develop_tools/run_offline_tests.py --suite activity`。[截图、弹窗、关卡和识别回归](references/offline-regression.md)。 |
| 游戏任务与调度 | `module/<任务>.py` 的 `implement` → `core/Baas_thread.py` 的 `func_dict` → `core/config/default_config.py` 的 `EVENT_DEFAULT_CONFIG`。调度看 `core/scheduler.py`，完成动作看 `handle_then`。 |
| 设备、OCR、配置、商店和通知 | [架构参考](references/architecture.md)。配置模板在 `core/config/default_config.py`，用 `develop_tools/generate_dataclass_code.py` 生成字段。`static.json`、`switch.json` 启动时重建。 |
| WebUI | 先读项目 `docs/develop_doc/frontend.md`（前端开发规范）和 [前端开发](references/architecture.md#6-前端开发)。使用 Node.js 24（前端运行环境）。页面通过 `webapp/src/shared/api/api.ts` 调用后端，修改配置、面板或接口后重新生成类型。完整回归用 `pnpm -C webapp run verify:all`。 |
| 桌面和容器 | `uv run python -m server.frontend --force` 构建网页；`desktop/` 下 `pnpm start` 或 `pnpm run smoke`。见 [桌面发行、更新与安装器](references/desktop-packaging.md)、[容器部署](references/docker.md)。 |
| 选择性同步上游 | 对照 `dev`、未合入成果和 `pyproject.toml`。关于页使用上游完整提交号生成短链接，YAB 版本独立。见 [版本与配置](references/desktop-packaging.md#2-版本配置与品牌兼容)。 |

## 工作区与临时文件

临时文件放项目 `.cache/`。构建路径过长时用 `D:/Build/<任务>`，新建后报完整路径，留给用户清理。提交按功能和依赖分组，用 `fix:`、`feat:` 等前缀加中文说明，默认仅本地。

## 维护技能

在独立源 `D:/Files/Skills/YAB-Skill` 运行 `python -B scripts/sync_skill.py` 比对副本。合并有效差异后加 `--apply` 分发，再检查一致性。额外目标用 `--target`。见 [同步脚本](scripts/sync_skill.py) 和 [场景示例](references/skill-evals.md)。
