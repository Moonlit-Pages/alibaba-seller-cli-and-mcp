# OneTalk里面的API（直接用登录cookie调用，不带tab）

本文档总结了`engine/onetalk_api.mjs`使用的OneTalk（卖家消息中心，`onetalk.alibaba.com/message/weblitePWA.htm`）Web客户端的内部请求。在浏览器开发工具级别观察网络屏幕发送的请求，并且仅记录名称和格式。价值（cookie、代币、ID、买家信息）都不小。

- 执行：`node engine/onetalk_api.mjs <op> [--json '{...}']`，标准输入`{"cookies":[...]}`，标准输出JSON。
- op: `listConversations` · `listInquiries` · `getHistory` · `markRead` · `getConversations` · `getBuyerInfo`.
- 发送：`node engine/onetalk_send.mjs <op> --json '{...}'`（操作：`sendText`·`sendNameCard`·`searchProducts`·`sendProductCard`·`uploadFile`·`sendImage`·`sendFile`），标准输入`{"cookies":[...]}`。 Web SDK 的 lwp `/r/MessageSend/sendByReceiverScope` 路由也在捆绑包中，但验证的发送路由是 `sendMessage.htm`。
- 使用模块：`createClient(cookies)` → `mtop()` / `form()` / `lwp()` / `close()`，一次性 `call(cookies, spec)`。
- 错误被抛出而不是隐藏（`MtopError`、`HttpError`、`LwpError`）。空数组·不更改为默认值。
- 无外部依赖（Node 22+内置`fetch`·`WebSocket`·`crypto`）。
- CLI 连接：`alibaba-inquiry reply|send-card|send-product|send-file|template list|template send|tags list|tag add|tag remove|conversations|buyer|messages|mark-read|mark-unread` → `engine/onetalk_cli.mjs`（指定此请求者和 `onetalk_send.mjs` 之上的对话，发送，然后回读并显示查询）。 `buyer`和`conversations`的`level`与现有的`getBuyerInfo`搜索`mtop.alibaba.icbu.im.getUserInfoByParams` v1.1的`userNewLevel`，1:1对话只有20人。 `levelSource`是`userNewLevel`（有评级）、`no_buyer_info`（无响应行）、`no_level_field`（无评级字段）、`not_one_to_one`（不是1:1，不包括查询），没有评级的是`level: null`。未能调用 API 是一个错误。 `buyer`使用现有的对话框指定选项，仅输出buyerAliId·level·levelSource·countryCode·joiningYears·potentialScore（无响应线= `status: "no_buyer_info"`，不是错误）。仅当现有 `searchProducts` 恰好有 1 个候选者时才发送 `send-product --product ‘搜索词’`，如果有 0 个或多个候选者，则返回错误以及候选者数量（`--product-id` 优先）。已读/未读查询请访问消息中心`message.alibaba.com/message/ajax/feedback/markRead.htm` `{readStatus, data:[{secTradeId}], listMode:"REC_AGGREGATED"}`。快速回复模板为`message.alibaba.com/template/index.htm`表单字段`json={cmd, params}`（`list` = id·name，`find {id}` = body HTML，Web也使用`add`·`delete` - CLI为只读），发送模板=以文本形式发送body（messageType 1）。标签为mtop `mtop.alibaba.icbu.tag.feature.query` v1.1（账户标签）、`mtop.alibaba.icbu.contact.tag.batch.query` v1.0（一名对手的标签，如果一次输入多个ID则为`FAIL_SYS_SERVICE_FAULT`）、`mtop.alibaba.icbu.tag.relation.save` v1.1（保存对手的所有星号和直接标签）。
- 买家等级规则不在运输代码中。呼叫者选择要发送的对话。

## 3种传输类型和令牌

|转让|格式|认证/令牌|
|---|---|---|
|米托普 | `GET https://acs.h.alibaba.com/h5/<api小写>/<v>/` 查询 `jsv, appKey, t, sign, api, v, dataType=json, ecode=1, type=originaljson, data=<JSON>` | Cookie + `sign = md5(token + "&" + t + "&" + appKey + "&" + data)`, `token` = `_m_h5_tk` The `_` front part of the cookie value.如果 cookie 中没有 `_m_h5_tk` 或者过期，则响应 ret 为 `FAIL_SYS_TOKEN_EMPTY` / `FAIL_SYS_TOKEN_EXOIRED`，新的 `_m_h5_tk`·`_m_h5_tk_enc` 为 Set-Cookie → 反映在内存 cookie 中并再次重新签名。 appKey is a web client constant (1 regular API, 1 issued IM token) |
|表格| `POST https://onetalk.alibaba.com/message/*.htm` Text `params=<JSON>&_csrf=<令牌>` · `POST https://message.alibaba.com/message/ajax/**.htm` Text `params=<JSON>&postId=<ms>&_csrf_token_=<令牌>` | onetalk token = `POST onetalk.alibaba.com/csrf/getToken.htm` → `token`. message token = `GET message.alibaba.com/message/ajax/csrftoken.htm` → `data.token`. The message.alibaba.com response is decoded because the string value is encoded as a HTML entity |
|轻量级工作量 | DingTalk IMPaaS frame (JSON) over `wss://wss-imakamai.alibaba.com/`.请求`{lwp:"/path", headers:{mid}, body:[位置参数]}`，响应`{code, headers:{mid, sid}, body}`。 `mid` = 随机数+ms+`" 0"` | ① mtop `mtop.alibaba.icbu.im.login.token.get` v1.0（数据`deviceId`，`appKey`=IMPaaS app-key）→ `accessToken` ② 第一帧`/reg`（标头`cache-header, app-key, token, ua, dt, wv, sync, did`）→代码200 ③ 服务器推送（帧中的`lwp`，例如`/s/sync`）响应 `{code:200}` with the received headers ④ Heartbeat `/!`. WebSocket handshake does not require cookies |

## 按操作排列的表格

| ＃|行动|端点|转让| Required parameters (name) | Response/Message Format |经验|
|---|---|---|---|---|---|---|
| ① |对话列表 | `/r/Conversation/listNewestPagination` |轻量级工作量 | body `[cursor, count]` (big number on first page, then `nextCursor`) | `nextCursor, hasMore, userConvs[]` (`type` 1=1:1·2=group, `singleChatUserConversation.redPoint`, `lastMessage.message`, `singleChatConversation.cid`, `user_extension.custom` (chatToken, etc. JSON string), `user_extension.target` (relative id)) | （屏幕对比度）|
| ②| Inquiry List (All Inquiries) | `message.alibaba.com/message/ajax/feedback/subjectList.htm` |表格|参数 `listType, pagination{nextPage,pageSize}, filter{isShowAtm}, order{order,orderBy}, search` | `data.totalCount` + row array (array of 1 element per row: `tradeId, secTradeId, feedbackId, createTime, lastestReplyTime, hasUnread, unreadCount, replyStatus, …`) | （屏幕对比度）|
| ③|公开对话（消息历史记录）| `/r/MessageManager/listUserMessages` |轻量级工作量 |机身 `[cid, false, cursor, count, false]` | `nextCursor, userMessageModels[]{readStatus, message{messageId, createAt, sender, content{contentType 1=text / 101=custom{type,data}}}}` | （屏幕对比度）|
| ④ |读取处理 | `/r/Conversation/clearRedPoint` |轻量级工作量 |机身 `[[{cid, messageId}]]` |代码 200。 (Recipient message read indication is `/r/MessageStatus/read` body `[[messageId…]]` — not used) | Some (call code 200, the target conversation is already read, so 0 → 0 before and after) |
| ⑤ |发送短信 | `POST onetalk.alibaba.com/message/sendMessage.htm` |表格|参数 `messageType, content, chatType, extParam, conversationId, receiverAliId` + `chatToken`，`_csrf`(`/csrf/getToken.htm`) | `messageType` 1, `content` String → History `contentType:1, text.content` | Yes (1 shipment, exact match to history readback text) |
| ⑥ |发送名片 | `sendMessage.htm`（与⑤相同的信封）|表格|参数 `messageType, content, chatType, extParam, conversationId, receiverAliId` + `chatToken`，`_csrf`(`/csrf/getToken.htm`) | `messageType` 57、`content{cardType:1, params{type, showCertification, showCompanyName, showEmailAddress}}` → 历史 `contentType:101, custom.type 10010`、`custom.data`(base64 JSON) `cardType 1` |已收到（1 批货物，回读 cardType 1）。单独的“交换请求”行动尚未得到证实 |
| ⑦ |发送产品卡+搜索产品|搜索 `GET hz-productposting.alibaba.com/product/managementproducts/asyQueryProductsList.do` → `sendMessage.htm` | http/表单 |搜索：`ignoreMember, displayStatus, status, isPrivate, isPublic, repositoryType, marketType, imageType, page, size, gmtModified, statisticsType`，选择 `subject`（搜索词）。发送：参数 `messageType, content, chatType, extParam, conversationId, receiverAliId` + `chatToken`、`_csrf`(`/csrf/getToken.htm`) |搜索答案 `result, count, currentPage, products[]{id, status, displayStatus, absImageUrl…}`。发货 `messageType` 2000、`content{cardType:2000, params{type, ids, ctime, country}}` → 历史 `custom.type 10010`、`cardType 2000` |是（搜索 + 1 批货，回读 cardType 2000）|
| ⑧ |文件/图片上传+发送 | `mtop.alibaba.interaction.clouddisk.prepareSendFileWithGroup` 1.0 → 响应 `policyDTO.host`(OSS) 多部分 → `mtop.alibaba.interaction.clouddisk.buildFileRelationWithGroup` 1.0 → `sendMessage.htm` | mtop / 多部分 / 表单 |准备数据 `appKey, fileName, scene{sceneType, idType, from, to}, isToken, chatToken` · OSS `key, policy, OSSAccessKeyId, success_action_status, callback, signature, name, file` · 关系数据 `appKey, scene, node{nodeName, nodeSize, materialType, md5}, params{source, needCardUrl}, chatToken` · 发送参数 `messageType, content, chatType, extParam, conversationId, receiverAliId` + `chatToken`、`_csrf`(`/csrf/getToken.htm`) |图片 `messageType` 60、`content{height, width, url, isOriginal, size, md5, fileId, suffix}` → 历史 `custom.type 7`。文件卡`content{cardType, params{type, ctime, version, extensionType, id, parentId, md5, url, name, size, thumbnailUrl, downloadUrl}}`| （图像发送回读 messageType 60，文件卡 PDF 发送回读 messageType 53。`downloadUrl` 可能不存在于关系响应中，因此发送空值） |
| ⑨ |买家信息（牌号 L0~L4）| `mtop.alibaba.icbu.im.getUserInfoByParams` v1.1 |米托普 |数据 `contactAliIds`（JSON 数组字符串）、`queryType`=`get_buyer_member_info`、`queryParams`（JSON 数组字符串）、`chatTokens`（逗号连接）— 一次最多 20 人 | `data.object[]{aliId, userNewLevel("L1"..., 如果不存在则没有字段), userNewLevelIcon, potentialScore, countryCode, joiningYears, ... }`|是（对比度屏幕图标）|

次要：`/r/Conversation/getByCids`主体`[[cid…]]`（对话单读回，`getConversations`）。

## 演示方法

- 读取（①②③⑨）：同时将临时浏览器屏幕上的行数和图标数与 API 结果进行比较（ID 仅作为哈希进行比较）。
- Cookie 只能从存储器读取到内存并通过管道传递。它不会留在打印、文件或日志中。
- 测试：`node --test test/onetalk_api.test.mjs test/onetalk_send.test.mjs`（无网络，`fetch`·`WebSocket`注入）。
- 副作用：当卖家直接向对话发送消息时，历史记录中会留下一条指示对话自动接收已关闭的系统消息。
