---
name: "seller-weekly-report"
description: "Prepare an Alibaba.com weekly seller report from advertising, store traffic and inquiry statistics."
---

# 卖家周报

1。根据理货完成时的美国太平洋日期确认目标卖家账户密钥和连续 7 天。开始日期并不重要，默认预设为 PST Sun~Sat。将 `account`、`start` 和 `end` 传递给 `seller_weekly_report`。如果是`state=running`，则用相同的`job_id`调用`seller_central_result`。
2。请求周期出现在 `data.requested_period` 中。 `data.sections`检查每次投票的成功和来源。失败的表被 `reason` 标记为不可搜索。如果只有部分投票成功，则表明该报告是部分聚合的。
3。因为账户广告费用是与整个站点（AI+手动）和手动`account_day`表重叠的，所以不是简单相加，而是根据结果的`account_spend_basis`使用`campaign_day`总和。由于向后兼容性更改，还使用该期间的展示次数、点击次数和查询次数的总计，而不是帐户表，帐户表可能会重叠。每种货币的总计报告为 `spend_by_currency`，如果有多种货币或 `spend_unknown_currency_rows`，则 `spend` 不解释为总体总计。 `store_summary`用于按日期查看店铺查询和访问情况，`inquiry_stats`的`us_date`用于查看日常查询。存储日期维护服务器符号。询价统计将同一询价聚合为多个类别，因此询价总数加起来只有`us_date`。
4。保持原单位，无值，实0。广告询价和总询价分开显示。如果仅通过广告账户表难以判断活动或产品的效果，请查看同期的`seller_weekly_ads`结果。
5。按以下顺序创建所需的报告：帐户、期间、广告、商店、查询和未确认指标。
