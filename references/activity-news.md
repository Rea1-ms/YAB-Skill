# 活动公告与支持核对

用于按区服查询蔚蓝档案的剧情活动与复刻，并核对 YAB（项目脚本）的支持情况。检查范围按当次要求确定；定时活动核验同时对照上次结果和已登录区服画面。

## 公告来源

| 区服 | 查询顺序 |
| --- | --- |
| 国服 | 查 [官网活动列表接口](https://bluearchive-cn.com/api/news/list?pageIndex=1&pageNum=10&type=4) 的 `data.rows`（公告列表）。按公告编号请求 `https://bluearchive-cn.com/api/news/detail?id=<编号>`（公告正文接口），读 `data.news.content`（正文）。报告链接使用 `https://bluearchive-cn.com/news/<编号>`（官网公告页）。 |
| 国际服 | 先查 Nexon（发行商）的[活动公告](https://forum.nexon.com/bluearchive-en/board_list?board=3218)和[更新维护](https://forum.nexon.com/bluearchive-en/board_list?board=3217)。论坛超时、拒绝访问或只显示网页框架时，查 [Steam（游戏平台）官方公告源](https://api.steampowered.com/ISteamNews/GetNewsForApp/v2/?appid=3557620&count=20&maxlength=0&feeds=steam_community_announcements)。从 `appnews.newsitems`（公告列表）的 `contents`（正文）提取原帖链接。若转发仅有标题，正文日期标为未核实。 |
| 日服 | 先查[日服官网](https://bluearchive.jp/news)和[日服官方账号](https://x.com/Blue_ArchiveJP)。正文不可用时查[日服资料站](https://bluearchive.wikiru.jp/)的进行中和预定活动，优先使用活动页附的官方预告。只查到资料站时标明来源，预定和占位日期照实说明。 |
| 韩语界面 | 与国际服按同一排期核对，可对照 [Nexon（发行商）韩文公告](https://forum.nexon.com/bluearchive/)。韩语识别素材和实机验证状态单独记录。 |

用公告正文确认开放、结束和所在时区。将兑换截止与活动结束分开；只有维护公告或网页活动时，按公告实际类型记录。网页只返回空框架时，优先取上表的公告数据；本机命令行请求失败可用 Node.js（运行环境）的 `fetch`（网页请求接口）查询。来源仍不可用时，写明区服和未核实的字段。

## 游戏内核验

定时检查前先读取运行中的任务、等待下一项任务的调度及所绑定设备。目标设备被占用或状态不明时，报告配置与运行状态，等用户停止或确认。确认空闲后，使用现有连接核对已登录区服的主页入口、活动标题、日期和关卡页；缺登录或语言画面时注明缺口。

日服只报告可帮助预判的活动。国服和国际服按各自公告与画面确定上线时间。剧情关卡、网页活动、掉落加倍和商店兑换分别记录。游戏内确认更替后，更新当期默认值、对应语言素材与关卡数据，保留历史活动，运行 `--suite activity`（活动组）；活动未变时沿用现有配置。

## 项目支持状态

1. 按区服和官方活动名核对 `core/config/default_config.py`（默认配置）的 `current_game_activity`（当期活动），再用活动名或往期活动标识检查 `module/activities`（活动模块）、`src/explore_task_data/activities`（关卡数据）和 `src/images`（对应区服与语言的识别素材）。项目内路径从产品仓库根目录查找。
2. 说明当期已启用、有历史资料但尚未启用或缺少同区服素材。复刻额外核对入口和关卡变化，配置与素材的静态核对不等于已经实机验证。
3. 与上次结果对比，报告新公布、正式开启和时间变更。列出区服、活动名、起止时间、支持状态和公告链接；时间统一为北京时间或标注原时区。没有新增和来源未核实按实际结果分别写明。
