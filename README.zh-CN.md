**简体中文** | [English](README.md)

# Alibaba Seller CLI + MCP

**把 56 个后台页面，装进一个命令行。**

本地优先的 Alibaba.com 卖家运营工具箱：人用 CLI，AI 用 MCP。

**开源 · v0.4.0 · MIT** · 169 个数据接口 · 9 个运营领域 · 默认 dry-run

![Alibaba Seller CLI + MCP 能解决的六个卖家痛点](docs/assets/alibaba-seller-cli-benefits-zh.jpg)

## 卖家每天卡住的 6 件事，现在都有解法

- **数据散在 56 个后台页面里** → **一条命令，批量导出。** 询盘、广告、商品、店铺指标 → JSON / CSV。
- **发品填表，类目属性反复改** → **Schema 驱动草稿发布。** 类目校验 → 草稿 → 回读核对；上线发布保持门禁。
- **不敢让 AI 直接操作卖家后台** → **MCP 安全护栏。** 默认 dry-run、确认门、写前自动备份。
- **询盘回得慢，客户悄悄流失** → **OneTalk 一站式处理。** 查看 → 草稿 → 确认 → 发送 → 已读，可审计。
- **主图和详情页，等设计排期** → **本地确定性出图。** Pillow 直出主图 / 详情页，无需图像模型。
- **数据上云，账号凭据不放心** → **Local-first，凭据不出本机。** 本地 SQLite、仅 loopback 面板、环境变量授权。

## 仓库里有什么

| 组件 | 作用 |
|---|---|
| `alibaba-data` | 卖家数据分析：询盘、广告、关键词、商品、店铺流量、订单、评论、资金与物流。输出结构化 JSON / CSV，也支持基于已保存转储的离线运行。 |
| `alibaba-inquiry` | OneTalk 操作：对话、买家上下文、回复、名片、文件、产品卡、模板和已读状态。 |
| `alibaba-ops` | 覆盖 9 个领域的 Seller Ops CLI 注册表：设置、流程、销售、交易、通知、广告、认证、报告、上架。 |
| `alibaba-manage` | 广告之外的卖家后台管理，带预览、自动备份与回读校验。 |
| `alibaba-ads` | 广告查看与管理。写操作采用预览、显式确认、写前备份与写后回读。 |
| `alibaba-readonly-mcp` | 只读 stdio MCP 服务，提供 `weekly`、`ads_report` 和 `inquiry_list` 三个工具。 |
| `accio/gateway-server/mcp_server.py` | Seller Ops MCP 服务，与 `alibaba-ops` CLI 共享同一套类型化工具注册表。 |
| `workspace/` 与 `skills/` | 本地、仅监听回环地址的仪表板，以及用于账号入驻、周报、广告和询盘的 Agent 技能。 |

## 快速开始

**环境要求：** Node.js 22 或更高版本、Python 3.9 或更高版本；在线命令还需要一个 Alibaba.com 卖家中心账号。

```sh
git clone https://github.com/Moonlit-Pages/alibaba-seller-cli-and-mcp.git
cd alibaba-seller-cli-and-mcp
npm link
python3 -m pip install -r requirements.txt
alibaba-data --help
```

账号配置放在仓库之外，默认位于 `~/.aliops-ops/seller-report/accounts.json`。配置方法和登录说明见[命令参考](docs/REFERENCE.md)。如果 Chrome 或 Edge 中已经登录卖家中心：

```sh
alibaba-data login --account mystore --browser chrome
alibaba-data session status --account mystore
```

然后可以试几条只读命令：

```sh
alibaba-data inquiries list --account mystore --days 7 --limit 5
alibaba-data analytics products --account mystore --weeks 4
alibaba-data ads quality --account mystore --days 30
alibaba-data keywords recommend --account mystore --days 30 --product "vitamin c"
alibaba-data bundle list
```

以上示例用 `mystore` 作为账号别名。Windows 上请用 `py -3` 代替 `python3`。

## 在 AI Agent 中使用

- 通过 stdio 运行 `alibaba-readonly-mcp`，可获得只读的 `weekly`、`ads_report` 和 `inquiry_list` 工具。
- 将完整的 Seller Ops MCP 服务接入 MCP 客户端：使用 Python 运行 `accio/gateway-server/mcp_server.py`。共享注册表、设置方式和工具示例见 [Seller Ops](docs/SELLER_OPS.md)。
- 安装仓库自带的[Agent 技能](skills/)（例如 `alibaba-ad-analysis`、`seller-weekly-report` 或 `seller-inquiry`），就能让助手按经过审阅的流程工作。

## 安全护栏

- **先预览，再写入。** 变更类命令先生成计划。修改卖家中心需要显式确认；OneTalk 发送还需要同时提供 `--send --confirm-token <token>` 和 `ALIBABA_SELLER_ALLOW_SEND=owner-approved`。
- **先备份，再回读。** 卖家中心写操作会在修改前备份当前值，并在修改后回读校验。
- **广告写入显式确认。** 广告写命令已启用，包括手动创建营销活动；仍然默认 dry-run，需 `--yes` 才发送，创建活动还需 `--start-billing`，并保留写前备份与写后回读。
- **缺失值不等于 0。** 缺少的指标保持空白并附上原因；Schema 驱动上架只创建草稿，不会直接上线发布。
- **机密留在本地。** 凭据和 cookie 不进入仓库；仪表板仅监听本机回环地址。

## 文档

- [命令参考](docs/REFERENCE.md) — 命令、选项、数据定义与响应说明。
- [Seller Ops](docs/SELLER_OPS.md) — 领域 CLI、MCP 工具与本地商品上架流程。
- [覆盖范围](docs/COVERAGE.md) — 已覆盖的卖家中心页面/接口，以及已知缺口。
- [OneTalk API 说明](docs/ONETALK-API.md) — OneTalk 会话读取与回复流程的实现细节。
- [Agent 技能](skills/) — 可安装给 AI 助手的工作流程。
- [测试说明](test/README.md)与[第三方声明](THIRD_PARTY_NOTICES.md)。

## 开发与测试

```sh
npm test
python3 -m unittest discover -s test -p 'test_*.py'
```

两套测试都使用固定测试数据离线运行。Python 测试使用标准库；渲染与 Seller Ops 的运行时依赖列在 `requirements.txt` 中。

## 许可证

MIT © 2026 Moonlit Pages。详见 [LICENSE](LICENSE)。
