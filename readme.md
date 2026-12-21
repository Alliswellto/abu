### 数字资产交易与美股趋势观察

在项目根目录使用 Python 3.9 或更高版本启动交易台：

```bash
python3 -m abupy_ui.crypto
```

打开 [本地交易台](http://127.0.0.1:8876/)，点击顶部行情卡或图表左上角的品种菜单选择 BTC、ETH、SOL、XRP、DOGE、ADA，切换 OKX、Binance 或模拟账户的 Gate 行情，以及现货或 USDT 永续合约。BTC 和 ETH 支持站内手动下单。也可以选择币安 Alpha 的 Bitway（BTW/USDT）现货，或美光（MU）、英伟达（NVDA）、闪迪（SNDK）、特斯拉（TSLA）四只美股。美股来自 Yahoo Finance，以美元计价，按美东常规交易时段展示。休市时可查看最近交易日。Bitway 和股票报价每 30 秒刷新，页面显示行情来源与报价时间。

#### Mac 菜单栏报价

打开「ABU Quotes」默认显示 BTC 和 ETC（以太经典），行情来自 OKX 的 USDT 永续，点击菜单栏价格可切换 USDT 现货。菜单栏只读行情，不需要交易密钥。修改自选不会改变交易台下单范围或策略。

- 点击菜单栏价格，选择「搜索与管理自选」。输入代码、交易对或常用中文名，例如 `ETH`、`SOL/USDT`、`以太经典`。搜索范围为当前市场的 OKX USDT 交易对，永续合约的价格和现货价格分开显示。
- 勾选后立即保存。切换到「已选」可取消勾选或点「置顶」，至少保留一项。现货、永续各有独立的列表和顺序。「恢复 BTC 和 ETC」只重置当前市场。
- 默认每组最多显示 3 项，可改为 1 或 2 项。有多组时，每 12 秒轮播一次，打开菜单或管理窗口时暂停。可点击「下一组自选」手动切换，或取消勾选轮播。
- 每项价格旁可显示最近 9 根 K 线。点击价格展开当前组每项最多 30 根的图表、24 小时涨跌和本地报价时间。绿涨红跌，最后一根「形成中」的 K 线会跟随报价变化。周期可选 1 分钟、5 分钟、15 分钟和 1 小时，默认 5 分钟。取消勾选「菜单栏显示 K 线」只保留价格，展开后仍能看图。市场、周期和显示设置会保留到下次启动。

交易台运行时，菜单栏读取本机 8876 端口的公开行情推送，每秒更新显示。未收到新推送时，应用会改用 OKX 公开接口，约每 5 秒刷新。单个币种的报价超过 15 秒就显示为「—」。K 线来自 OKX 公开接口，约每 12 秒校准。若数据缺失、跨周期等待新蜡烛或校准超过 30 秒，图表会暂停显示。菜单中的「打开 ABU 交易台」需要本机交易台正在运行。

在 macOS 12 或以上，安装 Swift 命令行工具后，可从项目根目录重新构建并启动。先从菜单退出已运行的副本，以免看到两个报价项目。

```bash
abupy_ui/crypto/menubar/build.sh
open "abupy_ui/crypto/menubar/.build/ABU Quotes.app"
```

构建脚本会自动运行离线测试。联网时执行 `abupy_ui/crypto/menubar/Tests/live-check.sh` 可验证搜索列表、切换自选、实时报价、全部 K 线周期及浅色和深色绘图。若本机交易台也在运行，可加环境变量 `ABU_CHECK_LOOPBACK=1` 同时验证本地推送。生成的应用可以复制到个人的「应用程序」文件夹，不会自动添加登录项。

#### 快速复盘

- 顶部行情卡显示所选市场的价格、24 小时涨跌和近 1 小时走势。切换现货或永续时，图表和手动委托会同步切换。实盘面板的「填入最新价」仅复制当前报价，仍需预览和确认才能发送委托。
- 点击周期按钮，拖动图表查看较早的蜡烛，用加减按钮缩放。悬停可查看开高低收、成交量和均线。报价只在所属周期内更新形成中的蜡烛，成交量随交易所 K 线刷新。
- 图表下方的趋势描述使用最近 66 根已收盘 K 线。MA20 高于 MA60 且 MA60 高于 6 根前，显示「均线偏强」。相反排列显示「均线偏弱」。同时列出 ATR14 与收盘价之比。趋势描述不触发交易。
- 在默认图表上手动勾选「拦截」，点灰圈或选择时间，可核对形态、量能、均线、评分和未通过条件。拦截记录独立于获准信号和交易账本。灰圈的时间按蜡烛起点定位，详情标示收盘确认时间。

#### 查看 ABU 原版因子的判断

在「行情交易」选择 OKX、BTC 或 ETH、永续合约，在策略下拉框选「ABU 原版因子」。图表自动转到 30 分钟，退出时恢复原周期。点击多空三角看触发和确认理由，勾选「拦截」后点灰圈看过滤原因。图表读取公开行情，不需要交易所密钥。研究观察点不会发出委托，也不写入前向模拟账本。

原库在单独的 Python 环境运行。交易台将已收盘半小时线交给原版突破、双均线、MA、MACD、RSI、ATR14。双均线卖出死叉映射为空向观察。组合分数、确认条件、Ump 的输入特征和合约撮合由交易台适配，Ump 复用原库的四簇 GMM 聚类和否决函数。图表使用 2026 年 12 月 7 日之前完成的 158 笔训练样本，按图表内已收盘行情重新初始化。滚动窗口的预热和冷却起点与整段回放可能不同。

启用图表前，将下面的路径换成已安装原库依赖的 Python 解释器。本次验证环境为 Python 3.6.1、pandas 0.20.1、NumPy 1.12.1、scikit-learn 0.18.1。外层 python3 仍使用 3.9 或更高版本。未配置或环境不可用时，原版观察点停用，实验室和其他策略仍可用。

```bash
export ABU_LEGACY_PYTHON=/path/to/legacy/bin/python
python3 -m abupy_ui.crypto
```

#### 用策略实验室判断一次改动有没有帮助

打开[策略实验室](http://127.0.0.1:8876/#lab)，在顶部切换研究和回放区间。每段、每组都从 700 USDT 重新开始。实验室使用项目保存的历史数据报告，不会向任何交易账户发单。

- **[ETH 箱体突破和仓位复核](abupy_ui/crypto/reports/eth-box-study.md)** 对照新增交易、错过的核心单及按历史表现调整风险后的收益和回撤。
- **[ETH 增频与止盈执行复核](abupy_ui/crypto/reports/eth-opportunities-study.md)** 复盘 709 笔方案的成本，独立检查四类新信号，比较市价、限价与未成交补救。
- **[ETH 入场与分批止盈对照](abupy_ui/crypto/reports/eth-execution-study.md)** 只交易 ETH 永续，比较触价入场、回踩、按前高前低决定减仓和补充信号。支持逐笔 K 线和月度复盘，单列扣费收益、持仓回撤及收益集中度。
- **[ETH 与 BTC 单币复盘](abupy_ui/crypto/reports/spot-pressure-study.md)** 默认查看只做 ETH 的 700 U 账户，可切换 BTC 单币、两币择一和同时最多两币。报告列出每月盈亏、交易成本、持仓回撤和单笔明细。
- **入场对照**默认打开 OKX 63 天研究，包含六组触价方案。下方「逐笔复盘」默认选择顺势回踩，按「扣费后转亏或持平」可查看原 277 笔中有价差利润但没保住利润的 21 笔。切换方案可查看历史成本检验、手续费假设、各笔多空理由。卡片保留未拦截对照，筛选后的笔数和净额另列。未通过前序成本检验的方案在本次筛选模拟中空仓。详见[成本复核结果](abupy_ui/crypto/reports/entry-study.md)和[复核条件](abupy_ui/crypto/reports/entry-cost-plan.md)。
- **[持仓量与波段](http://127.0.0.1:8876/?study=cycle#lab)** 回放 BTC 和 ETH 在币安的 USDT 永续。第一轮按增仓延续、减仓反转找机会。第二轮增加两币 48 小时同向条件。第三轮将多空分开，支持对比空单等收盘再回补和盘中触价回补。默认打开第四轮，用前三年表现为下一年筛选入场条件。第五轮探索加入成交量确认，并提供[跨年账户与季度盈亏](http://127.0.0.1:8876/?study=cycle&round=fifth&window=202526#lab)。可切换年份、对照不看持仓量的结果，并展开每笔交易查看信号依据、实际费用和退出原因。单独的 ABU 离场组检验改变退出规则后的结果。[试验方案](abupy_ui/crypto/reports/cycle-plan.md)和[完整复核](abupy_ui/crypto/reports/cycle-study.md)记录了选择过程与限制。
- **参考信号再判断**在「入场对照」中单独选择币安年份。回踩只产生候选点。两个模型分别判断同向、反向或放弃。展开「查看币安逐笔成交与理由」可核对当时的主动买卖量差和多空估值。报告中对所有时点逐次试单的方向诊断允许持仓重叠，不能相加为账户收益。详见[独立回放](abupy_ui/crypto/reports/flow-study.md)。
- **跨市场复核**比较趋势策略在两家交易所不同阶段的扣费表现，可勾选剔除各季最大盈利单。**入场时机**比较盘中触价和等待收盘。行情页的「盘中触价研究 · 5m」只显示原突破观察点，使用最近已收盘的 5 和 15 分钟线，不向真实或模拟账户发单。
- **ABU 原版因子**展示[原版因子与基准回放](abupy_ui/crypto/reports/abu-study.md)。逐层查看加指标、加主裁后的净额与回撤，并与上版小时突破、等额持有、空仓和两组随机对照比较。向下滚动可切换权益曲线、筛选逐笔成交和查看原版触发理由。主裁同组未盈利比例和胜出轮数都不能视为单笔胜率。
- **入场与退出**展示五组对照。先对比「上轮过滤」，再对比「入场和退出」，可以看到只改变仓位后的差异。移动光标或用方向键查看平仓权益。曲线按平仓时点更新，最大回撤还计入持仓期间的分钟估值。
- **主方案逐笔复盘**可按方向、盈亏和「超预算」筛选。展开一笔查看通道、成交量、小时波幅、计划止损和实际成交。0.75% 是按正常止损价计算的计划预算，跳空和资金费都可能增加亏损。
- **同一批入场**用固定持有 2、6、12 小时检查信号出现后的价格变化。只选后续有完整 12 小时的信号。允许样本重叠，不能将这些均值累加为组合回报。
- **成本过滤**保留上一轮的 BTC 和 ETH 永续原候选、成本过滤和按验证门槛放行的结果。详见[成本过滤对照](abupy_ui/crypto/reports/cost-study.md)。

[原版因子实验方案](abupy_ui/crypto/reports/abu-plan.md)以 2026 年 9 月 23 日至 10 月 11 日为初始训练段。每次复核只使用之前已完结的样本训练主裁。三段合计平仓 44 笔，净额相加为 −21.51 USDT。各段资金单独重置。最近一周原版组合亏损 24.11 USDT，同期等额持有盈利 15.93 USDT。未通过多空验证。

设好原版环境后，运行 `python3 -m abupy_ui.crypto.abu_study` 读取公开数据并打印报告。指定 `--output-dir` 可将报告和训练样本另存到新目录。指定 `--cache-dir` 时按顺序读取 `abu-factor-20261012-{BTC,ETH}.json`、`abu-swing-20261116-{BTC,ETH}.json`、`abu-cost-study-20261207-{BTC,ETH}.json` 和 `abu-swap-audit-20261214-{BTC,ETH}.json`，每个币单独一份，格式与 `contract_data` 的输出一致。前两组各含两日预热，后两组各含一日预热。实验室读取归档报告，图表会核对固定训练样本的校验值。

使用 `python3 -m abupy_ui.crypto.abu_study --extra START END` 可用图表固定的 158 笔训练样本检验后续数据。日期为 UTC 的 YYYY-MM-DD，起始日最早为 2026-12-15，结束日不含，须已结束。使用两日预热，指定输出目录时另存带日期的报告，不修改图表的训练样本。

#### 复现持仓量与波段

按上文设置原版 ABU 的 `ABU_LEGACY_PYTHON`。第一轮用 2024 年选参，第二轮参考了 2023 至 2025 年的结果。2026 年已看过第一轮结果，2022 年留作早期检验。每段年初两天预热，每个模拟账户独立从 700 USDT 开始。策略实验室直接读取保存的报告，不需要下载数据。

仅复跑时才需要以下命令。下载来源为[币安公开归档](https://github.com/binance/binance-public-data)，每个压缩包均核对 SHA-256。报价和资金费按月存放，持仓量按日存放。已备齐可直接运行最后一条。

```bash
for year in 2022 2023 2024 2025; do
  python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year "$year"
done
python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year 2026 --end-month 11
python3 -m abupy_ui.crypto.oi_archive --cache-dir /private/tmp/abu-um-archive --start 2022-01-01 --end 2026-12-01
python3 -m abupy_ui.crypto.cycle_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-cycle-review
```

每根 5 分钟线收盘后只读至少 5 分钟前的持仓量及对应价格。持仓量使用基础币数量，跳过所需端点缺测的机会。下一根 5 分钟线内触价成交，15 分钟 ATR14 参与止损和仓位计算。双币共用一笔资金，最大敞口 1 倍、计划风险 0.75%，另计手续费、滑点、价格取整与资金费。持仓量历史快照没有实际发布时间，报告另列参考数据滞后 15 分钟及提高模拟手续费时的表现。两种检验均独立重算。回放不会改变前向模拟账本或实盘下单逻辑。

#### 复现第三轮多空分开回放

打开[策略实验室](http://127.0.0.1:8876/?study=cycle#lab)，选择第三轮和「2026 年至 12 月 13 日 · 连续账户」，可比较每组各自从 700 USDT 开始的累计盈亏。展开交易可查看入场理由、费用与离场依据。连续账户保留跨月余额、持仓和冷却状态，不能再加上分段结果。时间按 UTC 计算。

多单结合双币方向、5 分钟 MA5、15 分钟 MA20 和 ATR14 判断强动量。空单沿用第二轮的入场条件，估算净利润达到一轮往返成本后启动保护。主组在后续 15 分钟收盘发现估算净利润降至零或以下时，于下一分钟开盘回补。追加的「盘中利润保护」组在启动时设好回补价，下一分钟起生效。该组参考了已经看过的历史表现，缺少独立检验。跳空和后续资金费可能使实际利润低于目标。详见[第三轮试验方案](abupy_ui/crypto/reports/refinement-plan.md)和[逐期结果](abupy_ui/crypto/reports/cycle-study.md)。

复跑时沿用上节的归档、原版 ABU 解释器和项目内已保存的前两轮报告。以下命令补齐 2021 年与 2026 年 12 月 1 至 13 日的数据，最后一条命令重新撮合五组，并校验旧区间内第二轮的成交与数据指纹。输出目录与交易台内置报告分开。

```bash
python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year 2021
python3 -m abupy_ui.crypto.oi_archive --cache-dir /private/tmp/abu-um-archive --start 2021-01-01 --end 2022-01-01 --symbols BTC
python3 -m abupy_ui.crypto.december_archive --cache-dir /private/tmp/abu-um-archive
python3 -m abupy_ui.crypto.oi_archive --cache-dir /private/tmp/abu-um-archive --start 2026-12-01 --end 2026-12-14
python3 -m abupy_ui.crypto.refinement_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-refinement-review
```

2021 年只有 BTC 提供全年持仓量，ETH 行情仅用于方向确认。读取当年的无表头分钟行情时保留首行。在 2021 年 1 月 1 日至 5 月 21 日 00:35 UTC 的 BTC 持仓量归档中，同一时间只允许一次内容完全一致的重复记录。12 月的分钟行情来自每日归档，资金费率来自币安公开接口，程序核对本次使用的响应摘要。12 月独立账户只用 11 月预热，12 月 1 日从空仓开始。

#### 复现第四轮滚动筛选与第五轮放量复核

[第四轮](http://127.0.0.1:8876/?study=cycle#lab)用 2022 至 2024 年筛选 2025 年的入场方式，再用 2023 至 2025 年筛选 2026 年的入场方式。评分逐年取四项中的最低净收益，分别是去掉最大盈利单、单边手续费提高到 0.15%、参考数据改为滞后 15 分钟、同分钟同类触价改为 ETH 优先。把三年最低净收益取平均，从三年累计多单至少 30 笔的候选中选最高分。实际复跑会逐笔核对第三轮盘中保护组。低波动突破获选两次，2026 年单独增费和延迟都出现小幅净亏损，未通过两年收益检验。详见[第四轮试验方案](abupy_ui/crypto/reports/rotation-plan.md)。

[第五轮](http://127.0.0.1:8876/?study=cycle&round=fifth&window=202526#lab)的「低波动突破放量」要求过去一小时的均量至少为此前 24 小时均量的两倍。另以过去 96 根已完成的 15 分钟线比较波动是回升还是偏低。年度账户从 700 U 独立开始。选择「跨年账户」可以在同一个 700 U 账户上检查 2025 年 1 月 3 日到 2026 年 12 月 13 日的连续资金曲线、季度净额及加费与延迟同时发生时的结果。展开「逐笔复盘」，选择对应组别查看每笔入场依据和成本。第四、五轮的 2020 和 2021 年只交易双币多单，不使用持仓量。第五轮是在看过历史数据后追加的探索，不改变第四轮评分和前向或实盘规则。详见[第五轮试验经过](abupy_ui/crypto/reports/confirmation-plan.md)和[五轮报告](abupy_ui/crypto/reports/cycle-study.md)。

沿用前面下载的行情及原版 ABU 解释器。补齐 2020 年归档后，两次回放都只读本机数据及项目已保存的前序研究，输出到不同目录。若已备齐归档，可跳过下载。2020 年和 2021 年的无表头分钟文件会严格验证第一行的起始时刻与字段。

```bash
python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year 2020
python3 -m abupy_ui.crypto.rotation_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-rotation-review
python3 -m abupy_ui.crypto.confirmation_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-confirmation-review
```

#### 第六轮 10 倍逐仓成交复核

[查看第六轮结果、规则和风险](abupy_ui/crypto/reports/execution-study.md)。沿用第五轮双币放量信号，只做多，分别测试入场过滤、分批后的止损、延后成交和模型过滤。该命令只读公开历史数据，模拟账户与实盘隔离。

在第五轮所用归档目录下增加 `markPriceKlines/` 子目录，放入[币安 USD-M 标记价归档](https://data.binance.vision/?prefix=data/futures/um/monthly/markPriceKlines/)的 BTCUSDT 和 ETHUSDT 一分钟 ZIP 与同名 `.CHECKSUM` 文件。覆盖 2020 年 1 月到 2026 年 12 月 13 日，末月或月包分钟不完整时补充对应日包。外层 Python 需要 NumPy、scikit-learn 和 threadpoolctl，因子沿用 `ABU_LEGACY_PYTHON`。结果写入指定目录的 `execution-study.json`，包含每次成交和各组汇总。

```bash
python3 -m abupy_ui.crypto.execution_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-execution-review
```

#### 第七轮按机会交易与开仓日历

[策略说明和回测结果](abupy_ui/crypto/reports/opportunity-study.md)包含双向放量突破、多窗口、急跌反弹和短线对照。开仓不设每日指标，频率在回放结束后按完整 UTC 自然日统计。沿用第六轮的离线数据、标记价和 ABU 解释器。只写入所选输出目录，不连接交易账户。

```bash
python3 -m abupy_ui.crypto.opportunity_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-opportunity-review
```

每个 `opportunity-年份.json` 的 `runs` 按仓位、策略和成交假设保存结果。`calendar.daily` 按窗口起点顺序列出每天的开仓数，分批退出不重复计数。`unavailable` 表示持仓期间缺少标记价，整组未核算。2025 至 2026 连续账户的文件名为 `opportunity-202526.json`。

#### 第八轮 ETH 成本和增量复核

[回测报告](abupy_ui/crypto/reports/eth-study.md)将原策略也曾持仓的时段和独立新增交易分开核算。单做 ETH、双币共享账户分别比较，持仓时段关系只用于事后复盘。数据和解释器沿用第七轮。

```bash
python3 -m abupy_ui.crypto.eth_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-eth-review
```

每个 `eth-年份.json` 内，`runs` 依次按仓位、币种范围和方案分组。`cases` 保存组合回放，`solo` 只回放补充信号。`differences` 中的 `added` 按开仓时间、币种和方向区分，`disjoint` 只统计持仓时间完全没有重叠的新交易。研究筛选 `passes` 要求正常和叠加压力下，单跑、增加交易、无重叠交易和账户增量四项扣费后均为正。此项只用于历史筛选，无法核验时不通过。工具不读取交易密钥或发送订单。

#### 第九轮逐笔退出和账户收益

[回测结果](abupy_ui/crypto/reports/returns-study.md)同时检验固定同一笔入场后如何退出，以及持仓延长对整个账户的影响。沿用第七轮的本地行情、标记价和 ABU 环境，只运行模拟。

```bash
python3 -m abupy_ui.crypto.returns_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-returns-review
```

`returns-trades.csv` 可直接比对原成交、锁定入场的逐笔对照和连续账户。连续账户未开仓时对应净额留空。每个 `returns-年份.json` 里，`fixed` 为固定上限，`sizing` 为复投与风险对照，`paired` 为同入场复盘，`eth72` 只改变 ETH 空单的最长持仓时间。开发期选优分数单独保存在 `scores.json`。2025、2026 年合并为 `202526`，连续账户中途不重置。

##### 月度收益和开仓频率

[实际仓位和开仓频率复核](abupy_ui/crypto/reports/position-frequency.md)按账户权益和保证金分别计算单笔回报，列出触价后的成交去向和持仓时长对照。

第九轮的命令还会在所选输出目录生成可离线打开的 `monthly.html` 和明细 `monthly.csv`。月报针对只延长 ETH 空单的 `eth72`，可比较固定 175 U 保证金上限与按权益 25% 复投，并切换正常、加费、下单延迟、行情参考滞后及三项压力叠加。月报不接触交易密钥。

- 「开仓频率与实际仓位」默认按每次开仓前权益的 25% 计算保证金上限。切换为 175 U 后，保证金占比会随账户权益变化。开仓名义价值等于开仓成交价乘数量，除以 10 得到保证金。单笔账户收益率和保证金收益率分别用开仓前权益和实际保证金作分母。
- 点选月份可查看触价、仓位占用、冷却、成交和逐笔盈亏。触价后成交按触价日期统计，实际开仓按成交日期统计，延后成交可能跨月。日均按所有自然日计算，约一笔只是比较目标，不会触发下单。
- `monthly-trades.csv` 每种条件和仓位方案下每笔只导出一次。毛价差减去滑点与取整、手续费，再加带符号的资金费净收入，得到净额。按成交价计算时，滑点已包含在价格里。跨月持仓按「当月贡献」核对网页月净额，避免重复加总整笔净额。
- 按 UTC 自然月划分，跨月持仓按月末最后一分钟的收盘标记价计入权益，已发生的手续费、减仓和资金费均计入当期。月收益率为该月权益变化除以期初权益。首尾不完整月份保留明细，排除在整月统计之外。
- 开仓次数只计入场，分批退出不重复计数。无开仓的日期可能仍有持仓。月内回撤以月初权益为起点，跨月回撤见全程统计。
- 模拟逐仓固定 10 倍、维持保证金率 0.4%，按分钟最不利标记价检查。持仓中缺标记价则相关组不可核验。实际强平会受到交易所、保证金模式和仓位档位影响。历史零强平不能保证未来安全。

#### 第十轮 · 止损与回撤复盘

[详细归因与结果](abupy_ui/crypto/reports/stop-study.md)对比不同止损、单笔预算和浮盈保护。沿用第九轮的原始归档和 ABU 环境，逐笔按最新权益的 25% 计算保证金上限，保留分批止盈。全程离线执行。

```bash
python3 -m abupy_ui.crypto.stop_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-stop-review
```

打开输出目录的 `stops.html`，切换正常或压力条件，选择方案及月份，查看初始止损、计划亏损、实际成交和最大回撤区间。逐笔账单在 `stop-trades.csv`。开发期评分在 `development.json`，最近连续账户在 `stops.json`。风险预算按开仓时可见信息估计，实际亏损仍可超出。

#### 第十一轮 · 波段高低点与止盈止损

[波段对照结果](abupy_ui/crypto/reports/pivot-study.md)按入场前已确认的 5 分钟、15 分钟高低点定位止损和首次减半价。沿用第十轮历史归档与 ABU 环境，只做本地模拟。

```bash
python3 -m abupy_ui.crypto.pivot_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-pivot-review
```

离线打开 `pivots.html` 查看两笔 ETH 的原始计划和当时已确认的结构点，可切换周期或展开后续行情。图表采用北京时间，账单按 UTC 导出。`pivot-entries.csv` 对每笔原交易分别记录两个周期的极值时间、确认时间、价位和原目标是否达成。`pivots.csv` 汇总各组表现，`pivots-年份.json` 包含逐笔和月度账单。

#### 第十二轮 · 多策略协同与逐笔复核

[组合报告](abupy_ui/crypto/reports/ensemble-study.md)对比预先定义的 16 组和追加的 4 组分场景方案。使用第十一轮的历史归档和原版 ABU 解释器，外层 Python 需要 NumPy、scikit-learn 和 threadpoolctl。全程离线模拟。

```bash
python3 -m abupy_ui.crypto.ensemble_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-ensemble-review
```

打开输出目录的 `ensemble.html`，选择「前推首选」「分场景候选」或「原策略」对比正常、延后成交与三重压力。点击月份筛选开仓，勾选「只看仓位、退出或入场有调整的交易」查看模型判断。前两种方案还会逐次撤销调整并重算后续交易。星号标记对最终净利影响最大的两次正向调整。

`ensemble.csv` 汇总连续账户，`ensemble-trades.csv` 导出成交、费用和判断依据。每组、每个成交条件均独立回放，不要跨组合累加净额。`ensemble-development.json` 保存逐年验证与排名，`ensemble.json` 保存完整复盘数据。没有改动实盘或前向模拟的下单逻辑。

#### ETH 七组实时模拟

[打开 ETH 实时模拟对照](http://127.0.0.1:8877/eth/)查看核心突破、三项合用、突破留仓、费差回踩、动态风险、突破后少减仓和急跌修复七份独立账本。每份从 700 U 起步，共用原币安后台的公开行情，只模拟 ETHUSDT 永续，BTC 仅作参照。每根 5 分钟线收盘检查一次，成交要等下一次有效报价，休眠或离线期间不会补单。交易台的「策略实验室」也提供入口。

[ETH 小时线与开仓频率复盘](abupy_ui/crypto/reports/eth-hourly-study.md) · [ETH 交易成本与入场复盘](abupy_ui/crypto/reports/eth-cost-study.md) · [单笔净额、留仓和交易频率](abupy_ui/crypto/reports/eth-turnover-study.md) · [费差回踩与三项合用的对照](abupy_ui/crypto/reports/eth-carry-study.md) · [原五组历史复核与运行说明](abupy_ui/crypto/reports/eth-forward-study.md) · [急跌修复的独立检验](abupy_ui/crypto/reports/eth-regime-study.md)

#### 币安 700 U 实时前向模拟

独立的[实时面板](http://127.0.0.1:8877/)跟踪第十二轮“分场景降仓与延长”（`noG`）候选。BTC、ETH 共用 700 USDT，只读取币安公开实时行情，在本地按后续新报价模拟成交。该账户与原 OKX 前向账本分开，不发送交易所委托。当前机器已安装登录启动及异常退出恢复的后台服务。

账户持久化、费用、运行方式和采样限制见[前向运行说明](abupy_ui/crypto/reports/binance-forward.md)。电脑须保持唤醒和联网；不补造暂停期间的历史成交。

#### 第十三轮 · 风险预算与增频

[研究报告](abupy_ui/crypto/reports/steady-study.md)和[方案说明](abupy_ui/crypto/reports/steady-plan.md)比较 2%、3% 计划风险与新增信号。沿用前面各轮的本地历史归档、未平仓量、标记价和 ABU 解释器，不接触交易账户。

```bash
python3 -m abupy_ui.crypto.steady_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-steady-review
```

打开输出目录下的 `steady.html`。点击风险对照表中的方案，切换成交条件、月份和信号类型，展开交易可查入场理由及费用。默认展示本轮测试的四窗口方案，是否通过研究条件在顶部标明。`steady.csv` 为各组汇总，`steady-trades.csv` 为逐笔账单，`steady.json` 和 `steady-年份.json` 分别保存近期与开发期结果。页面中的「只加 1 小时」指只增加该观察窗口的减仓反转信号，实际入场仍按 5 分钟线判断。

#### 复现入场与成本对照

实验室可直接读报告。重新生成时先配置前述原版环境，外层 Python 需要 scikit-learn 和 threadpoolctl，本次使用 scikit-learn 1.6.1。保留上述四组 OKX 缓存，指定币安官方月度行情和资金费归档所在目录。以下示例将报告另存到新目录。下载时核对每个 ZIP 的 SHA-256，已有归档可直接执行最后一条。

```bash
python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year 2024
python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year 2025
python3 -m abupy_ui.crypto.binance_archive --cache-dir /private/tmp/abu-um-archive --year 2026 --end-month 11
python3 -m abupy_ui.crypto.entry_study --cache-dir /private/tmp --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-entry-review
```

使用相同归档，运行 `python3 -m abupy_ui.crypto.flow_study --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-flow-review` 可独立生成主动成交复核。此回放只读取币安已有的压缩包，每个检验年份只使用前面的年份训练。

币安 2024、2025 年用于开发。2025 年验证模型只用 2024 年训练。2026 年复核使用两年合并训练，高低波动和其他市场下的表现可能不同。追加的拦截、跟随退出和降低费率场景在看到首次结果后设计。另可用 `python3 -m abupy_ui.crypto.validation_study --cache-dir /private/tmp --external-dir /private/tmp/abu-um-archive --output-dir /private/tmp/abu-validation-review` 生成跨市场研究，需要额外的 `abu-sanity-20260921-ETH.json`。

按[小时突破实验方案](abupy_ui/crypto/reports/swing-plan.md)回放时，该方案在三个双币窗口和一个 ETH 单币窗口均未盈利。ETH 单币复核与同一时段的双币组合共享 ETH 行情。详见[五组回放结果](abupy_ui/crypto/reports/swing-study.md)。新方案只用于研究，前向模拟仍使用原有双向验证规则。

在项目根目录运行 `python3 -m abupy_ui.crypto.swing_study` 或 `python3 -m abupy_ui.crypto.cost_study` 可读取公开行情并打印对应报告。添加 `--output-dir abupy_ui/crypto/reports` 可重新生成实验室数据。历史行情和已结算资金费的可用范围受数据源保留时间限制，研究会拒绝存在缺口的样本。

使用 `python3 -m abupy_ui.crypto.swing_study --extra START END` 可只复核本次方案确定后新出现的完整 UTC 自然日。将 START 和 END 替换为 YYYY-MM-DD 日期，起始日最早为 2026-12-15，结束日不含。附加报告默认打印到终端，使用输出目录时按日期另存。

#### 默认看盘与 90% 门槛

打开页面默认查看 OKX BTC/USDT 永续的 5 分钟图。「双向 90% 验证」分别核验开多与开空。只有在固定筛选期、校验期、最终独立区间达到扣费胜率、样本量、胜率下限与资金风控条件的方向，才放行该方向的图表候选信号。模拟成交另需空仓及信号之后的新报价，同一时间最多持有一仓。打开「验证明细」可以看到已平样本、费用后表现和验收范围。其他标的或周期显示未验证。

新版使用顺势回调后的再次突破，比较可解释评分与分别为多单、空单训练的逻辑回归筛选器。回放在信号收盘确认后以接下来一分钟的开盘价为成交参考，止盈与止损均按不利滑点和双边手续费计算。新的 700 USDT 前向模拟使用上述门槛，多空共用一笔资金。旧三因子账本封存于历史策略页，可查看最后采样时的权益和成交。可下载[多空独立验收报告](abupy_ui/crypto/reports/dual90-2026-10-11.md)，或在含 scikit-learn 的 Python 环境运行 `python3 -m abupy_ui.crypto.evaluate_dual` 复跑。

[BTC 与 ETH 永续合约成交复核](abupy_ui/crypto/reports/perpetual-2026-12-14.md)按交易所合约面值、张数、报价档距和已结算资金费回放。两个合约共用 700 USDT，最多一仓。在项目目录运行 `python3 -m abupy_ui.crypto.evaluate_perpetual --end 2026-12-14` 可复跑。

#### 看 K 线与多空理由

选择 K 线周期，例如 1 分钟、5 分钟、15 分钟、1 小时或 1 天。每根蜡烛代表所选周期的开盘、最高、最低和收盘价，选中蜡烛可以查看成交量。周期选项取决于行情源。价格图和信号列表中的方向标记都可点击，可查看当根 K 线的收盘时间、参考价与触发理由。[币安 K 线周期文档](https://developers.binance.com/en/docs/catalog/core-trading-spot-trading/api/rest-api/market)

历史复核选项中的「原三因子」策略以最近 20 根已收盘 K 线的高低点为突破阈值，同时检查 5 根和 20 根均线的方向、20 根均线的斜率，以及成交量是否达到此前 20 根的中位数。反向触发使用对称条件。持仓通过 10 根反向通道或相对入场价的 2 倍 ATR（14 根平均真实波幅）判断出场。每个周期都独立计算。现货历史模拟只开多，永续支持多空，美股提供美元行情和信号观察。

在图表的策略选择器中可以复核「成本过滤突破」或「顺势回调」对同一批 K 线的判定。前者在突破信号上加入成本门槛与 MA60 确认，后者在较长趋势下寻找重新穿越 MA5 的机会。点击标记可核对触发数值。这些历史策略共用已封存的三因子模拟记录作为对照。

#### 用 700 USDT 检验信号

- **历史回放**按当前图表的数据逐根推进，最近最多 250 根。信号由已收盘 K 线确认，模拟在下一根连续 K 线的开盘价计入滑点后成交。净值包含未平仓头寸的估值，胜率只统计扣费后盈利的已平仓交易。
- **前向模拟**使用一个独立的 700 USDT 账户，固定跟踪 OKX 的 BTC/USDT 永续合约和 5 分钟 K 线。服务运行期间即持续采样，浏览器可以关闭。只有信号被本机观察后到达的新鲜报价才可模拟成交。切换图表与刷新页面共用同一账本。重启服务后从 SQLite 恢复持仓和记录。
- 模拟假设为 1 倍敞口、每边 0.10% 手续费及 0.05% 不利滑点。历史图表策略和封存账本不含资金费。新版前向模拟按 OKX 合约面值、张数步长和报价精度处理，使用已结算费率和结算分钟标记开盘价估算[资金费](https://www.okx.com/help/perps-funding-fee-mechanism)。若资金费资料延迟，已触发的离场价会保留，结算后计入胜负。页面分别列出多单、空单的胜率与平仓笔数、净盈亏和最大回撤。前向记录只覆盖服务实际运行且收到有效行情的时段。
- [七日策略对照报告](abupy_ui/crypto/reports/2026-12-14.md)在相同行情和成本下对比三因子策略和单一突破。可在项目根目录运行 `python3 -m abupy_ui.crypto.evaluate_week --end 2026-12-14` 复跑，结束日期为 UTC 右开边界。

[两段各 28 天的策略复核](abupy_ui/crypto/reports/strategy-validation-2026-12-07.md)列出各组扣费收益、回撤、多空胜率和样本数。可运行 `python3 -m abupy_ui.crypto.validate_strategies --end 2026-12-07`，下载 OKX 历史并复跑。

#### 连接真实账户

行情无需凭证。要在本机连接交易账户，可以另开终端启动一个带凭证的实例：

```bash
python3 -m abupy_ui.crypto --connect okx binance --port 8878
```

只使用一家时，`--connect` 后只写 `okx` 或 `binance`。在终端提示中输入密钥后，打开 [带账户的交易台](http://127.0.0.1:8878/)。输入内容隐藏，凭证仅用于当前进程。若已有环境变量，服务直接读取以下变量：

| 交易所 | 变量 | 实盘支持 |
| --- | --- | --- |
| 欧易 OKX | `OKX_API_KEY`、`OKX_API_SECRET`、`OKX_API_PASSPHRASE` | 现货限价单、USDT 全仓永续限价单。永续数量单位为张。 |
| 币安 Binance | `BINANCE_API_KEY`、`BINANCE_API_SECRET`，使用 HMAC 类型的密钥 | 现货限价单、USDⓈ-M USDT 永续限价单。数量单位为 BTC 或 ETH。 |

密钥需要所选市场的交易和查单权限。OKX 默认使用全球接口；按账户注册地区，可将环境变量 `OKX_REGION` 设为 `us`、`au` 或 `eu`。两家交易所均使用账户已有的杠杆设置。币安使用账户已有的保证金模式。在单向持仓模式下，反向开仓委托会先抵减原仓位。[OKX API 文档](https://www.okx.com/docs-v5/en/) · [币安开发者文档](https://developers.binance.com/en/docs/catalog)

在「实盘交易」中填写限价、数量和方向，预览并确认后才会发送委托。「已受理」表示交易所接受了委托。可在「最近实盘委托」查询状态，到交易所管理或撤销挂单。提交结果不明确时，按原单号查询；服务重启或重试原单号均不会重复发送该单。

#### 模拟账户

切换「模拟交易」后使用 Gate 现货或永续行情，初始资金为 100,000 USDT。支持现货买卖、合约开多开空和部分或全部平仓。模拟交易按服务端最新价成交，报价超过 60 秒时暂停下单。合约按 1 倍逐仓计算，亏损以对应保证金为限。模拟结果未计入手续费、滑点、资金费和自动强平。

模拟账户和本机发起的实盘委托记录保存在项目根目录的 `.abu-crypto.sqlite3`。可用 `--db` 指定文件，用 `--port` 更改端口。按 Ctrl+C 停止服务。

### 索引

| 内容 | 位置 | 
| ------| ------ | 
| 阿布量化系统源代码 | abupy目录 |
| 阿布量化使用教程 | abupy_lecture目录 |
| 阿布量化非编程界面操作 | abupy_ui目录 |
| 《量化交易之路》示例代码 | ipython／python目录| 
| 《机器学习之路》示例代码 | https://github.com/maxmon/abu_ml | 


###  🏆 [览器访问网址: https://www.abuquant.com](https://www.abuquant.com)

1. [上证指数(000001) 实时AI研报:](https://www.abuquant.com/abu_context/output_gi_week3/report/000001/index.html)
2. [黄金/美元(XAU) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/XAU/index.html)
3. [纳斯达克(NDX) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/NDX/index.html)
4. [恒生指数(HSI) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/HSI/index.html)
5. [深证成指(399001) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/399001/index.html)
6. [美元兑离岸人民币(USDCNH) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/USDCNH/index.html)
7. [白银ETF(SLV) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/SLV/index.html)
8. [日経225(N225) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/N225/index.html)
9. [标普500(SPX) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/SPX/index.html)
10. [创业板指(399006) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/399006/index.html)
11. [沪深300(000300) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/000300/index.html)
12. [NYMEX原油(CL00Y) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/CL00Y/index.html)
13. [苹果(AAPL) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/AAPL/index.html)
14. [COMEX黄金(GC00Y) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/GC00Y/index.html)
15. [美元兑日元(USDJPY) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/USDJPY/index.html)
16. [韩国KOSPI(KOSPI) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/KOSPI/index.html)
17. [腾讯控股(00700) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/00700/index.html)
18. [上证50(000016) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/000016/index.html)
19. [科创50(000688) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/000688/index.html)
20. [英国富时100(FTSE) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/FTSE/index.html)
21. [红筹指数(HSCCI) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/HSCCI/index.html)
22. [道琼斯(DJIA) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/DJIA/index.html)
23. [法国CAC40(FCHI) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/FCHI/index.html)
24. [德国DAX30(GDAXI) 实时AI研报](https://www.abuquant.com/abu_context/output_gi_week3/report/GDAXI/index.html)
25. 🇨🇳 [沪深市场量化示例分析列表](https://www.abuquant.com/cn3/cn_symbol_list.html)
26. 🇺🇸 [美股市场量化示例分析列表](https://www.abuquant.com/us3/us_symbol_list.html)
27. 🚩 [港股市场量化示例分析列表](https://www.abuquant.com/hk3/hk_symbol_list.html)
28. 📡 [图形信号 交织 图形信号 策略:](https://www.abuquant.com/find_itl_v3.html)

	* 📐[上升三角整理向上突破＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_90triangle_up_up_break_symbol_list.html)
	* 🌊[波浪理论回调浪c点＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_5wr_c_revert_symbol_list.html)
	* ✂️[升趋势向下破位风险＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/trend_breakthrough_risk_symbol_list.html)
	* 🐶[c点将上涨到d点完成降赛福＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_cypher_xabc_predict_symbol_list.html)
	* ☯[缠论中继❸买向上＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_right_tangle_three_symbol_list.html)
	* 🚩[降楔型整理向上突破＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_wedge_dn_break_symbol_list.html)
	* 🦇[蝙蝠到达升蝙蝠d点＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_bat_abcd_regular_symbol_list.html)
	* ☯️[缠论中继❷买向上＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_right_tangle_two_symbol_list.html)
	* 🌊[波浪理论回调浪反转＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_5wr_c_revert_symbol_list.html)
	* ⚔️[趋势线突破机会＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/trend_breakthrough_chance_symbol_list.html)
	* ☯️[缠论中继❸卖向下＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_right_tangle_three_symbol_list.html)
	* 🐶[降赛福d点完成＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_cypher_xabc_predict_symbol_list.html)
	* ▴▲▴[头肩顶向下突破＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/trend_support_encounter_dn_symbol_list.html)
	* ✂️[升趋势强支撑破位可能＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_head_top_break_symbol_list.html)
	* 🌊[上涨回调浪中继b＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_5wr_b_pos_symbol_list.html)
	* 🦊[降伽利d点完成＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_gartley_abcd_predict_symbol_list.html)
	* ☯️[缠论中继❷卖向下＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_right_tangle_two_symbol_list.html)
	* ✂️[升趋势强支撑破位可能＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_head_top_break_symbol_list.html)
	* ❐[下跌矩形达成下跌目标＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_rect_dn_up_target_symbol_list.html)
	* 🌊[波浪理论下跌中继c＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_5wr_c_regular_symbol_list.html)
	* 🦀️[升螃蟹d点完成＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_crab_abcd_predict_symbol_list.html)
	* ⚑[降旗形整理向上突破＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_flag_dn_break_symbol_list.html)
	* ☯[缠论反转❶买向上＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_lr_tg_one_symbol_list.html)
	* 🌊[波浪理论上涨中继c＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/dn_5wr_c_regular_symbol_list.html)
	* 🦇[升蝙蝠第3反弹目标＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_bat_hm_t3_symbol_list.html)
	* 🚩[升楔型达成整理下跌目标＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/pattern_wedge_up_target_symbol_list.html)
	* ☯[缠论中枢b刚完成＋缠论｜谐波｜趋势线｜波浪｜形态模型:](https://www.abuquant.com/itl_feature3/up_left_ds_large_tg_one_symbol_list.html)

29. 📡 [均线信号 交织 图形信号 策略:](https://www.abuquant.com/find_ma_adv_v3.html)

	* [【金蜘蛛】买入点 ✚【📐形态反转中继】:](https://www.abuquant.com/ma_adv_feature3/golden_spider_pattern_symbol_list.html)
	* [葛兰威尔第①买入点 ✚【🌊波浪理论】:](https://www.abuquant.com/ma_adv_feature3/grenville_b1_5W_symbol_list.html)
	* [【金银山谷】买入点 ✚【☯️缠论】:](https://www.abuquant.com/ma_adv_feature3/golden_silver_valley_Tangle_symbol_list.html)
	* [葛兰威尔第⑥卖出点 ✚【📡谐波理论】:](https://www.abuquant.com/ma_adv_feature3/grenville_s6_HM_symbol_list.html)
	* [【战机起航】卖出点 ✚【📈趋势线理论】:](https://www.abuquant.com/ma_adv_feature3/warplane_Trend_symbol_list.html)
	* [葛兰威尔第③买入点 ✚【☯️缠论】:](https://www.abuquant.com/ma_adv_feature3/grenville_b3_Tangle_symbol_list.html)
	* [【乌云密布】卖出点 ✚【🌊波浪理论】:](https://www.abuquant.com/ma_adv_feature3/cloud_dark_5W_symbol_list.html)
	* [【旱地拔葱】买入点 ✚【📐形态反转中继】:](https://www.abuquant.com/ma_adv_feature3/dry_up_jump_pattern_symbol_list.html)
	* [葛兰威尔第⑦卖出点 ✚【📈趋势线理论】:](https://www.abuquant.com/ma_adv_feature3/grenville_s7_Trend_symbol_list.html)
	* [【断头铡刀】卖出点 ✚【📡谐波理论】:](https://www.abuquant.com/ma_adv_feature3/hc_chopper_HM_symbol_list.html)
	

30. 🅚[🄺线信号 交织 图形信号 策略:](https://www.abuquant.com/find_kc_v3.html)

	* [多方尖兵 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_pioneer_symbol_list.html)
	* [高开跳空缺口 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_jump_gap_symbol_list.html)
	* [塔形底 | 圆底＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_tower_symbol_list.html)
	* [冉冉上升|稳步上涨＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_unbroke_symbol_list.html)
	* [降势受阻＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_db_symbol_list.html)
	* [上涨Pinbar组合 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_pinbar_symbol_list.html)
	* [倾盆大雨 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/dn_down_pour_symbol_list.html)
	* [低档五阳线 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_lp_5yang_symbol_list.html)
	* [上涨身怀六甲 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_pregnant_6m_symbol_list.html)
	* [双针探底 ＋ 🌊波浪理论|💹形态模型|📡谐波理论|💸缠论❶❷❸|🎯趋势线阻力支撑:](https://www.abuquant.com/kc_feature3/up_2needle_symbol_list.html)

	
31. 📡 [均线信号 交织 🄺线信号 策略:](https://www.abuquant.com/find_kc_ma_v3.html)

	* [葛兰威尔第②买入点 ✚【🀔🀋🀝 5根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_b2_5k_symbol_list.html)
	* [【毒蜘蛛】卖出点 ✚【🀓🀊🀜 4根k线信号】】:](https://www.abuquant.com/kc_ma_feature3/ma_poison_spider_4k_symbol_list.html)
	* [【鱼跃龙门】买入点 ✚【🀒🀉🀛 3根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_fish_gate_3k_symbol_list.html)
	* [【死亡谷】卖出点 ✚【🀑🀈🀚 2根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_dtn_valley_2k_symbol_list.html)
	* [【高山滑雪】买入点 ✚【🀐🀇🀙 1根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_alpine_skiing_1k_symbol_list.html)
	* [葛兰威尔第④买入点 ✚【🀔🀋🀝 5根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_b4_5k_symbol_list.html)
	* [【烘云托月】买入点 ✚【🀓🀊🀜 4根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_cloud_moon_4k_symbol_list.html)
	* [【绝命跳】卖出点 ✚【🀒🀉🀛 3根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_dry_dn_jump_3k_symbol_list.html)
	* [葛兰威尔第③买入点 ✚【🀑🀈🀚 2根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_b3_2k_symbol_list.html)
	* [【蛟龙出海】买入点 ✚【🀐🀇🀙 1根k线信号】:](https://www.abuquant.com/kc_ma_feature3/ma_dragon_sea_1k_symbol_list.html)


32. 阿布量化架构概述

	* [道生一:](https://www.abuquant.com/media/dao/dao1_blog.html)
	* [一生二:](https://www.abuquant.com/media/dao/dao2_blog.html)
	* [二生三:](https://www.abuquant.com/media/dao/dao3_blog.html)
	* [三生万物:](https://www.abuquant.com/media/dao/dao4_blog.html)
	
### 特点

* 使用多种机器学习技术智能优化策略
* 在实盘中指导策略进行交易，提高策略的实盘效果，战胜市场

### 支持的投资市场:

* 美股，A股，港股
* 期货，期权
* 比特币，莱特币

### 工程设计目标：

* 分离基础策略和策略优化监督模块
* 提高灵活度和适配性
* 量化系统

阿布量化综合AI大数据系统, K线形态系统, 缠论，波浪理论，谐波理论，突破，整理形态分析（头肩形态，三头，三角，旗形，楔形，矩形），
经典指标系统, 走势趋势分析系统, 时间序列维度系统, 统计概率系统, 传统均线系统对投资品种进行深度量化分析, 彻底跨越用户复杂的代码量化阶段, 更适合普通人群使用, 迈向量化2.0时代.

* 基于道氏理论的一维特征

	* 🌊 艾略特波浪理论
	                    
		* 驱动浪,调整浪,上升浪,下跌浪,5浪理论,循环浪,9浪结构,锯齿型调整浪,规则平台型调整浪,顺势平台型调整浪,扩散平台型调整浪,双锯齿,双平台

	* 💸 缠论
	
		* 缠论一买 缠论二买 缠论三买 缠论一卖 缠论二卖 缠论三卖
	* 📡 谐波理论
	
		* 谐波蝴蝶，谐波螃蟹，谐波蝙蝠，谐波伽利，谐波鲨鱼，谐波赛福

	* 💹 形态模型
	
		* 旗形，楔型，三重底，三重顶，头肩底，头肩顶，对称三角形，上升三角形，下降三角形，扩散三角形，矩形，双重底，双重顶

	* 🎯 趋势线阻力与支撑
	
		* 上升趋势向下破位风险，下降趋势向上突破机会，下降趋势临近强阻力回调，上升趋势临近强支撑反弹
	
	* 🎢 均线信号
	
		* 葛兰威尔八大买卖法则, 葛兰威尔一二三四买，葛兰威尔五六七八卖，高山滑雪，战机起航，烘云托月，乌云密布，金山谷，银山谷，蛟龙出海，断头铡刀，金蜘蛛，毒蜘蛛，旱地拔葱，绝命跳，鱼跃龙门


	* 🅚 K线信号
	
		* 多方尖兵，空方尖兵，塔形底 | 圆底，塔形顶 | 圆顶，上升三部曲（升势三鸦），下降三部曲（降势三鹤），高档五阴线，低档五阳线，
	                    冉冉上升|稳步上涨，绵绵阴跌|下跌不止，徐缓上升，徐缓下降，向下加速度线，向上加速度线，下探上涨，上探下跌，上升抵抗，下跌抵抗，
	                    多方炮，空方炮，上涨两颗星|上涨三颗星，下跌两颗星｜下跌三颗星，跳空下跌三颗星，跳空上涨三颗星，上升覆盖线，下降覆盖线，
	                    早晨之星（黎明之星），黄昏之星（夜星），上涨Pinbar组合，下跌Pinbar组合，降势受阻，升势受阻，降势停顿，升势停顿，两黑夹一红，
	                    两红夹一黑，上涨镊子线（U形磁铁），下跌镊子线（n形磁铁），红三兵，三只乌鸦，三空阴线，三空阳线，双飞乌鸦(树上二鸦)，倾盆大雨，
	                    旭日东升，淡友反攻，好友反攻，射击之星形态，墓碑十字线（墓碑线），下跌螺旋桨，上涨螺旋桨，顶部尽头线（下山虎），底部尽头线（上山虎），
	                    双针探底，吊颈线（上吊线），乌云盖顶，曙光初现形态，上涨身怀六甲，下跌身怀六甲，上涨孕十字星，下跌孕十字星，上涨孤独十字星，
	                    下跌孤独十字星，阴包阳形态，阳包阴形态，低位并排阳线，高位并排阳线，中流砥柱，单针探底（定海神针），锤头线（锤子线），
	                    看跌(高位倒锤头)流星线，看涨(低位)倒锤头线，仙人指路，下降插入线（坠落线）

	* 💢 跳空缺口
	
		* 高开跳空缺口，低开跳空缺口，普通缺口，突破缺口，中继缺口，竭尽缺口

	* 🈯️ 指标信号
	
		* MACD，KDJ，BOLL，RSI，ATR，ADX，CCI，Williams R，指标背离信号，指标波动信号，指标通道强弱信号，指标趋势突破信号

* 量化模型

上述系统中结合上百种子量化模型, 如: 金融时间序列损耗模型, 深度形态质量评估模型, 多空形态组合评定模型, 多头形态止损策略模型, 空头形态回补策略模型, 大数据K线形态历史组合拟合模型, 交易持仓心态模型, 多巴胺量化模型, 惯性残存阻力支撑模型, 多空互换报复概率模型, 强弱对抗模型, 趋势角度变化率模型, 联动分析模型, 时间序列的过激反应模型, 迟钝报复反应模型, 趋势启动速度模型, 配对对冲模型等.

* AI量化

阿布量化针对AI人工智能从底层开发算法, 构建适合量化体系的人工智能AI系统, 训练了数个从不同角度识别量化特征的评分模型，整体上分为三个系别：物理模型组、多巴胺生物模型组、量化形态模型组。不同系别模型群从不同角度(主要物理交易实体分析、人群心理、图表等三个方向)评估走势，系别的模型群是由若干个独有的识别算法和参数遗传淘汰，组成族群，加权投票评分. 

* 量化策略

阿布量化结合了传统基于代码策的量化系统, 对未来择时信号发出时机的预判, 系统基于数百种简单种子交易策略，衍生出更多的量化交易策略新策略在这些种子基础上不断自我学习、自我成长，不断分裂，适者生存，淘汰选择机制下繁衍，目前应用的量化买入卖出信号策略共计18496种。

## 安装

### 部署

推荐使用Anaconda部署Python环境，详见 [量化环境部署](https://github.com/bbfamily/abu/blob/master/abupy_lecture/0-abupy%E9%87%8F%E5%8C%96%E7%8E%AF%E5%A2%83%E9%83%A8%E7%BD%B2(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 测试

```python
import abupy
```

## 使用文档

### 1：择时策略的开发

[第一节界面操作教程视频播放地址](https://v.qq.com/x/page/g0555b9k6ge.html)

择时策略决定什么时候买入投资品，回测告诉我们这种策略在历史数据中的模拟收益如何。

1. 买入择时因子的编写
2. 分解模式一步一步对策略进行回测
3. 卖出择时因子的实现

>在对的时间，遇见对的人(股票)，是一种幸福 
>
>在对的时间，遇见错的人(股票)，是一种悲伤 
>
>在错的时间，遇见对的人(股票)，是一声叹息 
>
>在错的时间，遇见错的人(股票)，是一种无奈 

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/1-%E6%8B%A9%E6%97%B6%E7%AD%96%E7%95%A5%E7%9A%84%E5%BC%80%E5%8F%91(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 2: 择时策略的优化

通过止盈止损保护策略产生的利润，控制风险。

1. 基本止盈止损策略
2. 风险控制止损策略
3. 利润保护止盈策略

![](./img/img1.png)

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/2-%E6%8B%A9%E6%97%B6%E7%AD%96%E7%95%A5%E7%9A%84%E4%BC%98%E5%8C%96(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 3: 滑点策略与交易手续费

考虑应用交易策略时产生的成交价格偏差及手续费。

1. 滑点买入卖出价格确定及策略实现
2. 交易手续费的计算以及自定义手续费

| type | date | symbol | commission |
| ------| ------ | ------ | ------ |
| buy | 20150423 | usTSLA | 8.22 |
| buy | 20150428 | usTSLA | 7.53 |
| sell | 20150622 | usTSLA | 8.22 |
| buy | 20150624 | usTSLA | 7.53 |
| sell | 20150706 | usTSLA | 7.53 |
| sell | 20150708 | usTSLA | 7.53 |
| buy | 20151230 | usTSLA | 7.22 |
| sell | 20160105 | usTSLA | 7.22 |
| buy | 20160315 | usTSLA | 5.57 |
| sell | 20160429 | usTSLA | 5.57 |

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/3-%E6%BB%91%E7%82%B9%E7%AD%96%E7%95%A5%E4%B8%8E%E4%BA%A4%E6%98%93%E6%89%8B%E7%BB%AD%E8%B4%B9(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 4: 多支股票择时回测与仓位管理

针对多支股票实现择时策略，通过仓位管理策略控制风险。

1. 多支股票使用相同的因子进行择时
2. 自定义仓位管理策略的实现
3. 多支股票使用不同的因子进行择时 
4. 使用并行来提升择时运行效率

![](./img/img3.png)

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/4-%E5%A4%9A%E6%94%AF%E8%82%A1%E7%A5%A8%E6%8B%A9%E6%97%B6%E5%9B%9E%E6%B5%8B%E4%B8%8E%E4%BB%93%E4%BD%8D%E7%AE%A1%E7%90%86(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 5: 选股策略的开发

一个好的策略需要一个好的标的。

1. 选股因子的编写
2. 多个选股因子并行执行
3. 使用并行来提升选股运行效率

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/5-%E9%80%89%E8%82%A1%E7%AD%96%E7%95%A5%E7%9A%84%E5%BC%80%E5%8F%91(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 6: 回测结果的度量

正确的度量引领着正确的前进方向。

1. 度量的基本使用方法
2. 度量的可视化
3. 扩展自定义度量类

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/6-%E5%9B%9E%E6%B5%8B%E7%BB%93%E6%9E%9C%E7%9A%84%E5%BA%A6%E9%87%8F(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 7: 寻找策略最优参数和评分

通过定制的评分机制，寻找一个策略最合理的参数，比如：应该考虑多少天的均线？

1. 参数取值范围
2. Grid Search寻找最优参数
3. 度量结果的评分
4. 不同权重的评分
5. 自定义评分类的实现

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/7-%E5%AF%BB%E6%89%BE%E7%AD%96%E7%95%A5%E6%9C%80%E4%BC%98%E5%8F%82%E6%95%B0%E5%92%8C%E8%AF%84%E5%88%86(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 8: A股市场的回测

1. A股市场的回测示例
2. 涨跌停的特殊处理
3. 对多组交易结果进行分析

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/8-A%E8%82%A1%E5%B8%82%E5%9C%BA%E7%9A%84%E5%9B%9E%E6%B5%8B(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 9: 港股市场的回测

1. 港股市场的回测示例
2. 优化策略，提高系统的稳定性
3. 将优化策略的'策略'做为类装饰器进行封装

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/9-%E6%B8%AF%E8%82%A1%E5%B8%82%E5%9C%BA%E7%9A%84%E5%9B%9E%E6%B5%8B(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 10: 比特币, 莱特币的回测

1. 比特币, 莱特币的走势数据分析
2. 比特币, 莱特币的走势可视化分析
3. 比特币，莱特币市场的回测

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/10-%E6%AF%94%E7%89%B9%E5%B8%81%E8%8E%B1%E7%89%B9%E5%B8%81%E7%9A%84%E5%9B%9E%E6%B5%8B(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 11: 期货市场的回测

1. 期货市场的特点
2. 看涨合约的回测
3. 看跌合约的回测
4. 位移路程比优化策略

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/11-%E6%9C%9F%E8%B4%A7%E5%B8%82%E5%9C%BA%E7%9A%84%E5%9B%9E%E6%B5%8B(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 12: 机器学习与比特币示例

如何在投资品的量化交易中正确使用机器学习技术？

1. 比特币特征的提取
2. abu中内置机器学习模块的使用
3. 测试集的验证与非均衡技术
4. 继承AbuMLPd对数据处理进行封装

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/12-%E6%9C%BA%E5%99%A8%E5%AD%A6%E4%B9%A0%E4%B8%8E%E6%AF%94%E7%89%B9%E5%B8%81%E7%A4%BA%E4%BE%8B(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 13: 量化技术分析应用

技术分析三大假设：市场行为涵盖一切；价格沿趋势移动；历史会重演。

1. 阻力线，支撑线自动绘制
2. 跳空技术分析
3. 传统技术指标技术分析

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/13-%E9%87%8F%E5%8C%96%E6%8A%80%E6%9C%AF%E5%88%86%E6%9E%90%E5%BA%94%E7%94%A8(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 14: 量化相关性分析应用

相似的投资品数据的背后，往往是相似行为模式的投资人群。

1. 相关相似度的度量
2. 距离的度量与相似度
3. 相似相关接口的应用
4. 自然相关性

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/14-%E9%87%8F%E5%8C%96%E7%9B%B8%E5%85%B3%E6%80%A7%E5%88%86%E6%9E%90%E5%BA%94%E7%94%A8(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 15: 量化交易和搜索引擎

搜索策略生成的失败交易，由裁判拦截住冲动的交易者。

1. 切分训练集交易的回测
2. 对交易进行人工分析
3. 主裁系统原理
4. 角度主裁
5. 赋予宏观上合理的解释
6. 最优分类簇筛选


[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/15-%E9%87%8F%E5%8C%96%E4%BA%A4%E6%98%93%E5%92%8C%E6%90%9C%E7%B4%A2%E5%BC%95%E6%93%8E(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### 19: 数据源

abu支持股票、期货、数字货币等多种金融投资品的行情和交易，并具有高度可定制性。

1. 数据模式的切换
2. 数据存储的切换
3. 数据源的切换
4. 全市场数据的更新
5. 接入外部数据源，股票数据源
6. 接入外部数据源，期货数据源
7. 接入外部数据源，比特币，莱特币数据源

[详细阅读](https://github.com/bbfamily/abu/blob/master/abupy_lecture/19-%E6%95%B0%E6%8D%AE%E6%BA%90(ABU%E9%87%8F%E5%8C%96%E4%BD%BF%E7%94%A8%E6%96%87%E6%A1%A3).ipynb)

### License
[GPL](./LICENSE)
