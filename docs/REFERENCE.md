# 详细信息：命令、选项和数据定义（针对开发人员）

阿里巴巴卖家CLI 3个，广告分析技能1个。 `alibaba-data` 使用卖家中心 HTTP API、`alibaba-inquiry` 在 OneTalk HTTP API 内发送/通话/检查命令（保存登录 cookie，不使用浏览器），`alibaba-accio` 使用 Accio Work 应用程序的本地网关（不使用浏览器）。

|查询响应 `alibaba-inquiry` = OneTalk 对话框操作 |数据分析 `alibaba-data` = 阅读/分析全部 | Accio Work `alibaba-accio` = 网关读取工具 |
|---|---|---|
|回复·交换名片·PDF/发送文件·产品卡（立即发送+API回读）·对话列表·已读对话·已读/未读·模板·标签|查询数据（列表、统计、按产品查询、查看的产品、国家/地区、垃圾邮件、买家评分）、广告报告（Manual、AI Smart）、AI 转化详情、Product Analyzer、关键词、出价、广告分析 |店铺总结/趋势/每月诊断/星级，近期询价对话/消息，效果0·低分产品，市场（行业国家排名/趋势/热门产品），RFQ历史记录-仅限阅读工具，基于GGS卖家账户|
| `alibaba-inquiry reply --account A --inquiry-id N --text-file r.txt` | `alibaba-data inquiries list --account A --start 2026-11-01 --end 2026-11-15` | `alibaba-accio login` |
| `alibaba-inquiry send-card --account A --inquiry-id N` | `alibaba-data inquiries stats --account A --days 30` | `alibaba-accio status` |
| `alibaba-inquiry send-file --account A --inquiry-id N --path catalog.pdf` | `alibaba-data inquiries by-product --account A --start 2026-06-01 --end 2026-11-15` | `alibaba-accio shop summary --arg statisticsType=week` |
| `alibaba-inquiry send-product --account A --inquiry-id N --product-id P` | `alibaba-data ads products --account A --start 2026-06-01 --end 2026-11-15` | `alibaba-accio conversations` |
| `alibaba-inquiry template send --account A --inquiry-id N --template "Welcome"` | `alibaba-data 关键字推荐 --account A --start 2026-06-01 --end 2026-11-15 --product <产品 ID 或部分名称>` | `alibaba-accio 特点 --tested` |
| `alibaba-inquiry tag add --account A --inquiry-id N --tag "VIP"` | `alibaba-data ads quality --account A --start 2026-06-01 --end 2026-11-15` | `alibaba-accio 调用 <工具> --arg k=v` |

- 数据命令是只读的。没有代码可以更改广告、出价、预算或活动。
- 写入查询窗口命令是基本预览，并检查实际对话以检查收件人和文本。实际发货时，需要`--send --confirm-token <令牌>`和`ALIBABA_SELLER_ALLOW_SEND=owner-approved`。名片、文件和产品卡仅通过 OneTalk 聊天消息发送（不通过电子邮件等其他途径）。
- 广告分析技能：[`skills/alibaba-ad-analysis/`](../skills/alibaba-ad-analysis/SKILL.md)（在此存储库中）。
- 旧名称 `alibaba-seller <命令>` 也保留（均为 CLI 指令）。
- 旧门数据名称 `alibaba-inquiry list|stats|by-product` (·`inquiry list` …) 也按原样工作。实际上，它运行 `alibaba-data inquiries …` 并向 stderr 宣告新名称。

## 文件夹·产品风险·订单·AI 知识库

常用执行：`alibaba-data <命令> --account <帐户密钥> --transport api --fresh [--json|--csv]`。
`--from <转储文件夹>` 可以在没有 HTTP 的情况下重用，即使重用时，它也会检查允许的列和行完整性。
这些都是当前的快照。 `--start/--end/--days`仅指定收集文件夹的请求间隔，不按日期过滤服务器数据。
如果您将多个快照传递给 `--from`，它将使用最近捕获的一个。

|命令 |响应和输出协议|
|---|---|
| `inquiries folders` | `queryFolders.htm`：客户组·用户/系统文件夹·查询类型。仅允许分类、名称和计数。 ID · 买家字段在保存前被删除。未返回的计数为空，并且不被文件夹数量或 ID | 替换。
| `products risk-counts` | `product/governance/negative/count`：`governanceType`、`count` 原始。估计型号编号不翻译|
| `products power-score` | `asyQueryProductsListWithPowerScore.do`：产品id·主题·状态·tradeType、`productPowerScoreDetails`计算状态·分数·质量分数·修改时间。使用 `count` 验证所有页面 |
| `products risk-tasks` |将`asyQueryProductsList.do`和`count`的所有产品进行对比后，将其中的100个产品绑定到`productIds`上，查询`asyQueryRiskTaskCount.do`。只打印返回的productId/count；不要为每种产品都用零填充空白地图 |
| `orders list` | `queryOrderList.json`：与`orderStatus@all`、`data.pagination.totalRecord`对比直至页尾。只允许下单ID·创建时间·bizCode·状态·商品数量·币种·totalAmount.number/numberStr。 buyer/seller 对象·姓名·联系人·备注·地址不保存/打印 |
| `knowledge metrics` | `queryKnowledgeMetrics.do`：buyerSearchCallCount·fileCount·smartReceptionCallCount·totalCallCount原始。未估计呼叫指标的聚合周期，因为它位于响应中 |

RFQ存储搜索/知识库存储容量是设置元，不是帐户数据，因此被排除（原因是`lib/bundles.json` `excluded`）。

所有表都保留响应值。缺少的字段显示为空格和 `missing_reason`，正常的空响应显示 stderr 的 0 行指南。
`completeness` 显示接收的行数、服务器总数和完成状态。对于没有总数的单个答复，会指出原因。
完全不一致/更改、重复页面或达到页面限制均属于失败。默认安全上限为600页，与现有收集器相同，可以通过`--max-pages`进行调整。
HTTP/业务错误以退出5退出，留下实际的HTTP状态·代码·消息/消息。身份验证/网络错误也不会将第 0 行更改为成功。
商品 API 使用屏幕 Origin 和 `xman_us_t` 内部 ctoken 的 URL 绑定，并且不会将 cookie/令牌写入转储。

## 笔记本电脑安装（如上图）

**1。看看您需要什么**

```sh
node -v # 必须是 v22 或更高版本（如果不是：brew install node）
python3 -V # 3.9及以上
放在一边 --version # Aside CLI。如果没有，安装 Aside 应用程序后将出现 ~/.local/bin/aside。
```

**2。下载/安装**（无需安装外部包）

```sh
git clone https://github.com/Moonlit-Pages/alibaba-seller-cli-and-mcp.git ~/Documents/Codex/repos/alibaba-seller-cli
cd ~/Documents/Codex/repos/alibaba-seller-cli
npm 链接 # alibaba-inquiry · alibaba-data · alibaba-accio · alibaba-seller 命令出现在 PATH 中
alibaba-inquiry --help
alibaba-data --help
npm test # 离线测试（无需浏览器或网络）
```

如果`npm link`是权限错误，则在`npm config set prefix ~/.local/npm-global`之后，将`export PATH=~/.local/npm-global/bin:$PATH`放入`~/.zshrc`，然后再次放入`npm link`。如果这不起作用，请直接将其称为`node ~/Documents/Codex/repos/alibaba-seller-cli/bin/alibaba-data.mjs …`。

**3。检查 Aside 连接**

Aside 可用于登录、解决验证码以及显式发送 REPL HTTP。基本数据和查询查询均使用存储cookie。

```sh
除了 --host local repl "console.log(1)" # 1 应该被打印。如果没有反应，请再次打开Aside应用程序。
```

- Aside个人资料 `u0`（如果是第二个个人资料则为`u1`...） 您必须在浏览器中登录阿里巴巴卖家中心。
- 一次只能调用一个 Aside。如果另一个会话正在使用相同的 Aside，请等待其完成。

**3-1。使用 HTTP API 作为存储 cookie** (Mac/Windows)

获取登录cookie为`alibaba-data 登录 --account <帐户密钥> --browser chrome`。
之后，数据命令调用`--transport api`，查询命令使用存储cookie调用HTTP API。
浏览器选择仅适用于 `login --browser chrome|edge|aside`。

**4。帐户配置文件** — 位置 `~/.aliops-ops/seller-report/accounts.json`（在存储库之外。其他路径是 `--config`）

```sh
mkdir -p ~/.aliops-ops/seller-report
cat > ~/.aliops-ops/seller-report/accounts.json <<'JSON'
{
  “<帐户密钥>”：{
    "loginId": "<卖家登录ID>",
    "outDir": "/Users/<Mac 用户>/30_Assets/<客户>/seller-report",
    "asideAccount": "u0",
    "keychainService": "aliops-<客户>-seller",
    "keychainAccount": "<登录电子邮件>"
  }
}
JSON
chmod 600 ~/.aliops-ops/seller-report/accounts.json
```

- `<帐户密钥>` 是任何英文密钥（例如 `mystore`）。将此密钥写入命令的 `--account` 中。客户名称不在代码中。
- `loginId` = ID 用于登录卖家中心。检查Aside cookie中是否包含`decodeURIComponent(document.cookie).includes(loginId)`代码。如果为空，则会被拒绝，如果不合适，则会被视为另一个卖家并被停止（退出代码 3）。 `keychainAccount` 可能会有所不同，因为它是登录电子邮件。
- 仅限钥匙串的密码：`安全 add-generic-password -s aliops-<客户公司>-seller -a <登录电子邮件> -w`（根据提示输入）。它不会保留在文件、参数或日志中。

**5。第一次运行**

```sh
alibaba-data login --account <account key> # 如果会话已经存在则跳过
alibaba-data 查询列表 --account <账户密钥> --days 7 --limit 5 # 查询列表 5 行
alibaba-data 广告报告 --account <帐户密钥> --start 2026-11-01 --end 2026-11-15 --out ./ads
```

生成的转储存储在 `outDir/sellercentral-raw-<start>_<end>/` 中。由于它包含买家数据，因此请勿将其附加到存储库或聊天中。

**5-1。从您常用的浏览器导入登录信息**（卖家中心会话登录到 Chrome/Edge 而不是 Aside）

```sh
alibaba-data 登录 --account <帐户密钥> --browser chrome # 自动配置文件选择（1 个 loginId 匹配）
alibaba-data 登录 --account <账户密钥> --browser 边缘 --profile "Profile 1"
alibaba-data 登录 --account <帐户密钥> --browser chrome --user-data-dir "<其他 Chrome 数据文件夹>"
alibaba-data login --account <account key> --browser chrome --sign-in # 使用钥匙串密码登录专用配置文件
alibaba-data 会话状态 --account <帐户密钥> # {"session":"valid|expired|wrong_account|none", ...}
```

- 仅读取和存储该配置文件的 alibaba.com cookie。屏幕上仅显示数量、域数量、来源（`chrome:Default`）、`route`（sqlite|cdp）、`store`（keychain|file600|dpapi）和保存时间。
- 保存：macOS = `~/.aliops-ops/seller-report/cookies/<账户密钥>.bin`(AES-256-GCM，钥匙是钥匙串`alibaba-seller-cookies`)。 Cookie JSON 超出了 `security -i` 一行限制（大约为 4 KB），并且仅将密钥放在钥匙串上。 Windows = `%APPDATA%\alibaba-seller-cli\cookies\<账户密钥>.bin`(DPAPI)。
- 如果您排除 `--profile`，则会有一个登录 cookie，并且 loginId 会选择正确的配置文件。如果有多个，则显示列表，退出代码为 64。如果没有，则仅显示每个配置文件的匹配项，退出代码为 3。
- Windows：解锁DPAPI的`Local State`密钥以读取AES-256-GCM cookie（`v10`/`v11`）。 Chrome 127+的`v20`（应用程序绑定加密）无法使用此方法解决。那时，浏览器在临时配置文件副本中无头启动，并以 CDP `Storage.getCookies` 形式接收（`route: cdp`，在 Mac 上强制为 `--via-cdp`）。如果浏览器打开并且cookie文件被锁定，则转到相同的CDP路径，如果复制也被阻止，则“关闭浏览器并重试”（退出代码69）。
- 如果不是：macOS Chrome从CDP路径中删除复制的cookie并返回0（2026-11-17实测，退出代码69）。 Mac 使用默认路径 (sqlite)。我还没有在实际的Windows中尝试过Windows v20 CDP路线。 `--browser aside`以与Chrome相同的方式读取Aside配置文件的cookie文件（`~/Library/Application Support/Aside/<配置文件>/Cookies`，钥匙串`Aside Safe Storage`），如果`--profile`不存在，则选择与loginId匹配的Aside配置文件（`aside repl`没有cookie API，测量2026-11-18）。当出现钥匙串权限窗口时，选择“始终允许”。没有CDP路径。
- 当数据命令遇到登录过期时，将从保存的源浏览器/配置文件中重新读取 cookie，并且仅重试一次。此外，如果过期，退出代码为 3。
- `--user-data-dir DIR`：读取该文件夹的配置文件，而不是默认的 Chrome/Edge 数据文件夹（可与 `--profile` 一起使用）。即使过期，该文件夹仍保留在存储源中并可再次读取。
- `--sign-in`（仅限Chrome/Edge）：在专用配置文件`~/.aliops-ops/seller-report/chrome-profiles/<账户密钥>`（Windows `%LOCALAPPDATA%\alibaba-seller-cli\chrome-profiles\<帐户密钥>`）中将安装的Chrome作为离屏窗口（`--window-position=-2400,-2400`，不是无头）打开，并在帐户设置中使用密码`keychainService`/`keychainAccount`登录（电子邮件→Continue→密码两步屏幕也处理）。密码仅进入钥匙串 → 启动器标准输入 → 密码字段。登录的浏览器传递并存储自己的cookie（`route: live`）。 Mac Chrome 158 使用新的配置文件 cookie 作为 `v11`，并且不会使用钥匙串密码“Chrome Safe Storage”（实际的 2026-11-17）打开。所以cookie文件（sqlite）不会被再次读取。过期后，请再次打开同一个专用配置文件，如果您仍处于登录状态，请再次登录，或者再登录一次。
- 如果 `--sign-in` 停止（退出代码 3，韩国原因）：滑块/验证码（即使在 1 次拖动尝试后仍然存在），需要两步验证码，即使在密码后也可以登录屏幕，以其他卖家身份登录。您可以在屏幕上显示专用配置文件，直接浏览它，然后再次执行相同的命令。如果钥匙串中没有密码，则退出代码 3；如果浏览器丢失或执行中断，则退出代码 69。
- `engine/cookie_store.py 加载|刷新<账户密钥>`是父进程仅通过管道读取的命令（发送cookie值）。不要直接敲终端（如果是终端，会被拒绝）。

**当钥匙串停止时**：如果钥匙串呼叫 (`security`) 在 15 秒内没有应答，则呼叫将挂断，并通过 69 提供退出代码（如果批准窗口在锁定的钥匙串或没有 GUI 的 SSH 会话中不可见）。查看 Mac 屏幕上是否有批准窗口，或者返回 GUI，然后在终端中返回 `security unlock-keychain ~/Library/Keychains/login.keychain-db`。等待时间为`ALIBABA_SELLER_KEYCHAIN_TIMEOUT=30`（秒）。同时，cookie 读取会转到 CDP 路径，保存会转到只有您可以读取的文件 `~/.aliops-ops/seller-report/cookies/<账户密钥>.json`（权限 600、`store: file600`）。读取时，使用现有文件中最新的文件。

**6。技能连接**（Claude Code·Codex使用广告分析技能）

```sh
ln -sfn ~/Documents/Codex/repos/alibaba-seller-cli/skills/alibaba-ad-analysis ~/.claude/skills/alibaba-ad-analysis
ln -sfn ~/Documents/Codex/repos/alibaba-seller-cli/skills/alibaba-ad-analysis ~/.agents/skills/alibaba-ad-analysis # Codex 如果有共享技能文件夹
```

更新：`cd ~/Documents/Codex/repos/alibaba-seller-cli && git pull`（链接，因此无需重新安装）。

## 安装Windows（PowerShell）

离线测试在GitHub、Actions、`windows-latest`（`.github/workflows/test.yml`）中运行。 **我从未真正运行过 Windows + Aside + 卖家中心**（没有 Windows 设备）。如果您是第一次运行，请告诉我结果。

```powershell
winget install OpenJS.NodeJS.LTS # 节点 22 或更高版本
运行 winget install Python.Python.3.12 # py -3 （按照 py -3 → python 的顺序自动选择 CLI，可指定为 ALIBABA_SELLER_PYTHON）
git clone https://github.com/Moonlit-Pages/alibaba-seller-cli-and-mcp.git $HOME\Documents\alibaba-seller-cli
cd $HOME\Documents\alibaba-seller-cli
npm link
npm test
alibaba-data --help
```

- 密码/网关令牌存储：Windows是DPAPI（目前只有Windows用户可以解锁）文件`%APPDATA%\alibaba-seller-cli\secrets\<服务>@<帐户>.dpapi`。没有外部包。输入（仅输入值，不会保留在屏幕上或记录）：
   ```powershell
   $p = Read-Host -AsSecureString "卖家中心密码"
   [Runtime.InteropServices.Marshal]::PtrToStringBSTR([Runtime.InteropServices.Marshal]::SecureStringToBSTR($p)) | py -3 engine\secret_store.py set aliops-<客户>-seller <登录电子邮件>
   ```
   macOS 将相同的命令放入登录钥匙串中（与 `security` 相同的位置）。
- 帐户设置文件：`$HOME\.aliops-ops\seller-report\accounts.json`（内容如下面的步骤4。`outDir` 与`C:\\Users\\<用户>\\…` 一样是双反斜杠）。
- Aside数据文件夹：默认`$HOME\.aside`（假设与macOS结构相同，否则指定为`$env:ALIBABA_SELLER_ASIDE_HOME`）。 `aside` 指令在 PATH（包括 `aside.cmd`）中查找。
- Accio Work：已确认该应用程序仅在macOS中使用`$HOME\.accio\accounts\<id>\.accio\runtime\gateway-cli.json`。如果Windows的位置不同，请将`.accio`文件夹指定为`$env:ACCIO_HOME`。

## 期间

period 命令解释 `--start YYYY-MM-DD --end YYYY-MM-DD` 并在聚合之前截断结束日期。广告报告将解释的日期放入API的`beginDateTime`/`endDateTime`中。

- `--days N` = 美国太平洋地区，截至昨天的最近 N 天（与卖家中心 `Last N days` 同期），`--weeks N` = 最近完成的 N 周（PST 周日至周六），`--all` = 美国太平洋地区，截至昨天的最近 181 天（卖家中心效果报告可视范围）。所有内容均在内部更改为开始/结束，并且仅使用一种类型的周期选项。
- 如果格式不正确或者start > end，将会被拒绝。美国太平洋 `--end` 较昨天晚截至当天警告。警报格式：`--end <结束日期> 尚未计算（美国太平洋昨天 <聚合日期>），因此被截断为 <聚合日期>`。
- 超过 91 天的范围被分成 91 天的窗口，为每个窗口转储 (`<转储>/w-<开始>_<结束>/`)，并合并在报告中（同一产品/营销活动/日期行仅一次）。
- 将`query_start`和`query_end`（实际查询范围）添加到每个输出行。公布的日期为美国太平洋日期 (`timeUs`)。

## 完整命令

```sh
alibaba-data inquiries list   --account A --start 2026-11-01 --end 2026-11-15 [--unread] [--type product|company|tm] [--country US] [--status 0] [--limit 20]
alibaba-data inquiries stats  --account A --start 2026-11-01 --end 2026-11-15
alibaba-data inquiries by-product --account A --start 2026-06-01 --end 2026-11-15
alibaba-data 广告报告 --account A --start 2026-06-01 --end 2026-11-15 --out ./ads # 产品 × 天 · 活动 × 天 · 帐户 × 天 CSV
alibaba-data ads products   --account A --start 2026-06-01 --end 2026-11-15
z 行与 API totalRows）。如果收到的较少，则退出 3，再次执行相同的命令 = 接管
alibaba-data 广告质量 --account A --start 2026-06-01 --end 2026-11-15 # L1+ 买家点击率（第一）·询价·L3+·1 次询价 费用：每个广告系列、每月、每期总计
alibaba-data ads conversions --account A --start 2026-06-28 --end 2026-11-15
alibaba-data 关键字 --account A --start 2026-06-01 --end 2026-11-15 [--seed 血清] [--nd 30d] [--no-index] # 3 种关键字 raw
alibaba-data 关键字推荐 --account A --start 2026-06-01 --end 2026-11-15 --product <产品 ID 或部分名称> [--top 10] # 为该产品推荐 10 个关键字
alibaba-data 关键词推荐 --account A --start 2026-06-01 --end 2026-11-15 # --product 如果没有，只是一个产品列表（说明选择）
alibaba-data 关键词推荐 --account A --start 2026-06-01 --end 2026-11-15 --all-products # 所有产品批量
alibaba-data bids           --account A --start 2026-06-01 --end 2026-11-15
alibaba-data analytics products --account A --start 2026-10-01 --end 2026-11-14 [--granularity week|month]
alibaba-data analytics products --account A --weeks 4
alibaba-data combine products --from /path/to/bundle --json
alibaba-data combine keywords --from /path/to/bundle --csv
alibaba-data combine daily --from /path/to/bundle
alibaba-data combine compare --from /path/to/bundle-a --from-b /path/to/bundle-b --json
alibaba-data dump           --account A --start 2026-06-01 --end 2026-11-15 [--pages ads-report,inquiries] [--resume]
alibaba-data pages
```

- 输出：默认为表（前30行），`--json`，`--csv`。如果是 `--out DIR`，则每个表的文件为 CSV。
- 使用已收到的转储重新计算：`--from <转储文件夹>` 而不是 `--account`（如果有多个窗口，则多次）。我不使用浏览器。
- 缓存：调用 `--account` 时，如果相同的页面已存在于相同的帐户/周期转储文件夹中（状态正常，相同的表/种子/周期）并且今天或窗口结束后 3 天收到，则不会再次收到（stderr `缓存使用情况：...`）。获取新的 = `--fresh`。
- 周期 0 信息（stderr 单行）：如果广告账户/营销活动/产品日表全部为 0，则广告命令为 `此期间广告费用及点击次数0（广告关闭）`（GGS 帐户日表即使在广告费用支出当天也是 0，因此也会查看营销活动/产品表）。询价订单为`期间0次询价（最后询价YYYY-MM-DD）`，`analytics products`为`Product Analyzer 搜索展示/点击 0`。
- 查询列表 API 没有日期条件，因此来自该帐户的所有查询都以页面形式接收。买家资料（每个查询 3 个请求）仅附加在 `--start..--end`（美国太平洋日期）内进行的查询，该期间之外的号码保留为 `skippedOutsideWindow`。 `查询页=N 行=已接收/所有配置文件=n` 被写入每个页面的 stderr。
- 实时执行仅转储必要的页面（例如，`inquiries list` = `inquiries` 页面，`ads quality` = 查询、广告报告、营销活动、产品分析、关键字）。转储位置：`<outDir>/sellercentral-raw-<start>_<end>/`（更改为`--dump-dir`）。

### 捆绑组合

`--from` 不是原始转储，而是单个 `alibaba-seller-bundle/1` 捆绑包。组合为`manifest.json`
它仅读取 `<slug>/result.json`，不使用帐户设置、cookie 或网络。
始终保存 `<捆绑>/combine/<类型>.json` 和 `.csv`。标准输出默认JSON，替换为`--csv`。
JSON 架构是 `alibaba-seller-combine/1`。 `key`为组合键，`fields`为各栏（`ko`）的含义、单位、来源、期间、判断标准、
`sources`为读取的源表及其行数，`notes`为遗漏、排除、比较注意事项。
CSV 具有与 JSON `rows` 相同的列/行，并且 null 是空单元格。架构和元数据是从 JSON 读取的。

|类型 |组合键|来源和汇总标准|
|---|---|---|
| `products` | `product_id` |该广告是 `ads report/product_day` 的总和，之前已经删除了重复的广告。如需广告咨询，请联系 `mcCnt`。 Product分析仪保留了`analytics products/analytics_products`的实际`covered_start/end`和`granularity`。如需查询，请使用列表中的直接产品ID，如果没有列表，则仅使用`inquiries by-product`中的编号`inflow`。订单仅计算具有产品 ID 的唯一订单，并且是当前列表的快照。目前，`orders list`投影没有产品ID，因此订单号为空。 |
| `keywords` | `keyword`、`product_id` | `ads tables` Word Report每日Optional Keywords（`ad_*`）和Search Terms（`search_term_*`）单独计算。如果没有表，则使用与`keywords/keywords`相同的广告表投影，但由于没有广告询价（`cvr3`或`businessLeadsCnt`），因此每次询价费用也为空。产品流入搜索词取自`keywordEffect`，如果没有找到，则取自`analytics_product_keywords`。该索引仅基于关键字，不会跨产品添加。 |
| `daily` | `date` | `ads report/account_day` 总和、`store summary/store_summary` 按日期汇总、`us_date` 查询列表中的行数（替换：`inquiries stats` 中的相同维度）。广告/查询日期以美国太平洋为基准，由于没有时区，因此商店服务器日期按照指示设置。服务器查询范围之外的存储单元为空。不要用产品金额代替账户广告价值。 |
| `compare` | `table_kind`及各表的键| A·B 两个键的并集。使用原始日期，不同日期不按顺序排列。 `period.a/b` 是每个清单的源，`bundle/bundle_b` 是路径。 `<类型>_<列>_a/b/delta/change_rate`为原值·B−A·(B−A)/A。无值、索引`nd`不匹配、A=0的原因留在相应比较列的`_reason`中。即使A=0，也会计算差值。 |

- 产品ID为数字字符串，日期为`YYYY-MM-DD`。将关键字更改为小写字母并仅删除前导和尾随空格。 `keyword_raw` 中保留了一种实际的观察符号。没有产品 ID 的广告/索引行不会从标题或相同搜索词推断产品。
- 丢失表、失败和跳过命令的原始数据不计算在内。如果没有其他正常来源，则为null，如果有空表或没有成功的key，则不填充0。如果每日某一行没有值进行聚合，则指标之和为null。
- CPC为广告费÷点击量，每次询价的广告费为广告费÷广告表询价量，`ad_ctr`为广告点击量÷展示量，`analyzer_inquiry_rate`为Analyzer询价量÷访客量。同一行提供`_num`·`_den`和`_reason`，无法计算。区分源的真0和空值。
- Product Analyzer 访客数是截止周/月的总和，不同时期之间可能重叠。由于仅读取投影到现有 Analyzer 报告中的值，因此无法在包中检查报告是否将原始空白值更改为 0。
- 在 Word 报告中，从总和中减去可能重复的种子过滤器行。当替换为`keywords`的广告投影时，如果有多行具有相同的key/date，则无法区分campaign/filter，因此该key的相关指标之和为空。
- Keyword指数是查询时的相对周期（`keyword_index_nd`），而不是捆绑的绝对周期。跨多个种子的重复指数不会相加，并且冲突的值为空。 `keyword_index_observed_at`是bundle命令结束时间，不是源采集/聚合结束时间。

### analytics products (Product Analyzer)

- 卖家中心每期调用API（`mydata.alibaba.com/self/.json`、`getVipEffectiveProductsAndStats`、`vip/product/getProdcutSummary`）如Analytics > Product Analyzer。这个API不接收日期，只接收`statisticsType=week|month` + `selected=N`（最晚完成周期之前的N周期）。
- 所以，用PST周（周日~周六，基本）或月覆盖`--start/--end`，为每个周期调用它，并为每个产品添加它。由于仅部分包含在范围内的周和月全部包含在内，因此 `covered_start`/`covered_end`（实际求和周期）也会写入输出中。 `--weeks N` = 最近完成的 N 股。
- 最近完成的一周 = 今天之前的周六结束的一周 (PST)（周二更新）。将摘要响应中的 `statDate` 与 `analytics_periods.statDate_matches` 进行比较，了解计算的期间开始日期。
- 表：`analytics_summary`（总计）、`analytics_periods`（按时期划分的产品数量·statDate比较）、`analytics_products`（按产品Views·Clicks·CTR·Visitors·Add到收藏夹·Shared·Add进行比较·Inquiries·Inquiry率·人负责·P4P/KWA）、`analytics_product_keywords`（产品×传入搜索词×周期：浏览量·点击量·p4pViews·p4pClicks·p4pCampaignStatus）。
- Visitors 是按时段划分的访客人数之和（多个时段的相同访客重叠）。 Inquiry 比率 = Inquiries ÷ Visitors。
- 列表为最近一个月的 3，每周 120,000 个，其余仅提供汇总产品数量：产品列表 API（`getVipEffectiveProductsAndStats`）仅给出最近一个月的 3 个产品（`selected=1..3`），每周 12 个（`selected=1..12`）。对于较旧的时期，即使总计不是 0，列表也是空的，因此在 `analytics_periods` 中写入 `available: false` 和 `reason: product_list_api_window`，并仅填写汇总值（`summary_products` = `totalProductCount`、`summary_visit_products` = `totalVisitProductCount`、`summary_inquiry_products` = `totalFbProductCount`）。如果存在任何这样的时期或`statDate_matches`为假的时期，则将原因写入`analytics_summary.note`中，并以终止代码3结束（较少收到）。

### 指标定义（所有者确认）

- **L1+买家点击率**（`l1plus_click_pct`，买家质量第一指标）=广告表`fiGrowthClickCnt`之和（L1+ Clicks）÷`clickCnt` × 100之和。每日费率将重新计算为总和而不是平均值。按产品 (`ads products`)、按活动、按月份、按期间 (`ads quality`)。
- 询价=广告产品清单`cvr3`（阿里巴巴商机号，屏幕Conversions）。 `mcCnt`（广告查询）和`atmSessionCnt`（广告TM对话）分别放置在历史栏中。
- `conversion_rate` = 查询 ÷ 点击。 `cost_per_inquiry_usd` = 广告费用 ÷ 询价，`cost_per_inquiry_by_cpc_usd` = CPC ÷ 转化率。如果两者不同，则两者都保留。
- 如果查询原始为 0 并且点击原始为正数，则 conversion_rate 0，成本为空白，源字段为 `no_inquiry`。
- 示例：广告费用 $600，21 次查询 → 1 次查询 $28.57。

- 查询广告连接仅使用直接产品连接记录。没有产品的询盘不会分发到广告产品中，并会被标记为“无广告连接记录”。

### 按产品划分的广告费用

- 产品广告单（`component_ggs_whole_site_offline_product`）中没有`cost`。在整个转储过程中，如果您找到日期为 `productId`+`cost` 的表，则该值为 `spend_actual_usd`（源 = 该表）。
- 如果每个产品没有原始广告费用，则 `spend_actual_usd` 为空，来源为“每个产品没有原始广告费用”。 CPC · 每次查询的成本也是空白，总计仅增加实际值。如果没有实际值，也会显示总计，并带有空格和原因。
- 不要使用没有期间的productId+成本表，因为您不知道期间，但将其作为原因记录在收集完整性表中。

### AI 广告系列转化详情（广告转化）

- 接收与活动详细信息中弹出的转化列表相同的表格（`component_ggs_ad_shop_conv_detail`、productLineId 110101、campaignType 51），直至页面末尾为 `--start/--end`。这是商店范围内的 AI 转化，没有广告活动 ID 过滤器。
- 我们存储的唯一字段是这些（以及响应行 `fieldNames` 中的键名称列表，无值）：转化时间 (timeUs/chatTime)、广告产品 (productId·productName)、转换产品 (fbProdId·fbProductName)、国家/地区 (countryId)、流入 (channelDisplay)、转化类型 (fbType)、买家等级（buyerLevel·senderMbrGrowthLevel）、isRepeat·isLowQuality·isPunish。买家姓名、头像、个人资料URL、对话内容、会员号、fbId、订单URL在浏览器RAM（`allow`的`engine/pages.json`）中被丢弃。
- 列：`conversion_time`(chatTime) · `conversion_date`（chatTime 之前 10 个字符，无时区符号。按此日期过滤期间并添加 `ad_product_clicks_on_date`，即当天广告产品的点击。粒度 ALL，因此 timeUs 是搜索部分字符串） · `ad_product_*` · `converted_scope`（`product` = 转化产品）是，`shop` = 否 fbProdId，存储单位转换） · `converted_product_*` · `buyer_level`(buyerLevel) · `growth_level`(senderMbrGrowthLevel) · `channel` · `conversion_type` · `is_repeat` · `is_low_quality` · `is_punish`。
- 如果产品名称为API至`"0"`且为空，则填写产品广告标题`subject`，然后填写Product和Analyzer。有一个帐户的广告表为空 `subject`，因此 `ads conversions` 也会收到 `analytics-product` 页面。在这两个地方，没有标题的产品都留空。
- Product Analyzer(`analytics-product`) 仅给出关闭的周和月。 `--granularity month`（默认）如果请求期间（例如本月的最后 7 天）没有关闭月份，则搜索该期间内的关闭周并在注释中留下 `请求期间无休息月份 → 按休息周搜索`。如果没有关闭周，则结束代码为 5 和 `请求期间没有关闭的周或月`。
- 买家评级分两栏。屏幕切换规格卡显示为`senderMbrGrowthLevel`，因此`ads conversions`的规格L3+比例是基于`growth_level`的。
- `conversion_summary`:
  - `campaign_table_conversions`·`campaign_table_l3plus` = 活动日表cvr3·l3PlusCvr3之和（实际测量，与屏幕Conversions·L3+相同）。 `spend_per_conversion_usd` = 活动广告费用总和 ÷ cvr3 总和。
  - `detail_rows` = 规格行数。屏幕数量可能不同（包括重复/惩罚行）。
  - `channel_source`：如果响应行中不存在 `channelDisplay`，则为“无”。该名称仅存在于屏幕设置中。保存之前，在`engine/pages.json` `ai.conv_detail.allow`中读取原始密钥。
- `ads products`产品列表的`conv_detail_*`列显示规格中记录的每个产品的转化次数和买家评分。

### 关键词raw·推荐

- `keywords` = 每个关键字 3 个原始投票：
  1。 Word Report — Optional Keywords(`component_ggs_offline_keyword`)·Search Terms(`component_ggs_offline_searchword`)、AI(4、10型)·Manual(1、2)、`--start/--end`一览。
2。 Product Analyzer 按产品划分的买家流入搜索词（`keywordEffect`，每月）+ Keyword Analyzer (`getKeywords`)。
  3。 Keyword Index (Analytics > Keyword Index, `vip/kwIndex/searchWords`) = `keyword_index` 表：搜索指数(`pv`)·卖家规模=竞争程度(`resultCnt`)·点击率·增加/减少·12周期趋势。这个API只接收`--nd`（默认30d）窗口而不是日期。
- Keyword Index 每个种子（标题）每页接收 100 行，最多为 API 的总行数。 `--kw-pages` 是可选的上限，如果被上限截断，则返回不完整且退出代码为 5。种子 = `--seed`（多次），如果不是，则来自我们的数据（最大 5 `--max-seeds`，基于 stderr `种子：` 行）：
  - `--product`：该产品的前 2 个传入搜索词（按照点击和曝光的顺序）→ 该产品标题词（首先包含在该产品的传入搜索词中的词，然后是出现在我们的多个产品标题中的词=首先是项目/特性，最后是仅出现在一个产品中的名称）。不包括品牌字词（标题中的 90% 或更多）。
  - 否 `--product` (`keywords`·`--all-products`)：我们产品的两个或多个传入搜索词以及产品标题中包含的单词。如果没有传入搜索词，则为两个或多个产品标题中的词。
  - 不接受`--no-index`。如果您在没有`--product`的情况下调用`keywords recommend`，则不会收到，因为它只会显示产品列表。
- `keywords recommend --product X` = `--top`（默认10）一款产品的推荐关键词。对于产品，显示产品 ID 或部分标题（忽略大小写）。如果多项都正确，则显示列表，退出代码为 64。
  - 您收到的内容：Product Analyzer（产品标题/传入搜索词）+仅广告报告中的产品/关键字/搜索词表+产品种子的Keyword Index。我们不会收到询价清单或转换详细信息。
  - 表上一行=产品（产品单元）的时间段总和：广告曝光·点击·CTR·询价·L1+%（广告产品表），搜索流入曝光·点击（Product Analyzer），该产品在广告关键词/搜索词表中的行数。仅当广告关键字或搜索词表中有该产品或关键字的行时，每个关键字的广告列才会填充数字。
  - 候选仅根据产品特性：产品流入搜索词（Product Analyzer）、产品广告Word Report关键词、Keyword Index搜索词中的所有词都在产品标题中。
  - Keyword Index 无搜索量的候选者被排除（不推荐无搜索量依据的关键词）。
  - 输出 = `关键词 |分数 |搜索量 |竞争（卖家数量）|出价 USD |曝光|点击| CTR% |联系我们 | L1+%`，按分数顺序。没有数字的单元格是空白的（没有原始的）。底部一行的评分公式：
    `得分 = 搜索量² ÷ 竞争度`，空格算0。搜索量² ÷ 竞争度=KEI（搜索次数越多，卖家越少）。
- 号码来源：搜索量=Keyword Index `pv`，竞争=`resultCnt`（`--nd`窗口，默认30d）·曝光量·点击=产品Product Analyzer `keywordEffect`（周期总和）的搜索词，CTR=点击次数÷曝光量·询价=产品Word的广告Report `cvr3` · L1+ % = 该产品的广告 Word Report `fiGrowthClickCnt ÷ clickCnt` · Bid = 广告关键字表中的 Bid 列（如果不存在则为空，不被 CPC 替换）。

### 搜索词详细信息、访客、市场分析

常见：`--account A --transport api [--fresh] [--json|--csv] [--out DIR]`。仅使用 HTTP 存储 cookie，不切换到浏览器或 Accio。下面的周期是基于服务器的相对周期`nd`。不支持 `--start/--end/--weeks/--max/--all/--nd`，如果使用，将在请求之前失败。 `--from DIR`在没有账号的情况下离线重印，不会收到与保存条件冲突的`--keyword/--category-id/--days`。

|命令（`alibaba-data …`）|选项/默认 |回复 |
|---|---|---|
| `keywords index-detail` | `--keyword 'test widget'` 必需，`--days 7|30` 默认 7 |按前/后/上下文/扩展搜索词、国家/地区和趋势模块列出的表格 |
| `keywords category-top` | `--category-id N`、`--days 7|30` 基本型 7 |热门搜索原始 |
| `keywords breakout` | `--category-id N`、`--days 90|180` 基本型 90 |快速上升的原始搜索词，收集到最后一个空页 |
| `analytics visitor-keywords` | `--days 7|30|90` 基本型 30 |访问买家商店搜索词（`kwType=shop`）|
| `analytics visitor-products` |相同 |感兴趣的产品参观|
| `analytics visitor-categories` |相同 |类别收藏夹 (`dimName=cate`) |
| `analytics visitor-market-products` |相同 |所有感兴趣的项目 (`dimName=total_ab_prod`) |
| `analytics visitor-groups` |服务器快照 |买家团|
| `analytics market-keywords` | `--category-id N`、`--days 30` |市场搜索词排名|
| `analytics market-countries` |相同 |国家排名|
| `analytics market-summary` | `--category-id N`，服务器快照|市场综述|
| `analytics market-trend` |相同 |服务器返回趋势·`statDate` |
| `analytics seller-benchmark` |相同 |卖家构成/比例原始 |
| `analytics market-products` | `--category-id N`、`--days 30` | `blueRank`、`duvRank`、`abRank` 单独表和 `count` 元数据 |

- 自动类别：`category-top` 是 `getTopCateLv3Id` 第一行的最后一个数字节点，`breakout` 是同一第一行的第一个节点，行情分析是 `getTopLeafCateId` 第一行的第一个节点。它不是所有类别的总和。如果给出 `--category-id`，则跳过列表搜索。整个路径 (`家长 > 孩子`) 不作为 ID 传递。
- 访客查询条件为`byrGroup=visit`、`byrGrowthLevel=TOTAL`、`isDistinctCrossDay=Y`。组查询没有句点参数。访客页面与 `recordCount` 进行比较。如果连`--max-pages N`（默认30）都没有完成，则终止5，`--from`播放也保持失败状态。
- 该值与响应字段名称和值保持相同。我们不会将搜索索引转换为搜索次数或重新计算比例或排名。嵌套产品列表也按原样保留。每行的缺失/空字段输出空格和 `_missing_reason`。空数组向 stderr 输出零行指南。
- `request_context`是实际的`nd`、搜索词、类别等搜索条件。转储 `manifest.json` 中的日期仅用于集合管理目的，不会替换服务器上的相对周期/趋势日期。不要估计响应中未包含的期间的开始和结束日期。
- 成功由HTTP 200和任务代码0/200判断。 1000、1003、302 等输出实际代码/消息，结束 5，并将错误响应留在转储中。关键字搜索限制`isExceed=true`也是失败的。如果类别列表为空或者响应结构不同，则不会标记为成功。
- 这16条命令的集合页通过专用命令`keywords/analytics`来选择。它不包括在通用 `dump` 总体集合中，如果指定为 `dump --pages`，则提供专用命令。缓存按关键词、类别、时段分隔，仅重用同一天同一天的缓存。

捆绑合约基础：[Keyword Index](https://s.alicdn.com/@g/assets-group/ida-dataportal2-industry/0.0.268/pages/keyword-index-sale/index.js)、[Visitor Analyzer](https://s.alicdn.com/@g/assets-group/ida-dataportal2/3.0.25/pages/adviser-buyer/index.js)、[Market Analyzer](https://s.alicdn.com/@g/ma-spa/data-analysis-page/1.0.51/js/p_market-analyzer-index.js)。周期支持仅限于屏幕实际提供的值。市场排名/产品30天内交付，3类市场详情仅由`cateId`交付。

### Bid

- AI 营销活动（GGS，类型 51）：`ads-campaigns` 响应 `properties.maxPrice` = 1 转化目标价格（bidType 4、optimizeTarget Whole_site_fb）。
- 关键字：如果广告关键字表中有原始出价，则其值；如果不是，则为 null 和“无关键字原始竞价”。转换率、CPC和查询成本仅根据行的实际分子和分母计算。出价不用作实际每次点击费用。
- Manual活动（类型1、2）表是`engine/pages.json`的`ads-report.rangeTables`中的`manual.*`项目。如果收款完整性表显示对应表为“无”，则在检查实际HTTP请求/响应中的`tableName`·`filters`·`extendParams.context`后，更新固定收款合同。 `dump --pages ads-report`仅执行已注册的合约，不会捕获浏览器选项卡中的网络请求。

## Accio Work (`alibaba-accio`) — GGS 基于卖家账户

Accio Work 桌面应用程序为代理启动的本地网关按原样调用。 Aside·卖家中心不使用cookies。

- 网关：`http://localhost:4097`（由应用程序确定）。工具清单 `GET /mcp/proxy/tools`，致电 `POST /mcp/proxy {name, arguments, trace:{connectId}}`，认证 HTTP Basic `凤凰：<密码>`。
- 密码来源：每次打开应用程序时创建一个新密码并将其写入`~/.accio/accounts/<Accio账户>/.accio/runtime/gateway-cli.json`中。 `alibaba-accio login` 将值移动到 OS 秘密存储（Mac Keychain / Windows DPAPI，服务 `aliops-accio-gateway`），后续调用从存储中读取。当您再次打开应用程序并看到 401 时，请将其移回应用程序文件并重试。该值不会保留在输出、日志或存储库中。
- connectId：在应用程序中链接到 `connected-accounts.json` 的阿里巴巴帐户 (`alibaba:<connector_id>`)。如果多人的话，`--connector <部分名称>`。

**数据路径（默认 = 网关，后备 = 直接连接）** — 如果省略 `--transport`，则 `alibaba-data` 读取命令首先经过 `seller-gw` 和 MCP 服务器。服务器将存储库 HEAD 副本（`~/.aliops-ops/seller-gw/cli`）的 CLI 与 `--transport api` 一起运行，因此它是相同的引擎和相同的输出合约（`--json/--csv/--out`，退出代码）。如果网关关闭或服务器未注册或HTTP有错误，则向stderr写入一行`信息：通过网关失败（<原文>）→通过直连（api）接收`并直接接收。命令本身的rc（3·5·64）不会回退。不携带网关调用的可选读取，例如`--limit/--seed/--product/--granularity`，会直接静默连接。

```sh
alibaba-accio Attach # 将 HEAD + 服务器的副本放在 ~/.aliops-ops/seller-gw 中并注册 API (POST/PUT) /test → 连接，toolCount 2
alibaba-accio 分离 # enabled:false PUT（左注册；DELETE 为 409）
```

- 如果一个工具的结果很大，网关会截断中间的字符串。 `seller-gw`原子地将超过200k的答案写入`runs/<job>.json`并仅返回`result_file`，而CLI读取文件并输出整个stdout。
- 如果网关中存在另一台服务器公开相同的工具名称（`seller_central_read`），则第一个注册的服务器将做出响应。 `alibaba-data`将`server:"seller-gw"`发送到`POST /mcp/proxy`并通过自注册进行修复。



```sh
# 启动Accio Work APP + 连接阿里巴巴卖家账户（APP内）
alibaba-accio login     # {"login":"ok","secret_store":"keychain","seller_tools":285 …}
alibaba-accio status # 会话正常，连接帐户数，工具数
```

**命令**

```sh
alibaba-accio 特征 [--tested 变为] [--search ggs] [--read-only] [--format csv] # 特征表（如下）
alibaba-accio工具[--search店铺]#网关现在的卖家工具（可调用或不可调用）
alibaba-accio schema <tool> # 工具描述/参数
alibaba-accio shop summary|trends|report|metrics|merchant|star-rating|risk [--arg statisticsType=week]
alibaba-accio shop diagnosis --arg dailyScenarioCode=AGENTIC_DIAGNOSIS_PRODUCT_D   # OPPORTUNITIES·PRODUCT·STAR_RANK·TRAFFIC
alibaba-accio 对话 [--arg limitTimeStamp=<先前结果 nextTimeStamp>] # 20 个最近查询对话（只读，不处理读取，仅屏幕）
alibaba-accio 消息 --arg conversationId=... --arg startTime=<ms> --arg endTime=<ms> # 仅过去 30 天
alibaba-accio 产品 zero-effect | low-score [--arg minScore=0 --arg maxScore=5] | by-name --arg productName=<字>
alibaba-accio产品信息 --arg productId=… # 基本 queryType=主干、标题·图片·属性·SKU·MOQ·价格·关键词·包装
alibaba-accio 产品类别 --arg imageInfo='["<Image URL>"]' # 如果只给出 textInfo，网关给出[]（实际 2026-11-17）
alibaba-accio 行情 hot-products --arg 查询=… |机会| country-rank|趋势|详细|buyer-profile --arg cateId=<类别id>
alibaba-accio rfq history
alibaba-accio 调用 <工具> --arg k=v | --args '{… }' # 任何阅读工具
```

- 功能表=`accio/features.json`：285网关卖家工具（工具包`alibaba` 228 + `alibaba-ggs` 57）未称为102）。 `alibaba-accio features` 在表格中显示一个命令框。
- 称呼：仅限表中为 `读` 并且名称中没有写入动词（创建·更新·设置·保存·删除·提交·发布·编辑·发送·变异·上传·生成·优化·出价·预算·支付·充值...）的工具。其他（写作、运输、产品发行、广告出价/预算/活动更改、付款、充值、AI 创建/信用使用以及“如果不存在则自动创建”副作用工具）在请求之前被拒绝（退出代码 65）。
- 询价/买家工具结果仅在屏幕上显示（`--out` 被拒绝）。不要留下买家的姓名或联系信息。
- 如果工具返回 `success:false` 或 `payload.error_info=failed` 失败，它会发出 1 + 原因的退出代码，以便它看起来不像空结果。读取`payload.error_info=failed`（热门商品搜索上游间歇性故障），因此最多再次调用3次。如果 GGS 工具为您提供 `data` 作为 JSON 字符串，它将解压并显示它。
- 您还没有的：向代理 Accio 发送新问题并获得答案（积分使用 = 待写入），接收对话文件。

### `--transport accio`（Accio网关而不是cookie）

仅接受 `alibaba-inquiry conversations|messages|buyer`。输出的JSON密钥与cookie API相同（没有`--transport`），网关未给出的值是`null`。该对话仅通过`--buyer-ali-id`进行搜索（网关上没有查询列表工具）。

|命令 |网关工具|与cookie API（2026-11-17真实账户）对比|差异|
| --- | --- | --- | --- |
| `conversations` | `query_recent_conversation` | 1:1同一窗口中的对话id、订单、未读、上次时间、发件人、评分、下一个光标全部相同 |无群组对话，`chatType`·`lastType` = null，`modifyTime` 以秒为单位，`levelSource` = `contactLevel`，`--count` 向上舍入为 20（工具忽略计数） |
| `messages` | `query_conversation_msg` |常用消息id、顺序、时间、发件人、读同|系统通知（类型 9999·9998）缺失，`messageType` = null，`--with-text` 不 |
| `buyer` | `query_recent_conversation`（`contactLevel`·`contactCountry`）的对话线 |同级别/国家 | `joiningYears`·`potentialScore` 无，`levelSource` = `contactLevel`。不使用 `get_buyer_basic_info`，因为某些买家评级和国家/地区与 cookie 不同 API |

读取`alibaba-data`时，首先按照上面的数据路径使用网关，如果未建立连接，则在一行引导后回落到直接连接（api）。 `alibaba-inquiry`发送/读取标记（不调用写入工具）、Aside屏幕命令和`alibaba-data`的发现/`--from`/带自己选项的读取（`--limit/--seed/--product/--granularity`）仅使用直接连接（API）。

## 查询窗口（OneTalk）操作

```sh
alibaba-inquiry conversations --account A [--count 50] [--cursor T] # List of conversations (most recent), next page = nextCursor
alibaba-inquiry messages     --account A --inquiry-id N [--count 20] [--with-text]
alibaba-inquiry reply        --account A --inquiry-id N --text-file reply.txt
alibaba-inquiry send-card    --account A --trade-id N
alibaba-inquiry send-file    --account A --inquiry-id N --path catalog.pdf
alibaba-inquiry send-product --account A --inquiry-id N --product-id 1600000000000
alibaba-inquiry send-product --account A --inquiry-id N --product "搜索词" # 仅当恰好有 1 个候选词时发送
alibaba-inquiry buyer --account A --buyer-ali-id B # Rating/non-identification buyer information
alibaba-inquiry mark-read    --account A --inquiry-id N
alibaba-inquiry mark-unread  --account A --inquiry-id N
alibaba-inquiry reply --account A --buyer-ali-id B --text "..." --dry-run # Request summary only, nothing called
alibaba-inquiry template list --account A # Quick reply template id/name
alibaba-inquiry template send --account A --inquiry-id N --template "Welcome" # 以文本形式发送模板正文
alibaba-inquiry 模板发送 --account A --inquiry-id N --template "Welcome" --dry-run # 查找模板，仅正文长度（不查询，不发送）
alibaba-inquiry tags list --account A # Account tag (name, type, color, manual = tag attached by hand)
alibaba-inquiry tag add|remove --account A --inquiry-id N --tag "VIP" # Add/remove tag to the chat partner + readback
alibaba-inquiry inspect --account <account key> --buyer-ali-id <ID> # HTTP API
```

### API 路径 (`engine/onetalk_cli.mjs`)

- CLI 启动 Node 引擎（`engine/onetalk_cli.mjs`、请求者 `engine/onetalk_api.mjs`、发送者 `engine/onetalk_send.mjs`）并将 cookie 和请求 JSON 发送到 stdin（响应正文、文件路径和 cookie 不在进程参数中）。 The engine writes only one line of the result, JSON, to stdout.没有额外的包。
- Login: Seller Center cookie of the account saved by `alibaba-data login` (`engine/cookie_store.py load`, passed only through pipe). Cookie·csrf·h5 令牌值仅存在于引擎进程内，不会保留在输出、日志或文件中。如果 cookie 丢失或已过期（将您带回登录页面），请退出代码 2。
- 买家评级规则不在代码中：仅通过参数 (`--inquiry-id`/`--trade-id`/`--buyer-ali-id`) 选择要发送的对话。
- 端点：

|工作|致电 |
|---|---|
| csrf | `onetalk.alibaba.com/csrf/getToken.htm` |
|对话列表 | `onetalk.alibaba.com/message/pageListRecentConversation.htm` `{count, limitTimeStamp}` |
|阅读对话 | `onetalk.alibaba.com/message/listRecentMessage.htm` `{contactAliId, pointTimeStamp, forward:false, count}`（不处理读取）|
|运输 | `onetalk.alibaba.com/message/sendMessage.htm` `{messageType，内容，chatType，extParam，chatToken，receiverAliId：[买家，我]}` |
|上传文件 | mtop `mtop.alibaba.interaction.clouddisk.prepareSendFileWithGroup` → 上传 OSS → `...buildFileRelationWithGroup` |
|询价清单 | `message.alibaba.com/message/ajax/feedback/subjectList.htm` (`_csrf_token_` = `/message/ajax/csrftoken.htm`、`postId` 的值) |
|已读/未读 | `message.alibaba.com/message/ajax/feedback/markRead.htm` `{readStatus: read|unread, data:[{secTradeId}], listMode}` |
|产品搜索 (`--product`) | `hz-productposting.alibaba.com/product/managementproducts/asyQueryProductsList.do` `主题=<搜索词>`（与网页产品选择窗口相同的条件：显示/批准的产品、标题词匹配）|
|模板列表/文本| `message.alibaba.com/template/index.htm` 表单字段 `json={cmd:"list"|"find", params:{}|{id}}`（列表 = 名称，查找 = 正文 HTML）|
|帐户标签 | mtop `mtop.alibaba.icbu.tag.feature.query` v1.1 `{language, userRole:"seller"}` | mtop `mtop.alibaba.icbu.tag.feature.query` v1.1 `{language, userRole:"seller"}` |
|联系标签 | mtop `mtop.alibaba.icbu.contact.tag.batch.query` v1.0 `{targetIds:[aliId], tagObjType:1, tagTypeList:[1,2]}` | mtop `mtop.alibaba.icbu.contact.tag.batch.query` v1.0 `{targetIds:[aliId], tagObjType:1, tagTypeList:[1,2]}` |
|保存标签 | mtop `mtop.alibaba.icbu.tag.relation.save` v1.1 `{tagObjType:1, targetId, tagTypeList:[1,2], tagRelReqList:[{tagId, tagType}], userRole:"seller"}` (覆盖对手整个星号/直接标签：读取现有标签，加减一并保存) |

- 仅当模板名称 (`--template`) 完全相同、不存在、以该单词开头的名称、或者不存在则只有一个包含该单词的名称时，才会选择模板名称 (`--template`)。如果有两个或两个以上，则为候选人姓名和退出代码 64，如果没有，则为 `template_not_found`（退出代码 1）。文本作为网页屏幕发送，其中 `<br>` 替换为换行符并删除标签。
- 仅添加和删除带有星号 (1) 或自定义标签 (2) 的标签。缺少的名称/系统标记是 `tag_not_found`（终止代码 1）。保存后，再次读取以检查该标签是否存在以及是否维护其他标签（`otherTagsKept`）。如果已经处于该状态，`unchanged:true`无需保存。
- 如果有 0 个 `send-product --product` 搜索，则会显示帐户中已显示和批准的产品数量以及退出代码 64。如果有多个搜索，则显示考生 ID 和标题（最多 10 个），退出代码为 64。

- 消息类型（`messageType`）：1文本·57名片（cardType 1）·2000产品卡（cardType 2000）·53文件卡（cardType 12）·60图像。
- 指定对话：`--buyer-ali-id`（对话列表中的`buyerAliId`=contactAliId）或`--inquiry-id`/`--trade-id`（在查询列表中找到查询，并在对话中选择发送者帐户id=contactAccountId的对话）。 `mark-read`/`mark-unread`仅接受询价指定（需secTradeId）。
- 确认（回读）：发送前，记下对话顶部的消息 ID，发送后，重读对话最多 4 次（1.5 秒间隔），以找到上面发布的相同类型的 `send` 消息。文本必须为前 60 个字符，并且产品卡必须适合产品 ID、`ok`。如果找不到，请输入 `sent_not_confirmed`（退出代码 1）。读取标记重新读取查询列表，查看`hasUnread`是否发生变化。如果已经处于该状态，则不要调用 `unchanged: true`（400 被给予同一端点的请求）。
- 输出：对话列表为buyerAliId·级别·levelSource·未读数·仅最后一条消息类型/方向/时间（无名称·令牌）。 `buyer`仅输出API给出的buyerAliId·level·levelSource和countryCode·joiningYears·潜在分数。 1:1对话中仅由20人检查水平。 `levelSource`：具有评级 `userNewLevel`，无响应行 `no_buyer_info`，无评级字段 `no_level_field`，不是 1:1（不包括查找）`not_one_to_one`。如果没有等级，则为`level: null`，而`buyer`的缺失响应线为`status: "no_buyer_info"`。未能调用 API 是一个错误。如果有 0 个或多个候选者（`--product-id` 优先），`send-product --product` 将返回错误以及候选者数量。 `messages` 为 `--with-text` 的类型、方向、时间、id、文本（电子邮件和电话被阻止，300 个字符）。
- 所有装运/读取指示，无论成功还是失败，都在 `<outDir>/inquiry-replies.jsonl` 中的一行中（没有买家姓名或联系信息）。查看为 `alibaba-inquiry log`。对于同一查询（`flow run`），同一流仅发送一次。

### 客户面板/留言查询

`inspect` 使用查询列表 → querySummary → maDetail HTML GET → queryCustomerInfo JSONP 和消息 API。
HTML 脚本不运行，也不处理任何读取。 `found.products`是客户面板产品，
无法查看分为`null`和`productsReason`。该消息包含`--count`范围内的返回次数（默认20）和最后一次，
打印 `tail`，并隐藏联系信息。旧的 DOM 元素计数不在 API 中，因此出于某种原因将其标记为 `null`。
Flow 的检查也使用相同的 API。 `--dry-run`也进行事实调查，仅输出出货计划。
`ui probe`、`--runner`、`--shot` 和 `--button` 已删除。

## 买家信息

- 询价清单仅名为`message.alibaba.com/message/ajax/feedback/subjectList.htm`。它不会打开对话，因此读取处理不会更改（只读更改为 `mark-read`）。
- 仅保留浏览器中允许的字段：id、tradeId、时间、源代码、类型、产品 ID、国家/地区、回复状态、未读、垃圾邮件、设备以及名称 `level/grade` 的短代码值（例如 `L3`）。姓名、电子邮件、电话号码、标题和文本不会保存。响应中的键名称列表（无值）保留在转储清单的 `fieldNames` 中。
- 转储结果包括订单、RFQ 和访问者国家/地区等买家数据。结果仅保存在客户的资产文件夹中，原始文本不会附加到存储库或聊天中。

## 退出代码

0 正常 · 1 查询窗口操作失败（结果状态） · 2 会话过期（`login` 后重新运行） · 3 需要登录（登录到其他卖家，没有保存 cookie · 过期，即使再次读取也过期：原因是 stderr） · 4 找到 Token 类型字符串（结果已删除） · 5 阿里巴巴机器人确认页面 · 64 参数错误 · 65 Accio 写入工具被拒绝 · 69 钥匙串无响应 · 浏览器启动失败 · 77 安全网关被拒绝

`alibaba-ads` 分别承诺： 0 正常（包括 dry-run） · 1 请求失败（服务器拒绝，预确认被拒绝） · 2 连接不可用 · 会话过期 · 3 回读不匹配（已发送，但读取值与预期不同） · 64 参数错误 · 请求格式未验证（操作大于捕获的请求批次） · 不可逆更改 · 否 `--start-billing`在`campaign create` · 77 帐户被阻止（`wonnischoice`·`linea`）。

### 广告操作 (`alibaba-ads`)

`engine/ads_write.py` + `bin/alibaba-ads.mjs`。请求形状来自 2026-11-18 真实账户屏幕截图（specs.json 26 个，主要为 captured-xform）。
默认仅显示预览计划（dry-run）；`--yes` 才发送。发送前自动备份，发送后回读校验。手动创建活动默认会在创建后立即关闭（`--keep-on` 可保持开启）；创建本身需同时提供 `--yes` 和 `--start-billing`，因为创建后会立即激活并开始计费。

常见本体：`POST https://www2.alibaba.com<path>`、`application/x-www-form-urlencoded; charset=UTF-8`、`ads={"productLineId":110106}&type=normal&data=<JSON>&_csrf=<令牌>`。手动创建营销活动是 `productLineId=110101`。令牌和 cookie 不会留在输出或备份中的任何位置。成功检查是响应 `status:1000`。

```sh
alibaba-ads campaign set <campaign-id> [--name N] [--status on|off] [--budget N] [--bid N] [--week-budget on|off] [--hours "0,1,2,3"] [--countries CA,US,...] [--yes]
alibaba-ads products add|remove|pause|resume <campaign-id> <product-id...> [--yes]
alibaba-ads keywords add|remove|pause|resume|bid <campaign-id> <word...> [--price N] [--yes]
alibaba-ads campaign create --name N --budget N --bid N [--products ID...] [--keywords a,b] [--keyword-price N] [--hours "0,1,2,3"] [--week-budget on|off] [--keep-on] --yes --start-billing
alibaba-ads restore <backup-file> [--yes]
alibaba-ads backups [--account A] [--format json]
```

`campaign set` 一次仅接受一个字段（仅限预算+出价）。如果超过两个，则结束64。

下表仅供实施参考。

|操作|请求 |成本影响|格式来源|
|---|---|---|---|
|名称 | `POST /api/campaign/update` `{id,title,…}` |减少/无 |屏幕截图（读取响应变体）|
|上 | `/api/campaign/can/startup` → `/api/campaign/update` `{id,onlineStatus:1,…}` | `/api/campaign/can/startup` → `/api/campaign/update` `{id,onlineStatus:1,…}` |可能增加|屏幕截图|
|关闭 | `/api/campaign/update` `{id,onlineStatus:0,…}` |减少/无 |屏幕截图|
|预算/投标价| `/api/campaign/update/precheck`(模块`price`、`modifyNum`) → `/api/campaign/update` `{maxPrice,bidType,budget,weekBudgetStatus,needUpdateCampaignIds,modifyNum}` |可以通过提高 | 来增加屏幕截图|
|国家预算上限| `/api/campaign/update` `{id,weekBudgetStatus,…}` | on=可以增加 |屏幕截图|
|时区 | `/api/campaign/update/batch` `{campaignOperationList:[{id,syncPromotionHourConf:"0,1,2"}]}` |如果你减少它，它就会减少|屏幕截图|
|国家目标 | `/api/campaign/update/batch` `{campaignOperationList:[{id,syncPromotionRegionConf:"CA,US"}]}` | Add=可增加 / `all`·Reduce=减少 |屏幕截图|
|添加产品 | `/api/campaign/can/create` → `/adgroup/create` `{adGroupOperationList:[{productId,onlineStatus:1}]}` | `/api/campaign/can/create` → `/adgroup/create` `{adGroupOperationList:[{productId,onlineStatus:1}]}` |可能增加|屏幕截图|
|删除产品 | `/api/campaign/{id}/adgroup/delete` `{adGroupOperationList:[{id,productId}]}` |减少/无 |屏幕截图|
|产品停产 | `/api/campaign/{id}/adgroup/update` `{adGroupOperationList:[{id,onlineStatus:0}]}` |减少/无 |屏幕截图|
|产品恢复 | `/api/campaign/can/startup` → `adgroup/update` `{…onlineStatus:1}` | `/api/campaign/can/startup` → `adgroup/update` `{…onlineStatus:1}` |可能增加|屏幕截图|
|添加关键字 | `/api/campaign/{id}/bidword/create` `{keywordList:[{word,price,source}]}` |可能增加|屏幕截图|
|删除关键字 | `…/bidword/delete` `{keywordList:[{id}]}` |减少/无 |屏幕截图|
|关键字暂停/恢复 | `…/bidword/update` `{updateType:"update_status",keywordList:[{id}],updateInfo:{onlineStatus}}` |恢复=可能增加|屏幕截图|
|关键词出价| `…/bidword/update` `{updateType:"add_price",keywordList:[{id,price}]}` |可以通过提高 | 来增加屏幕截图|
|创建活动 | `/api/campaign/can/create` → `/api/campaign/create`(`type:2`, `productLineId:110101`) → 关闭 `onlineStatus:0` |可增加（创建后立即开启）|屏幕截图|

Read (raw value/readback): `/api/campaign/{id}` `data={}` → `title`, `onlineStatus`, `properties.budget`, `properties.maxPrice`, `properties.weekBudgetStatus`, `properties.operationScope.campaignScope.regions`/`syncPromotionHourConf` · `/api/campaign/{id}/adgroup/batch` · `/api/campaign/adgroup/count` · `/api/campaign/{id}/bidword/query` (keyword word → id interpretation).

`--yes` 顺序： Backup (`<帐户文件旁边>/ads-backups/<帐户>-<营销活动 ID>-<时间微秒>.json`, account·campaignId·action·before all·request·createdAt) → Pre-check (Turn on·Resume `can/startup`, Add `can/create`, Budget·Bid down `update/precheck`) → Write → Readback (up to 3 times) → If there is a discrepancy, it is different from 3. The default is dry-run 并且没有发送任何内容。

恢复：关键字添加↔删除、删除添加到原词·价格、出价·状态更新到备份值、产品删除→添加、创建→关闭（删除格式未捕获）。无法发出恢复请求的组合将 `--yes` 拒绝​​为 64。

Allowed actions (`CAPTURED_TYPES`) by campaign type: Manual (type 2) includes name, status, budget, bid, weekly budget, time zone, product add/delete/suspend/resume, and all keywords;自动交付计划（类型51·47）仅添加名称、国家和产品。其他类型/组合为64+原因。

创建会立即打开并计费，因为捕获中没有字段将其关闭。单独`--yes`会被当成64拒绝，而`--yes --start-billing`都需要发送。如果`--keep-on`不存在，则传输后立即将其关闭并读回。

不包括：自动投放计划（类型51·47）创建（因是套餐支付类型而排除）、总预算上限（手动活动屏幕上无字段，not-capturable）。

## 卖家中心操作（`alibaba-manage`）

`engine/manage_write.py` + `bin/alibaba-manage.mjs`。仅使用2026-11-18真实账户的一张屏幕截图（specs.json 69例-捕获的38·captured-xform 2·not-capturable 29）中的形状。
常见：基本dry-run（请求发送、输出前/后值、屏蔽令牌）、仅作为`--yes`发送、传输前自动备份（`<账户文件旁边>/manage-backups/`）、传输后回读比较（不匹配3）。

|命令 |请求 |评级 |格式来源|
|---|---|---|---|
| `products offline\|online --ids` | `POST us-productposting…/asyChangeDisplayStatus.do` `productIds,newStatus` |可逆（相反状态）|捕获|
| `products group --ids --group` | `POST us-productposting…/group_ajax.do?event=adjustGroup` `productIdList,groupId` |可逆（原组）|捕获|
| `products delete --ids` | `POST us-productposting…/asyDelete.do` `productIds,deleteType=product` |不可逆（恢复格式未捕获）|捕获|
| `showcase add\|remove --ids [--campaign]` | `POST www2 /api/campaign/<id>/adgroup/create\|delete` `{adGroupStatus,campaignType,adGroupOperationList}` / `{onlineStatus,adGroupOperationList:[{id}]}` |可逆|捕获|
| `showcase replace --ids ADGROUP --to PD` | `POST …/adgroup/replace` `{adgroupStatus,id,oldEntityId,newEntityId}` |可逆（反向更换）|捕获|
| `showcase sort --ids ADGROUP --to-index` | `POST …/adgroup/sort` `{onlineStatus,id,srcIndex,targetIndex}` |可反转（原数）|捕获|
| `rfq search-add --keyword` | `GET mysourcing …/rfq/mySearch/rfq_my_search_ajax.do` `params{keyword,…},type=new` |可逆 (`rfq search-delete`) |捕获|
| `rfq search-delete --search` | `GET mysourcing …/rfq_my_search_ajax.do` `params{"id":"<搜索 ID>"},type=delete,tracelog=list_del_my_search` |不可逆转（必须重新添加）|捕获|
| `rfq search-notify on\|off` | `GET mysourcing …/RfqMySearchNotifyAjax.do` `op=update,atm`（全账户一键切换，当前值`op=view`）|可逆|捕获|
| `rfq quote --rfq --price …` | `POST rfqposting …/rfq_quotation_post_ajax.do` `formData{product[],other,quoOpen,rfqId,…}` |外部交割不可逆转（一次性报价许可） |捕获|
| `rfq quote-template save` | `POST rfqposting …/rfq_quotation_draft_post_ajax.do` `formData,method=insert` |可逆|捕获|
| `promo coupon create [--shop]` | `POST marketing …/coupon/v2/createSellerCouponAjax.do` `名称,startMoney,discountMoney(分),couponParticipateList[{rangeType:shop,participateId}]`。 participateId是`--shop`，如果不是，优惠券屏幕中的`window.userInfo.adminAccountId` = `GET biz …/ggs/page/service/context.json`（失败·如果代码≠200，`…/web/service/proxy/context.json`） `data.userInfo.adminAccountId` |成本/外部影响（恢复=停止优惠券）|捕获|
| `promo coupon stop --id` | `GET marketing …/coupon/v2/terminateApplyAjax.do?couponTemplateId` |不可逆转| captured-xform |
| `promo discount end --id` | `POST marketing …/promotion/earlyTerminateActivityAjax.do` `activityId` |不可逆转| captured-xform |
| `promo event enroll --topic --protocol` | `GET marketing /enroll/sign.do?topicId&protocolId` |不可逆转/外部影响（签署条款和条件）|捕获|
| `shipping rename\|price-ratio\|carrier add` | `POST template …/luyou/ggs/updateTemplate.json` `json=<整个模板>`（概述像原版中的屏幕一样组装，仅覆盖要更改的空格；price-ratio = 顶部`discount`）|可回复（重新发送原文）|捕获|
| `shipping default --template` | `POST template …/luyou/settemplateDefault.json` `{"json":"{\"id\":…}"}` |可逆|捕获|
| `shipping auto-route on\|off` | `insertCarriers` 仅显示当前值 — 更改列未确认，`--yes` 64 |可逆|捕获|
| `shipping add-template --title --countries` | `POST template …/luyou/ggs/addTemplate.json` `json=<模板整个，ftId null>` |不可逆（不删除UI）|捕获|
| `store version rename --version --to` | `POST siteadmin /page/editPage` `pageType=6,pageId,pageName` |可逆|捕获|
| `store version publish --version` | `POST siteadmin /publish?pageId,pageType=6,commonPageType=100`（无文字）|可以恢复（直播前重新发布）|捕获|
| `store version delete --version` | `POST siteadmin /page/deletePage` `pageType=6,pageId` (拒绝直播·可删除=false) |不可逆（删除后无法恢复）|捕获|
| `settings message` | `POST message /feedbackset/index.htm` `json={cmd:updateForm,params{…}}`（仅更改空格）|可逆|捕获|
| `隐私设置 --set 项=所选值` | `GET profile /privacy/privacySettingShow.htm` → `POST /ajax/privacy/privacy_setting_update.do` `privaceSetting` |可逆|捕获|
| `reviews invite --order` | `POST fb /review/action/inviteReviewAction.do?reviewEntity=TAOrder&entityId` `inviteComment` |外部交付不可逆 |捕获|

读取（目标 ID 解释/回读，屏幕按原样调用的路径/参数/响应字段；正常响应的空列表 = []）：
`asyQueryProductsList.do`(statisticsType·repositoryType·imageType·状态·displayStatus·showPowerScore·页面·大小→`products[]`，显示状态`displayStatus` y/n，组`groupId/2/3`)·`group_query_ajax.do?event=listGroupCombine`(`data[]`)·`www2 /api/campaign/find/showcase`(`data`=活动id) · `/api/campaign/<id>/adgroup`(`data[]`，广告组 ID = `adGroupId`、Referer 展示屏幕) · `sourcing /rfq/ajax/my_search_list_ajax.do`（顶部阵列） · `RfqMySearchNotifyAjax.do?op=view`(`notify.sendAtm`) · `marketing querySellerCouponListAjax.do`(`data.sellerCouponTemplateList`) · `querySellerActivityListAjax.do`(`data.sellerActivityList`) · `template getTemplateList.json`（`data.templateSimplifyInfoList`）·`getTemplateInfoOverview.json?ftId&dispatchLocation`·`siteadmin /page/getPageTypeNew`→`/package/getPagePackageList`→`/page/list/keyword/packageId?pagePackageId`（现场=捆绑`currentPageId`）·`message /feedbackset/basic.htm`（`ASSIGN_DATA`）·`profile privacySettingShow.htm`（`#J-form`无线电·`data-parent`子）。
对于 siteadmin 请求，会话会附加 `cToken`（xman_us_t 中的 ctoken）、POST 和 `GET /csrf/ajax?cToken` 的 `parameterName=token` 附加到查询。

备份格式：`{帐户，操作，目标，createdAt，之前，之后，请求[不包括令牌]，恢复}`。 `restore`是①相同命令argv（产品展示、分组、展示、版本名称、基本模板）②原始请求正文（交付模板、设置个人信息）③`否： 原因`（删除、停止优惠券、结束折扣、签名事件、RFQ报价、审核请求）之一。要创建优惠券，请在发送后填写从列表中读取的 `couponTemplateId` 。

由于格式未经验证而拒绝 `--yes`：`shipping auto-route`（未经确认的更改字段）、`shipping carrier add`（验证 `basicRule` 正文未验证）、带有费率表的模板中的 `shipping rename·price-ratio`（在费率表之前截断正文的捕获正文）、智能 (smartEntrust) 模板中的 `shipping rename`（名称已修复：交付模板屏幕编辑捆绑包 `p_shipping-templates-entry-index.js` 的名称） `templateType === 'smartEntrust'`，挡住输入框，重新输入`name`中原来的名字。服务器也收到`{"code":0}`，但忽略标题（真实账户2026-11-18）。对于智能模板中的其他updateTemplate操作，dry-run增加“真实账户未确认”。

仅在发送时从屏幕读取屏幕令牌（计划/备份/输出中无值）： `products group` 正文 `_csrf_token_` = `us-productposting /product/asyQueryParameter.do` 中的 `csrfToken.token` · `rfq search-add·search-delete` 查询 `_csrf_token_` · `identityCode` = `sourcing /rfq/rfq_search_list.htm` 中的隐藏输入（`_csrf_token_`、`#my-search-identity-code`；在响应中更新为新的 identityCode） · `settings message` `csrfTokenVal` 的参数 `_csrf_token_` = `message /feedbackset/basic.htm`。 `rfq quote`的rfq{...}·uuid·pageId仍为空发送，如果拒绝则结束1。

不包含：产品编辑提交/临时保存/批量编辑（用官方ICBU API发布工具复制）、所有者指定（子账号经理实名管理）、公司信息存储/证书草稿（提交未抓取）、知识库上传/网页同步（删除未抓取-不可恢复）、星级作业注册/添加RFQ订阅（原始统一格式未确认）、资金/消息管理（不含）内裤）。原因是`docs/COVERAGE.md`。

## 结构

- `bin/alibaba-inquiry.mjs`（查询响应）·`bin/alibaba-data.mjs`（数据分析）·`bin/alibaba-seller.mjs`（旧名，全部）→`lib/cli.mjs`指令表/范围/账户/期间/窗口划分，`lib/dates.mjs`期间解释。
- `bin/alibaba-ads.mjs`（广告操作）→ `engine/ads_write.py`：读取原始值、前后表、备份、预检查、写入、回读。 `engine/api_session.py`的存储cookie会话和`_csrf`的获取按原样使用。
- `bin/alibaba-manage.mjs`（广告之外的卖家中心操纵）→ Z​​XQ1QX：评级表、原始值读取、前后表、备份、恢复、读回。它使用相同的会话/令牌引导程序。
- `engine/seller_central_raw.py` + `engine/http_collect.py` + `engine/pages.json` HTTP 采集引擎。 `engine/login.js` 登录。
- `lib/onetalk.mjs`查询窗口命令表·API请求·发送日志→`engine/onetalk_cli.mjs`（OneTalk·消息中心HTTP API、`onetalk_api.mjs`请求者·`onetalk_send.mjs`以上发送）+`engine/onetalk_inspect.mjs`（客户面板HTTP查询）。
- `engine/cdp_runner.mjs` 是 `login --sign-in` 中使用的 Chrome/Edge 登录适配器。存储cookie由`engine/cookie_store.py`管理。
- `engine/report.py`转储文件夹→表格（询价、广告、关键词、出价、分析）。 `engine/inquiry_attribution.py` 查询 → 产品链接规则。
- `skills/alibaba-ad-analysis/` 广告分析技能（SKILL.md + scripts/analyze.py，在本仓库中称为 alibaba-data）。
- 测试：`test/*.test.mjs`（节点--test），`test/test_*.py`（单元测试）。赛程是合成数据。 Smoke，实际上启动了 Chrome，仅适用于 `ALIBABA_SELLER_E2E=1 npm test`（本地 HTML，不使用网络）。

## 领取广告券直至结束

收到广告报告表后，大约需要 105 秒即可翻页。由于大表（关键字、搜索词、产品）如果还不够，`rangeIncomplete` 将保留在清单中，如果再次运行相同的命令，它将继续而不使用缓存。使用 `alibaba-data ads tables` 的 `completeness.csv` 检查每个表的接收行数和总行数。

### AI 草稿（无转账）

`alibaba-inquiry 草稿 --account <账户密钥> --buyer-ali-id <ID> [--draft-kind 回复|摘要]` 是
仅返回 Copilot `/reception/aiCopilot` 的响应 SSE 的最终草案。默认为回复建议 (`reply`)。
电子邮件和电话被阻止，模型推论和令牌也不会被打印。未调用输入窗口/发送/草稿保存 API。
如果没有退出事件，则失败，并显示 `draft_incomplete`；如果内容为空，则失败，显示 `draft_empty`。
`--dry-run`甚至不请求创建。未提供 Content 增强器，因为它无法验证 API 草稿返回。

## 商店指标：`alibaba-data store …`

仅使用存储cookie HTTP (`api`)。 Basic/`auto`也被固定为API，并且拒绝传输REPL·Accio。
所有指令均支持 `--account`、`--json|--csv`、`--out`、`--fresh` 和 `--from <转储>`。
`--from`在没有网络请求的情况下读取存储响应，非采集/业务错误导致退出码为1。

|命令 |内容 |读取端点|
|---|---|---|
| `store summary` |每日店铺客流量汇总|我的数据 `OneAction: minisite/new/summary` |
| `store visitors` |按页面类型划分的每日访问详情 |我的数据 `OneAction: minisite/new/visitorsDetails` |
| `store today` |今日商店管理指标|网站管理员 `/minisite/effectdata` |
| `store rating` |当前评级/实时评级 | merchant-rating `/capability/fetchGgsFinalStar.jsonp` |
| `store health` |星级健康 | merchant-rating `/capability/fetchGgsStarHealthyByType.jsonp` |
| `store indicators` |当前星级指标| merchant-rating `/capability/fetchGgsIndicatorsByType.jsonp` |
| `store thresholds` |指标×星级标准| merchant-rating `/capability/fetchGgsStarRatingThresholds.jsonp` |

```sh
alibaba-data store summary --account A --start 2026-01-01 --end 2026-01-03 --json
alibaba-data store visitors --account A --days 7 --transport api --fresh
alibaba-data store thresholds --from /path/to/dump --csv
```

`summary`·`visitors`读取屏幕HTML中的`window.STATISTICS.date/day`以确定可以查看的日期。
与捆绑包中的 `DateCal.cal` 一样，将基准日期减去选择日期得到的值作为 `selected` 发送，即 `statisticsType=day`。
一天一次搜索 `--start/--end/--days` 部分。 stderr 信息并排除超出屏幕范围的部分
指定`period`表中`requested_*`、`available_*`、`effective_*`和`query_day`的实际范围。
如果全部超出范围或无法确认屏幕参考日期，则不进行估算并失败。

`today` 和星级命令是当前快照，不应用日期选项。收集时间和原因出现在`period`中。

该值与响应相同，并且比率不乘以 100 或将 null 更改为 0。对象字段以点表示法扩展。
维持该安排。空格区分 `_blank_reasons` 中的 null、空字符串和缺失字段。没有计算列。
`thresholds` 保留了其父级的 `starCode` 和 `tenant` 并扩展了标准列表。
正常空数组分为0行引导和成功，HTTP/任务错误分为实际状态、代码、消息和失败结束代码。

### 广告附加读取命令

常见格式为`alibaba-data 广告 <命令> --account A --transport api --fresh`。使用 CookieJar 的 CSRF 引导程序来存储 cookie。支持`--json`、`--csv`、`--out`和`--from <转储>`，并且没有更改广告的请求。

|命令 |查看数据 |请求期限/范围 |
|---|---|---|
| `competition-keywords` | `/api/report/competition/keyword` |期间交货至`queryTimeCondition`；目前空响应，服务器该时段的申请尚未得到验证 |
| `segments` | `/api/data/dynamic/component/data` — `component_ggs_whole_site_offline_region`·`component_ggs_offline_region`·`component_ggs_offline_hour`·`component_ggs_offline_tag` |期间在文本 `data.time` 中指定；店铺/产品区划分为31天窗口，手动/时区/目标划分为31天窗口 |
| `industry` | `/api/report/v2/industry` + `component_offline_product_diagnosis_ggs`(high/low/cate) |对比表仅支持最近1/7/30天预设（其他时段最后30天）；诊断表为最近31天|
| `industry-compare` | `/api/campaign/report/industry/compare` | `campaignId`、`beginDate/endDate`(YYYYMMDD) 按活动划分； 7天分段成功确认|
| `product-benchmark` | `/api/productReport/industry/compare` |活动列表 ID·类型·子类型，`queryEffect` 期间 (YYYYMMDD) |
| `campaign-countries` | `/api/campaign/listCountry` |按活动ID、`beginDate/endDate`(YYYY-MM-DD)、离线`queryEffect` |
| `campaign-advice` | `/api/campaign/advice` | Search·WholeSite 目前各型号推荐值列表，仅供询价|
| `campaign-type-count` | `/api/campaign/type/count` | Search·WholeSite 当前型号数量 |
| `guaranteed-performance` | `/api/guaranteedperformance/data` |当前型号51、`ggs_ai_whole_site`活动覆盖情况；在捆绑包中按包使用 businessType 分支 |
| `premium-industry` | `/api/premium/industry/aggregation/data` |按行业搜索，删除最多 20 个推荐产品的重复项 `cateLv2Id` |
| `recommended-products` | `/api/recommend/product` | `productIdList=[]`、`size=20`；最多 20 个当前推荐，并非完整的产品列表 |
| `brand-accounts` | `/brand/napi/common/getAccountList` |当前品牌帐户过滤器 |
| `brand-groups` | `/brand/napi/common/getGroupList` |当前品牌组过滤器|
| `brand-report-categories` | `/brand/napi/dataReport/getProductCategory` |当前品牌报告类别 |
| `product-groups` | `/api/product/group` | `data.children`产品组；子树与响应 | 相同

`competition-keywords`·`industry-compare`·`product-benchmark`·`campaign-countries`支持`--start YYYY-MM-DD --end YYYY-MM-DD`或`--days N`。请求最多分为 7 天，并且不添加各部分的总计。 `industry-compare` 使用 7 天的分割，因为 `queryIndustryReportCompareData dateDiff over range` 在 15 天的请求中得到确认。由于首次查询日期尚未验证，不支持 `--max`。其他命令是当前快照，不会使用日期选项恢复过去的状态。

对于活动列表，将类型1·2·4·10·47·`campaign/type/allList`读取到页面末尾的51处，并绑定ID·productLineId·type·subType。如果有0个目标，则不发送相应的查询并输出原因。列表错误、缺失页面和缺失必填字段也被视为失败。不要将实际标识符存储在代码或装置中。

`data` 的列名和值是原始的。对象和数组也保留其原始形式，并且可以通过 JSON 输出进行确认。将活动密钥从 `industry-compare` 移至 `_key`。 `_query`是请求标签/周期/绑定值，快照的日期为空。 `_missing`记录`响应为空`或`无按键响应`。 `requests` 是每个请求的行数以及空响应/无目的地的原因。空响应不承担成本 0·广告 OFF·无许可。当使用`--from`重新读取周期转储时，如果仅请求存储的聚合部分的一部分，则该值不会被截断和估计，并且会发生需要重新查询的错误。

### 广告细分/行业比较（`ads segments`、`ads industry`）

- `ads segments` — **何时**：按地区、时区和目标条件划分广告效果时。该表显示`region`（商店51，产品47 = `component_ggs_whole_site_offline_region`，手册1，2，存储4，10 = `component_ggs_offline_region`），`hour`（`component_ggs_offline_hour`，工业4，10，手册1， 2 — `hourRange` 24 行）、`target`（`component_ggs_offline_tag`、tagType 13 区域定位、14 潜在客户、15 交付终端、16 交付场景、17 组合标签）。每行附加`group`·`campaign_type`·`view`·`period_start/period_end`，指示器的编号与响应值相同。
- `ads industry` — **何时**：将我们的广告和产品表现与行业平均水平和最高水平进行比较时。该表为`industry_compare`（`/api/report/v2/industry`、`scope` = `mine`·`cateAvg`·`cateTop10`）、`product_diagnosis`（`component_offline_product_diagnosis_ggs`，在屏幕上选择high/low）和`category_products`（同一组件的类别=同一类别中其他公司产品的排名）。
- 持续时间：两个命令都在请求正文 `time` 中指定 `--start/--end`（或 `--days`）。即使屏幕有时会向子选项卡发送默认的 7 天，CLI 仍会发送请求的时间段。对比表中，由于服务器只接收最近1/7/30天的预设，因此请求其他时段为最近30天，并在`view`中记下实际发送的预设。诊断表仅显示屏幕上显示的最近 31 天。
- 类别：如果`--category-id`不存在，`ads industry`从`/api/marketing/ability/category`读取账户主类别（`isMainCate`）。如果调用没有返回值，它将失败并停止。
- 页：一次重复 50 行，直到响应 `totalRows`。当服务器增加页面大小时，会重复1页，因此固定为50。在`category_products`中，查询过程中市场排名可能会发生变化，并且相同的产品可能会再次出现，因此用`productId`删除重复并将事实留在转储`notes`中。
-实测（2026-11-18，1个真实账户，读取）：`segments --start 2026-07-01 --end 2026-07-31`→区域店铺96行·点击1036·印象64005，小时工业24行+手动24行（值为0），10个目标请求全0行，退出0。 `industry --start 2026-10-17 --end 2026-11-16`→`industry_compare`第3行，`product_diagnosis`高第17行，`category_products`第4752行（删除重复后），退出0。如果服务器拒绝该期限，则以原始原因退出3，如果请求本身失败则退出5。

在实际的搜索会议中，竞争区域（`competition-regions`）在维护CSRF cookie后达到了HTTP 200，但只剩下`{"status":1001,"ok":false,"error":"isp.internal-error","errorVO":null}`，并且屏幕没有使用此API，因此该命令被删除（在捆绑包`excluded`中留下了原因）。竞争性关键词/产品行业比较/营销活动国家/品牌报告类别中的实际测量行 0 不会取代对非空案例的验证。

HTTP 错误或业务错误在 stderr 上显示原始代码/消息并且退出≠0。故障响应也保留在转储中，并且即使在 `--from` 重用中也保留 `errors` 和故障终止。 Ads信封中的`status=1000, ok=true`为成功合约，单独的`code=1000/1003`则视为错误。不要将计算列添加到新值。
## 评论、交易、促销、物流、资金、认证、内容

| `alibaba-data`命令|查询范围|
|---|---|
| `reviews counts` |每个标签的原始评论数量（不包括评论正文和评级）|
| `orders refunds` |原始退款案例列表（不含买家信息）|
| `orders chargebacks` |原始退款争议列表 |
| `promotions discounts` |产品折扣活动清单原单|
| `promotions coupons` |促销优惠券清单原始 |
| `logistics orders` |物流订单清单原始（不含地址和联系方式）|
| `funds collected` |原始存款详细信息（不包括银行/付款识别信息）|
| `funds fees` |原始费用详情 |
| `funds withdrawals` |原始提款历史记录（无提款执行）|
| `funds settlements` |查看结算详情（原文/服务器错误则失败）|
| `certifications list` |认证列表查询（正文为空，服务器错误时终止失败）|
| `funds invoice-bills` |未开票发票清单原始 |
| `funds invoice-history` |原始发票历史记录 |
| `certifications suggestions` |推荐认证列表原始|

- 常见：`--account <account> --transport api --fresh`、`--json/--csv`、`--from <dump>`。 `auto`修复了API并拒绝其他传输。不打开浏览器选项卡。
- 期间：当前服务器列表/快照。日期选项仅适用于请求历史记录，不适用于服务器过滤器。它不会重建历史上任何时刻的状况。
- 列表：将总数与服务器上的页码进行比较。如果收集的数量低于`--max-pages`限制，则不会被标记为成功。如果没有响应总数或列表格式发生变化，则会失败。
- 个人信息：仅指定的标量字段保存在转储中。当使用 `--from` 读取现有转储时，将应用相同的允许列表。不包括买方姓名、联系信息、地址、帐户、银行和付款标识符。
- 值：保持原始响应值/类型。不进行金额转换或导数计算，并且用空格和`_blank_reasons`表示非返回/空信息。
- 错误：HTTP 302、任务 code/responseCode 错误、HTTP 200 空体、SSE 缺少所需事件失败。将其与正常的第0行分开并输出代码/消息。
- `reviews counts`：仅使用SSE的`interplay.reviewmananger.tab.reviewcount`。未返回列表/评级模块的状态不被假定为0评论。
- `funds settlements`：在屏幕上下文中绑定 site/memberType/区域设置，并在存储 cookie 中嵌套 ctoken。 Pending资金屏幕上的列表查询也返回了`code=500`和`message="site config exception."`。屏幕上显示的 `No Data` 不会被解释为正常的空列表，并且 CLI 保留文本错误并退出 5。成功数据模式未经验证。
- `certifications list`：预查询 Auth Center 令牌并以 `_csrf_token` 外形尺寸发送。响应中的 `content.certInfoVoList` 即 `hasError=false` 仅限于允许列表和输出。缺失的行是 `null` 和 `missing_fields`，新密钥只有名称 `unknown_fields`。 `availableDate` 输出为 `available_date`，但显示为未经验证的值而不是到期日期，并且状态相关值的含义未确定。正文为空、错误、列表格式不匹配都会导致失败。
- 内容通道打开（设置）命令被排除，因为它不是帐户数据。
- 由于主机DNS解释失败，hz广告分屏尚未验证查询合约，且未添加新命令。

## 广告、产品、店铺运营等咨询

| `alibaba-data`命令|何时使用 |输出表（`period`通用）|
|---|---|---|
| `ads adgroups` |按展示广告组查看曝光度、点击次数、成本和订单时 | `adgroups`、`adgroup_summary` |
| `ads showcase` |查看展示订单状态/操作时段/期间表现（曝光/点击趋势）时 | `showcase_order_counts`、`showcase_orders`、`showcase_overview`、`showcase_effect_total`、`showcase_effect_trend`、`showcase_effect_interval` |
| `ads brand` |在查看品牌活动/材料/排除设置和关键字效果时| `brand_campaigns`、`brand_word_packages`、`brand_excluded_products`、`brand_excluded_words`、`brand_creatives`、`brand_keyword_effect` |
| `ads creatives` |查看广告素材的筛选和发布状态时 | `creative_summary`、`creatives` |
| `products effect` |查看所有产品的每月效果/锁定状态和雷达汇总时 | `product_effect`、`product_lock`、`product_radar` |
| `products growth` |查看拟培育产品列表时 | `products_growth` |
| `funds balance` |查看费用状态、钱包、余额、未连接外币时 | `funds_fee_status`、`funds_wallets`、`funds_balance`、`funds_pending` |
| `promotions events` |当查看可用促销活动和我的参与历史记录时 | `promotion_available`、`promotion_enrolled` |
| `store tasks` |当查看成长/星级任务进度和制裁分数时 | `growth_tasks`、`star_tasks`、`punishment_scores` |
| `knowledge files` |查看知识库文件夹和文件的元数据时 | `knowledge_files` |

- 实际搜索仅通过保存的帐户 cookie 执行。 `--transport api` 是默认值，`auto` 也仅使用 API。没有登录、浏览器回退或原始转储，并且不支持 `--from` 和 `--dump-dir`。输出可以保存为表特定的 CSV，如 `--json` 或 `--csv`、`--out DIR`。
- 仅`ads brand`的关键字性能适用于`--start/--end`或`--days`。默认为基于卖家中心统计日期的最近 7 天。其他表格为当前，产品效果为卖家中心基本每月查询。
- 广告组行是屏幕默认过滤器（在线）。单独显示每个在线/离线条件的摘要。展示订单列表查询服务器状态。
- 将逐页总计与服务器范围的行数进行比较。如果遇到不匹配或 `--max-pages` 限制，则为 3。服务器错误在 stderr 上留下原始文本，而没有机密或个人信息，并退出 5。
- 不打印买家姓名、联系信息、登录名 ID 和地址。制裁分数查询所需的卖家 ID 和签名仅用于请求。知识库仅读取列表元数据，不下载文件正文。
- 排除（71）：`POST /api/product/setting` 是记录设置的调用，因此不包含在查询命令中。
- 排除（40）：OneTalk `listRecentConversationContactDetail`返回买家个人信息，调用所需的ID仅在websocket中确认。
