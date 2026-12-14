---
name: "alibaba-ad-analysis"
description: "阿里巴巴.com 卖家广告分析：L1+ 买家点击率、询价标准分析、出价分析、转化率（询价 ÷ 点击）、计算 1 次询价成本、根据转化买家等级和国家/地区选择热门产品。使用 alibaba-data CLI（此存储库）选择并以表格和摘要形式呈现。‘广告分析’、‘按产品划分的广告成本’、‘转化成本’、‘1 次询价对于“费用”、“出价分析”、“L1+ 点击次数”、“买家质量”和“花费 600 美元的 21 次转化是多少？”等请求为只读。"
---

# alibaba-ad-analysis

数据由`alibaba-data` CLI绘制和计算。该技能调用 CLI 并读取结果。该技能位于 CLI 存储库 (`skills/alibaba-ad-analysis/`) 中，并安装在同一存储库中。

## 准备好

存储库 README 顶部“笔记本电脑安装”步骤 1~6。摘要：

```sh
git clone https://github.com/Moonlit-Pages/alibaba-seller-cli-and-mcp.git ~/Documents/Codex/repos/alibaba-seller-cli
cd ~/Documents/Codex/repos/alibaba-seller-cli && npm link                      # Node 20+, python3
ln -sfn "$PWD/skills/alibaba-ad-analysis" ~/.claude/skills/alibaba-ad-analysis
```

账户设置`~/.aliops-ops/seller-report/accounts.json`(loginId·outDir·asideAccount·钥匙串)。客户公司名称仅用作帐户密钥。

登录：要使用正常登录Chrome或Edge的卖家中心会话而不是Aside，请使用`alibaba-data 登录 --account <帐户密钥> --browser chrome|edge [--profile "Profile 1"] [--user-data-dir DIR]`（如果没有浏览器登录，则使用`--sign-in`：使用钥匙串密码登录专用Chrome配置文件，如果是验证码或两步验证，则退出代码3）并检查`alibaba-data 会话状态 --account <帐户密钥>`是否为`valid`。 cookie值不会被记录，仅进入OS秘密存储。 Windows Chrome 127+ (`v20`) 启动无头浏览器，当 Chrome 打开且文件被锁定时，它会关闭并重新启动（退出代码 69）。如果钥匙串在 15 秒内没有响应，它将停止并显示退出代码 69（README“当钥匙串停止时”）。

## 运行

```sh
S=~/Documents/Codex/repos/alibaba-seller-cli/skills/alibaba-ad-analysis/scripts
python3 $S/analyze.py --account <账户密钥> --start 2026-06-01 --end 2026-11-15 --out <客户资产文件夹>/seller-report/ad_analysis-20261115
python3 $S/analyze.py --from <现有转储文件夹> --out /tmp/ad # 使用已收到的转储重新计算（不使用浏览器）
```

- `--account`用Aside打开卖家中心。一次只能调用一个 Aside。
- 默认期间为 `--start/--end`（美国太平洋日期）。如果超过91天，CLI将其划分为窗口并合并它们。实际查询周期显示在结果的第一行。
- 输出放置在客户端的资产文件夹或临时文件夹中。不要将原始文本标签附加到存储库或聊天中。
- 一张桌子：`alibaba-data ads quality|ads products|ads conversions|bids|keywords …`。

## 分析顺序（按此顺序报告）

1。 **买家质量 = L1+ 买家点击率第一** — `buyer_quality.csv`(`alibaba-data ads quality`)。
   - 按活动 (`level=campaign`)、月份 (`month`)、期间总和 (`total`)、Manual / AI Smart 分类 (`campaign_kind`)。
   - `l1plus_click_pct` = L1+点击(fiGrowthClickCnt)总和÷点击总和×100。它不是每日费率的平均值。定义如屏L1+ Buyer Click Percentage。
   - 每个产品的值为 `l1plus_click_pct` 或 `product_ad_performance.csv`（第一个指标列）。

2。 **询价标准分析** — 询价=广告表`cvr3`（商业机会）。查询账本（列表、国家、垃圾邮件、本产品）为`alibaba-data inquiries list|by-product`（数据分析CLI）。 `alibaba-inquiry` 不用于分析，因为它仅用于发送 OneTalk 回复、名片、产品卡和文件（默认是预览，检查实际对话；实际发送需要批准环境变量、`--send` 和确认令牌）。发送的回复必须保留在日志中（`inquiry-replies.jsonl`，查询`alibaba-inquiry log`）。产品特定查询、L3+查询、连接查询视为`inquiries by-product`和`conversions.csv`（AI转换规格实测等级、国家、通道）。
3。 **转化率 → 计算每次查询的成本** — `conversion_rate` = 查询 ÷ 点击。 `cost_per_inquiry` = CPC ÷ 转化率 = 广告费用 ÷ 询价。 CPC·转化率·1询价费用 三栏一起提及。
4。 **出价分析** — `bid_analysis/bids.csv`：活动·关键字原始出价 (`bid_usd`·`bid_unit`)·预算。同一活动的一次广告、点击、查询或查询的费用可以在 `buyer_quality.csv` 至 `level=campaign` 行中看到。如果没有原始数据，则显示空格和原因（`note`）。
5。 **选择顶级产品** — `product_ad_performance.csv`：最低单次询价成本+最多询价、L1+点击率、转化买家等级/国家（`conv_detail_growth_levels`·`conv_detail_countries`、AI转化规格实测）。

6。 **关键词推荐** — 当店主索取产品时，只推荐该产品：`alibaba-data 关键词推荐 --account <账户密钥> --start … --end … --product <产品 ID 或部分名称>`→该产品10个关键词，仅数字（关键词|得分|搜索量|竞争|出价|曝光|点击|CTR|询价|L1+），底部一行得分公式。按原样显示表格和公式行，并按原样保留空格（不要粘贴文字）。如果您尚未决定产品，请从不使用 `--product` 调用的产品列表中选择它。所有散装产品均为`--all-products`，只有当业主全部想要时。

## 结果（`--out` 文件夹）

|文件|内容 |
|---|---|
| `buyer_quality/buyer_quality.csv` | `ads quality`：L1+ 点击率·L1+ 点击次数·点击次数·广告费用·查询·L3+ 查询·L3+ 比率·CPC·转化率·查询 1 成本 — 按活动、月份、期间总计 |
| `product_ad_performance/product_ad_performance.csv` | `ads products`：按产品划分的 L1+ 点击率、广告费用、展示次数、点击次数、CTR、询价 (`inquiries_cvr3`)、`cpc_usd`、`conversion_rate`、`cost_per_inquiry_usd`、L3+ 率、订单、出价 |
| `conversions/conversions.csv` | `ads conversions`：AI转换规格实测（等级、国家、渠道、转换目标产品）|
| `bid_analysis/bids.csv` | `bids`：活动·关键字原始出价·出价单位·预算·产品·关键字，遗漏原因（`note`）|
| `keyword_seeds/keywords.csv` | `keywords`：关键词、来源（广告Word Report / Product Analyzer流入搜索词）、产品ID、曝光量、点击量、CPC、广告费用、出价。 `keywords recommend` | 得分、搜索量和竞争度均排名第 6

每个产品（类别、国家/地区、垃圾邮件、回复、应用程序/网络）的查询分类帐均以 `alibaba-data inquiries list|by-product` 形式单独接收。

## 定义（所有者确认）

- 询价=广告产品清单`cvr3`。 `conversion_rate` = 查询 ÷ 点击。 `cost_per_inquiry` = 广告费用 ÷ 询价 = CPC ÷ 转化率。如果查询原始为 0 并且点击原始为正，则转化率 0，成本空白，来源 `no_inquiry`。
- 计算：广告费用$600，21个查询→1个查询$28.57。
- 如果每种产品没有原始广告成本，请留空并“每种产品没有原始广告成本”。按产品、买家级别、国家划分的转化次数为AI转化详情（`conv_detail_*`）的实际记录。
- 买家姓名、联系信息和对话内容不会保存（CLI 在浏览器中丢弃它们）。

## 质量评分规则（建议）

`Quality_score = 100 × (0.6 × L3+ 率 + 0.4 × min(查询数, 10) / 10)`。 L3+比率为`l3PlusCvr3 ÷ cvr3`。排名按照查询费用从小到大排列，如果相同，则按查询次数排序。对于询价1~2的产品，成本意外的低，所以询价数和L1+点击率一起提。

##报告

- 将数字按原样写在表中。不要创建表中没有的数字。
- 总广告费用仅增加实际价值。如果没有实际值，则会显示空格和原因。
- 缺失的项目在每个表的来源/遗漏原因栏中注明。空值保持空白，不填充其他值。
