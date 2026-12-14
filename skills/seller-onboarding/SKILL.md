---
name: "seller-onboarding"
description: "Inspect Alibaba.com seller certification and permit registration status and guide an operator through document registration."
---

# 卖家身份验证/许可文件入职

## 检查注册状态

1。确认目标卖家账户密钥，将`account`转入`seller_onboarding_status`。
2。如果是`state=running`，则用相同的`job_id`调用`seller_central_result`。
3。如果成功，检查每行的`data.certifications_list`和`missing_fields`·`unknown_fields`允许的字段。 `available_date`不是过期日期（未经验证），与状态相关的`status_meaning`的原始值也维持为`unverified`。如果是`bindingProductCount=null`，则显示为不在本行响应中的值，并且还区分空列表和搜索失败。

## 运营商注册流程

1。操作员从 My Alibaba 菜单打开 Compliance 管理。选择要销售的国家和产品类别，并检查所需和推荐的文件。
2。在相关认证/许可项目的上传屏幕上查看文件类型和适用范围。检查准备的原件的名称、有效期和目标产品是否与申请详细信息相符。
3。操作员上传文档。当屏幕询问连接的类别或产品时，根据应用范围进行选择。运营商审核提交内容并决定是否提交。
4。重新检查审核状态和产品连接状态。如果屏幕被拒绝有原因，则会通知操作员。帐户特定的菜单和所需的文档遵循屏幕上显示的项目。

MCP 提供状态查询和程序指导。我们不接受原始文件或认证信息作为输入。各产品的文档分类和屏幕说明，请参阅[Alibaba.com产品指南](https://seller.alibaba.com/kr/usage-guidelines/product-understanding-guide)。
