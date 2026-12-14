# Seller Ops agent workflow

操作员请求为 `company_init` → `setup_check(account, mock)` → 批准的 `docs_add` 且
`pricelist_set` → `flow_create`/添加/移动步骤 → `flow_preview` →
转换为 `flow_activate` 顺序。激活前，请务必检查预览结果和问题顺序。
确认。状态为 `setup_status`，实际进度为 `sales_board`
读作 `sales_case_position`。

不要存储或输出秘密值。我们不估计价格、MOQ、交货日期或运费。
请勿发送未经授权的文件或未经确认的价格、票价或抵达日期。网络,
不使用真实账户、实际发货和订单创建；仅使用模拟传输。
