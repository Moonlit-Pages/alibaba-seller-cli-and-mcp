# Seller Ops (W3a)

## 区域地图

`alibaba-ops --company ID <area> <command>` and MCP `<area>_<command>` share one registry. Existing binaries remain unchanged.

| Area | New commands | Existing bin commands | Read/write |
|---|---|---|---|
| setup | `company init/get`, `docs add/list/get/remove` | `alibaba-manage` | read/write |
| flow | `create/get/list`, `step add/update/move/remove`, `validate/activate/deactivate` | `alibaba-accio` | read/write |
| sales | `ingest`, `case get/list/timeline`, `fields define/get`, `reply draft/send`, `doc-send`, `run event/get/list` | `alibaba-inquiry` | read/write |
| deal | `order create/get/list`, `quote create/get/list`, `official status` | `alibaba-manage` | read/write; status read-only |
| notify | `channel add/list/test`, `send`, `log` | — | mock read/write |
| ads | `report`, `campaigns` | `alibaba-data ads`, `alibaba-ads` | read-only |
| cert | `list` | `alibaba-manage` | read-only, unverified |
| report | `summary` | `alibaba-data` | read-only |
|上市| `connect/status`、`shipping`、`init/import`、`keywords import/list`、`plan/approve/run/reconcile`、`validate/upload/list/get` | — |本地优先OpenAPI读/写；发布双门|

`setup status`, `setup check`, and `setup pricelist` are reserved for W3a-2.

`bin/alibaba-ops`、`seller_ops_*` 和 MCP 工具均称为 `seller_ops.service.call`。数据是
分为`SELLER_OPS_HOME/<company_id>/ops.db`，实际传输基本都是mock/preview。

## CLI examples

```sh
alibaba-ops --company synthetic setup company init
alibaba-ops --company synthetic setup docs add --file "$SELLER_OPS_HOME/synthetic/docs/intro.pdf" --kind brochure --title Intro
alibaba-ops --company synthetic sales ingest --input '{"inquiry_id":"i1","cid":"c1","message_id":"m1","sender":"fixture","timestamp":"2026-01-01T00:00:00Z","body":"Company: Example"}'
alibaba-ops --company synthetic deal order create --input '{"case_id":"case_ID","items":[{"sku":"S1","qty":"2","unit_price":"3.10","currency":"USD"}],"shipping_fee":{"amount":"1.00","currency":"USD"},"incoterm":"EXW","valid_until":"2026-02-01","idempotency_key":"order-1"}'
alibaba-ops --company synthetic report summary --input '{"start":"2026-01-01","end":"2026-01-31"}'
```

## MCP client

AI 连接屏幕显示运行应用程序的 Python 解释器的绝对路径 (`sys.executable`)。
创建用作 `command` 的设置。服务器路径也是根据存储布局计算出的绝对路径。
由于它单独存储在`args`中，因此即使MCP客户端在存储库之外运行，也可以找到服务器。
此自动配置基于使用 `accio/gateway-server/mcp_server.py` 进行的**源签出运行**。
做吧。如果您在安装布局等中找不到该文件，那么它不会导出错误的设置路径，并且
`client_config: null`和`mcp_server_not_found`错误和手动设置说明显示在屏幕和API上。

```json
{"mcpServers":{"seller-ops":{"command":"/absolute/path/to/python","args":["/path/to/accio/gateway-server/mcp_server.py"],"env":{"SELLER_OPS_HOME":"/private/seller-ops"}}}}
```

手动设置时，可以在macOS/Linux中使用`command: "python3"`。窗户
如果使用Python Launcher，则变为`command: "py"`、`args: ["-3", "C:\\\\path\\\\to\\\\mcp_server.py"]`
如果没有启动器，请使用 `command: "python"` 和服务器路径 `args`。

这些工具是公司 (`company_init/get`)、文档 (`doc_add/list/get/remove/send`)、联系人
(`case_ingest/get/list`)、提取(`field_define/case_extract`)、回答(`reply_draft/send`)、订购
(`order_draft_create/get/list`)、报价 (`quote_create/get/list`)、编辑/运行流程
(`flow_create/get/list`, `flow_step_add/update/move/remove`, `flow_validate/activate/deactivate`,
分别为`flow_run_event`)、执行查询(`run_get/list`、`case_timeline`)、分析(`analytics_summary`)。
它被暴露为`seller_ops_<name>`。 `tools/list`的`annotations.readOnlyHint`区分读/写，
每个输入模式指定 `company_id` 和关键所需的输入。

官方订购API仍然是`unverified`，并且请求字段和网络实现故意留空。

## 上传轻量级产品

`listing connect`接收每个公司的AppKey/AppSecret并创建OAuth批准URL，秘密和令牌是
仅保存在 `SELLER_OPS_HOME/<company>/listing/.credentials.json` (0600) 中。 `shipping`是现有的
只需选择带有EMS的物流模板，不要创建新模板。 `init`为Products、Logistics，
创建 `products.xlsx` 和包含 Images、SKUs 和 _meta 表的本地数据库。客户使用Excel和`images/`
先用`import`填写文件夹并查看每行的验证结果，然后用`confirm:true`申请。 `confirm`
如果省略或指定为`false`，则仅进行验证，不更改本地产品数据。重量、库存、
检查价格范围、MOQ、类别属性和图像扩展名/尺寸/存在性，并通过准备门。
只有产品才能进入下一阶段。 Products表中的`language*`必须由客户输入，系统
它不会假定或自动填充语言。 v1 因为工作簿合同 v2 中需要此列
无法导入工作簿。您必须将现有文件中的值传输到新创建的 v2 模板并再次导入。
未创建价格、MOQ 和描述，仅按原样使用 Excel 值。

`keywords import`可以转换为HotKeyword XLS（可选`xlrd`；如果没有，CSV转换指南），
应用规范化和阻止列表后，将其保存在 SQLite 中。 `plan` 仅在产品事实和测量关键字之间有标记重叠
用它来创建草稿组合和JSON/CSV审核文件，只有`approve`批准的组合处于待处理状态。
`run` 具有未注册的产品优先级循环队列、特定于产品的序列化、默认 3 工作线程、每日上限和错误/基础设施。
应用停止规则。省略 `upload`、`import`、`run` 或 `false` 中的 `confirm` 设置本地状态。
这是一个空运行，没有做任何改变，网络是0次。不清楚的发行结果从`reconcile`发送，无需重传。
60分钟后判断为release/adopt/不明确。判断时需要`reconcile`的远程列表。
省略 `confirm` 或 `false` 执行 `/icbu/product/list` 只读查找一次，但是
它不会写入或更改本地状态，并返回 `applied:false` 和 `dry_run:true`。凭证
如果不是，它会在发出网络请求之前中止并出现明显错误。每日限额预订包括：
UTC日期存储在一起，成功/采用转换为该日期的成功数量，确认失败/发布转换为该日期的成功数量。
返回 与迁移前保留一样，具有 NULL 日期的行不会更改任何日期的上限。

`upload` 基本上是 XML，无网络预览，仅显示图像顺序和 SHA256。
实际发行由`confirm:true`和`ALIBABA_SELLER_ALLOW_PUBLISH=owner-approved`双方编写
这是必要的。它不包括真实账户考试，只允许HTTP模拟考试。

商品详情页默认使用经济简装型（`productDescType=4`），不会自动改为全能精装版（`productDescType=5`）。只有在调用方显式提供 `product_desc_type` 时才使用其他值；AI 文案生成未指定 `detail_version` 时默认 `lite`。

```text
listing/
├── inbox/<product-key>/product.json
├── inbox/<product-key>/images/01.jpg
├── uploaded/
├── failed/
├── schema-cache/
├── products.xlsx
├── listing-plan.json
├── listing-plan.csv
├── product.schema.json
├── product.example.json
└── listing.db
```

轻量级版本包括LLM/嵌入相关性判定、托管/共享关键词池、视频组合、VLM图像QA、
不包括客户特定规则 DB、自动删除、证书/最终审核收据、通道配额和内存门控。

应用程序 HTML 和 `/api` 默认隐藏更改历史记录，包括自定义字段。

MCP的`sales_case_get`和`sales_fields_get`用于本地代理处理，因此它们返回地址和电话文本。

## 监控通知渠道和新查询

`notify channel-add` 支持 `slack`、`telegram` 和 `mock`。

将 Slack 传入 Webhook 或 `chat.postMessage` 通道 ID 指定为 `target`。

Telegram 将 `chat_id` 指定为 `target`。

仅使用允许的前缀而不是秘密原始文本以 `env:SELLER_OPS_SECRET_SLACK_A` 或 `env:SELLER_OPS_SECRET_TELEGRAM_A` 格式注册 `secret_ref`。

操作者必须在相应的环境变量中单独准备一个token。

默认执行是不使用网络的mock，只有指定`SELLER_OPS_NOTIFY_LIVE=1`才允许实际发送。

`SELLER_OPS_NOTIFY_FAKE` 和 `SELLER_OPS_NOTIFY_TEST_SLEEP_ZERO` 是专用于使用合成响应文件和无等待重试进行测试的环境变量。

仅供测试的假发射器和`SELLER_OPS_NOTIFY_LIVE=1`不能同时使用。

网关操作结果默认保存在`accio/gateway-server/runs`中，可以将位置更改为`SELLER_GW_RUNS`。

监控新查询不是常驻进程，而是作为`sales watch --source snapshot.json --once true`执行一次。

一个 cron 示例是 `*/5 * * * * alibaba-ops --company seller-a sales watch --source "$SELLER_OPS_HOME/seller-a/inbox/inquiries.json" --once true`。

在launchd中，将相同的命令放在`ProgramArguments`中，并根据运行策略设置`StartInterval`。

如果源 JSON 完整，则为 `{"complete":true,"items":[...]}`；如果页面读取较少，则为 `complete:false`。

不完整的快照返回 `partial:true` 并且不前进光标。
