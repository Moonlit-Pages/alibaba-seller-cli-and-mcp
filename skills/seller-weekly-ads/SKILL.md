---
name: "seller-weekly-ads"
description: "Read and present Alibaba.com daily advertising performance for one seven-day reporting period."
---

# 每周广告数据输出

1。根据理货完成时的美国太平洋日期确认目标卖家账户密钥和连续 7 天。开始日期无关紧要，并且包括开始日期和结束日期。默认预设为 PST 日-周六。
2。将 `account`、`start` 和 `end` 传递给 `seller_weekly_ads`。日期格式为YYYY-MM-DD。如果是`state=running`，则用相同的`job_id`调用`seller_central_result`。
3。如果成功，`data` 的每日帐户、营销活动、产品和关键字表将以所需的单位打印。由于相同的广告活动可能出现在多个单元中，因此请按单元维护总和。包括支出货币和来源日期。
4。如果 CLI 指示未核算期间已被截断，请再次检查已统计的 7 天。区分查询失败、空表和源中的实际零。如果响应中只有`result_file`，则表明结果文件已创建，检查并打印内容。

不会对广告进行任何更改、创建或删除。
