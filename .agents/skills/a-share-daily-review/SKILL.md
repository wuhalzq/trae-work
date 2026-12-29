---
name: a-share-daily-review
description: 执行A股每日短线复盘自动化任务（含五类股票筛选图片推送、客观数据预取、情绪周期判定、题材生命周期跟踪、每日短线复盘PDF报告生成推送及Git同步）。当用户要求执行"每日复盘"、"A股复盘"或定时任务触发时调用。
---

# A股每日短线复盘任务（反重力省算力版 SOP）

仓库根目录：`/home/antigravity/wuhalzq/trae-work`（若存在 `/workspace/trae-work` 亦兼容）。
**核心原则**：输出的企业微信推送内容（5张选股/风格赚钱效应图 + 1份11章节完整PDF复盘报告）与原版 **100% 一致**，但通过 `market_data_prefetch.py` 脚本预取客观行情与本地同周历史，替代大量重复搜索，大幅节省 Token 与运行耗时。

---

## 第0步：环境检查与交易日确认

在仓库根目录执行：
```bash
bash setup.sh
```
- 若当日为周末或A股法定节假日休市（无当日新收盘数据），提示非交易日并结束任务，避免重复推送上一交易日报告。
- 确定复盘基准日期 `YYYYMMDD`（北京时间交易日 15:05 后取当天，凌晨运行取上一交易日）。

---

## 任务一：股票筛选图片生成与推送（5+3张图）

执行优化后的选股脚本（内部已合并涨停池、实时行情与70日K线缓存，并自动落盘 `screener_cache_YYYYMMDD.json` 供任务二复用），并追加运行主线高辨识度候选池 & 核心锚点 & 容量核心脚本：
```bash
python3 stock_images/daily_stock_screener.py
python3 stock_images/mainline_pool_screener.py
```
- 自动生成并推送企业微信（共 8 张图）：
  - 原版 5 张：`连板_YYYYMMDD.png`、`回调_YYYYMMDD.png`、`断板_YYYYMMDD.png`、`N字反包_YYYYMMDD.png`、`风格赚钱效应_YYYYMMDD.png`
  - 新增第 6 张：`主线辨识度候选池_YYYYMMDD.png`（★主线未退潮 + 前排高辨识度 + 断板承接/10日线低吸/企稳二波三大模式）
  - 新增第 7 张：`主线核心锚点_YYYYMMDD.png`（最强 3 大主线 × 每主线 5 只绝对主板核心锚点，极简5列纯表格）
  - 新增第 8 张：`容量核心首分歧_YYYYMMDD.png`（周期择时 + Top3主线12~65亿容量核心首分歧/冰点卡位，自动高亮 `★双模式交叉` 与近异动红线提示）

---

## 任务二：每日短线复盘 PDF 报告（只推送 PDF 文件）

### 第1步：运行客观数据预取与上下文压缩脚本（省算力关键！）

```bash
python3 stock_images/market_data_prefetch.py YYYYMMDD
```
读取生成的 `stock_images/prefetch_YYYYMMDD.json`（不要直接全量读取 60KB+ 的 `theme_tracking.json` 归档区）。该快照已包含：
- `index_table_ready`：六大指数收盘、涨跌幅、成交额及两市合计成交额
- `market_breadth` / `screener_sentiment` / `zt_structure`：涨跌家数、非ST涨停数、跌停数、炸板数、封板率、连板高度、晋级率、涨停最集中行业、连板梯队明细、昨日连板今日断板名单
- `concept_top15` / `concept_bottom8`：概念板块涨跌幅排行（替代"板块涨幅排名"搜索）
- `industry_inflow_top8` / `industry_outflow_top5`：行业主力资金净流入/净流出排行
- `this_week_history`：从本地 `report_data_*.json` 自动提取的本周前序交易日 `cycle_week` 与 `week_reflection`（无需重新搜索本周前几天的数据！）
- `active_theme_pool`：在池活跃题材及 `deadline_alert` 到期墓碑提醒

> **网络降级兜底**：若 `prefetch_YYYYMMDD.json` 中 `api_online` 为 `false`（例如未开启 Turbo 出站网络），则改用 `google_search` 批量搜索当日指数收盘、涨跌停情绪指标与板块排行。

### 第2步：并行定向联网搜索（仅补齐定性催化与晚间消息，控制在 2~3 轮并行 `google_search`）

利用 `google_search` 一次性传入多个查询词（并行批量查询，避免逐条串行浪费轮次）：
1. **今日热点催化与回溯题材表现**：
   - 结合 `concept_top15`、`zt_structure.top_zt_industries` 与 `active_theme_pool`，搜索今日 Top5 热点题材的催化逻辑与核心龙头表现，以及前 1~3 日强势题材今日是**延续 / 分化 / 退潮 / 反包二波**。
   - **主板核心标的过滤**：`quick` 核心标的重点关注主板（`600/601/603/000/001/002` 开头），排除 `688/300/北交所`（行业/题材描述中可客观提及20cm弹性先锋，但主板接力锚点须明确）。
2. **资金细节与晚间消息面**：
   - 搜索 `"YYYY年MM月DD日 A股 收评 北向成交 龙虎榜 主力资金"`
   - 搜索盘后政策催化与利空公告：`"YYYY年MM月DD日 证监会 央行 发改委 工信部 盘后 政策 减持 立案"`
3. **本周缺失日期与未来两周日历**：
   - 若 `this_week_history.prior_cycle_week` 缺少本周早些交易日，仅定向补搜缺失日数据；
   - 搜索未来两周重大财经日历（会议/宏观数据/解禁/财报/发射/IPO）填入 `calendar`。

### 第3步：情绪周期判定标准（必做）

严格对照以下标准判定 `cycle_current`，并在 `prior_cycle_week` 基础上追加今日行组成 `cycle_week`，填写 `cycle_judgment` 与 `cycle_watch`：
- **冰点期**：涨停 < 50只，连板 <= 2板，跌停 > 涨停，炸板率高
- **启动期**：涨停 60-80只，连板突破 3-4板，主线未明确
- **发酵期**：涨停 80-120只，连板 4-5板，梯队成型
- **高潮期**：涨停 120+只，连板 6-8板+，封板率 80%+
- **分歧/退潮初期**：涨停持续减少，龙头首次断板，炸板增多
- **退潮深化期**：涨停 < 80只，连板高度持续压缩，跌停激增
- **退潮期末期**：涨停持续降，5/10日线破位，亏钱效应扩散

### 第4步：写入 JSON 文件并生成推送 PDF（省 Token 文件模式）

将复盘数据直接写入 `report_data_YYYYMMDD.json`（**不要**在 bash 命令行里拼超长 JSON 字符串；且使用 `mode_speed_current` 仅写第9行"当前"数据，`build_report.py` 会自动拼接前8行固定速查表，省去 ~600 输出 Token！）：

必填 JSON 字段清单：
- `date`: `"YYYY年MM月DD日 星期X"`
- `index`: `[["指数","收盘","涨跌幅","成交额"], ...]`（不含重复表头或含表头均可，`build_report.py` 自动去重）
- `market_summary`: 大盘概况详述
- `bx`: 北向资金 `[["方向","金额","说明"], ...]`（不含表头行）
- `zl`: 主力资金 `[["板块","净流入","代表个股"], ...]`（不含表头行）
- `qx`: 情绪指标 `[["指标","数值","解读"], ...]`（不含表头行）
- `qx_summary`: 情绪小结
- `cycle_current`: 当前情绪周期阶段判定及详细对照依据
- `cycle_week`: 本周情绪周期演进表，每行8列 `[日期, 涨停, 跌停, 连板高度, 封板率, 晋级率, 阶段判定, 标志事件]`（不含表头行）
- `cycle_judgment`: 当日判定信号表，每行3列 `[判定维度, 信号, 状态]`（不含表头行）
- `cycle_watch`: 下一步/下周观察信号文字说明
- `strong_sectors`: 强势板块表，每行5列 `[板块, 强度, 催化逻辑, 龙头个股, 表现]`（不含表头行）
- `ladder`: 连板梯队表，每行5列 `[层级, 个股, 连板数, 定位, 风险提示]`（不含表头行）
- `risk_sectors`: 退潮风险板块表，每行4列 `[板块, 状态, 代表个股, 回避原因]`（不含表头行）
- `theme_lifecycle`: 近10日主线题材生命周期表，每行7列 `[题材, 启动日, 当前阶段, 演变轨迹, 今日表现, 人气龙头, 操作提示]`（不含表头行）
- `themes`: 热点题材详情数组 `[{"title": "...", "logic": "...", "stocks": [["个股","代码","今日表现","定位"], ...]}]`（Top5热点）
- `bad_news`: 利空消息（`\n` 换行分隔）
- `good_news`: 政策催化（`\n` 换行分隔）
- `calendar`: 未来两周重大事项表 `[["日期","时间","事件","影响板块/关注点"], ...]`
- `features`: 今日核心特征（`\n` 换行分隔，含前日强势题材延续/分化/退潮及到期题材墓碑提示）
- `opportunities`: 机会方向（`\n` 换行分隔）
- `risks`: 风险提示（`\n` 换行分隔，含退潮题材风险）
- `strategy`: 操作策略（含2万本金仓位与风控底线）
- `quick`: 主板核心标的速览，每行4列 `[层级, 个股, 代码, 今日表现]`
- `mode_today`: 当日两模式操作建议，2行3列 `[["打板接力", "操作建议", "原因"], ["龙回头", "操作建议", "原因"]]`
- `mode_speed_current`: 速查表第9行动态行（7列）：`["当前", "根据今日实际数据填写", "打板操作", "打板仓位", "龙回头操作", "龙回头仓位", "2万本金参考"]`（`build_report.py` 自动合并前8行固定速查表，PDF 输出完整9行！）
- `week_reflection`: 本周复盘反思表，每行5列 `[日期, 周期阶段, 打板接力最优操作, 龙回头最优操作, 是否该操作]`（复用 `prior_week_reflection` 追加今日行）

执行生成并自动推送企业微信：
```bash
python3 stock_images/build_report.py report_data_YYYYMMDD.json YYYYMMDD
```
若脚本内自动推送失败，按终端输出的 `curl` 命令手动补推 PDF 文件。

---

## 第3步：更新题材池与 Git 同步

1. 按 `stock_images/theme_tracking.json` 顶部 `meta` 规则更新当日活跃题材状态、新增主线题材，将超过 `pool_deadline` 或触发加速退出的题材移入 `archive`。
2. 同步代码与复盘数据至 GitHub：
```bash
bash git_sync.sh "每日复盘更新 YYYYMMDD"
```
若任何步骤报错，输出完整错误日志以便排查。
