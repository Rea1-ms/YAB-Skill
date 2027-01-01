# 活动公告与支持核对

用于按区服查询蔚蓝档案的剧情活动与复刻，并核对 YAB（项目脚本）的支持情况。检查范围按当次要求确定；定时活动核验同时对照上次结果和已登录区服画面。

## 周检先查三服日历

活动日历统一从 `D:/Files/Python/starrailassistant-top`（星铁助手资料站仓库）核对。以下命令从该仓库根目录执行。

1. 运行 `node scripts/check-stale-activity.mjs`（检查已有日历是否过期），查看蔚蓝档案三服结果。未过期也可能漏掉新公告。
2. 用 `node scripts/gen-ba-activity.mjs --out-dir <本次临时目录>`（从游戏资料站生成三服日历）获取最新排期。逐服对比生成结果、仓库 `public/api/v1/activity/` 下的文件和线上数据，区分源数据差异与尚未上线的更新。

周检只做比对，不覆盖正式数据。`--out-dir`（输出目录）只改变文件位置，配置了对象存储时脚本仍会上传配图。只读核对时，将这份独立脚本放在本次临时目录的 `scripts/` 下运行，确保临时目录没有 `.env`（环境配置），并在子进程中移除 `R2_*`（对象存储环境变量）。脚本运行失败时注明原因，继续核对线上日历和官方公告。

读取 `https://starrailassistant.top/api/v1/activity/ba-{cn,global,jp}.json`（分别替换为国服、国际服、日服标识）。按北京时间对照各服上次成功记录，用名称、开始时间和期次区分同名多轮活动。对照 `webapp/src/features/runtime/game.ts`（已核实排期和名称对应关系），标出新增、复刻、改期、消失和临近截止项。日服只作预告参考。

三服日历由资料站整理，可能过滤网页活动、合并同名同期开启的条目或把结束时间写到分钟末。每服仍查下列官方公告增量和进行中活动的更正，分别核对维护后实开、关卡、领奖和兑换。日历缺项、为空、过期或请求失败时直接查官方来源，不能据此判定活动结束或没有变化。记录分服来源、核查时间和未核实项，证据不足时保留上次成功记录。

## 公告来源

| 区服 | 查询顺序 |
| --- | --- |
| 国服 | 查 [官网活动列表接口](https://bluearchive-cn.com/api/news/list?pageIndex=1&pageNum=10&type=4) 的 `data.rows`（公告列表），另查 `type=2` 的维护说明和日程笔记、`type=3` 的掉落预告。按公告编号请求 `https://bluearchive-cn.com/api/news/detail?id=<编号>`，读 `data.news.content`（正文）。报告链接使用 `https://bluearchive-cn.com/news/<编号>`（官网公告页）。 |
| 国际服 | 先查 Nexon（发行商）的[活动公告](https://forum.nexon.com/bluearchive-en/board_list?board=3218)和[更新维护](https://forum.nexon.com/bluearchive-en/board_list?board=3217)。列表缺项或只显示框架时，查[论坛最新消息](https://forum.nexon.com/bluearchive-en/main)或 [Steam（游戏平台）官方公告源](https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=3557620&count=20&maxlength=0&feeds=steam_community_announcements)，从 `appnews.newsitems` 的 `contents` 提取原帖链接。 |
| 日服 | 先查[日服官网](https://bluearchive.jp/news)和[日服官方账号](https://x.com/Blue_ArchiveJP)。正文不可用时查[日服资料站](https://bluearchive.wikiru.jp/)的进行中和预定活动，优先使用活动页附的官方预告。只查到资料站时标明来源，预定和占位日期照实说明。 |
| 韩语界面 | 与国际服按同一排期核对，可对照 [Nexon（发行商）韩文公告](https://forum.nexon.com/bluearchive/)。韩语识别素材和实机验证状态单独记录。 |

论坛原帖只有摘要或转载仅有标题时，取原帖链接中 `thread` 的值，请求 `https://forum.nexon.com/api/v1/thread/<编号>`（公开公告正文）。核对 `boardId`、`threadId` 和 `title` 与原帖一致，读 `content`，不要用 `summary` 代替正文。保留表格行和单元格的对应关系，逐项核对活动时间、兑换期限和加倍日程；按原时区换算，注意跨日、跨年。报告链接用原帖。

本机命令行请求失败可用 Node.js（运行环境）的 `fetch`（网页请求接口）查询。正文仍不可用或资料站列表与详情冲突时，列出未核实项，不猜日期。

## 游戏内核验

日服只报告可帮助预判的活动。国服和国际服分清预加载、复刻、常驻回顾和已开放关卡。网页联动、登录赠礼、各类掉落及经验加倍、商店兑换分别记录。游戏内确认更替后，更新当期默认值、对应语言素材与关卡数据，保留历史活动，运行 `--suite activity`（活动组）；未确认更替时保留配置，明确提示已过期的默认值不能当作当期支持。

实机看已登录区服的主页入口、活动标题、日期和关卡页。收尾设为「关闭游戏」时，调度停稳后可能已回到桌面。缺登录、黑屏或前台不对就结束实机部分，继续公告和离线检查。

### 已授权周检的临停与恢复

`device-lock` 管串号互斥，`weekly_scheduler.py` 管 YAB 调度。上轮中断时，先对照 `~/.cache/yab-weekly/` 的请求记录和当前状态核实待恢复项。旧记录不作重放。

在技能的 `scripts/` 下用装有 `websockets>=15` 的 Python 运行 `python -B weekly_scheduler.py --port 22267`，只读列出配置。端口取实际服务，按配置目录、绑定和本次运行设备定位目标。新服务提供 `runtime_device` 和 `run_id`，旧服务由工具核对本轮连续日志。

持锁后在同一连接里做限时页面核验，每步使用 `check()` 返回的地址：

```python
from weekly_scheduler import weekly

with weekly(profile=profile_dir, device=device_address, port=service_port,
            authorized=weekly_authorized) as check:
    verify_screen(check())
```

工具会等在途任务自然结束，检查空队列、收尾、到期和其他占用。只临停已授权且正在等待的调度；原停和单次结束保持停用。临停后在设备锁登记暂停并续租。离开上下文即复查恢复，仅恢复本轮停掉且仍归本轮的调度。核实新运行状态后清标释锁，再做适配。接管、断线或恢复不明时保留记录和暂停标记，只读核实并报告。

调试工具本身时，从产品仓库根目录把仓库根加入 `PYTHONPATH`，运行技能的 `scripts/test_weekly_scheduler.py`。它用内存协议覆盖新旧服务、消息乱序、占用变更、到期、异常退出和恢复，不连接设备。

## 项目支持状态

1. 按区服和官方活动名核对 `core/config/default_config.py`（默认配置）的 `current_game_activity`（当期活动），再用活动名或往期活动标识检查 `module/activities`（活动模块）、`src/explore_task_data/activities`（关卡数据）和 `src/images`（对应区服与语言的识别素材）。项目内路径从产品仓库根目录查找。
2. 说明当期已启用、有历史资料但尚未启用或缺少同区服素材。复刻额外核对入口和关卡变化，配置与素材的静态核对不等于已经实机验证。
3. 与上次结果对比，报告新公布、正式开启和时间变更。列出区服、活动名、起止时间、支持状态和公告链接；时间统一为北京时间或标注原时区。没有新增和来源未核实按实际结果分别写明。
