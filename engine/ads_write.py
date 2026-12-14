"""更改广告活动的名称、状态、预算、国家/地区或产品（包括出价、时区、关键字或新活动）。

默认只显示计划（dry-run）；--yes 才发送。写入前自动备份，写入后回读校验。
仅体现为默认dry-run、--yes，写入前自动备份。请求形状仅使用 2026-11-18 屏幕截图（specs.json 26 例）中的形状。
所有写入都是POST https://www2.alibaba.com<path>，表单主体
ads={"productLineId":<pl>}&type=normal&data=<JSON>&_csrf=<token>，成功 = 响应状态 1000。
令牌是从与读取命令相同的引导程序 (api_session.py) 接收的。

标准输出：报告（表前/表后、发送请求、成本影响、格式源、备份路径、回读）。
stderr：进度/错误。终止：0正常/dry-run、1请求失败、2无法连接/会话过期、
3 回读不匹配、64 使用错误/格式未经验证/不可逆转的更改、77 帐户被阻止。
"""
import argparse
import json
import math
import os
import re
import sys
import time
from pathlib import Path

from api_session import ApiSession
from http_session import SessionError, compact, scrub
from seller_central_raw import DEFAULT_CONFIG, load_account

HOST = 'https://www2.alibaba.com'
ADS_PAGE = HOST + '/supereme/index.htm'
PRODUCT_LINE = 110106            # productLineId 用于已运行的活动的写入请求
MANUAL_PRODUCT_LINE = 110101     # 创建屏幕（create.htm?type=customized）固定值
BLOCKED_ACCOUNTS = ('wonnischoice', 'linea')
COST_RISE = "成本可能会增加"
COST_DOWN = "降低/无成本"

CAMPAIGN_UPDATE = '/api/campaign/update'
CAMPAIGN_UPDATE_BATCH = '/api/campaign/update/batch'
CAMPAIGN_PRECHECK = '/api/campaign/update/precheck'
CAMPAIGN_CAN_STARTUP = '/api/campaign/can/startup'
CAMPAIGN_CAN_CREATE = '/api/campaign/can/create'
CAMPAIGN_CREATE = '/api/campaign/create'
ADGROUP = '/api/campaign/{id}/adgroup'
BIDWORD = '/api/campaign/{id}/bidword'

# ---- 从屏幕截图中请求形状 --------------------------------------------------------------------------
# key = 我们的操作名称，value = 格式源+捕获文件
VERIFIED = {
    'campaign.rename': 'captured', 'campaign.countries': 'captured', 'product.add': 'captured',
    'campaign.status': 'captured-xform', 'campaign.budget': 'captured-xform', 'campaign.bid': 'captured-xform',
    'campaign.weekBudget': 'captured-xform', 'campaign.hours': 'captured-xform',
    'product.remove': 'captured-xform', 'product.pause': 'captured-xform', 'product.resume': 'captured-xform',
    'keyword.add': 'captured-xform', 'keyword.remove': 'captured-xform', 'keyword.pause': 'captured-xform',
    'keyword.resume': 'captured-xform', 'keyword.bid': 'captured-xform', 'campaign.create': 'captured',
}
# 格式源文本按 dry-run/plan 输出中的原样打印。
SOURCE_LABEL = {
    'captured': "格式来源：屏幕截图",
    'captured-xform': "格式来源：屏幕截图（读取响应变体）",
}
# 允许针对每种营销活动类型进行 --yes 的操作。仅包含该类型 (productLineId) 的屏幕截图。
# 2（手动，110101）：操作操作捕获读响应变体（m12·m18~m37），同名/api/campaign/update {id,title}。
# 51·47（自动发货计划，110106）：仅限第一次捕获（添加名称、国家/地区、产品）。由于预算是打包付款，所以屏幕上没有编辑。
CAPTURED_TYPES = {
    2: ('campaign.rename', 'campaign.status', 'campaign.budget', 'campaign.bid', 'campaign.weekBudget',
        'campaign.hours', 'product.add', 'product.remove', 'product.pause', 'product.resume',
        'keyword.add', 'keyword.remove', 'keyword.pause', 'keyword.resume', 'keyword.bid'),
    51: ('campaign.rename', 'campaign.countries', 'product.add'),
    47: ('campaign.rename', 'campaign.countries', 'product.add'),
}
TYPE_LABEL = {2: "手册", 47: "产品推广", 51: "商店促销"}
# Keep the established writer wording; read-only reports use the newer labels.
STATUS_LABEL = {1: "在线(1)", 0: "关闭（0）", 9: "发布结束 (9)"}
DEFAULT_HOURS = list(range(24))       # 创建屏幕默认值：每天 24 小时
# 创建屏幕固定值（相机捕获 w9.out）：语言、区域、智能标题/照片字段按屏幕上的样子发送。
CREATE_SITES = ('ES,FR,PT,DE,IT,JA,RU,AR,KO,TH,VI,TR,NL,HE,ID,HI,EN')
CREATE_KEYWORD_SOURCE = 'customer'  # 直接输入关键字（m28捕获）。当您从推荐列表中进行选择时，屏幕会显示“推荐”。


class Usage(Exception):
    pass


class Unverified(Exception):
    pass


class Blocked(Exception):
    """Account refused for ad writes (exit 77)."""


# ---- transport -----------------------------------------------------------------------------------

def send(session, path, data, *, cid=None, product_line=None):
    """One request in the captured envelope; data is the `ads[...data]` JSON."""
    target = path.format(id=cid) if cid is not None else path
    params = {'ads': {'productLineId': PRODUCT_LINE if product_line is None else product_line},
              'type': 'normal', 'data': data}
    return session.request('POST', HOST + target, None, params, 'form', referer=ADS_PAGE)


def parsed(response):
    try:
        value = json.loads(response['text'])
    except (ValueError, KeyError, TypeError):
        return None
    return value if isinstance(value, dict) else None


def short(value):
    return compact(scrub(value))[:200] if value is not None else ''


def read_failure(response, value, what):
    if response.get('status') != 200 or not isinstance(value, dict):
        return "读取%s失败：HTTP %s %s" % (what, response.get('status'), short(value))
    if value.get('status') not in (1000, '1000'):
        return "读取%s失败：%s" % (what, short({k: value[k] for k in ('status', 'code', 'message', 'msg') if k in value}))
    return None


def write_failure(response, value):
    """None when the server accepted the write; else a short reason (no token, no raw body)."""
    keys = ('status', 'code', 'ok', 'success', 'error', 'errorVO', 'message', 'msg')
    if response.get('status') == 200 and isinstance(value, dict):
        rejected = (value.get('ok') is False or value.get('success') is False or value.get('successed') is False
                    or value.get('errorVO') or value.get('error') not in (None, False, '', 0)
                    or value.get('status') not in (1000, '1000', None))
        if not rejected:
            return None
        return short({k: value[k] for k in keys if k in value}) or "HTTP %s 拒绝" % response.get('status')
    return 'HTTP %s: %s' % (response.get('status'), short(value) or "JSON 未回复")


def read_data(session, path, data, what, *, cid=None):
    response = send(session, path, data, cid=cid)
    value = parsed(response)
    error = read_failure(response, value, what)
    if error:
        raise SessionError(error)
    return value.get('data') if value else None


def read_campaign(session, cid):
    data = read_data(session, '/api/campaign/{id}', {}, "活动", cid=cid)
    if not isinstance(data, dict):
        raise SessionError("营销活动读取失败：无数据")
    return data


def read_adgroups(session, cid):
    data = read_data(session, ADGROUP + '/batch', {}, "产品列表", cid=cid)
    if not isinstance(data, list):
        raise SessionError("读取产品列表失败：数据不是数组")
    return data


def read_keywords(session, cid):
    "bidword/query — 将关键字 word 更改为 id 并将其写入回读中。"
    data = read_data(session, BIDWORD + '/query', {}, "关键词列表", cid=cid)
    if isinstance(data, dict):
        data = data.get('list') or data.get('keywordList') or data.get('data')
    return data if isinstance(data, list) else []


def adgroup_count(session, cid):
    response = send(session, '/api/campaign/adgroup/count', {'campaignIdList': [cid], 'adgroupOnlineStatus': 1})
    value = parsed(response)
    data = value.get('data') if value else None
    return data.get(str(cid)) if isinstance(data, dict) else None


# ---- 当前值 --------------------------------------------------------------------------------------------------

def get_in(value, *keys):
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def campaign_scope(campaign):
    scope = get_in(campaign, 'properties', 'operationScope', 'campaignScope')
    return scope if isinstance(scope, dict) else {}


def with_scope(campaign, **fields):
    "批量响应中没有更新的营销活动，因此反馈是单次读取 - 响应反映了时区。"
    props = campaign.setdefault('properties', {})
    conf = props.setdefault('operationScope', {}).setdefault('campaignScope', {})
    for key in ('syncPromotionHourConf', 'syncPromotionRegionConf'):
        if key in fields and isinstance(fields[key], list):
            fields[key] = ','.join(str(v) for v in fields[key])   # 屏幕以字符串“0,1,2”的形式返回
    conf.update(fields)
    return campaign


def hours_text(campaign):
    raw = campaign_scope(campaign).get('syncPromotionHourConf')
    return raw if isinstance(raw, str) and raw else None


def campaign_view(campaign):
    props = campaign.get('properties') or {}
    scope = campaign_scope(campaign)
    return {'type': campaign.get('type'), 'title': campaign.get('title'), 'onlineStatus': campaign.get('onlineStatus'),
            'settleStatus': campaign.get('settleStatus'), 'budget': props.get('budget'), 'bid': props.get('maxPrice'),
            'bidType': props.get('bidType'), 'weekBudget': props.get('weekBudgetStatus'),
            'hours': hours_text(campaign), 'regions': scope.get('regions') if scope else None}


def country_count(code):
    return 1 if code in (None, 'all') else len([c for c in str(code).split(',') if c])


def as_float(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def hours_list(text):
    "'0,1,...' → [0,1,...]; None/空值为None。"
    if text in (None, ''):
        return None
    parts = text if isinstance(text, (list, tuple)) else str(text).split(',')
    return [int(h) for h in parts if str(h).strip().isdigit()]


def as_list(text):
    "'0,1,2' / [0,1,2] / [None] → [0,1,2]; None·空值为None。"
    if text in (None, ''):
        return None
    if isinstance(text, str):
        parts = [p.strip() for p in text.split(',')]
    elif isinstance(text, (list, tuple)):
        parts = [str(p).strip() for p in text]
    else:
        return None
    if not parts or all(p in ('', 'None') for p in parts):
        return None
    return [int(p) for p in parts if p.isdigit()]


def equal(field, expected, actual):
    if field in ('budget', 'bid', 'price'):
        want, got = as_float(expected), as_float(actual)
        return want is not None and got is not None and math.isclose(want, got, rel_tol=0, abs_tol=1e-9)
    if field in ('onlineStatus', 'bidType'):
        try:
            return int(expected) == int(actual)
        except (TypeError, ValueError):
            return False
    if field == 'hours':
        if expected is None:
            return actual in (None, '')
        return as_list(expected) == as_list(actual)
    if field in ('products', 'keywords', 'keywordPrices'):
        return expected == actual
    return expected == actual


# ----计划-----------------------------------------------------------------------------------------------------------------

def campaign_before(action, view):
    if action == 'campaign.rename':
        return {'title': view['title']}
    if action == 'campaign.status':
        return {'onlineStatus': view['onlineStatus'], 'settleStatus': view['settleStatus']}
    if action == 'campaign.budget':
        return {'budget': view['budget']}
    if action == 'campaign.bid':
        return {'bid': view['bid'], 'bidType': view['bidType']}
    if action == 'campaign.weekBudget':
        return {'weekBudget': view['weekBudget']}
    if action == 'campaign.hours':
        return {'hours': view['hours']}
    return {'regions': view['regions']}


def campaign_after(action, opts):
    if action == 'campaign.rename':
        return {'title': opts.name}
    if action == 'campaign.status':
        return {'onlineStatus': 1 if opts.status == 'on' else 0}
    if action == 'campaign.budget':
        return {'budget': float(opts.budget)}
    if action == 'campaign.bid':
        return {'bid': float(opts.bid)}
    if action == 'campaign.weekBudget':
        return {'weekBudget': 'on' if opts.week_budget == 'on' else 'off'}
    if action == 'campaign.hours':
        return {'hours': list(opts.hours)}
    return {'regions': None if opts.countries == 'all' else opts.countries}


def campaign_rows(action, view, opts):
    if action == 'campaign.rename':
        return [dict(field="活动名称 标题", current=view['title'], after=opts.name)]
    if action == 'campaign.status':
        return [dict(field="状态 onlineStatus", current=STATUS_LABEL.get(view['onlineStatus'], view['onlineStatus']),
                     after=STATUS_LABEL[1 if opts.status == 'on' else 0]),
                dict(field='settleStatus', current=view['settleStatus'], after="没有变化（不在请求中）")]
    if action == 'campaign.budget':
        return [dict(field="每日预算", current=view['budget'], after=float(opts.budget))]
    if action == 'campaign.bid':
        return [dict(field="活动出价 maxPrice", current=view['bid'], after=float(opts.bid)),
                dict(field="招标方式bidType", current=view['bidType'], after=view['bidType'])]
    if action == 'campaign.weekBudget':
        return [dict(field="每周预算 weekBudgetStatus", current=view['weekBudget'], after=opts.week_budget)]
    if action == 'campaign.hours':
        return [dict(field="时区 syncPromotionHourConf", current=view['hours'] or "（无：24 小时）", after=opts.hours)]
    return [dict(field="国家地区", current="全国" if view['regions'] is None else view['regions'],
                 after="全国" if opts.countries == 'all' else opts.countries),
            dict(field="国家数量", current=country_count(view['regions']), after=country_count(opts.countries))]


def cost_lines(action, before, after):
    """Cost direction for both dry-run and real runs: the commands stay allowed, but say it."""
    if action == 'campaign.status':
        if after.get('onlineStatus') != 1:
            return [COST_DOWN + "：关闭活动后，广告费用将停止。"]
        if before.get('onlineStatus') in (1, '1'):
            return ["成本：已经上线——预计不会有变化"]
        return [COST_RISE + "：当您开启营销活动时，曝光度和点击量就会开始"]
    if action in ('campaign.budget', 'campaign.bid', 'keyword.bid'):
        key = 'price' if action == 'keyword.bid' else ('bid' if action == 'campaign.bid' else 'budget')
        now, want = as_float(before.get(key)), as_float(after.get(key))
        if now is not None and want is not None and want > now:
            return [COST_RISE + "：如果增加 %s，曝光/点击上限会增加。" % key]
        if now is not None and want is not None and want < now:
            return [COST_DOWN + "：下%s" % key]
        return ["成本：按原样——预计不会有变化"]
    if action == 'campaign.weekBudget':
        return [COST_RISE + "：如果您开启每周预算，则每天最多可以多花 +20%。"] if after.get('weekBudget') == 'on' \
            else [COST_DOWN + "：如果关闭每周预算，您最多只能支出每日预算。"]
    if action == 'campaign.hours':
        now, want = hours_list(before.get('hours')) or DEFAULT_HOURS, hours_list(after.get('hours')) or []
        if len(want) > len(now):
            return [COST_RISE + "：增加时区（%d → %d 时间）会增加曝光。" % (len(now), len(want))]
        if len(want) < len(now):
            return [COST_DOWN + "：减少时区（%d→%d时间）" % (len(now), len(want))]
        return ["成本：时隙长度保持不变——预计不会发生变化"]
    if action == 'campaign.countries':
        now, want = country_count(before.get('regions')), country_count(after.get('regions'))
        if want > now:
            return [COST_RISE + "：添加国家会增加曝光范围（%d → %d）" % (now, want)]
        if want < now:
            return [COST_DOWN + "：缩短国家（%d→%d）" % (now, want)]
        return ["成本：各国保持不变——预计不会发生变化"]
    if action in ('product.add', 'product.resume'):
        return [COST_RISE + "：如果将产品添加到广告中，曝光目标就会增加。"]
    if action in ('product.remove', 'product.pause'):
        return [COST_DOWN + "：如果产品从广告中删除，目标受众就会减少。"]
    if action == 'keyword.add':
        return [COST_RISE + "：添加关键词可以增加曝光度和点击量"]
    if action == 'keyword.resume':
        return [COST_RISE + "：再次打开关键字时曝光开始"]
    if action in ('keyword.remove', 'keyword.pause'):
        return [COST_DOWN + "：如果使用关键字%s，曝光率会降低。" % ("删除" if action == 'keyword.remove' else "中断")]
    if action == 'campaign.create':
        return [COST_RISE + "：当您创建广告活动时，它会立即激活，广告费用可能与您的每日预算一样高。"]
    return []


def req(path, data, cid=None, product_line=None):
    return {'method': 'POST', 'url': HOST + (path.format(id=cid) if cid else path),
            'contentType': 'application/x-www-form-urlencoded; charset=UTF-8',
            'ads': {'productLineId': PRODUCT_LINE if product_line is None else product_line},
            'type': 'normal', 'data': data}


def price_update(plan, *, modify=None):
    "屏幕截图 (m36.out)：在一个请求中发送预算和出价以及四个当前值。"
    view = plan['view']
    data = {'id': plan['campaignId'], 'maxPrice': float(plan['target']['bid']),
            'bidType': view.get('bidType') if view.get('bidType') is not None else 2,
            'budget': float(plan['target']['budget']),
            'weekBudgetStatus': 'on' if (view.get('weekBudget') or 'on') == 'on' else 'off',
            'needUpdateCampaignIds': []}
    if modify:
        data['modifyNum'] = modify
    return data


def target_prices(plan):
    "改变的值为新值，其余为当前值（捕获格式：一起在一个请求中）。"
    view = plan['view']
    bid = view.get('bid')
    budget = view.get('budget')
    if plan['action'] == 'campaign.bid':
        bid = float(plan['opts'].bid)
    if plan['action'] == 'campaign.budget':
        budget = float(plan['opts'].budget)
    return {'bid': bid if bid is not None else 0.5, 'budget': budget if budget is not None else 20}


def plan_requests(plan):
    action, cid, opts = plan['action'], plan['campaignId'], plan['opts']
    if action == 'campaign.create':
        return [req(CAMPAIGN_CAN_CREATE, plan['create']['data'], product_line=MANUAL_PRODUCT_LINE),
                req(CAMPAIGN_CREATE, plan['create']['data'], product_line=MANUAL_PRODUCT_LINE)]
    if action in ('campaign.budget', 'campaign.bid'):
        requests = []
        if plan['modify']:
            # 只需先发送预检查（模块价格）——当前正在加载 maxPrice (m36·m37)。
            requests.append(req(CAMPAIGN_PRECHECK, {'id': cid, 'module': 'price',
                                                    'params': {'bidType': str(plan['view'].get('bidType') or 2),
                                                               'maxPrice': as_float(plan['view'].get('bid'))}}))
        requests.append(req(CAMPAIGN_UPDATE, price_update(plan, modify=1 if plan['modify'] else None)))
        return requests
    if action == 'campaign.rename':
        return [req(CAMPAIGN_UPDATE, {'id': cid, 'title': opts.name})]
    if action == 'campaign.status':
        data = {'id': cid, 'onlineStatus': 1 if opts.status == 'on' else 0, 'productLineId': PRODUCT_LINE}
        requests = [req(CAMPAIGN_CAN_STARTUP, {'id': cid, 'onlineStatus': 1, 'settleStatus': 1})] if opts.status == 'on' else []
        requests.append(req(CAMPAIGN_UPDATE, data))
        return requests
    if action == 'campaign.weekBudget':
        return [req(CAMPAIGN_UPDATE, {'id': cid, 'weekBudgetStatus': 'on' if opts.week_budget == 'on' else 'off'})]
    if action == 'campaign.hours':
        operation = {'id': cid, 'syncMultipleSiteConf': CREATE_SITES,
                     'syncPromotionHourConf': ','.join(str(h) for h in opts.hours)}
        return [req(CAMPAIGN_UPDATE_BATCH, {'campaignOperationList': [operation]})]
    if action == 'product.add':
        return [req(ADGROUP + '/can/create', {'adGroupOperationList': [{'productId': p} for p in opts.products]}, cid),
                req(ADGROUP + '/create', {'adGroupOperationList': [{'productId': p, 'onlineStatus': 1}
                                                                   for p in opts.products]}, cid)]
    if action == 'product.remove':
        pairs = [{'id': i, 'productId': p} for i, p in plan['pairs']]
        return [req(ADGROUP + '/delete', {'adGroupOperationList': pairs}, cid)]
    if action in ('product.pause', 'product.resume'):
        status = 1 if action == 'product.resume' else 0
        groups = [{'id': i, 'onlineStatus': status} for i in plan['adgroups']]
        requests = [req(ADGROUP + '/can/startup', {'adGroupOperationList': [{'id': g['id']} for g in groups]}, cid)] \
            if action == 'product.resume' else []
        requests.append(req(ADGROUP + '/update', {'adGroupOperationList': groups}, cid))
        return requests
    if action == 'keyword.add':
        items = [{'word': k['word'], 'price': float(k['price']), 'source': k.get('source') or CREATE_KEYWORD_SOURCE}
                 for k in plan['keywords']]
        return [req(BIDWORD + '/create', {'keywordList': items}, cid)]
    if action == 'keyword.remove':
        return [req(BIDWORD + '/delete', {'keywordList': [{'id': k['id']} for k in plan['keywords']]}, cid)]
    if action in ('keyword.pause', 'keyword.resume'):
        return [req(BIDWORD + '/update', {'updateType': 'update_status',
                                          'keywordList': [{'id': k['id']} for k in plan['keywords']],
                                          'updateInfo': {'onlineStatus': 1 if action == 'keyword.resume' else 0}}, cid)]
    if action == 'keyword.bid':
        return [req(BIDWORD + '/update', {'updateType': 'add_price',
                                          'keywordList': [{'id': k['id'], 'price': float(k['price'])}
                                                          for k in plan['keywords']]}, cid)]
    # 国家
    operation = {'id': cid}
    if opts.countries != 'all':
        operation['syncPromotionRegionConf'] = opts.countries
    return [req(CAMPAIGN_UPDATE_BATCH, {'campaignOperationList': [operation]})]


def plan_reads(plan):
    cid = plan['action'] == 'campaign.create' and None or plan['campaignId']
    action = plan['action']
    if action == 'campaign.create':
        return [req('/api/campaign/{id}', {}, plan['need_id']) if plan.get('need_id') else
                req('/api/campaign/type/allList', {'paging': False, 'typeList': [1, 2, 5, 9, 47, 51]})]
    if action.startswith('keyword.'):
        return [req('/api/campaign/{id}', {}, cid), req(BIDWORD + '/query', {'paging': False}, cid)]
    if action.startswith('product.'):
        return [req(ADGROUP + '/batch', {}, cid),
                req('/api/campaign/adgroup/count', {'campaignIdList': [cid], 'adgroupOnlineStatus': 1})]
    return [req('/api/campaign/{id}', {}, cid)]


# ---- 备份 --------------------------------------------------------------------------------------------------

def backup_root(account):
    """Backups live where the report CLI already writes for this account."""
    base = Path(account['outDir']) if account.get('outDir') else Path.home() / '30_Assets' / account['name'] / 'seller-report'
    return base / 'ads-backups'


def write_backup(account, plan, requests, *, root=None):
    directory = Path(root) if root else backup_root(account)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%dT%H%M%S') + '-%06d' % (int(time.time() * 1000000) % 1000000)
    stem = '%s-%s-%s' % (account['name'], plan.get('campaignId') or 'new', stamp)
    target, n = directory / (stem + '.json'), 1
    while target.exists():
        n += 1
        target = directory / ('%s-%d.json' % (stem, n))
    before = dict(plan['before'])
    for key in ('adgroups', 'keywords', 'products'):
        if plan.get(key):
            before[key] = plan[key]
    record = {'account': account['name'], 'campaignId': plan.get('campaignId'), 'action': plan['action'],
              'createdAt': time.strftime('%Y-%m-%dT%H:%M:%S'), 'before': before, 'request': requests,
              'note': "使用restore <this file>恢复原始值（相同规则：默认dry-run、--yes）。"}
    target.write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    return target


def list_backups(account, *, root=None):
    directory = Path(root) if root else backup_root(account)
    if not directory.is_dir():
        return []
    rows = []
    for file in sorted(directory.glob('*.json'), reverse=True):
        try:
            record = json.loads(file.read_text(encoding='utf-8'))
        except (ValueError, OSError):
            rows.append({'file': str(file), 'note': "读取失败"})
            continue
        rows.append({'file': str(file), 'account': record.get('account'), 'campaignId': record.get('campaignId'),
                     'action': record.get('action'), 'createdAt': record.get('createdAt')})
    return rows


# ---- 运行 --------------------------------------------------------------------------------------------------

def show_plan_or_run(account, plan, session, *, dry_run):
    """Print the before/after table + request, then write only with --yes."""
    action = plan['action']
    source = VERIFIED.get(action)
    if action == 'campaign.create':
        print("警告：一旦创建，活动就会被激活，并根据每日预算开始收费。保存为关闭（草稿）的字段有：")
        print("      不在捕获中。 --yes 不能单独用于发送：--yes 和 --start-billing 必须同时存在才能发送。")
        print("      如果传输后 --keep-on 不立即存在，则会发送请求（onlineStatus 0）以立即将其关闭（它打开了几秒钟）。")
    head = "计划：%s — %s" % (action, "活动 %s" % plan['campaignId'] if plan.get('campaignId') else "新活动")
    print(head)
    if source:
        print(SOURCE_LABEL[source])
    print()
    print('%-26s %-44s %s' % ("领域", "现在", "改变后"))
    for row in plan['rows']:
        # 值不会被截断：如果名称、国家/地区或关键字列表被截断，您将无法看到发生了什么变化。
        print('%-26s %s' % (row['field'], row['current'] if row['current'] is not None else '—'))
        print('%-26s %s' % ('', '→ ' + str(row['after']) if row['after'] is not None else '→ —'))
    print()
    print("请求发送（不包括token）：")
    print(json.dumps(plan_requests(plan), ensure_ascii=False, indent=1))
    print("发送后在哪里阅读（回读）：")
    print(json.dumps(plan_reads(plan), ensure_ascii=False, indent=1))
    print()
    for text in cost_lines(action, plan['before'], plan['after']):
        print(text)
    print()
    blocked = send_block_reason(plan)
    if blocked:
        print("--yes 不可能： " + blocked)
    if dry_run:
        print("dry-run：什么也没发送。如果你真的想发送，--yes。")
        return 0
    if blocked:
        raise Unverified(blocked)
    path = write_backup(account, plan, plan_requests(plan))
    print("备份：%s" % path)
    print()
    return execute(session, plan)


def send_block_reason(plan):
    """Why --yes 不得发送该图（None = 可以发送）。仅发送带有屏幕截图的形状，
    拒绝不可逆转的更改（猜测文本也可能会更改其他内容）。"""
    action = plan['action']
    if action not in VERIFIED:
        return "%s：请求格式未验证（无屏幕截图）- 仅计划" % action
    if action == 'campaign.create':
        missing = [] if plan['opts'].start_billing else ["--start-billing（创建后立即收费）"]
        missing += [] if plan['create'].get('products') else ['--products']
        missing += [] if plan['create'].get('keywords') else ['--keywords']
        if missing:
            return "如果没有 %s，将不会发送活动创建" % ', '.join(missing)
        return None
    ctype = plan.get('campaignType')
    if ctype is None or action not in CAPTURED_TYPES.get(ctype, ()):
        return "营销活动类型 %s (%s)：此类型屏幕中不会捕获 %s 请求 — 仅计划" % (
            ctype, TYPE_LABEL.get(ctype, '?'), action)
    if action == 'campaign.countries':
        if plan['opts'].countries == 'all':
            return "返回所有国家/地区的请求格式未经验证（仅捕获国家/地区列表）"
        if plan['before'].get('regions') is None:
            return "现在所有国家/地区：如果将其减少到列表，则无法恢复它，因为没有恢复到所有国家/地区的请求表。"
    return None


def stop(request, error, what="请求"):
    print("失败：%s 被拒绝 — %s" % (what, error))
    return 1


def execute(session, plan):
    action, cid, opts = plan['action'], plan.get('campaignId'), plan['opts']
    if action == 'campaign.create':
        return execute_create(session, plan)
    if action in ('campaign.budget', 'campaign.bid'):
        for request in plan_requests(plan):
            data = request['data']
            response = send(session, request['url'].split('www2.alibaba.com')[1], data)
            value = parsed(response)
            error = write_failure(response, value)
            if error:
                return stop(request, error)
        return readback_campaign(session, plan)
    for request in plan_requests(plan):
        path = request['url'].split('www2.alibaba.com')[1]
        response = send(session, path, request['data'], cid=cid)
        value = parsed(response)
        error = write_failure(response, value)
        if action == 'product.add' and path.endswith('/can/create'):
            inner = get_in(value, 'data', 'status')
            if error is None and inner not in (None, 1000, '1000'):
                error = "预检查 can/create 状态 %s（1001=与其他营销活动重复，1002=无法添加）" % inner
            if error:
                return stop(request, error, "预先确认")
            continue
        if error:
            return stop(request, error)
    if action.startswith('keyword.'):
        return readback_keywords(session, plan)
    if action.startswith('product.'):
        return readback_products(session, plan)
    return readback_campaign(session, plan)


def readback_campaign(session, plan, tries=3):
    cid, expected = plan['campaignId'], dict(plan['after'])
    view, diff = {}, {}
    for attempt in range(tries):
        view = campaign_view(read_campaign(session, cid))
        diff = {k: {"期望": v, "实际的": view.get(k)} for k, v in expected.items() if not equal(k, v, view.get(k))}
        if not diff or attempt == tries - 1:
            break
        time.sleep(0.5)
    print("回读（/api/campaign/%d）：" % cid)
    print(json.dumps(view, ensure_ascii=False, indent=1))
    if diff:
        print("读回不匹配： " + json.dumps(diff, ensure_ascii=False))
        return 3
    print("匹配回读：确认更改已得到反映")
    return 0


def readback_products(session, plan):
    cid = plan['campaignId']
    groups, count = read_adgroups(session, cid), adgroup_count(session, cid)
    by_id = {g.get('id'): g for g in groups}
    print("回读（/api/campaign/%d/adgroup/batch）：" % cid)
    if plan['action'] in ('product.remove', 'product.pause', 'product.resume'):
        now = [{'id': g.get('id'), 'onlineStatus': g.get('onlineStatus')} for g in groups
               if g.get('id') in set(plan['adgroups'])]
    else:
        now = [{'productId': g.get('productId')} for g in groups]
    print(json.dumps({'adgroups': now, 'adgroupCount': count}, ensure_ascii=False, indent=1))
    expected = plan['after']['products'] if plan['action'] == 'product.add' else plan['expected_adgroups']
    if plan['action'] == 'product.add':
        have = [g.get('productId') for g in groups]
        if sorted(map(str, have)) != sorted(map(str, expected)):
            print("读回不匹配： " + json.dumps({"产品": {"期望": expected, "实际的": have}}, ensure_ascii=False))
            return 3
    else:
        diff = {}
        for want in expected:
            got = by_id.get(want['id'])
            if got is None or int(got.get('onlineStatus', -1)) != int(want['onlineStatus']):
                diff[str(want['id'])] = {"期望": want['onlineStatus'],
                                         "实际的": None if got is None else got.get('onlineStatus')}
        if plan['action'] == 'product.remove':
            extra = [i for i in plan['adgroups'] if i in by_id]
            if extra:
                diff["遗骸"] = extra
        if diff:
            print("读回不匹配： " + json.dumps(diff, ensure_ascii=False))
            return 3
    print("匹配回读：确认更改已得到反映")
    return 0


def readback_keywords(session, plan):
    cid = plan['campaignId']
    rows = read_keywords(session, cid)
    view = {k['word']: {'id': k.get('id'), 'price': k.get('price'), 'onlineStatus': k.get('onlineStatus')}
            for k in rows if isinstance(k, dict) and k.get('word')}
    print("回读（/api/campaign/%d/bidword/query）：" % cid)
    print(json.dumps(view, ensure_ascii=False, indent=1))
    action, diff = plan['action'], {}
    if action == 'keyword.add':
        for k in plan['keywords']:
            got = view.get(k['word'])
            if got is None or not equal('price', k['price'], got.get('price')):
                diff[k['word']] = {"期望": k['price'], "实际的": None if got is None else got.get('price')}
    elif action in ('keyword.remove', 'keyword.pause', 'keyword.resume', 'keyword.bid'):
        want = {(k.get('id'), k.get('word')) for k in plan['keywords']}
        for kid, word in want:
            got = view.get(word)
            if action == 'keyword.remove':
                if got is not None:
                    diff[word] = {"期望": "无", "实际的": got}
                continue
            if got is None:
                diff[word] = {"期望": "是的", "实际的": "无"}
                continue
            if action == 'keyword.bid':
                price = next(k['price'] for k in plan['keywords'] if k['word'] == word)
                if not equal('price', price, got.get('price')):
                    diff[word] = {"期望": price, "实际的": got.get('price')}
            else:
                status = 1 if action == 'keyword.resume' else 0
                if not equal('onlineStatus', status, got.get('onlineStatus')):
                    diff[word] = {"期望": status, "实际的": got.get('onlineStatus')}
    if diff:
        print("读回不匹配： " + json.dumps(diff, ensure_ascii=False))
        return 3
    print("匹配回读：确认更改已得到反映")
    return 0


def new_campaign_id(session, before_ids):
    "创建后回读：从列表中选择新创建的手动营销活动 ID。"
    data = read_data(session, '/api/campaign/type/allList', {'paging': False, 'typeList': [2]}, "活动列表")
    rows = []
    if isinstance(data, dict):
        for value in data.values():
            rows.extend(value if isinstance(value, list) else [])
    elif isinstance(data, list):
        rows = data
    fresh = [r.get('id') or r.get('campaignId') for r in rows
             if isinstance(r, dict) and (r.get('id') or r.get('campaignId')) not in before_ids]
    return fresh[0] if fresh else None


def execute_create(session, plan):
    for request in plan_requests(plan)[:-1]:
        path = request['url'].split('www2.alibaba.com')[1]
        response = send(session, path, request['data'], product_line=MANUAL_PRODUCT_LINE)
        value = parsed(response)
        error = write_failure(response, value)
        inner = get_in(value, 'data', 'status') if isinstance(get_in(value, 'data'), dict) else None
        if error is None and inner not in (None, 1000, '1000'):
            error = "预检查 can/create 状态 %s" % inner
        if error:
            return stop(request, error, "预先确认")
    request = plan_requests(plan)[-1]
    response = send(session, request['url'].split('www2.alibaba.com')[1], request['data'],
                    product_line=MANUAL_PRODUCT_LINE)
    value = parsed(response)
    cid = get_in(value, 'data', 'id') or get_in(value, 'data', 'campaignId')
    if not isinstance(cid, int):
        cid = new_campaign_id(session, plan['before'].get('campaignIds') or [])
    error = write_failure(response, value)
    print("生成响应：%s" % (short(value) or "不是JSON"))
    if error:
        return stop(request, error)
    if cid is None:
        print("创建响应中没有营销活动 ID — 我也无法在列表中找到我的新营销活动。现在需要检查状态。")
        return 3
    plan['campaignId'] = cid
    print("新活动 ID：%s — 创建后立即开启（开始收费）。" % cid)
    if not plan['opts'].keep_on:
        off = send(session, CAMPAIGN_UPDATE, {'id': cid, 'onlineStatus': 0, 'productLineId': PRODUCT_LINE})
        error = write_failure(off, parsed(off))
        if error:
            print("无法关闭：%s — 创建的营销活动保持打开状态。在屏幕上检查。" % error)
            return 1
        print("发送关闭请求：onlineStatus 0（创建和关闭之间有几秒钟的时间）。")
    view, diff = {}, {}
    for attempt in range(3):
        view = campaign_view(read_campaign(session, cid))
        expected = {'title': plan['after']['title']}
        if not plan['opts'].keep_on:
            expected['onlineStatus'] = 0
        diff = {k: {"期望": v, "实际的": view.get(k)} for k, v in expected.items() if not equal(k, v, view.get(k))}
        if not diff or attempt == 2:
            break
        time.sleep(0.5)
    print("回读（/api/campaign/%d）：" % cid)
    print(json.dumps(view, ensure_ascii=False, indent=1))
    if diff:
        print("读回不匹配： " + json.dumps(diff, ensure_ascii=False))
        return 3
    print("匹配回读：创建·检查%s" % ("维持（上）" if plan['opts'].keep_on else "关闭"))
    return 0


# ---- CLI --------------------------------------------------------------------------------------

def sub_parser(parent, name, **kwargs):
    """Leaf subcommand: inherits the global options so `--account` works before or after the command."""
    return parent.add_parser(name, parents=[GLOBAL], **kwargs)


GLOBAL = argparse.ArgumentParser(add_help=False, conflict_handler='resolve')


def build_parser():
    """Global options live on GLOBAL; every command parser inherits them, so order does not matter."""
    if not GLOBAL._actions:
        GLOBAL.add_argument('--account')
        GLOBAL.add_argument('--config')
        GLOBAL.add_argument('--format', choices=('table', 'json'), default='table')
    ap = argparse.ArgumentParser(prog='alibaba-ads',
                                 description="广告写操作：更改广告活动、产品、关键词，恢复备份，或手动创建营销活动。"
                                             "默认只显示计划（dry-run），--yes 才发送；写入前自动备份，写入后回读校验。",
                                 parents=[GLOBAL])
    sub = ap.add_subparsers(dest='group')

    def add(name, help_text):
        # 由于组解析器与父（目标组）解析器分离，因此它不会再次接收 --account。
        return sub.add_parser(name, help=help_text).add_subparsers(dest='sub')

    campaign = add('campaign', "更改广告系列设置（名称、状态、预算、出价、每周预算、时区、国家/地区/创作）")
    cset = sub_parser(campaign, 'set', help="更改广告系列设置",
                      description="更改营销活动设置（营销活动集）")
    cset.add_argument('campaignId')
    cset.add_argument('--name')
    cset.add_argument('--status', choices=('on', 'off'))
    cset.add_argument('--budget', help="每日预算（最低 $20）")
    cset.add_argument('--bid', help="广告系列出价 maxPrice（最低 0.45）")
    cset.add_argument('--week-budget', choices=('on', 'off'), dest='week_budget')
    cset.add_argument('--hours', help="暴露时间窗口“0，1，…，23”（如果为空则为24小时）", dest='hours_list')
    cset.add_argument('--countries')

    ccreate = sub_parser(campaign, 'create', help="手动创建营销活动",
                         description="手动创建营销活动")
    ccreate.add_argument('--name')
    ccreate.add_argument('--budget', help="每日预算（最低 $20）")
    ccreate.add_argument('--bid', help="广告系列出价 maxPrice（最低 0.45）")
    ccreate.add_argument('--products', nargs='+', help="产品编号")
    ccreate.add_argument('--keywords', nargs='+', help="关键词")
    ccreate.add_argument('--keyword-price', help="对关键字进行出价（默认 1.30）")
    ccreate.add_argument('--hours', help="曝光时区“0，1，…，23”（默认24小时）")
    ccreate.add_argument('--week-budget', choices=('on', 'off'), dest='week_budget')
    ccreate.add_argument('--start-billing', action='store_true', dest='start_billing',
                         help="立即批准付款（必须与 --yes 一起发送）")
    ccreate.add_argument('--keep-on', action='store_true', dest='keep_on',
                         help="创建后不要关闭（默认是立即关闭）")

    products = add('products', "添加/删除/暂停/恢复广告系列产品（广告组）")
    for name in ('add', 'remove', 'pause', 'resume'):
        p = sub_parser(products, name, help="产品 %s" % name)
        p.description = "产品 %s" % name
        p.add_argument('campaignId')
        p.add_argument('products', nargs='+')

    keywords = add('keywords', "添加/删除/暂停/恢复关键字/出价（以单词形式接收并在列表中查找ID）")
    for name in ('add', 'remove', 'pause', 'resume', 'bid'):
        p = sub_parser(keywords, name, help="关键词 %s" % name)
        p.description = "关键词 %s" % name
        p.add_argument('campaignId')
        p.add_argument('items', nargs='+')
        if name == 'bid':
            p.add_argument('--price')
        if name == 'add':
            p.add_argument('--price', help="关键词出价（全部为一，字数为多）")

    restore_p = sub_parser(sub, 'restore', help="将备份文件恢复为原始值",
                           description="将备份文件恢复为原始值")
    restore_p.add_argument('file')
    sub_parser(sub, 'backups', help="备份列表")
    return ap


def positive_int(value, what):
    if not re.fullmatch(r'[1-9][0-9]*', str(value)):
        raise Usage("%s是大于或等于1的整数：%r" % (what, value))
    return int(value)


MONEY = re.compile(r'[0-9]+(\.[0-9]+)?')


def money(value, what):
    if value is None or not MONEY.fullmatch(str(value)) or float(value) <= 0:
        raise Usage("%s 是大于 0 的数字：%r" % (what, value))
    return float(value)


def hours_option(text):
    if text is None:
        return None
    parts = [p.strip() for p in str(text).split(',') if p.strip()]
    if not parts or any(not p.isdigit() or not 0 <= int(p) <= 23 for p in parts):
        raise Usage("--hours 是整数列表 0~23: %r" % text)
    values = [int(p) for p in parts]
    if len(values) != len(set(values)):
        raise Usage("--hours 中重复：%s" % text)
    return sorted(values)


def campaign_opts(args):
    given = [k for k in ('name', 'status', 'budget', 'bid', 'week_budget', 'hours_list', 'countries')
             if getattr(args, k, None) is not None]
    if not given:
        raise Usage("战役套装：需要 --name/--status/--budget/--bid/--week-budget/--hours/--countries 之一")
    # 预算和出价通过一个屏幕 (m12) 上的一个请求发送 - 只是它们会一起接收。
    if len(given) > 1 and set(given) != {'budget', 'bid'}:
        raise Usage("广告系列设置：一次仅一个字段（仅预算 + 出价一起）：已收到 %s"
                    % ', '.join('--' + k.replace('_', '-') for k in given))
    args.campaignId = positive_int(args.campaignId, "活动 ID")
    if args.status is not None:
        return 'campaign.status'
    if args.budget is not None and args.bid is not None:
        money(args.budget, '--budget')
        money(args.bid, '--bid')
        # 将两者放在一个请求中 (price_update) — 提高出价被视为成本增加。
        return 'campaign.bid'
    if args.budget is not None:
        money(args.budget, '--budget')
        return 'campaign.budget'
    if args.bid is not None:
        money(args.bid, '--bid')
        return 'campaign.bid'
    if args.week_budget is not None:
        return 'campaign.weekBudget'
    if args.hours_list is not None:
        args.hours = hours_option(args.hours_list)
        return 'campaign.hours'
    if args.countries is not None:
        if args.countries != 'all':
            codes = [c.strip().upper() for c in args.countries.split(',') if c.strip()]
            if not codes or any(not re.fullmatch(r'[A-Z]{2,6}', c) for c in codes):
                raise Usage("--countries 全部或 CA,US,… 国家代码：%r" % args.countries)
            if len(codes) != len(set(codes)):
                raise Usage("--countries 中的重复代码：%s" % args.countries)
            args.countries = ','.join(codes)
        return 'campaign.countries'
    if not str(args.name).strip():
        raise Usage("--name 为空")
    return 'campaign.rename'


def campaign_plan(args, session, action=None):
    action = action or campaign_opts(args)
    args.campaignId = positive_int(args.campaignId, "活动 ID")
    raw = read_campaign(session, args.campaignId)
    view = campaign_view(raw)
    plan = dict(action=action, campaignId=args.campaignId, opts=args, before=campaign_before(action, view),
                after=campaign_after(action, args), rows=campaign_rows(action, view, args), adgroups=None,
                campaignType=view.get('type'), view=view)
    if action in ('campaign.budget', 'campaign.bid'):
        plan['target'] = target_prices(plan)
        now = view.get('bid') if action == 'campaign.bid' else view.get('budget')
        want = plan['target']['bid'] if action == 'campaign.bid' else plan['target']['budget']
        plan['modify'] = as_float(now) is not None and as_float(want) < as_float(now)
    return plan


def keyword_prices(args, words):
    if args.price is None:
        return [1.3] * len(words)
    prices = [money(p, '--price') for p in str(args.price).split(',') if p.strip()]
    if len(prices) == 1:
        return prices * len(words)
    if len(prices) != len(words):
        raise Usage("--price 计数 (%d) 与关键字计数 (%d) 不同" % (len(prices), len(words)))
    return prices


def keyword_plan(args, session):
    sub = args.sub
    action = {'add': 'keyword.add', 'remove': 'keyword.remove', 'pause': 'keyword.pause',
              'resume': 'keyword.resume', 'bid': 'keyword.bid'}[sub]
    cid = positive_int(args.campaignId, "活动 ID")
    words = [w.strip() for w in args.items if w.strip()]
    if not words:
        raise Usage("关键字为空")
    if sub == 'bid':
        if args.price is None:
            raise Usage("关键词出价：--price必填（以逗号为多个字或一个）")
    have = read_keywords(session, cid)
    ctype = campaign_view(read_campaign(session, cid)).get('type')
    by_word = {}
    for row in have:
        if isinstance(row, dict) and row.get('word'):
            by_word.setdefault(row['word'], []).append(row)
    if action == 'keyword.add':
        prices = keyword_prices(args, words)
        if any(w in by_word for w in words):
            raise Usage("此活动中已存在的关键字：%s" % ', '.join(w for w in words if w in by_word))
        items = [dict(word=w, price=p, source=CREATE_KEYWORD_SOURCE) for w, p in zip(words, prices)]
        after = [{'word': k['word'], 'price': k['price']} for k in items]
        rows = [dict(field="要添加的关键字（单词、出价）", current=None, after=after),
                dict(field="现在关键字", current=sorted(by_word), after=None)]
        return dict(action=action, campaignId=cid, opts=args, before={}, after={'keywords': after}, rows=rows,
                    keywords=items, campaignType=ctype)
    missing = [w for w in words if w not in by_word]
    if missing:
        raise Usage("不在此活动关键字列表中：%s（存在的关键字：%s）" % (
            ', '.join(missing), ', '.join(sorted(by_word)) or "无"))
    chosen = [row for w in words for row in by_word[w]]
    if action == 'keyword.bid':
        prices = keyword_prices(args, words)
        price_by_word = dict(zip(words, prices))
        items = [{'id': row.get('id'), 'word': row['word'], 'price': price_by_word[row['word']]} for row in chosen]
        before = [{'word': w, 'price': by_word[w][0].get('price')} for w in words]
        after = [{'word': k['word'], 'price': k['price']} for k in items]
        rows = [dict(field="关键字出价（当前）", current=before, after=after)]
    elif action == 'keyword.remove':
        items = [{'id': row.get('id'), 'word': row['word'], 'price': row.get('price')} for row in chosen]
        rows = [dict(field="要删除的关键字（id、word）", current=None,
                     after=[{'id': k['id'], 'word': k['word']} for k in items]),
                dict(field="删除后剩余的关键词", current=sorted(by_word), after=sorted(w for w in by_word if w not in words))]
    else:
        items = [{'id': row.get('id'), 'word': row['word'], 'price': row.get('price')} for row in chosen]
        status = 1 if action == 'keyword.resume' else 0
        rows = [dict(field="关键字（id、单词）", current=[k['word'] for k in items], after=None),
                dict(field="状态 onlineStatus", current=[k.get('onlineStatus') for k in chosen], after=[status] * len(items))]
    if action == 'keyword.remove':
        before = {}
    elif action == 'keyword.bid':
        before = {'price': before[0]['price'] if len(before) == 1 else None}
    else:
        before = {'onlineStatus': chosen[0].get('onlineStatus') if chosen else None}
    after = {'keywords': [k['word'] for k in items]}
    if action == 'keyword.remove':
        # 将当前值保留在备份中，以便恢复可以将其恢复到原始出价（原始价格=当前值）。
        # 备份之前，每个元素必须是这些项目 - 恢复是 raw['keywords']
        # 按原样读取单词·价格（如果只保留单词字符串，您将失去出价）。
        after['keywords'] = items
    if action == 'keyword.bid':
        after['price'] = items[0]['price'] if len(items) == 1 else None
    return dict(action=action, campaignId=cid, opts=args, before=before, after=after, rows=rows,
                keywords=items, campaignType=ctype)


def product_plan(args, session):
    action = {'add': 'product.add', 'remove': 'product.remove', 'pause': 'product.pause',
              'resume': 'product.resume'}[args.sub]
    cid = positive_int(args.campaignId, "活动 ID")
    products = [positive_int(p, "产品编号") for p in args.products]
    args.products = products
    groups = read_adgroups(session, cid)
    ctype = campaign_view(read_campaign(session, cid)).get('type')
    have = [g.get('productId') for g in groups]
    by_product = {}
    for group in groups:
        by_product.setdefault(group.get('productId'), []).append(group.get('id'))
    by_id = {g.get('id'): g for g in groups}
    if action == 'product.add':
        if any(p in have for p in products):
            raise Usage("此活动中已有的产品：%s" % ', '.join(str(p) for p in products if p in have))
        after = have + products
        return dict(action=action, campaignId=cid, opts=args, before={'products': have},
                    after={'products': after}, rows=[dict(field="产品（广告组）", current=have, after=after)],
                    adgroups=None, campaignType=ctype)
    missing = [p for p in products if p not in by_product]
    if missing:
        raise Usage("不在此广告系列广告组中的产品：%s（存在的产品：%s）" % (
            ', '.join(map(str, missing)), ', '.join(map(str, by_product)) or "无"))
    pairs = [(i, p) for p in products for i in by_product[p]]
    ids = [i for i, _ in pairs]
    if action == 'product.remove':
        after = [p for p in have if p not in products]
        rows = [dict(field="产品（广告组）", current=have, after=after),
                dict(field="要删除的广告组 ID", current=None, after=ids)]
        return dict(action=action, campaignId=cid, opts=args, before={'products': have},
                    after={'products': after}, rows=rows, adgroups=ids, pairs=pairs, campaignType=ctype,
                    expected_adgroups=[])
    status = 1 if action == 'product.resume' else 0
    current = [(i, by_id[i].get('onlineStatus')) for i in ids]
    rows = [dict(field="产品（广告组）", current=have, after=None),
            dict(field="目标广告组（状态）", current=current, after=[(i, status) for i in ids])]
    return dict(action=action, campaignId=cid, opts=args,
                before={'products': have, 'onlineStatus': [c[1] for c in current]},
                after={'onlineStatus': [status] * len(ids)}, rows=rows, adgroups=ids, pairs=pairs,
                campaignType=ctype, expected_adgroups=[{'id': i, 'onlineStatus': status} for i in ids])


def create_plan(args):
    action = 'campaign.create'
    if not args.name or not args.name.strip():
        raise Usage("营销活动创建：需要 --name")
    args.name = args.name.strip()
    name = args.name
    budget = money(args.budget if args.budget is not None else '20', '--budget')
    bid = args.bid if args.bid is not None else '0.5'
    money(bid, '--bid')
    products = [positive_int(p, "产品编号") for p in (args.products or [])]
    words = [w.strip() for w in (args.keywords or []) if w.strip()]
    prices = keyword_prices(argparse.Namespace(price=args.keyword_price), words) if words else []
    hours = hours_option(args.hours) if args.hours is not None else list(DEFAULT_HOURS)
    week = args.week_budget or 'on'
    data = {'title': name, 'type': 2, 'subType': None, 'budget': budget, 'weekBudgetStatus': week,
            'bidType': 2, 'maxPrice': str(bid), 'syncMultipleSiteConf': CREATE_SITES,
            'syncPromotionRegionConf': 'QTQT', 'syncPromotionHourConf': ','.join(str(h) for h in hours),
            'smartTitle': 'on', 'smartPicture': 'on',
            'properties': {'createMode': 'async',
                           'adgroupBatchOperation': {'adGroupOperationList': [
                               {'productId': p, 'onlineStatus': 1} for p in products]},
                           'keywordBatchOperation': {'keywordList': [
                               {'word': w, 'price': p, 'source': CREATE_KEYWORD_SOURCE} for w, p in zip(words, prices)]}}}
    rows = [dict(field="姓名 职务", current=None, after=name),
            dict(field="类型 类型", current=None, after="2（手动、productLineId %d）" % MANUAL_PRODUCT_LINE),
            dict(field="每日预算", current=None, after=budget),
            dict(field="买入价 maxPrice / bidType", current=None, after='%s / 2' % bid),
            dict(field="每周预算 weekBudgetStatus", current=None, after=week),
            dict(field="时区", current=None, after="%d时间" % len(hours)),
            dict(field="产品productId", current=None, after=products),
            dict(field="关键词（词、出价）", current=None, after=[(w, p) for w, p in zip(words, prices)]),
            dict(field="创建后立即", current=None, after="维持（上）" if args.keep_on else "发送请求")]
    return dict(action=action, campaignId=None, opts=args, before={}, after={'title': name}, rows=rows,
                create={'data': data, 'products': products, 'keywords': words}, campaignType=2)


# ---- restore -----------------------------------------------------------------------------------

def restore_plan(args, session):
    """Plan that brings back the values a backup recorded: same rules (dry-run, --yes, backup first)."""
    try:
        record = json.loads(Path(args.file).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise Usage("无法读取备份文件：%s (%s)" % (args.file, error))
    if not isinstance(record, dict) or not isinstance(record.get('before'), dict) or not record.get('action'):
        raise Usage("不是备份格式（需要 account/campaignId/action/before）：%s" % args.file)
    action, raw = record['action'], record['before']
    if action not in VERIFIED:
        raise Unverified("备份操作 %s 没有恢复请求格式：不支持恢复" % action)
    opts = argparse.Namespace(campaignId=record.get('campaignId'), name=None, status=None, budget=None,
                              bid=None, week_budget=None, hours=None, countries=None, products=None,
                              keyword_price=None, hours_list=None, items=None, price=None)
    cid = None if record.get('campaignId') is None else positive_int(record.get('campaignId'), "备份campaignId")
    if action == 'campaign.create':
        if cid is None:
            raise Usage("备份中没有campaignId（创建响应中没有id的备份无法恢复）")
        opts.status = 'off'
        action = 'campaign.status'
        target = campaign.status
        rows = [dict(field="恢复创建（关闭）", current=cid, after="onlineStatus 0（未捕获的删除请求格式：仅直到关闭为止）")]
        view = campaign_view(read_campaign(session, cid))
        print("恢复至：campaign.create → 关闭/活动 %s/备份 %s (%s)" % (cid, args.file, record.get('createdAt')))
        return dict(action='campaign.status', campaignId=cid, opts=opts, before=campaign_before('campaign.status', view),
                    after=campaign_after('campaign.status', opts), rows=rows, adgroups=None,
                    campaignType=view.get('type'), view=view)
    if cid is None:
        raise Usage("备份中缺少 campaignId")
    view = campaign_view(read_campaign(session, cid))
    if action == 'campaign.rename':
        opts.name = raw.get('title')
        if not isinstance(opts.name, str) or not opts.name.strip():
            raise Usage("备份中没有标题")
        plan = campaign_plan(argparse.Namespace(campaignId=str(cid), name=opts.name, status=None, budget=None,
                                                bid=None, week_budget=None, hours=None, countries=None),
                             session, action=action)
    elif action in ('campaign.status', 'campaign.budget', 'campaign.bid', 'campaign.weekBudget',
                    'campaign.hours', 'campaign.countries'):
        if action == 'campaign.status':
            opts.status = 'on' if raw.get('onlineStatus') in (1, '1') else 'off'
        elif action == 'campaign.budget':
            opts.budget = str(raw.get('budget'))
            money(opts.budget, "备用预算")
        elif action == 'campaign.bid':
            opts.bid = str(raw.get('bid') if raw.get('bid') is not None else raw.get('maxPrice'))
            money(opts.bid, "备份maxPrice")
        elif action == 'campaign.weekBudget':
            opts.week_budget = 'on' if raw.get('weekBudget') == 'on' else 'off'
        elif action == 'campaign.hours':
            opts.hours = hours_option(raw.get('hours') or ','.join(str(h) for h in DEFAULT_HOURS))
        else:
            regions = raw.get('regions')
            opts.countries = 'all' if regions in (None, '') else ','.join(str(regions).split(','))
        plan = campaign_plan(argparse.Namespace(campaignId=str(cid), name=None, status=opts.status,
                                                budget=opts.budget, bid=opts.bid, week_budget=opts.week_budget,
                                                hours=None if opts.hours is None else ','.join(map(str, opts.hours)),
                                                countries=opts.countries), session, action=action)
        plan['rows'] = [dict(field="恢复原来的值", current=plan['before'], after=plan['after'])]
    elif action == 'product.add':
        groups = read_adgroups(session, cid)
        by_product = {}
        for group in groups:
            by_product.setdefault(group.get('productId'), []).append(group.get('id'))
        pairs = [(i, p) for p in raw.get('products') or [] for i in by_product.get(p, [])]
        if not pairs:
            raise Unverified("要恢复的产品当前不在活动中（已删除）：无法恢复 - 请重新添加该产品")
        opts.products = [p for _, p in pairs]
        return dict(action='product.remove', campaignId=cid, opts=opts, before={'products': list(by_product)},
                    after={'products': [p for p in by_product if p not in opts.products]},
                    rows=[dict(field="删除已添加的产品", current=None, after=[{'id': i, 'productId': p} for i, p in pairs])],
                    adgroups=[i for i, _ in pairs], pairs=pairs, campaignType=view.get('type'), expected_adgroups=[])
    elif action == 'product.remove':
        # product.remove 返回 = 再次添加已删除的产品 (adgroup/create)。
        products = [p for p in (raw.get('products') or []) if p] \
            or [p for p, _ in (raw.get('pairs') or []) if p]
        if not products:
            raise Usage("备份中没有产品（不知道删除了哪些产品）")
        opts.products = [positive_int(p, "产品编号") for p in products]
        opts.items = None
        have = [g.get('productId') for g in read_adgroups(session, cid)]
        return dict(action='product.add', campaignId=cid, opts=opts, before={'products': have},
                    after={'products': have + opts.products},
                    rows=[dict(field="重新添加已删除的产品", current=have, after=have + opts.products)],
                    adgroups=None, campaignType=view.get('type'), products=opts.products)
    elif action in ('product.pause', 'product.resume'):
        ids = raw.get('adgroups') or []
        if not ids:
            raise Usage("备份中没有广告组")
        opts.products = []
        status = 1 if action == 'product.pause' else 0   # 恢复暂停=恢复
        return dict(action='product.resume' if status == 1 else 'product.pause', campaignId=cid, opts=opts,
                    before={'onlineStatus': [status] * len(ids)}, after={'onlineStatus': [status] * len(ids)},
                    rows=[dict(field="恢复广告组状态", current=None, after=[{'id': i, 'onlineStatus': status} for i in ids])],
                    adgroups=ids, campaignType=view.get('type'),
                    expected_adgroups=[{'id': i, 'onlineStatus': status} for i in ids])
    elif action == 'keyword.add':
        # keyword.add 撤消 = 删除添加的单词。如果备份中有 ID，则按原样使用它。如果没有，请使用该词再次搜索。
        items = [k for k in (raw.get('keywords') or []) if k.get('word')]
        words = [k['word'] for k in items]
        have = {r.get('word'): r for r in read_keywords(session, cid) if isinstance(r, dict)}
        ids = [k['id'] if k.get('id') is not None else (have.get(k['word']) or {}).get('id') for k in items]
        chosen = [{'id': i, 'word': w} for i, w in zip(ids, words) if i is not None]
        if not chosen:
            raise Unverified("您添加的关键字不再存在（已删除）：无法恢复")
        opts.items = [c['word'] for c in chosen]
        return dict(action='keyword.remove', campaignId=cid, opts=opts, before={},
                    after={'keywords': opts.items},
                    rows=[dict(field="删除已添加的关键字", current=None, after=opts.items)],
                    keywords=chosen, campaignType=view.get('type'), products=[])
    elif action == 'keyword.remove':
        items = raw.get('keywords') or []
        if not items:
            raise Usage("备份中没有关键字")
        opts.items = [k['word'] for k in items]
        opts.price = ','.join(str(k.get('price')) for k in items)
        prices = [money(k.get('price'), "备份关键词价格") for k in items]
        return dict(action='keyword.add', campaignId=cid, opts=opts, before={},
                    after={'keywords': [(k['word'], p) for k, p in zip(items, prices)]},
                    rows=[dict(field="添加回已删除的关键字", current=None, after=[(k['word'], p) for k, p in zip(items, prices)])],
                    keywords=[{'word': k['word'], 'price': p} for k, p in zip(items, prices)],
                    campaignType=view.get('type'))
    elif action == 'keyword.bid':
        items = raw.get('keywords') or []
        price = raw.get('price') if raw.get('price') is not None else (items[0].get('price') if items else None)
        money(price, "备份关键词价格")
        opts.items = [k.get('word') for k in items]
        opts.price = str(price)
        have = {r.get('word'): r for r in read_keywords(session, cid) if isinstance(r, dict)}
        chosen = [{'id': have[k['word']].get('id'), 'word': k['word'], 'price': float(price)}
                  for k in items if k.get('word') in have]
        if not chosen:
            raise Unverified("目前没有可恢复出价的关键字：无法恢复")
        return dict(action='keyword.bid', campaignId=cid, opts=opts, before={'price': price}, after={'price': float(price)},
                    rows=[dict(field="关键词出价恢复", current=None, after=[(c['word'], c['price']) for c in chosen])],
                    keywords=chosen, campaignType=view.get('type'))
    elif action in ('keyword.pause', 'keyword.resume'):
        items = raw.get('keywords') or []
        status = 1 if action == 'keyword.pause' else 0    # 暂停=继续
        target = 'keyword.resume' if status == 1 else 'keyword.pause'
        have = {r.get('word'): r for r in read_keywords(session, cid) if isinstance(r, dict)}
        chosen = [{'id': have[k['word']].get('id'), 'word': k['word']} for k in items if k.get('word') in have]
        if not chosen:
            raise Unverified("目前没有关键字可以恢复状态：恢复是不可能的")
        opts.items = [c['word'] for c in chosen]
        return dict(action=target, campaignId=cid, opts=opts, before={}, after={},
                    rows=[dict(field="恢复关键字状态", current=None, after=[(c['word'], status) for c in chosen])],
                    keywords=chosen, campaignType=view.get('type'))
    else:
        raise Unverified("%s 无法发出恢复请求：不支持恢复" % action)
    print("恢复至：%s / 战役 %s / 备份 %s (%s)" % (record['action'], cid, args.file, record.get('createdAt')))
    return plan


def show_backups(account, args):
    rows = list_backups(account)
    if args.format == 'json':
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if not rows:
        print("无备份：%s" % backup_root(account))
        return 0
    print('%-19s %-60s %-18s %s' % ("时间", "文件", "操作", "活动"))
    for row in rows:
        print('%-19s %-60s %-18s %s' % (row.get('createdAt') or '?', row.get('file'), row.get('action') or '?',
                                        row.get('campaignId')))
    return 0


def run(argv, session=None, *, dry_run=True):
    """Parse and run one command. Global options may appear before or after the subcommand."""
    try:
        args = build_parser().parse_args(list(argv))
    except SystemExit as exit_:
        raise Usage("参数解析失败") if exit_.code else exit_
    if args.group is None:
        raise Usage("所需命令：campaign set|create |产品添加|删除|暂停|恢复| "
                    'keywords add|remove|pause|resume|bid | restore | backups')
    if args.group in ('campaign', 'products', 'keywords') and getattr(args, 'sub', None) is None:
        raise Usage("%s：需要子命令" % args.group)
    if not args.account:
        raise Usage("你需要--account")
    if args.account in BLOCKED_ACCOUNTS:
        raise Blocked(args.account)
    # Reject a bad request shape before the account file or a network call is touched.
    if args.group == 'campaign' and args.sub == 'create':
        create_plan(args)
    elif args.group == 'campaign':
        args.campaignId = positive_int(args.campaignId, "活动 ID")
        campaign_opts(args)
    elif args.group == 'products':
        args.campaignId = positive_int(args.campaignId, "活动 ID")
        args.products = [positive_int(p, "产品编号") for p in args.products]
    elif args.group == 'keywords':
        args.campaignId = positive_int(args.campaignId, "活动 ID")
        if args.sub == 'bid':
            money(args.price, '--price')
    if not args.config:
        # Same accounts file the reading CLI uses (lib/cli.mjs DEFAULT_CONFIG); --config overrides.
        args.config = DEFAULT_CONFIG
    account = load_account(args.config, args.account)
    if account['name'] in BLOCKED_ACCOUNTS:
        raise Blocked(account['name'])
    # Backups land beside the account config (~/.aliops-ops/seller-report by default).
    account['outDir'] = account.get('outDir') or os.path.dirname(os.path.abspath(args.config))
    if args.group == 'backups':
        return show_backups(account, args)
    session = session or ApiSession(account, args.config, refresh_saved=False)
    if args.group == 'restore':
        plan = restore_plan(args, session)
    elif args.group == 'products':
        plan = product_plan(args, session)
    elif args.group == 'keywords':
        plan = keyword_plan(args, session)
    elif args.sub == 'create':
        plan = create_plan(args)
    else:
        plan = campaign_plan(args, session)
    return show_plan_or_run(account, plan, session, dry_run=dry_run)


def cli(argv=None, session=None):
    """Entry point: --yes turns the dry-run into a real write; exceptions map to exit codes."""
    argv = list(sys.argv[1:] if argv is None else argv)
    yes = '--yes' in argv
    try:
        return run([a for a in argv if a != '--yes'], session=session, dry_run=not yes) or 0
    except Usage as error:
        print("用途：%s" % error, file=sys.stderr)
        return 64
    except Unverified as error:
        print("中断 — %s" % error, file=sys.stderr)
        return 64
    except SystemExit as exit_:
        return 0 if exit_.code in (None, 0) else 1
    except Blocked as error:
        print("拒绝：%s" % error, file=sys.stderr)
        return 77
    except SessionError as error:
        text = str(error)
        print("故障：%s" % text, file=sys.stderr)
        if any(hint in text for hint in ('transport', 'timeout', 'session_expired_or_captcha', 'saved_cookie')):
            print("会话过期/连接失败：没有新的登录/身份验证 - 检查帐户设置/登录状态。", file=sys.stderr)
            return 2
        return 1


if __name__ == '__main__':
    sys.exit(cli())
