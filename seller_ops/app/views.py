"""Redacted view models and server-rendered Chinese HTML."""

from datetime import datetime, timedelta, timezone
from html import escape
import json
import os
from pathlib import Path
import sys

from engine.pacific_tz import pacific
from seller_ops.service import SellerOps


NAV = (("setup", "配置"), ("channels", "通知渠道"), ("flow", "流程"), ("board", "运营看板"), ("ai", "AI 连接"), ("report", "报表"))


def _masked(value):
    if value is None:
        return None
    return str(value)[:1] + "***"


def _active(service):
    return next((item for item in service.s.list("flow") if item.get("active")), None)


def companies(stores):
    items = []
    for company in stores:
        with SellerOps(company) as service:
            setup = service.setup_status()["stages"]
            flow = _active(service)
            board = service.ops_board()["items"]
            start, end = default_report_period()
            recent = service.analytics_summary(start, end)
            items.append({
                "company_id": company,
                "setup_done": sum(row["state"] == "done" for row in setup),
                "setup_total": 6,
                "active_flow": None if not flow else {"name": flow["name"], "version": flow["version"]},
                "waiting_count": sum(row.get("waiting_reason") is not None for row in board),
                "review_count": sum(run.get("state") == "needs_review" for run in service.s.list("run")),
                "channel_kinds": sorted({row["kind"] for row in service.s.list("channel")}),
                "notification_failures": sum(row.get("status") == "failed" for row in service.s.list("notification")),
                "recent_period": {"start": start, "end": end},
                "response_rate": recent["response_rate"],
                "quote_conversion_rate": recent["quote_conversion_rate"],
            })
    return {"companies": items}


def setup(company):
    with SellerOps(company) as service:
        return {"company_id": company, **service.setup_status()}


def channels(company):
    with SellerOps(company) as service:
        channels_by_id = {item["id"]: item for item in service.channel_list()["items"]}
        records = []
        for item in service.notify_log()["items"][-50:]:
            records.append({**item, "channel": (channels_by_id.get(item["channel_id"]) or {}).get("name"), "case_link": None if not item.get("case_id") else f'/c/{company}/case/{item["case_id"]}'})
        return {"company_id": company, "channels": list(channels_by_id.values()), "records": records}


def flow(company):
    with SellerOps(company) as service:
        return _flow(service, company)


def _flow(service, company):
    versions = [{"id": item["id"], "name": item["name"], "version": item["version"], "active": item["active"]} for item in service.s.list("flow")]
    active = _active(service)
    described = service.flow_describe(active["id"]) if active else None
    counts = {}
    for run in service.s.list("run"):
        node = run.get("current_step_id")
        if node:
            counts[node] = counts.get(node, 0) + 1
    if described:
        for node in described["nodes"]:
            node["case_count"] = counts.get(node["id"], 0)
    return {"company_id": company, "versions": versions, "active_flow": described}


def board(company, status=None, overdue=False):
    with SellerOps(company) as service:
        return _board(service, company, status, overdue)


def _board(service, company, status, overdue):
    runs = {run["case_id"]: run for run in service.s.list("run")}
    now_value = datetime.now(timezone.utc)
    items = []
    for row in service.ops_board()["items"]:
        run = runs.get(row["case_id"], {})
        state = "confirmed" if row.get("deal_stage") == "order_confirmed" else "review" if run.get("state") == "needs_review" else "complete" if run.get("state") == "completed" else "waiting"
        due = row.get("due_at")
        is_overdue = False
        if due:
            try:
                is_overdue = datetime.fromisoformat(due.replace("Z", "+00:00")) < now_value
            except ValueError:
                pass
        item = {**row, "status": state, "overdue": is_overdue}
        notifications = service.notify_log(case_id=row["case_id"])["items"]
        item["notification"] = notifications[-1] if notifications else None
        if (not status or status == state) and (not overdue or is_overdue):
            items.append(item)
    return {"company_id": company, "filters": {"status": status, "overdue": overdue}, "items": items}


def case(company, case_id):
    with SellerOps(company) as service:
        return _case(service, company, case_id)


def _case(service, company, case_id):
    raw = service.s.get("case", case_id)
    if not raw:
        return None
    extraction = service.case_extract(case_id)
    definitions = {item["key"] for item in service.s.list("field")}
    present = [{"field": key, "state": "present", "masked": _masked(value)} for key, value in extraction["fields_present"].items()]
    missing_names = sorted(set(extraction.get("fields_missing", [])) | (definitions - set(extraction["fields_present"])))
    missing = [{"field": key, "state": "missing", "masked": None} for key in missing_names]
    timeline = []
    for run in service.run_list(case_id)["items"]:
        timeline.append({"at": run.get("created_at"), "type": "message", "summary": "隐藏消息内容"})
        for step in run.get("steps", []):
            timeline.append({"at": run.get("created_at"), "type": "step", "kind": step.get("kind"), "status": step.get("status")})
    orders = service.order_draft_list(case_id)["items"]
    order_ids = {item["id"] for item in orders}
    quotes = [item for item in service.s.list("quote") if item["order_id"] in order_ids]
    docs = {item["id"]: item for item in service.s.list("doc")}
    deliveries = []
    for row in service.s.cx.execute("SELECT data FROM outbox WHERE kind='send-file'"):
        payload = json.loads(row[0])
        if payload.get("case_id") == case_id:
            document = docs.get(payload.get("doc_id"), {})
            deliveries.append({"language": document.get("language"), "version": document.get("version")})
    grouped = {}
    for delivery in deliveries:
        key = (delivery["language"], delivery["version"])
        grouped[key] = grouped.get(key, 0) + 1
    public_history = {"quantity", "currency", "status", "incoterm"}
    history = [
        {**item, "from": _masked(item.get("from")), "to": _masked(item.get("to"))}
        if item.get("field") not in public_history else item
        for item in extraction.get("field_history", [])
    ]
    return {
        "company_id": company,
        "case_id": case_id,
        "position": service.case_position(case_id),
        "timeline": timeline,
        "fields": present + missing,
        "field_history": history,
        "orders": orders,
        "quotes": quotes,
        "deliveries": [{"language": key[0], "version": key[1], "count": count} for key, count in grouped.items()],
        "notifications": service.notify_log(case_id=case_id)["items"],
        "watch": raw.get("watch"),
    }


def mcp_client_config():
    server = Path(__file__).resolve().parents[2] / "accio" / "gateway-server" / "mcp_server.py"
    if not server.is_file():
        return None
    return {"mcpServers": {"alibaba-seller-ops": {"command": sys.executable, "args": [str(server)], "env": {"SELLER_OPS_HOME": "<本地路径>"}}}}


def ai(company):
    with SellerOps(company) as service:
        rows = service.s.cx.execute("SELECT called_at,tool_name,area,access,success,error_code FROM tool_calls ORDER BY id DESC LIMIT 50").fetchall()
        calls = [dict(row) for row in rows]
        example = mcp_client_config()
        error = None if example is not None else {
            "code": "mcp_server_not_found",
            "message": "MCP 未找到服务器文件。从源签出运行它或手动设置服务器路径。",
        }
        return {"company_id": company, "client_config": example, "config_error": error, "tool_calls": calls}


def default_report_period():
    fixed_today = os.environ.get("SELLER_OPS_TODAY")
    today = datetime.fromisoformat(fixed_today).date() if fixed_today else datetime.now(pacific()).date()
    days_since_saturday = (today.weekday() - 5) % 7 or 7
    end = today - timedelta(days=days_since_saturday)
    return (end - timedelta(days=6)).isoformat(), end.isoformat()


def report(company, start=None, end=None):
    with SellerOps(company) as service:
        default_start, default_end = default_report_period()
        start, end = start or default_start, end or default_end
        result = service.report_dashboard(start, end)
        return {"company_id": company, "start": start, "end": end, "summary": result}


_ZH_EXACT = {
    "账户关联": "账号连接",
    "简介/提案/产品数据/价目表": "介绍/提案·商品资料·价格表",
    "销售规则": "销售规则",
    "通知渠道": "通知渠道",
    "预习考试": "预览测试",
    "激活": "启用",
    "需要关联账户": "需要连接账号",
    "需要介绍/提案/产品数据/价目表": "需要准备介绍/提案、商品资料和价格表",
    "需要销售规则": "需要配置销售规则",
    "需要通知渠道": "需要配置通知渠道",
    "需要预习考试": "需要完成预览测试",
    "需要激活": "需要启用流程",
    "隐藏消息内容": "消息内容已隐藏",
    "检查价格和交货日期": "确认价格与交期",
    "负责人将核实并回复。": "负责人确认后将回复。",
    "等待送货地址回复": "等待收货地址回复",
    "所需信息等待回复": "等待必需信息回复",
    "创建报价/等待确认": "报价草拟/待确认",
    "确认报价/等待发货": "报价确认/待发送",
    "等待订单草稿确认": "订单草稿待确认",
    "确定订单——无后续联系": "确认订单 — 无需后续联系",
    "<本地路径>": "<本地路径>",
    "MCP 未找到服务器文件。从源签出运行它或手动设置服务器路径。": "未找到 MCP 服务器文件。请在源码 checkout 中运行，或手动设置服务器路径。",
    "询问": "咨询",
    "报价": "报价",
    "确定订单": "确认订单",
    "广告": "广告",
    "广告产品": "广告商品",
    "询价预估（未确认）": "咨询（推断，未确认）",
    "询价以UTC为基准，广告以America/Los_Angeles为基准。": "咨询按 UTC，广告按 America/Los_Angeles 统计",
    "没有经过验证的campaign_id和日期依据": "没有经核实的 campaign_id 和日期依据",
    "新查询，排除来自同一查询的后续消息（按 message_id 重复）": "按 message_id 去重，并排除同一咨询后续消息后的新咨询",
    "如果给买家的答复或文件被多次发送给询价。发送的模拟传输也包含在测试计数中，并且应用程序会显示传输。": "该咨询至少有 1 次已发送给买家的回复或文档；mock 传输中的 sent 也计入测试统计，应用会显示传输方式",
    "询价/新询价以及每个订单的最新报价": "有最新报价的咨询数 / 新咨询数",
    "已确认订单/报价的查询实际上由 quote_id 链接": "通过 quote_id 实际关联的确认订单数 / 有报价的咨询数",
}
_STATE_ZH = {
    "blocked": "受阻",
    "todo": "待办",
    "done": "已完成",
    "waiting": "等待中",
    "review": "需审核",
    "complete": "已完成",
    "completed": "已完成",
    "confirmed": "已确认",
    "passed": "通过",
    "failed": "失败",
    "ok": "成功",
    "sent": "已发送",
    "pending": "待处理",
    "active": "已启用",
    "inactive": "未启用",
}
_ACCESS_ZH = {"read": "读取", "write": "写入"}
_AREA_ZH = {
    "setup": "配置", "flow": "流程", "sales": "销售", "deal": "交易",
    "notify": "通知", "ads": "广告", "cert": "认证", "report": "报表",
    "listing": "商品发布",
}
_CHANNEL_ZH = {"slack": "Slack", "telegram": "Telegram", "mock": "模拟"}
_REPORT_DEF_ZH = {
    "new_inquiry": "新咨询",
    "first_response": "首次响应",
    "quote_conversion": "报价转化",
    "quote_to_confirmed": "报价转确认订单",
}
_STYLE = """body{font-family:system-ui,sans-serif;max-width:1100px;margin:auto;padding:24px;color:#172033}nav a{margin-right:16px}table{border-collapse:collapse;width:100%;margin:16px 0}th,td{border:1px solid #ccd3df;padding:8px;text-align:left;vertical-align:top}.card{border:1px solid #ccd3df;border-radius:8px;padding:14px;margin:12px 0}.muted{color:#64748b}.bad{color:#b91c1c;font-weight:bold}code,pre{background:#f1f5f9;padding:3px}pre{white-space:pre-wrap}ul.flow{list-style:none;padding:0}ul.flow li{border-left:4px solid #64748b;padding:10px;margin:8px}"""


def _zh(value):
    if value is None:
        return ""
    text = str(value)
    return _ZH_EXACT.get(text, text)


def _state(value):
    if value is None:
        return ""
    return _STATE_ZH.get(str(value), _zh(value))


def _bool_zh(value):
    if value is None:
        return ""
    return "成功" if value else "失败"


def _layout(company, title, content):
    links = "" if not company else "".join(
        f'<a href="/c/{escape(company)}/{path}">{label}</a>' for path, label in NAV
    )
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{escape(title)}</title><style>{_STYLE}</style></head><body><header><a href="/">企业列表</a><nav>{links}</nav></header><main><h1>{escape(title)}</h1>{content}</main></body></html>'''


def html_page(kind, data):
    company = data.get("company_id")
    e = lambda value: escape("" if value is None else str(value))
    if kind == "home":
        ratio = lambda r: "—" if not r["denominator"] else f'{r["numerator"]}/{r["denominator"]} ({r["value"]:.0%})'
        rows = "".join(f'<tr><td><a href="/c/{e(x["company_id"])}/setup">{e(x["company_id"])}</a></td><td>{x["setup_done"]}/{x["setup_total"]}</td><td>{e(_zh((x["active_flow"] or {}).get("name")))} v{e((x["active_flow"] or {}).get("version"))}</td><td>{x["waiting_count"]}</td><td>{x["review_count"]}</td><td>{e(ratio(x["response_rate"]))}</td><td>{e(ratio(x["quote_conversion_rate"]))}</td><td>{x["notification_failures"]}</td></tr>' for x in data["companies"])
        return _layout(None, "企业列表", f'<table><tr><th>企业</th><th>配置进度</th><th>启用流程</th><th>待回复</th><th>需审核</th><th>本周响应率</th><th>本周报价转化率</th><th>最近发送失败</th></tr>{rows}</table>')
    if kind == "setup":
        rows = "".join(f'<tr><td>{e(x["stage"])} · {e(_zh(x["label"]))}</td><td>{e(_state(x["state"]))}</td><td>{e("; ".join(_zh(b["message"]) for b in x["blockers"]))}</td><td>{e(", ".join(b["fix_tool"] for b in x["blockers"]))}</td><td>{e((x.get("evidence") or {}).get("checked_at"))} {e(_state((x.get("evidence") or {}).get("result")))}</td></tr>' for x in data["stages"])
        return _layout(company, "分步配置", f'<p>查看接下来可交给 AI 处理的事项。</p><table><tr><th>阶段</th><th>状态</th><th>阻塞原因</th><th>修复工具</th><th>最近验证</th></tr>{rows}</table>')
    if kind == "flow":
        versions = "".join(f'<li>{e(_zh(x["name"]))} v{e(x["version"])} {"（已启用）" if x["active"] else ""}</li>' for x in data["versions"])
        active = data["active_flow"]
        nodes = "<p>暂无已启用的流程。</p>"
        if active:
            edge_map = {}
            for edge in active["edges"]:
                edge_map.setdefault(edge["from"], []).append(f'{edge["condition"]} → {edge["to"]}')
            nodes = '<ul class="flow">' + "".join(f'<li><strong>{e(_zh(x["kind"]))} · {e(_zh(x["label"]))}</strong> · 当前阶段咨询 {x["case_count"]} 条<br>问题：{e(_zh(x["question"])) or "-"}<br>字段：{e(", ".join(x["fields"])) or "-"}<br>分支：{e("; ".join(edge_map.get(x["id"], []))) or "-"}</li>' for x in active["nodes"]) + "</ul>"
        return _layout(company, "已启用流程", f'<h2>版本列表</h2><ul>{versions}</ul>{nodes}')
    if kind == "channels":
        channels_rows = "".join(f'<tr><td>{e(_CHANNEL_ZH.get(str(x["kind"]), x["kind"]))}</td><td>{e(x["name"])}</td><td>{e(x.get("target"))}</td><td>{e((x.get("secret") or {}).get("kind"))}:{e((x.get("secret") or {}).get("name"))}</td><td>{e(_bool_zh((x.get("last_test") or {}).get("ok")))} {e((x.get("last_test") or {}).get("error_code"))} {e((x.get("last_test") or {}).get("checked_at"))}</td></tr>' for x in data["channels"])
        records = "".join(f'<tr><td>{e(x.get("channel"))}</td><td>{e(x["event_type"])}</td><td><a href="{e(x.get("case_link"))}">{e(x.get("case_id"))}</a></td><td>{e(_state(x["status"]))}</td><td>{e(x["attempts"])}</td><td>{e(x.get("error_code"))}</td><td>{e(x["created_at"])}</td></tr>' for x in data["records"])
        return _layout(company, "通知渠道", f'<h2>渠道列表</h2><table><tr><th>类型</th><th>名称</th><th>脱敏目标</th><th>密钥引用</th><th>最近连接测试</th></tr>{channels_rows}</table><h2>最近发送记录</h2><table><tr><th>渠道</th><th>事件</th><th>咨询</th><th>状态</th><th>尝试次数</th><th>错误代码</th><th>时间</th></tr>{records}</table>')
    if kind == "board":
        rows = "".join(f'<tr class="{"bad" if x["overdue"] else ""}"><td><a href="/c/{e(company)}/case/{e(x["case_id"])}">{e(x["case_id"])}</a></td><td>{e(_state(x["status"]))}</td><td>{e(_zh(x["current_stage"]))}</td><td>{e(_zh(x["deal_stage"]))}</td><td>{e(_state((x.get("notification") or {}).get("status")))} ({e((x.get("notification") or {}).get("attempts"))})</td><td>{e(_zh(x["waiting_reason"]))}</td><td>{e(_zh(x["next_action"]))}</td><td>{e(x["assignee"])}</td><td>{e(x["due_at"])}</td><td>{e(x["last_message_at"])}</td></tr>' for x in data["items"])
        filters = '<p>筛选：<a href="?status=waiting">等待中</a> · <a href="?status=review">需审核</a> · <a href="?status=complete">已完成</a> · <a href="?overdue=1">已逾期</a></p>'
        return _layout(company, "运营看板", filters + f'<table><tr><th>咨询</th><th>状态</th><th>当前阶段</th><th>交易阶段</th><th>通知</th><th>等待原因</th><th>下一步</th><th>负责人</th><th>截止时间</th><th>最后消息</th></tr>{rows}</table>')
    if kind == "case":
        position = data["position"]
        fields = "".join(f'<tr><td>{e(x["field"])}</td><td>{e(_state(x["state"]))}</td><td>{e(_zh(x["masked"]))}</td></tr>' for x in data["fields"])
        timeline = "".join(f'<li>{e(x.get("at"))} · {e(x["type"])} · {e(_zh(x.get("kind") or x.get("summary")))} · {e(x.get("status"))}</li>' for x in data["timeline"])
        history = "".join(f'<li>{e(x["field"])}: {e(x["from"])}→{e(x["to"])}</li>' for x in data["field_history"])
        orders = "".join(f'<li>{e(x["id"])} · 小计 {e((x.get("items_subtotal") or {}).get("currency"))} {money((x.get("items_subtotal") or {}).get("amount"))} · 运费 {"待确认" if x.get("shipping_fee", {}).get("status") == "pending" else e(x.get("shipping_fee"))} · 最终总额 {money((x.get("final_total") or {}).get("amount")) or "空"}</li>' for x in data["orders"])
        quotes = "".join(f'<li>{e(x["id"])} · 小计 {e((x.get("items_subtotal") or {}).get("currency"))} {money((x.get("items_subtotal") or {}).get("amount"))} · 运费 {"待确认" if x.get("freight", {}).get("status") == "pending" else e(x.get("freight"))} · 最终总额 {money((x.get("final_total") or {}).get("amount")) or "空"}</li>' for x in data["quotes"])
        deliveries = "".join(f'<li>语言 {e(x["language"])} · 版本 {e(x["version"])} · {x["count"]} 次</li>' for x in data["deliveries"])
        notifications = "".join(f'<li>{e(x["event_type"])} · {e(_state(x["status"]))} · 尝试 {e(x["attempts"])} · {e(x.get("created_at"))}</li>' for x in data["notifications"])
        watch = data.get("watch") or {}
        content = f'<p>当前位置：{e(_zh(position.get("current_node")))}</p><p>交易阶段：{e(_zh(position.get("deal_stage")))}</p><p>下一步：{e(_zh(position.get("next_action")))}</p><p>已走路径：{e(" → ".join(_zh(item) for item in position.get("path", [])))}</p><p>检测来源：{e(watch.get("source"))} · {e(watch.get("detected_at"))}</p><h2>时间线</h2><ul>{timeline}</ul><h2>字段</h2><table><tr><th>字段</th><th>填写状态</th><th>脱敏值</th></tr>{fields}</table><h2>字段修正记录</h2><ul>{history}</ul><h2>订单草稿</h2><ul>{orders}</ul><h2>报价</h2><ul>{quotes}</ul><h2>文档发送记录</h2><ul>{deliveries}</ul><h2>通知记录</h2><ul>{notifications}</ul>'
        return _layout(company, "咨询详情 " + data["case_id"], content)
    if kind == "ai":
        rows = "".join(f'<tr><td>{e(x["called_at"])}</td><td>{e(x["tool_name"])}</td><td>{e(_AREA_ZH.get(x["area"], x["area"]))}</td><td>{e(_ACCESS_ZH.get(x["access"], x["access"]))}</td><td>{("成功" if x["success"] else "错误 " + e(x["error_code"]))}</td></tr>' for x in data["tool_calls"])
        error = data.get("config_error")
        config = f'<p class="bad">{e(_zh(error["message"]))}</p><p>错误代码：<code>{e(error["code"])}</code></p>' if error else f'<pre>{e(json.dumps(data["client_config"], ensure_ascii=False, indent=2).replace("<本地路径>", "<本地路径>"))}</pre>'
        return _layout(company, "AI 连接", f'<h2>MCP 客户端配置示例</h2>{config}<h2>最近 50 次工具调用</h2><table><tr><th>时间</th><th>工具名称</th><th>模块</th><th>读/写</th><th>结果</th></tr>{rows}</table>')
    summary = data["summary"]
    ratio = lambda r: "—" if not r["denominator"] else f'{r["numerator"]}/{r["denominator"]} ({r["value"]:.0%})'
    cards = "".join(f'<div class="card"><strong>{label}</strong><br>{value}</div>' for label, value in (("新咨询", str(summary["inquiries"])), ("响应率", ratio(summary["response_rate"])), ("报价转化率", ratio(summary["quote_conversion_rate"])), ("报价转确认订单率", ratio(summary["quote_to_confirmed_rate"]))))
    amounts = "".join(f'<tr><td>{e(currency)}</td><td>{money(row["quote_subtotal"])}</td><td>{money(row["confirmed_order_amount"])}</td><td>{row["unconfirmed_count"]}</td></tr>' for currency, row in sorted(summary["amounts"].items()))
    ads = summary["ads"]
    spend = "".join(f'<tr><td>{e(currency)}</td><td>{money(value)}</td><td>{"—" if ads["total_by_currency"] is None else money(ads["total_by_currency"].get(currency))}</td></tr>' for currency, value in sorted((ads["covered_total_by_currency"] or {}).items()))
    links = "".join(f'<tr><td>{e(_zh(x["from"]))}→{e(_zh(x["to"]))}</td><td>{x["numerator"]}{"/" + str(x["denominator"]) if x["denominator"] is not None else ""}</td><td>{e(_zh(x.get("reason")))}</td></tr>' for x in summary["data_links"])
    stages = "".join(f'<tr><td><a href="/c/{e(company)}/board?node={e(node)}">{e(node)}</a></td><td>{count}</td></tr>' for node, count in summary["flow_stages"].items())
    deal_stages = "".join(f'<tr><td>{e(stage)}</td><td>{count}</td></tr>' for stage, count in summary["deal_stages"].items())
    definitions = "".join(f'<li><strong>{e(_REPORT_DEF_ZH.get(key, key))}</strong>：{e(_zh(value))}</li>' for key, value in summary["definitions"].items())
    form = f'<form method="get"><label>开始 <input type="date" name="start" value="{e(data["start"])}"></label> <label>结束 <input type="date" name="end" value="{e(data["end"])}"></label> <button>查询</button></form>'
    missing_reasons = ", ".join(f'{row.get("date")}: {_zh(row.get("reason"))}' for row in ads["coverage"].get("missing_date_reasons", []))
    campaign_coverage = ads["coverage"].get("table_coverage", {}).get("campaign_day", {})
    coverage = f'<p>{"部分统计" if ads["partial"] else "完整统计"} · 缺失日期：{e(", ".join(ads["coverage"]["missing_dates"]) or "无")} · 缺失原因：{e(missing_reasons or "无")} · 服务端最后可用日期：{e(ads["coverage"].get("server_available_until"))} · incomplete={e(ads["coverage"]["incomplete"])} · no_raw_rows={e(ads["coverage"]["no_raw_rows"])} · 广告系列消耗：{e(ads.get("campaign_total_by_currency")) if ads.get("campaign_total_by_currency") is not None else "—"} ({e(_zh(campaign_coverage.get("reason")))}) · 时区 {e(ads["report_timezone"])}</p>'
    return _layout(company, "业绩报表", form + cards + f'<h2>金额</h2><table><tr><th>币种</th><th>报价小计</th><th>已确认订单金额</th><th>未确认数量</th></tr>{amounts}</table><h2>广告</h2>{coverage}<table><tr><th>币种</th><th>已覆盖合计</th><th>期间合计</th></tr>{spend}</table><h2>数据关联</h2><table><tr><th>关联</th><th>实际关联</th><th>未归因原因</th></tr>{links}</table><h2>各节点数量</h2><table>{stages}</table><h2>各交易阶段数量</h2><table>{deal_stages}</table><h2>定义</h2><ul>{definitions}</ul><p class="muted">来源 {e(summary["source"])} · 期间 {e(data["start"])}~{e(data["end"])} · 报表时区 {e(summary["report_timezone"])} · {e(_zh(summary.get("timezone_difference")))}</p>')


def money(value):
    if value is None:
        return ""
    try:
        return f'{float(value):,.2f}'
    except (TypeError, ValueError):
        return escape(str(value))
