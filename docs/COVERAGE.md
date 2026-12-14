# 卖家中心覆盖范围

此表显示此 CLI 从卖家中心屏幕接收的数据量以及丢失的原因。
实际账户是一个卖家账户。仅使用现有 cookie 会话 (2026-11-18) 进行读取。

##1。屏幕库存

菜单树直接取自卖家中心的菜单 API（`i.alibaba.com/ajax/menu/listMenus.do`、`tp_simplified_menu_tree`）。
我一一点击屏幕上的选项卡并捕获传出的请求。

|一级菜单 |屏幕|选项卡|屏幕名称 |
|---|---|---|---|
| Home | 1 | 2 | Home |
| Messages | 2 | 0 | Messages, Settings |
| Request for Quotation | 2 | 2 | Request for Quotation, My quotes |
| Orders | 5 | 5 | Orders, All reviews, Refund requests, Credit limit management, Trade service center |
| Products | 5 | 21 | Products, Bulk upload products, Product growth center, High demand products, Tools |
| Logistics | 3 | 2 | Logistics, Logistic orders, Shipping template |
| Store | 3 | 9 | Store, Company profile, Membership Center |
| Growth | 3 | 0 | Growth, Star Ratings, Learning Center |
| Analytics | 5 | 7 | Analytics, Market Analyzer, Visitor Analyzer, Product Analyzer, Keyword Analyzer |
| Marketing | 11 | 37 | Marketing, Performance Ads, Sponsored Brands, Premium Sponsored Ads, Super Brand Card, Search Suggestion Ads, Display Ads Report, Display Ads Diagnosis, Brand Card, Report, Tools |
| Promotions | 6 | 14 | Promotions, Online event, Product Discount, Promotion Coupon, Showcases, Tips video |
| Funds | 5 | 3 | Funds, Collected payments, Withdrawals, Fees, Invoice |
| Knowledge Base | 1 | 3 | Knowledge Base |
| Compliance Management | 3 | 7 | Compliance Management, Certifications, EU Responsible Person |
| Settings | 1 | 0 | Settings |
| **总计** | **56** | **112** | |

API的数量就这样减少了。

- 屏幕调用了 362 个独特的 API。
- 此处，98 个非数据项已被删除。常见设置、通知、跟踪和脚本位于此处。
- 还剩 264 个 **数据 API**。

##2。覆盖范围：264个数据API

|类别 |计数|内容 |
|---|---|---|
|有命令 | **169** |收到 76 个读取命令（`alibaba-data`）和查询命令（`alibaba-inquiry`） |
|排除（有理由）| **95** |下表|

命令 169 的计算如下：

- 第一次盘点期间，有 148 个 API 命令。
- 添加了 27 个新的读取命令 (#34)。
- 删除了 5 条清理命令（下表中的“命令清理”行）。
- 删除1名展示会员API（返还客户经理真实姓名）。
- 148 + 27 − 5 − 1 = 169.

命令169中执行真实账户的结果如下。

- 168将被接受。
- 1 (`funds settlements`) 产生服务器错误。屏幕也显示相同的错误（`site config exception.`）。 CLI输出原始文本并失败。

### 95 项排除和原因

|原因 |计数|
|---|---|
|所有屏幕通用的 shell（会员级别、AI 条目状态等）。不是数据| 21 |
|屏幕装饰和设置的元 | 28 |
|权限/灰色分布/进入状态标志| 13 |
|用于内部跟踪/令牌/日志 | 10 |
|上传/导出工具状态 | 6 |
|通过不同路径接收相同数据（重复）| 5 |
|刚刚收到空回复（无数据）| 3 |
|个人信息（联系方式）| 1 |
|请求写入设置（不读取）| 1 |
|隐私 + WebSocket | 1 |
|个人信息：展示会员API（`account/member/showcase`）返回账户代表真实姓名| 1 |
|命令概要：各国星级规则、各等级福利信息、RFQ存储搜索条件、知识库存储容量、内容频道开通状态。信息/设置，而非账户操作数据 | 5 |
| **总计** | **95** |

### 每个命令的减法

指令减法在`lib/bundles.json` 的`excluded` 中，原因(19)。
其中，18 人的订单已获批准。
`ads competition-regions` 不是作为命令创建的。这是一个不在屏幕上使用的API，即使直接从浏览器调用，也会显示`isp.internal-error`。
离开 API 而忽略命令有两个原因。

- 与其他命令类似的数据：`store trends`、`ads campaign-type-count`、`ads premium-industry`、`coverage`、`ads analyze`
- 出于诊断目的，仅输出按键名称：`inquiries fields`、`ads conversion-fields`

##3。不包含在路线数量中的附加部分

- **广告报告子选项卡**仅将组件名称更改为相同路径 (`component/data`)。因此，在上面的 264 中，它计为 1。您会单独收到每个选项卡。
  - 地区/时区/目标：`ads segments`
  - 行业报告/产品诊断：`ads industry`
- 我们将其与 7 月份的屏幕值进行了比较，结果是相同的。区域为第 96 行，展示次数 64005，点击 1036。
- **展示期间表现**（总计·趋势·间隔）以 `ads showcase` 形式列出。
- **写入**包括`alibaba-ads`（广告）和`alibaba-manage`（非广告）。
  - `alibaba-ads`（广告操作：广告活动名称/状态/预算/国家/地区、产品添加/删除等）：默认仅预览（dry-run）；`--yes` 才发送。写入前自动备份，写入后回读；手动创建营销活动同样可用，但必须同时提供 `--yes` 与 `--start-billing`。`alibaba-ads backups` 为本地备份列表。
  - `alibaba-manage`（广告除外：产品展示、展示、RFQ、优惠券等）基本上是空运行。必须给`--yes`才能体现，写之前会自动备份，恢复到`restore`。
  - 广告写入记录（真实账户）：曾验证过改名→还原→回读匹配。当前已恢复写入，仍遵循预览、确认、备份和回读流程。

##4。写入卖家中心：不是由命令创建的操作

### 产品/列表和新阅读报道

|地区 |从 CLI 完成 |在 CLI / 原始版本中不可用 |
|---|---|---|
| OAuth |使用 `auth status`、`auth refresh`、`auth check-consent` 检查过期/续订/重新同意 |卖家帐户浏览器登录仅供人类使用，不能在 CLI 中使用 |
|运输模板| `logistics coverage` 国家/运营商表、`logistics ems` EMS 阅读模板 |删除无API/UI格式。现有`alibaba-manage shipping`写维护预览和`--yes`网关|
|迷你网站| `minisite pages` 页面列表/发布/实时状态 阅读 |保存编辑器·新装修无格式|
|产品列表/状态 | `products effect`、`products growth`、`products risk-*`、`alibaba-manage products` 状态读取/限制管理 |新品发布及文字修改**通过AliOps MCP**（AliOps Open API为原创）|
|发布/编辑列表 |重点查看发行结果和卖家中心状态 |通过**AliOps MCP**进行创建/身体/图像/属性修改；此 CLI 中没有重复的实现 |
|付款/删除/外部交付 |仅查看或基本预览 |无显式网关传输；广告写作总是结束69，营销活动创作困难|

另外，表中的`not-capturable`功能为CLI指令**无**。我们添加已确认读取API的功能，并继续排​​除返回买家个人信息的读取。

`alibaba-manage` 仅写入捕获的请求几何图形。即使它被捕获，下面的图像也没有被创建。

|操作|格式|原因 |
|---|---|---|
|提交产品编辑/暂时保存/提交批量编辑|捕获|产品内容已使用官方ICBU API（发行工具）进行修改-重复|
|打开批量编辑屏幕|捕获|只需打开屏幕（无请求）。因上述原因被排除编辑 |
|指定所有者 |捕获|子账户经理（实名）排除管理|
|保存公司信息（临时）|捕获|仅捕获草稿保存，不捕获提交 - 无反射效果 |
|知识库文件上传/外部网站同步 |捕获|文件删除/不同步未捕获-无法恢复 |
|编辑证书保存（草稿）|捕获|仅捕获草稿保存，不捕获提交 - 无反射效果 |
| RFQ 添加订阅 |捕获|原创制服类型未确认 |
|星级销售任务登记|捕获|原创制服类型未确认|
|展示`删除所有无效产品` | not-capturable |按钮已禁用（0 个无效产品）|
|发货模板`新路线自动反射开关` |捕获|费率表前面的捕获文本已被截断和更改（估计为`insertCarriers`）未确认-仅dry-run，`--yes` 64 |
|复制商店版| not-capturable |请求未记录 |

### 29 项未捕获（not-capturable）及原因

|工作|操作|原因（specs.json笔记）|
|---|---|---|
|产品 |现有产品的重复注册|停止在屏幕验证处（图片未上传，组未选择）；图片上传本身写|
|产品 |应用AI批量优化标题|专家组（aipro）提案请求被阻止，无法进入“应用于产品名称”阶段 |
|产品 |批量更新RTS/回收站恢复/库存| RTS 屏幕未加载，垃圾箱 0，未找到库存输入字段 |
|展示 |删除所有无效产品 |按钮已禁用（0 个无效产品）|
|留言 |移动文件夹/添加标签/垃圾邮件处理/删除对话/收藏夹(5) |列表悬停/右键/更多聊天窗口中找不到该控件 |
|留言 |回复·名片·文件·产品名片|已在 `alibaba-inquiry`（超出范围）|
|促销 |创建产品折扣 提交 | 0 个产品选择窗口列表（“仅支持贸易产品”）；没有产品的提交在屏幕验证时停止（请求 0）|
|运输 |删除模板 | UI | 无删除按钮
|商店 |复制版 | 1 反映实际服务器，请求未记录 |
|商店 |店内导航显示开关|单击时状态不会更改（请求 0）|
|商店 |创建新的智能/手动装修·保存编辑器 |没有尝试过（编辑单独的应用程序，时间）|
|公司简介 |提交公司信息 |单击“提交”没有响应（请求/验证消息 0）|
|知识库|删除知识库文件 | 0 个文件 |
|证书|提交证书 | “选择要连接的类别”卡在所需的验证上（请求 0）|
|证书|删除证书 |点击“请删除”时无反应（请求/确认窗口0）|
|证书|证书上传（新）|不要尝试（与编辑保存相同的屏幕）|
|设置 |电子邮件接收设置 |加载 0 个屏幕控件 |
|设置 |更改邮箱/密码/添加子账户 |安全认证流程（认证码）——禁止内裤，请勿尝试|
|订单|创建订单 / Modify Contract / 分配 / 退款响应 |有实际订单（未付款1·已完成3·终止6，退款已解决1）。没有尝试，因为这是买家的实际订单；分配已禁用 |
|资金 |提款（提现）/T/T账户/批量付款/开具发票/订单链接/导出（6）|简介：仅列出，无点击|

##5。服务器设置的限制（与屏幕相同）

|数据|限制| CLI操作|
|---|---|---|
| Product Analyzer 产品列表 |每月是最近 3 个月，每周是最近 12 周 |超出范围的期间为 `available=false`，仅显示汇总产品计数，结束代码 3 |
| Product Analyzer |无预交割期 |只统计关闭期间，一行信息 |
|专卖店参观总结/详情 |约43天|只接收服务器给定的范围 |
|广告变更历史记录 | 2 个月保留 |只接受期限内的记录 |
|结算（`funds settlements`）| `site config exception.` | 屏幕图打印原文，失败结束 |

##6。 CLI ↔ MCP 对应

MCP 是一种执行现有 CLI 注册表的 **组工具** 方法，无需复制每个子命令的列表。
因此，当一个命令被添加到CLI时，它立即暴露在同一个程序组中，客户选择需要单独的服务器。
它不是浮动的，而是对每个请求使用一个 `account` 参数。

| CLI | MCP工具|回应 |写作之门|
|---|---|---|---|
| `alibaba-data`（所有读命令） | `seller_central_read` 或 `seller_cli(program="data")` | 1:N集团|只读 |
| `alibaba-readonly-mcp` | `weekly`、`ads_report`、`inquiry_list` |修复了 3 个 stdio 服务器 |只读/随机 CLI 参数拒绝 |
| `alibaba-inquiry`（阅读、回复、标记等）| `seller_cli(program="inquiry")` | 1:N集团|需要写入子命令 `confirm:true` |
| `alibaba-manage`（除广告外的所有管理）| `seller_cli(program="manage")` | 1:N集团|仅当 `confirm:true` | 时才在 CLI 中转发 `--yes`
| `alibaba-accio`（Accio 所有视图）| `seller_cli(program="accio")` | 1:N集团|只读|
| `alibaba-ads backups` | `seller_cli(program="ads")` | 1:1 |允许本地备份只读 |
| `alibaba-ads`（广告活动、产品、关键词、恢复和营销活动创建）| `seller_cli(program="ads")` | 1:N集团|需要 `confirm:true`，才在 CLI 中转发 `--yes` |
|长期结果| `seller_central_result` |职位ID查询|不适用 |

上述群组工具始终出现在 `tools/list` 中。`alibaba-ads` 写命令与其他组一样，只有 `confirm:true` 时才在 CLI 中转发 `--yes`。
