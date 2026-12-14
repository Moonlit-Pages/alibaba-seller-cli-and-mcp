"""在广告之外操纵卖家中心（产品显示/分组/删除、展示、RFQ、优惠券/折扣/优惠、运输模板、商店版本、设置、审核请求）。

只发送到默认的dry-run和--yes，发送前自动备份（manage-backups），发送后回读比较。
请求形状来自一个2026-11-18真实账户的屏幕截图（specs.json 69例/捕获38·captured-xform 2）
我只写结果。不要创建不在捕获中的路径或正文（格式未验证 = --yes 被拒绝，退出 64）。

排名（每个计划的第一行）：
  可以逆转 - 使用restore <backup>恢复原始值。
  不可逆——单向，例如删除、暂停或外部发送。您可以将其发送到 --yes，但恢复是“无法：原因”。
  成本/外部影响——优惠券（销售折扣）、发送给买家、签名活动、在商店张贴。您可以将其发送至--yes。

终止：0正常/dry-run、1请求失败、2无法连接/会话过期、3回读不匹配、
64 使用错误/格式未验证，77 帐户被阻止 (wonnischoice·linea)。
"""
import argparse
import json
import re
import sys
import time
import unicodedata
from html.parser import HTMLParser
from pathlib import Path

from api_session import ApiSession
from http_session import SessionError, compact, scrub
from seller_central_raw import DEFAULT_CONFIG, load_account

PRODUCT = 'https://us-productposting.alibaba.com'
WWW2 = 'https://www2.alibaba.com'
MARKETING = 'https://marketing.alibaba.com'
TEMPLATE = 'https://template.alibaba.com'
SITEADMIN = 'https://siteadmin.alibaba.com'
MESSAGE = 'https://message.alibaba.com'
PROFILE = 'https://profile.alibaba.com'
FB = 'https://fb.alibaba.com'
SOURCING = 'https://sourcing.alibaba.com'
MYSOURCING = 'https://mysourcing.alibaba.com'
RFQPOST = 'https://rfqposting.alibaba.com'

SHOWCASE_ADS = {'productLineId': 110101, 'productId': 110101009}   # 展示屏幕上的广告信封 (engine/ads_dashboard.py)
SHOWCASE_SLOTS = 20            # 展示曝光槽位限制（捕获：17/20）
BLOCKED_ACCOUNTS = ('wonnischoice', 'linea')

REVERSIBLE = "可逆的"
IRREVERSIBLE = "不可逆转的"
COST = "成本/外部影响"
SOURCE_LABEL = {
    'captured': "格式来源：captured（屏幕截图）",
    'captured-xform': "格式来源：captured-xform（读取响应变体）",
}
# 动作→（成绩，格式来源）。不会创建不在表中的操作。
ACTIONS = {
    'products.offline': (REVERSIBLE, 'captured'),
    'products.online': (REVERSIBLE, 'captured'),
    'products.group': (REVERSIBLE, 'captured'),
    'products.delete': (IRREVERSIBLE, 'captured'),
    'showcase.add': (REVERSIBLE, 'captured'),
    'showcase.remove': (REVERSIBLE, 'captured'),
    'showcase.replace': (REVERSIBLE, 'captured'),
    'showcase.sort': (REVERSIBLE, 'captured'),
    'rfq.search-add': (REVERSIBLE, 'captured'),
    'rfq.search-notify': (REVERSIBLE, 'captured'),
    'rfq.search-delete': (IRREVERSIBLE, 'captured'),
    'rfq.quote': (IRREVERSIBLE, 'captured'),
    'rfq.quote-template': (REVERSIBLE, 'captured'),
    'promo.coupon.create': (COST, 'captured'),
    'promo.coupon.stop': (IRREVERSIBLE, 'captured-xform'),
    'promo.discount.end': (IRREVERSIBLE, 'captured-xform'),
    'promo.event.enroll': (IRREVERSIBLE, 'captured'),
    'shipping.rename': (REVERSIBLE, 'captured'),
    'shipping.default': (REVERSIBLE, 'captured'),
    'shipping.price-ratio': (REVERSIBLE, 'captured'),
    'shipping.auto-route': (REVERSIBLE, 'captured'),
    'shipping.carrier-add': (REVERSIBLE, 'captured'),
    'shipping.add-template': (IRREVERSIBLE, 'captured'),
    'store.version.rename': (REVERSIBLE, 'captured'),
    'store.version.publish': (REVERSIBLE, 'captured'),
    'store.version.delete': (IRREVERSIBLE, 'captured'),
    'settings.message': (REVERSIBLE, 'captured'),
    'settings.privacy': (REVERSIBLE, 'captured'),
    'reviews.invite': (IRREVERSIBLE, 'captured'),
}
# 无法逆转的操作的恢复语句（按原样打印）。
IRREVERSIBLE_NOTE = {
    'products.delete': "不可能：未捕获回收站恢复请求格式 — 24 小时后仅在屏幕上恢复",
    'rfq.search-delete': "否：删除的已保存搜索无法恢复（必须使用 rfq search-add 重新添加）",
    'rfq.quote': "不可能：已发送给买家（报价权限消耗一次）",
    'promo.coupon.stop': "否：暂停的优惠券无法重新发放（必须创建新的优惠券）",
    'promo.discount.end': "否：提前结束的折扣无法恢复（必须创建新的折扣）",
    'promo.event.enroll': "不可能：捕获中没有返回事件条款和条件签名的格式。",
    'shipping.add-template': "不可能：没有模板删除按钮 UI（规格 not-capturable）",
    'store.version.delete': "不可能：删除后无法恢复（屏幕消息：删除后无法恢复）",
    'reviews.invite': "否： 已发送给买家",
}


class Usage(Exception):
    pass


class Unverified(Exception):
    pass


class Blocked(Exception):
    """Account refused for seller-center writes (exit 77)."""


# ---- 常见 --------------------------------------------------------------------------------------------------

def get_in(value, *keys):
    for key in keys:
        if not isinstance(value, dict) or key not in value:
            return None
        value = value[key]
    return value


def short(value):
    return compact(scrub(value))[:240] if value is not None else ''


def jsonp(text):
    "JSON 或 JSONP(callback({...})) 主体为 dict/list。或None（HTML确认页）。"
    text = (text or '').strip()
    if text.startswith('/**/'):          # 我的采购 JSONP 刘海
        text = text[4:].lstrip()
    if not text:
        return None
    if text[0] in '{[':
        try:
            return json.loads(text)
        except ValueError:
            return None
    match = re.match(r'^[\w$.]+\((.*)\)\s*;?$', text, re.S)
    if match:
        try:
            return json.loads(match.group(1))
        except ValueError:
            return None
    return None


def list_at(value, path, what):
    """从响应中的给定空间检索列表（点路径，'' = 顶层）。如果单元格为空（空列表·空）[] — 不是错误。
    如果框本身不存在或者不是列表，则会失败，因为响应形状已更改。"""
    node = value
    for key in [k for k in path.split('.') if k]:
        if not isinstance(node, dict) or key not in node:
            raise SessionError("读取 %s 失败：无 %s 响应" % (what, path))
        node = node[key]
    if node is None:
        return []
    if not isinstance(node, list):
        raise SessionError("读取 %s 失败：%s 不是列表" % (what, path or "反应"))
    return node


def read_json(session, method, url, query, params, what, encoding='form', referer=None):
    response = session.request(method, url, query, params, encoding, referer)
    if not 200 <= response.get('status', 0) < 300:
        raise SessionError("读取%s失败：HTTP %s" % (what, response.get('status')))
    value = jsonp(response['text'])
    if value is None:
        raise SessionError("%s读取失败：JSON无响应" % what)
    return value


def write_failure(response, value):
    "如果是None，则服务器收到。或者一个简短的原因（没有令牌或原文）。"
    status = response.get('status')
    if not isinstance(status, int) or not 200 <= status < 300:
        return 'HTTP %s: %s' % (status, short(value) or "JSON 未回复")
    if not isinstance(value, dict):
        return None                      # HTML 确认页面/安排 — 2xx 被视为提交
    keys = ('status', 'code', 'ok', 'success', 'result', 'error', 'errorVO', 'message', 'msg')
    rejected = (value.get('ok') is False or value.get('success') is False or value.get('result') is False
                or bool(value.get('errorVO')) or value.get('error') not in (None, False, '', 0))
    for key in ('status', 'code'):
        flag = value.get(key)
        if flag is True:
            continue                     # RfqMySearchNotifyAjax 是 {"status": true}
        if flag is not None and str(flag).lower() not in ('200', '1000', '0', 'ok', 'success'):
            rejected = True
    if not rejected:
        return None
    return short({k: value[k] for k in keys if k in value}) or "HTTP %s 拒绝" % status


def flat_args(**kwargs):
    return argparse.Namespace(**kwargs)


def request(method, url, query=None, params=None, encoding='form', label=None, referer=None, fill=None):
    "fill：发送时要读取并粘贴到屏幕上的令牌类型（产品·rfq·消息）。该值不会保留在计划、备份或输出中。"
    req = {'method': method, 'url': url, 'query': query or {}, 'params': params or {},
           'encoding': encoding, 'label': label or url}
    if referer:
        req['referer'] = referer
    if fill:
        req['fill'] = fill
    return req


SECRET_KEY = re.compile(r'csrf|xsrf|token|^sign$|^_m_h5_tk|cookie|authorization', re.I)


def masked(value):
    "对于输出：Token值用***屏蔽（这样会话cookie值即使混入计划也不会泄漏）。"
    if isinstance(value, dict):
        return {k: ('***' if SECRET_KEY.search(str(k)) and value[k] not in (None, '') else masked(v))
                for k, v in value.items()}
    if isinstance(value, list):
        return [masked(v) for v in value]
    if isinstance(value, str) and '{{' in value:
        return "<会话令牌>"
    return value


def printable(requests):
    "它显示了要按原样发送的请求 - 令牌不在这里，因为它附加到会话中。"
    return [{k: masked(v) for k, v in r.items() if k in ('method', 'url', 'query', 'params', 'encoding')}
            for r in requests]


def send_one(session, req):
    query, params = dict(req['query']), dict(req['params'])
    if req.get('fill'):
        query, params = FILLERS[req['fill']](session, query, params)
    response = session.request(req['method'], req['url'], query, params, req['encoding'], req.get('referer'))
    if req.get('fill') == 'rfq':
        value = jsonp(response.get('text'))
        if isinstance(value, dict) and value.get('identityCode'):
            page_tokens(session)['rfq']['identityCode'] = value['identityCode']   # 屏幕也会转换为响应值。
    return response


# ---- 屏幕令牌（仅在发送时读取和粘贴） ----------------------------------------------------------------------
PRODUCT_CONFIG = PRODUCT + '/product/asyQueryParameter.do'      # 产品管理屏幕默认值（csrfToken.token）
RFQ_PAGE = SOURCING + '/rfq/rfq_search_list.htm'                # 我的搜索屏幕（_csrf_token_·my-search-identity-code）


def page_tokens(session):
    cache = getattr(session, '_manage_page_tokens', None)
    if cache is None:
        cache = {}
        setattr(session, '_manage_page_tokens', cache)
    return cache


def html_input(text, attr, name):
    "<input ... attr='name' ... value='...'> 的值（属性顺序无关）。"
    for tag in re.findall(r'<input\b[^>]*>', text or ''):
        if re.search(r'''\b%s=['"]%s['"]''' % (attr, re.escape(name)), tag):
            value = re.search(r'''\bvalue=['"]([^'"]*)['"]''', tag)
            return value.group(1) if value else None
    return None


def product_token(session):
    cache = page_tokens(session)
    if 'product' not in cache:
        value = read_json(session, 'GET', PRODUCT_CONFIG, {}, None, "产品屏幕令牌")
        token = get_in(value, 'csrfToken', 'token')
        if not token:
            raise SessionError("无法读取产品屏幕令牌：无 csrfToken")
        cache['product'] = token
    return cache['product']


def rfq_tokens(session):
    cache = page_tokens(session)
    if 'rfq' not in cache:
        response = session.request('GET', RFQ_PAGE, {}, None)
        text = response.get('text') or ''
        csrf, identity = html_input(text, 'name', '_csrf_token_'), html_input(text, 'id', 'my-search-identity-code')
        if response.get('status') != 200 or not csrf or not identity:
            raise SessionError("无法读取 RFQ 屏幕令牌：无_csrf_token_·identityCode（如果登录屏幕，会话已过期）")
        cache['rfq'] = {'csrf': csrf, 'identityCode': identity}
    return cache['rfq']


def message_token(session):
    cache = page_tokens(session)
    if 'message' not in cache:
        response = session.request('GET', MESSAGE_SETTINGS_PAGE, {'source': 'portal'}, None)
        token = re.search(r'''["']?csrfTokenVal["']?\s*[:=]\s*["']([^"']+)''', response.get('text') or '')
        if response.get('status') != 200 or not token:
            raise SessionError("消息设置屏幕令牌读取失败：csrfTokenVal 丢失")
        cache['message'] = token.group(1)
    return cache['message']


def fill_product(session, query, params):
    "产品管理屏幕：group_ajax主体末尾的_csrf_token_ = asyQueryParameter.csrfToken.token。"
    return query, dict(params, _csrf_token_=product_token(session))


def fill_rfq(session, query, params):
    "我的搜索屏幕：params·type 后跟 _csrf_token_·identityCode（屏幕隐藏输入）— 按照捕获顺序。"
    tokens = rfq_tokens(session)
    head = {k: query[k] for k in ('params', 'type') if k in query}
    tail = {k: v for k, v in query.items() if k not in head and k not in ('_csrf_token_', 'identityCode')}
    return dict(head, _csrf_token_=tokens['csrf'], identityCode=tokens['identityCode'], **tail), params


def fill_message(session, query, params):
    "消息设置屏幕：adminFeedback 内的 json.params，后跟 _csrf_token_（屏幕 csrfTokenVal）。外部值由会话附加。"
    body = json.loads(params['json'])
    inner, token = {}, message_token(session)
    for key, value in body['params'].items():
        if key != '_csrf_token_':
            inner[key] = value
        if key == 'adminFeedback':
            inner['_csrf_token_'] = token
    body['params'] = inner
    return query, dict(params, json=compact(body))


FILLERS = {'product': fill_product, 'rfq': fill_rfq, 'message': fill_message}


def run_requests(session, requests):
    "send 即使有一个被拒绝，也会返回（拒绝请求，原因）。"
    for req in requests:
        response = send_one(session, req)
        value = jsonp(response['text'])
        error = write_failure(response, value)
        if error:
            return req, error
    return None, None


# ---- 读取（查找目标ID/读回） ----------------------------------------------------------------------------------
# 路径、参数、响应字段是屏幕实际调用的内容（查看2026-11-18真实账户GET/查询POST）。
# 正常响应的空列表是 [] （不是错误）。如果盒子本身不存在，则响应形状已更改→失败。

PRODUCT_LIST = PRODUCT + '/product/managementproducts/asyQueryProductsList.do'
PRODUCT_LIST_QUERY = {'statisticsType': 'month', 'repositoryType': 'all', 'imageType': 'all', 'status': 'all',
                      'displayStatus': '', 'showPowerScore': 'true', 'lang': 'en_US'}
PRODUCT_PAGE = 50
SHOWCASE_REFERER = WWW2 + '/showcase/index.htm'
SHOWCASE_LIST_DATA = {'orderBy': 'ad_group_sort', 'order': 'desc', 'adgroupOnlineStatus': 1, 'page': 1, 'size': 50}
SEARCH_LIST = SOURCING + '/rfq/ajax/my_search_list_ajax.do'
SEARCH_AJAX = MYSOURCING + '/rfq/mySearch/rfq_my_search_ajax.do'
SEARCH_NOTIFY = MYSOURCING + '/rfq/mySearch/RfqMySearchNotifyAjax.do'
COUPON_LIST = MARKETING + '/coupon/v2/querySellerCouponListAjax.do'
COUPON_QUERY = {'pageNo': 1, 'pageSize': 20}
ACTIVITY_LIST = MARKETING + '/promotion/querySellerActivityListAjax.do'
ACTIVITY_QUERY = {'pageNo': 1, 'pageSize': 10}
TEMPLATE_LIST = TEMPLATE + '/luyou/ggs/getTemplateList.json'
TEMPLATE_OVERVIEW = TEMPLATE + '/luyou/ggs/shippingTemplates/getTemplateInfoOverview.json'
VERSION_HOME_TYPE = 6          # 商店主页（一种包含版本列表的页面）
VERSION_LIST = SITEADMIN + '/page/list/keyword/packageId'
MESSAGE_SETTINGS_PAGE = MESSAGE + '/feedbackset/basic.htm'
PRIVACY_PAGE = PROFILE + '/privacy/privacySettingShow.htm'


def read_products(session, want=None):
    """产品管理列表（屏幕：asyQueryProductsList，产品[]）。当你找到所有想要的ID时，停止翻页。
    status = 显示状态（displayStatus y/n → on/off），groupId = 最深组（0 = 未分类）。"""
    want = {str(p) for p in want or ()}
    products, page = [], 1
    while True:
        value = read_json(session, 'GET', PRODUCT_LIST, dict(PRODUCT_LIST_QUERY, page=page, size=PRODUCT_PAGE),
                          None, "产品列表")
        rows = list_at(value, 'products', "产品列表")
        for row in rows:
            if not isinstance(row, dict) or row.get('id') is None:
                continue
            level = next((n for n in ('3', '2', '') if row.get('groupId' + n) not in (None, 0, '0', '')), None)
            products.append({'id': row['id'], 'subject': row.get('subject'),
                             'status': norm_status(row.get('displayStatus')),
                             'approval': row.get('status'),
                             'groupId': 0 if level is None else row.get('groupId' + level),
                             'groupName': None if level is None else row.get('groupName' + (level or '1')) or None})
        total = value.get('count') if isinstance(value, dict) else None
        if not rows or len(rows) < PRODUCT_PAGE or (isinstance(total, int) and len(products) >= total):
            return products
        if want and want <= {str(p['id']) for p in products}:
            return products
        page += 1


def product_status(products, pid):
    for row in products:
        if str(row['id']) == str(pid):
            return row
    return None


def read_groups(session):
    value = read_json(session, 'GET', PRODUCT + '/product/group_query_ajax.do',
                      {'event': 'listGroupCombine', 'lang': 'en_US'}, None, "产品组")
    groups = []
    for row in list_at(value, 'data', "产品组"):
        if isinstance(row, dict) and row.get('id') is not None and row.get('name'):
            groups.append({'id': row['id'], 'name': row['name']})
    return groups


def showcase_post(session, path, data, what):
    value = read_json(session, 'POST', WWW2 + path, {}, {'ads': SHOWCASE_ADS, 'type': 'normal', 'data': data},
                      what, referer=SHOWCASE_REFERER)
    if not isinstance(value, dict) or value.get('ok') is not True or str(value.get('status')) != '1000':
        raise SessionError("读取%s失败：%s" % (what, short({k: value.get(k) for k in ('status', 'ok', 'error')}
                                                         if isinstance(value, dict) else value)))
    return value


def showcase_campaign(session, explicit=None):
    "展示活动 ID — 读取 engine/ads_dashboard.py 等合同（广告信封 POST，数据 = 活动 ID）。"
    if explicit is not None:
        return positive_int(explicit, '--campaign')
    data = showcase_post(session, '/api/campaign/find/showcase', {}, "展示活动").get('data')
    if type(data) is int and data > 0 or isinstance(data, str) and data.isdigit() and int(data) > 0:
        return int(data)
    raise SessionError("无法读取展示活动 ID — 指定为 --campaign")


def read_showcase_groups(session, cid):
    "曝光期间展示（屏幕：广告组列表数据[]，广告组 ID = adGroupId）。 index 是屏幕顺序（从 1 开始）。"
    value = showcase_post(session, '/api/campaign/%d/adgroup' % cid, SHOWCASE_LIST_DATA, "展示列表")
    groups = []
    for row in list_at(value, 'data', "展示列表"):
        if isinstance(row, dict) and row.get('adGroupId') is not None:
            groups.append({'id': row['adGroupId'], 'productId': row.get('productId'),
                           'status': row.get('adGroupStatus'), 'index': len(groups) + 1})
    return groups


def read_saved_searches(session):
    "RFQ 我的搜索（屏幕：采购 my_search_list_ajax — 顶级数组，行 {id，关键字，...}）。"
    value = read_json(session, 'GET', SEARCH_LIST, {}, None, "RFQ 保存搜索")
    return [{'id': row.get('id'), 'keyword': row.get('keyword')}
            for row in list_at(value, '', "RFQ 保存搜索") if isinstance(row, dict) and row.get('id') is not None]


def read_search_notify(session):
    "我的搜索通知的当前值 (TradeManager) — 每个帐户一个开关 (op=view → notify.sendAtm Y/N)。"
    value = read_json(session, 'GET', SEARCH_NOTIFY, {'op': 'view'}, None, "RFQ 我的搜索通知")
    atm = get_in(value, 'notify', 'sendAtm')
    if not isinstance(value, dict) or value.get('status') is not True or atm not in ('Y', 'N'):
        raise SessionError("RFQ 无法读取我的搜索通知：未找到 notify.sendAtm")
    return atm


def marketing_rows(session, url, query, path, what):
    value = read_json(session, 'GET', url, query, None, what)
    if not isinstance(value, dict) or str(value.get('code')) != '200':
        raise SessionError("读取 %s 失败：代码 %s" % (what, value.get('code') if isinstance(value, dict) else '?'))
    return list_at(value, path, what)


def read_coupons(session):
    "购物优惠券（屏幕：data.sellerCouponTemplateList）。行键基于屏幕行渲染（couponTemplateId·名称·状态）。"
    rows = marketing_rows(session, COUPON_LIST, COUPON_QUERY, 'data.sellerCouponTemplateList', "优惠券清单")
    return [{'id': r.get('couponTemplateId'), 'name': r.get('name'), 'status': r.get('status')}
            for r in rows if isinstance(r, dict)]


# 优惠券制作画面(global_seller_spa p_marketing-create-promotion-index.js)是店铺优惠券制作画面。
# 用 window.userInfo.adminAccountId 填充 couponParticipateList[0].participateId。 window.userInfo 是
# 同一个应用程序data-loader.js是page/service/context.json（故障代码≠200，则web/service/proxy/context.json）
# 输入data.userInfo（2026-11-19真实账户：与捕获participateId相同的值）。
SHOP_CONTEXT = ('https://biz.alibaba.com/ggs/page/service/context.json',
                'https://biz.alibaba.com/ggs/web/service/proxy/context.json')


def read_shop_id(session):
    "优惠券屏幕使用的商店 ID (context.json data.userInfo.adminAccountId) — 屏幕顺序中的两个路径。"
    reasons = []
    for url in SHOP_CONTEXT:
        try:
            value = read_json(session, 'GET', url, {}, None, "优惠券商店 ID")
        except SessionError as error:
            reasons.append(str(error))
            continue
        shop = get_in(value, 'data', 'userInfo', 'adminAccountId') if isinstance(value, dict) else None
        if isinstance(value, dict) and str(value.get('code')) == '200' and str(shop or '').isdigit():
            return int(shop)
        code = value.get('code') if isinstance(value, dict) else '?'
        reasons.append('%s: code %s, adminAccountId %s' % (url.split('/ggs/')[1], code, "是的" if shop else "无"))
    raise SessionError("读取优惠券商店id失败（context.json data.userInfo.adminAccountId）：%s — --shop可直接给出"
                       % '; '.join(reasons))


def read_activities(session):
    "产品折扣（屏幕：data.sellerActivityList）。"
    rows = marketing_rows(session, ACTIVITY_LIST, ACTIVITY_QUERY, 'data.sellerActivityList', "折扣清单")
    return [{'id': r.get('activityId'), 'name': r.get('activityName') or r.get('name'), 'status': r.get('status')}
            for r in rows if isinstance(r, dict)]


def read_templates(session):
    "运输模板选项卡（屏幕：data.templateSimplifyInfoList、ftId = id）。"
    value = read_json(session, 'GET', TEMPLATE_LIST, {}, None, "运输模板列表")
    templates = []
    for row in list_at(value, 'data.templateSimplifyInfoList', "运输模板列表"):
        if not isinstance(row, dict) or row.get('id') is None or not row.get('title'):
            continue
        location = next((d.get('id') for d in row.get('dispatchLocationList') or [] if isinstance(d, dict)), None)
        templates.append({'ftId': row['id'], 'title': row['title'], 'templateType': row.get('templateType'),
                          'isDefault': row.get('isDefault') is True, 'dispatchLocation': location})
    return templates


def read_template_body(session, template, what="运输模板"):
    "模板屏幕读取的源（getTemplateInfoOverview、ftId + 目标）。"
    query = {'ftId': str(template['ftId'])}
    if template.get('dispatchLocation'):
        query['dispatchLocation'] = template['dispatchLocation']
    value = read_json(session, 'GET', TEMPLATE_OVERVIEW, query, None, what)
    body = value.get('data') if isinstance(value, dict) else None
    if not isinstance(body, dict) or not isinstance(body.get('carrierList'), list):
        raise SessionError("无法读取正文 %s：无 data.carrierList" % what)
    return body


FARE_TABLES = ('byWeightFreightDetailsDTO', 'byNumberFreightDetailsDTO', 'byOrderFreightDetailsDTO')


def template_update_body(overview):
    """阅读原文 → 屏幕发送到 updateTemplate.json 的文本 (json=...)。
    列和值与smartEntrust模板捕获主体（规格34）相同（与2026-11-18的实际帐户相比）。只有要更改的空间才会被调用方覆盖。"""
    location = next((d.get('countryCode') for d in overview.get('dispatchLocationList') or [] if isinstance(d, dict)),
                    None)
    zip_code = overview.get('dispatchZipCode')
    carriers = []
    for carrier in overview.get('carrierList') or []:
        details = carrier.get('freightTemplateDetailList') or []
        if not details:
            continue                       # 屏幕上不显示运输公司（可选）
        info = get_in(carrier, 'carrierInfoMap', 'wtd') or {}
        entry = {}
        warehouse = details[0].get('warehouseDTO')
        if warehouse:
            entry['selectedWarehouse'] = {'name': warehouse.get('name'), 'warehouseCode': warehouse.get('warehouseCode')}
        entry.update({'carrierCode': info.get('carrierCode') or details[0].get('carrierCode'),
                      'dispatchZipCode': zip_code, 'dispatchLocation': location,
                      'hasSurcharge': details[0].get('hasSurcharge'), 'detailList': []})
        for detail in details:
            source = detail.get('freightDetailsDTO') or {}
            fares = {k: source[k] for k in FARE_TABLES if source.get(k) is not None}
            fares['currency'] = source.get('currency') or 'USD'      # 捕获订单：费率表→货币→折扣
            fares.update({k: v for k, v in source.items() if k not in FARE_TABLES and v is not None})
            entry['detailList'].append({
                'freightType': detail.get('freightType'), 'countries': detail.get('countries'),
                'minFreightTime': detail.get('minFreightTime'), 'maxFreightTime': detail.get('maxFreightTime'),
                'shippingType': detail.get('shippingType'), 'isAliCarrier': info.get('isAliCarrier'),
                'destinations': detail.get('destinations'),
                'enableDeliveryGuarantee': detail.get('enableDeliveryGuarantee'), 'id': detail.get('id'),
                'freightDetailsDTO': fares})
        entry['dropShipping'] = carrier.get('dropShipping')
        entry['tradeTerm'] = carrier.get('tradeTerm')
        carriers.append(entry)
    return {'title': overview.get('title'), 'ftId': str(overview.get('ftId')), 'dispatchLocation': location,
            'dispatchZipCode': zip_code, 'templateType': overview.get('templateType'), 'carrierList': carriers,
            'insertCarriers': overview.get('insertCarriers'), 'lastCarrierMap': {location: overview.get('carriers') or []},
            'discount': overview.get('discount'), 'countriesForTemplate': overview.get('countries') or []}


def unverified_fares(body):
    "带有费率表（按重量、数量、订单）的送货公司 - 捕获文本被剪切在其前面，因此格式未经验证。"
    return sorted({c['carrierCode'] for c in body['carrierList'] for d in c['detailList']
                   if any(k in d['freightDetailsDTO'] for k in FARE_TABLES)})


def siteadmin_read(session, path, query, what):
    value = read_json(session, 'GET', SITEADMIN + path, query, None, what)
    if not isinstance(value, dict) or value.get('success') is not True:
        raise SessionError("%s读取失败：未成功" % what)
    return value.get('result')


def read_versions(session):
    """商店家庭版（屏幕：getPageTypeNew→getPagePackageList→page/list/keyword/packageId？pagePackageId）。
    Live = 捆绑包中的 currentPageId（正在发布的版本）。"""
    types = siteadmin_read(session, '/page/getPageTypeNew', {}, "商店页面类型")
    home = next((t for t in types or [] if isinstance(t, dict) and t.get('pageType') == VERSION_HOME_TYPE), None)
    if home is None:
        raise SessionError("无法读取商店页面类型：主页 (pageType 6) 无")
    packages = siteadmin_read(session, '/package/getPagePackageList',
                              {'currentPage': 1, 'pageSize': 10, 'keyword': '', 'pageType': VERSION_HOME_TYPE,
                               'pageTemplateId': home.get('pageTemplateDetailId'),
                               'commonPageType': home.get('commonPageType')}, "商店版本捆绑包")
    versions = []
    for package in list_at(packages or {}, 'data', "商店版本捆绑包"):
        if not isinstance(package, dict) or package.get('pagePackageId') is None:
            continue
        rows = siteadmin_read(session, '/page/list/keyword/packageId', {'pagePackageId': package['pagePackageId']},
                              "商店版本列表")
        for row in list_at({'r': rows}, 'r', "商店版本列表"):
            if isinstance(row, dict) and row.get('pageId') is not None:
                versions.append({'pageId': row['pageId'], 'name': row.get('pageName'),
                                 'package': package.get('pagePackageName'),
                                 'packageId': package['pagePackageId'],
                                 'live': str(row['pageId']) == str(package.get('currentPageId')),
                                 'published': row.get('pageDisplayStatus') == 'published',
                                 'released': row.get('publishTime'),
                                 'deletable': row.get('deletable') is not False,
                                 'commonPageType': home.get('commonPageType')})
    return versions


def read_message_settings(session):
    "消息设置当前值 - 屏幕 HTML 的 window.ASSIGN_DATA 作为屏幕包 (inquiry-assign) 创建的参数。"
    response = session.request('GET', MESSAGE_SETTINGS_PAGE, {'source': 'portal'}, None)
    if response.get('status') != 200:
        raise SessionError("读取消息设置失败：HTTP %s" % response.get('status'))
    data = assign_data(response['text'])
    members = data.get('inquiryAutoDistributeMemberList')
    if not isinstance(members, list):
        raise Unverified("消息设置 无法读取当前值 (ASSIGN_DATA) — 更改屏幕结构")
    default = next((m for m in members if isinstance(m, dict) and m.get('defaultConnect')), {})
    params = {'defaultContact': default.get('memberSeq'), 'cc': data.get('ccFlag'), 'tmCc': data.get('tmCcFlag'),
              'isCustomerFirst': data.get('isCustomerFirst'), 'rule': data.get('type'),
              'adminFeedback': {'autoDistribute': data.get('adminInquiryAutoDistribute'), 'accountStatus': [],
                                'hlbAccountStatus': []},
              'syncRuleToIm': data.get('syncRuleToIm'), 'syncAutoTurnToIm': data.get('syncAutoTurnToIm'),
              'subTransferRec': data.get('subTransferRec'), 'highLevelBuyerTurn': data.get('highLevelBuyerTurn')}
    return {'params': params,
            'members': [m.get('memberSeq') for m in members if isinstance(m, dict) and m.get('memberSeq') is not None]}


def assign_data(html):
    "window.ASSIGN_DATA = { key: <JSON or 'a' == 'b'>, ... } 作为字典（不要保留名称等值）。"
    start = html.find('ASSIGN_DATA = {')
    end = html.find('</script>', start)
    if start < 0 or end < 0:
        raise Unverified("消息设置 无法读取当前值 (ASSIGN_DATA) — 更改屏幕结构")
    data = {}
    for line in html[start + len('ASSIGN_DATA = {'):end].splitlines():
        match = re.match(r'\s*([A-Za-z_]\w*)\s*:\s*(.*?)\s*,?\s*$', line)
        if not match:
            continue
        key, raw = match.groups()
        compare = re.fullmatch(r"'([^']*)'\s*==\s*'([^']*)'", raw)
        if compare:
            data[key] = compare.group(1) == compare.group(2)
            continue
        if raw.startswith("'") and raw.endswith("'"):
            data[key] = raw[1:-1]
            continue
        try:
            data[key] = json.loads(raw)
        except ValueError:
            data[key] = None
    return data


class _PrivacyForm(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = None
        self.radios, self.children = [], []

    def handle_starttag(self, tag, attrs):
        attr = dict(attrs)
        if self.depth is None:
            if tag == 'form' and attr.get('id') == 'J-form':
                self.depth = 0
            return
        if tag == 'form':
            self.depth += 1
        if tag == 'input' and attr.get('type') == 'radio' and attr.get('name'):
            self.radios.append(attr)
        if attr.get('data-parent') is not None and attr.get('data-key') is not None:
            self.children.append(attr)

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        if self.depth is not None and tag == 'form':
            self.depth = None if self.depth == 0 else self.depth - 1


def read_privacy(session):
    """隐私设置 — 屏幕表单 (#J-form) 无线电到 privaceSetting，其规则与屏幕脚本 (privacy_2json) 相同。
    privaceSetting = {data-key：{可选值：{子 data-key：data-value}}}，子 = data-parent '<名称>-<值>'。"""
    response = session.request('GET', PRIVACY_PAGE, {}, None)
    if response.get('status') != 200:
        raise SessionError("无法读取隐私设置：HTTP %s" % response.get('status'))
    form = _PrivacyForm()
    form.feed(response['text'])
    if not form.radios:
        raise Unverified("隐私设置无法读取当前值（#J-form 无线电）—更改屏幕结构")
    options, names, current = {}, {}, {}
    for radio in form.radios:
        key, value = radio.get('data-key'), radio.get('value')
        if key is None or value is None:
            continue
        names[key] = radio['name']
        children = {c['data-key']: c.get('data-value') for c in form.children
                    if c.get('data-parent') == '%s-%s' % (radio['name'], value)}
        options.setdefault(key, {})[value] = children
        if 'checked' in radio:
            current[key] = value
    setting = {key: {value: options[key][value]} for key, value in current.items()}
    return {'setting': setting, 'options': options}


# ----计划共同--------------------------------------------------------------------------------

def width(text):
    return sum(2 if unicodedata.east_asian_width(c) in 'WF' else 1 for c in text)


def pad(text, size):
    return text + ' ' * (size - width(text))


def grade_line(plan):
    grade = plan['grade']
    if plan.get('grade_note'):
        return "评级：%s" % plan['grade_note']
    if grade == REVERSIBLE:
        return "等级：%s — 使用restore <backup>恢复原始值" % grade
    if grade == COST:
        return "评级：%s — %s" % (grade, plan.get('effect') or "销售/外部影响")
    return "评级：%s — %s" % (grade, plan.get('effect') or "单向改变")


def make_plan(action, *, target, rows, requests, reads, before, after, restore=None, effect=None,
              grade_note=None, warnings=None, blocked=None, readback=None):
    grade, source = ACTIONS[action]
    plan = {'action': action, 'grade': grade, 'source': source, 'target': target, 'rows': rows,
            'requests': requests, 'reads': reads, 'before': before, 'after': after,
            'restore': restore or {'note': IRREVERSIBLE_NOTE.get(action, "否：没有要恢复的请求格式")},
            'effect': effect, 'grade_note': grade_note, 'warnings': warnings or [], 'blocked': blocked,
            'readback': readback}
    return plan


def write_backup(account, plan, *, root=None):
    directory = Path(root) if root else backup_root(account)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%dT%H%M%S') + '-%06d' % (int(time.time() * 1000000) % 1000000)
    stem = '%s-%s-%s' % (account['name'], plan['action'].replace('.', '-'), stamp)
    target, n = directory / (stem + '.json'), 1
    while target.exists():
        n += 1
        target = directory / ('%s-%d.json' % (stem, n))
    record = {'account': account['name'], 'action': plan['action'], 'target': plan['target'],
              'createdAt': time.strftime('%Y-%m-%dT%H:%M:%S'), 'before': plan['before'],
              'after': plan['after'], 'request': printable(plan['requests']), 'restore': plan['restore'],
              'note': "使用restore <this file>恢复原始值（相同规则：默认dry-run、--yes）。"}
    target.write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    return target


def backup_root(account):
    base = Path(account['outDir']) if account.get('outDir') else Path.home() / '30_Assets' / account['name'] / 'seller-report'
    return base / 'manage-backups'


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
        rows.append({'file': str(file), 'account': record.get('account'), 'action': record.get('action'),
                     'target': record.get('target'), 'createdAt': record.get('createdAt'),
                     'restorable': 'note' not in (record.get('restore') or {'note': ''})})
    return rows


# ---- 运行 --------------------------------------------------------------------------------------------------

def show_plan_or_run(account, plan, session, *, dry_run):
    print(grade_line(plan))
    print("计划：%s — %s" % (plan['action'], plan['target']))
    print(SOURCE_LABEL[plan['source']])
    print()
    shown = [(str(r['field']), '—' if r['current'] is None else str(r['current']),
              '—' if r['after'] is None else str(r['after'])) for r in plan['rows']]
    widths = [max([width(h)] + [width(row[i]) for row in shown]) for i, h in enumerate(("领域", "现在"))]
    print('%s | %s | %s' % (pad("领域", widths[0]), pad("现在", widths[1]), "改变后"))
    for field, current, after in shown:     # 不要截断值（这样您就可以准确地看到发生了什么变化）
        print('%s | %s | %s' % (pad(field, widths[0]), pad(current, widths[1]), after))
    print()
    print("请求发送（不包括token）：")
    print(json.dumps(printable(plan['requests']), ensure_ascii=False, indent=1))
    print("发送后在哪里阅读（回读）：")
    print(json.dumps([{'method': r['method'], 'url': r['url'], 'query': r['query']} for r in plan['reads']],
                     ensure_ascii=False, indent=1) if plan['reads'] else "（未捕获读取路径 - 仅检查发送的请求）")
    print()
    for warning in plan['warnings']:
        print("注意： " + warning)
    if plan['restore'].get('note'):
        print("恢复： " + plan['restore']['note'])
    elif plan['restore'].get('argv'):
        print("恢复：alibaba-manage %s（或恢复<备份>）" % ' '.join(plan['restore']['argv']))
    else:
        print("Revert：恢复<backup>（重新发送原始请求体）")
    print()
    if plan['blocked']:
        print("--yes 不可能： " + plan['blocked'])
    if dry_run:
        print("dry-run：什么也没发送。如果你真的想发送，--yes。")
        return 0
    if plan['blocked']:
        raise Unverified(plan['blocked'])
    path = write_backup(account, plan)
    plan['backupPath'] = str(path)
    print("备份：%s" % path)
    print()
    code = execute(session, plan)
    if code == 0 and plan['action'] == 'promo.coupon.create':
        link_coupon_restore(session, plan)
    return code


def link_coupon_restore(session, plan):
    "优惠券 ID 仅在创建后才知道 - 使用“停止”请求填充备份恢复。"
    path = plan.get('backupPath')
    name = plan['after'].get('name')
    if not path or not name:
        return
    try:
        coupons = read_coupons(session)
    except SessionError as error:
        print("恢复准备失败：无法重新读取优惠券列表 (%s) — 使用促销优惠券停止 --id <id> 直接停止" % error)
        return
    chosen = [c for c in coupons if (c.get('name') or '') == name and c.get('id') is not None]
    if not chosen:
        print("恢复准备失败：列表中未找到新优惠券 - 直接使用促销优惠券停止 --id <id> 停止")
        return
    record = json.loads(Path(path).read_text(encoding='utf-8'))
    record['restore'] = {'argv': ['promo', 'coupon', 'stop', '--id', str(chosen[-1]['id'])]}
    record['after']['couponTemplateId'] = chosen[-1]['id']
    Path(path).write_text(json.dumps(record, ensure_ascii=False, indent=1) + '\n', encoding='utf-8')
    print("准备恢复：促销优惠券停止--id %s（记录在备份中）" % chosen[-1]['id'])


def execute(session, plan):
    error_request, error = run_requests(session, plan['requests'])
    if error:
        print("失败：%s 被拒绝 — %s" % (error_request['label'], error))
        return 1
    if not plan['reads'] and not plan.get('readback'):
        print("回读：捕获中没有读取路径 - 仅确认发送的请求（需要在屏幕上确认）")
        return 0
    return (plan.get('readback') or (lambda session, plan: readback_skip(session, plan)))(session, plan)


def readback_skip(session, plan):
    print("回读：此操作在捕获中没有读取路径 - 它仅检查发送的请求。")
    return 0


def readback_diff(rows):
    return {k: v for k, v in rows.items() if v}


def report_readback(plan, view, diff):
    print("回读（%s）：" % plan['target'])
    print(json.dumps(view, ensure_ascii=False, indent=1))
    if diff:
        print("读回不匹配： " + json.dumps(diff, ensure_ascii=False))
        return 3
    print("匹配回读：确认更改已得到反映")
    return 0


# ---- products ----------------------------------------------------------------------------------

def norm_status(value):
    "列表显示状态（displayStatus y/n）和请求值（on/off）设置为on/off。"
    text = str(value).strip().lower() if value is not None else ''
    if text in ('y', 'on', 'online'):
        return 'on'
    if text in ('n', 'off', 'offline'):
        return 'off'
    return text or None


def product_list_read():
    return request('GET', PRODUCT_LIST, dict(PRODUCT_LIST_QUERY, page=1, size=PRODUCT_PAGE), label="产品列表")


def product_plan(args, session):
    sub = args.sub
    action = {'offline': 'products.offline', 'online': 'products.online', 'group': 'products.group',
              'delete': 'products.delete'}[sub]
    ids = [positive_int(p, "产品编号") for p in args.ids]
    products = read_products(session, ids)
    found = []
    missing = []
    for pid in ids:
        row = product_status(products, pid)
        (found if row else missing).append(row or pid)
    if missing:
        raise Usage("ID不在产品列表中：%s（列出了%d项目）" % (', '.join(str(m) for m in missing), len(products)))
    if sub in ('offline', 'online'):
        want = 'on' if sub == 'online' else 'off'
        same = [r['id'] for r in found if r.get('status') == want]
        if same:
            raise Usage("已处于 %s 状态：%s" % ("在线" if want == 'on' else "离线", ', '.join(map(str, same))))
        requests = [request('POST', PRODUCT + '/product/managementproducts/asyChangeDisplayStatus.do',
                            {'lang': 'en_US'}, {'productIds': ','.join(str(i) for i in ids), 'newStatus': want},
                            label='asyChangeDisplayStatus')]
        rows = [dict(field="产品显示状态（%s）" % ','.join(map(str, ids)),
                     current=[{str(r['id']): r.get('status')} for r in found], after={'newStatus': want})]
        opposite = 'online' if sub == 'offline' else 'offline'
        return make_plan(action, target="产品%s" % ','.join(map(str, ids)), rows=rows, requests=requests,
                         reads=[product_list_read()],
                         before={str(r['id']): r.get('status') for r in found},
                         after={str(i): want for i in ids},
                         restore={'argv': ['products', opposite, '--ids'] + [str(i) for i in ids]},
                         effect="买家曝光%s" % ("开始" if want == 'on' else "中断"),
                         readback=readback_products)
    if sub == 'group':
        if not args.group_name or not str(args.group_name).strip():
            raise Usage("产品组：--group <组名称> 必填")
        groups = read_groups(session)
        match = [g for g in groups if g['name'] == args.group_name.strip()]
        if not match:
            raise Usage("不在列表中的群组名称：%s（存在群组：%s）"
                        % (args.group_name, ', '.join(g['name'] for g in groups) or "无"))
        target = match[0]
        same = [r['id'] for r in found if str(r.get('groupId')) == str(target['id'])]
        if same:
            raise Usage("已在 %s 组中: %s" % (target['name'], ', '.join(map(str, same))))
        requests = [request('POST', PRODUCT + '/product/group_ajax.do', {'event': 'adjustGroup'},
                            {'productIdList': ','.join(str(i) for i in ids), 'groupId': str(target['id'])},
                            label='group_ajax(adjustGroup)', fill='product')]
        rows = [dict(field="groupId组 → %s(%s)" % (target['name'], target['id']),
                     current=[{str(r['id']): r.get('groupName') or ("未分类" if not r.get('groupId') else r['groupId'])}
                              for r in found],
                     after=target['name'])]
        originals = {str(r['id']): r.get('groupId') for r in found}
        return make_plan(action, target="产品 %s → 组 %s" % (','.join(map(str, ids)), target['name']),
                         rows=rows, requests=requests, reads=[product_list_read()], before=originals,
                         after={str(i): target['id'] for i in ids}, restore=_group_restore(originals, groups),
                         effect="只是店铺分类发生了变化", readback=readback_products_group,
                         warnings=["_csrf_token_是发送时从产品屏幕初始值（asyQueryParameter）读取并粘贴的。"])
    # delete
    requests = [request('POST', PRODUCT + '/product/managementproducts/asyDelete.do', {'lang': 'en_US'},
                        {'productIds': ','.join(str(i) for i in ids), 'deleteType': 'product'},
                        label='asyDelete')]
    rows = [dict(field="要删除的产品", current=[r.get('subject') for r in found], after="移至回收站"),
            dict(field="恢复", current=None, after="否 — 仅在 24 小时后在屏幕上显示")]
    return make_plan(action, target="产品%s" % ','.join(map(str, ids)), rows=rows, requests=requests,
                     reads=[product_list_read()],
                     before={str(r['id']): r.get('subject') for r in found}, after={'deleted': ids},
                     effect="下拉产品（垃圾桶）", readback=readback_products_deleted)


def _group_restore(originals, groups):
    """提前请求返回原组（同group_ajax adjustGroup，原groupId）。
    如果存在最初未分类的产品 (groupId 0)，则无法反转它们 — 没有请求在捕获中取消对它们的分组。"""
    ungrouped = sorted(pid for pid, gid in originals.items() if not gid)
    if ungrouped:
        return {'note': "否：原始未分类产品 (%s) — 未捕获取消分组请求格式" % ', '.join(ungrouped)}
    by_id = {str(g['id']): g['name'] for g in groups}
    by_group = {}
    for pid, gid in originals.items():
        by_group.setdefault(str(gid), []).append(str(pid))
    requests = [request('POST', PRODUCT + '/product/group_ajax.do', {'event': 'adjustGroup'},
                        {'productIdList': ','.join(pids), 'groupId': gid},
                        label="group_ajax（恢复原始值：%s）" % by_id.get(gid, gid), fill='product')
                for gid, pids in by_group.items()]
    return {'requests': requests, 'action': 'products.group', 'target': "恢复到原来的组"}


def readback_products(session, plan):
    products = read_products(session, list(plan['after']))
    view = {str(p['id']): p.get('status') for p in products}
    diff = {}
    for pid, want in plan['after'].items():
        got = view.get(str(pid))
        if got != str(want):
            diff[str(pid)] = {"期望": want, "实际的": got}
    return report_readback(plan, {k: view.get(k) for k in plan['after']}, readback_diff(diff))


def readback_products_group(session, plan):
    products = read_products(session, list(plan['after']))
    view = {str(p['id']): p.get('groupId') for p in products if str(p['id']) in plan['after']}
    diff = {pid: {"期望": want, "实际的": view.get(pid)} for pid, want in plan['after'].items()
            if str(view.get(pid)) != str(want)}
    return report_readback(plan, view, diff)


def readback_products_deleted(session, plan):
    products = read_products(session)
    have = {str(p['id']) for p in products}
    left = [str(i) for i in plan['after']['deleted'] if str(i) in have]
    return report_readback(plan, {"剩余产品数量": len(have)}, {"仍在名单上": left} if left else {})


# ---- showcase ----------------------------------------------------------------------------------

def showcase_plan(args, session):
    sub = args.sub
    action = {'add': 'showcase.add', 'remove': 'showcase.remove', 'replace': 'showcase.replace',
              'sort': 'showcase.sort'}[sub]
    cid = showcase_campaign(session, getattr(args, 'campaign', None))
    groups = read_showcase_groups(session, cid)
    base = WWW2 + '/api/campaign/%d/adgroup/' % cid
    envelope = lambda data: {'ads': SHOWCASE_ADS, 'type': 'normal', 'data': compact(data)}

    def post(kind, data):
        return request('POST', base + kind, {}, envelope(data), label='adgroup/' + kind, referer=SHOWCASE_REFERER)

    reads = [request('POST', WWW2 + '/api/campaign/%d/adgroup' % cid, {},
                     {'ads': SHOWCASE_ADS, 'type': 'normal', 'data': SHOWCASE_LIST_DATA}, label="展示列表")]
    if sub == 'add':
        ids = [positive_int(p, "产品编号") for p in args.ids]
        have = [g['productId'] for g in groups]
        if any(i in have for i in ids):
            raise Usage("已展示产品：%s" % ', '.join(str(i) for i in ids if i in have))
        if len(groups) + len(ids) > SHOWCASE_SLOTS:
            raise Usage("超出展示槽限制 %d：现在 %d + %d 更多" % (SHOWCASE_SLOTS, len(groups), len(ids)))
        data = {'adgroupStatus': 1, 'campaignType': 9,
                'adGroupOperationList': [{'productId': i, 'onlineStatus': 1} for i in ids]}
        rows = [dict(field="要添加的产品", current=len(groups), after=ids),
                dict(field="插槽（当前/限制）", current='%d/%d' % (len(groups), SHOWCASE_SLOTS),
                     after='%d/%d' % (len(groups) + len(ids), SHOWCASE_SLOTS))]
        return make_plan(action, target="展示%s产品%s" % (cid, ','.join(map(str, ids))), rows=rows,
                         requests=[post('create', data)], reads=reads, before={'products': have},
                         after={'products': have + ids},
                         restore={'argv': ['showcase', 'remove', '--campaign', str(cid), '--ids'] + [str(i) for i in ids]},
                         effect="使用曝光槽", readback=readback_showcase)
    if sub == 'remove':
        ids = [positive_int(p, "产品编号") for p in args.ids]
        by_product = {}
        for group in groups:
            by_product.setdefault(str(group['productId']), []).append(group['id'])
        missing = [i for i in ids if str(i) not in by_product]
        if missing:
            raise Usage("未展示的产品：%s（现有产品：%s）"
                        % (', '.join(map(str, missing)), ', '.join(sorted(by_product)) or "无"))
        adgroup_ids = [gid for i in ids for gid in by_product[str(i)]]
        data = {'onlineStatus': 1, 'adGroupOperationList': [{'id': gid} for gid in adgroup_ids]}
        rows = [dict(field="要删除的广告组", current="曝光%d" % len(groups), after=adgroup_ids),
                dict(field="备用插槽", current='%d/%d' % (len(groups), SHOWCASE_SLOTS),
                     after='%d/%d' % (len(groups) - len(adgroup_ids), SHOWCASE_SLOTS))]
        return make_plan(action, target="展示%s产品%s" % (cid, ','.join(map(str, ids))), rows=rows,
                         requests=[post('delete', data)], reads=reads,
                         before={'adgroups': adgroup_ids, 'products': [g['productId'] for g in groups]},
                         after={'products': [g['productId'] for g in groups
                                             if str(g['productId']) not in {str(i) for i in ids}]},
                         restore={'argv': ['showcase', 'add', '--campaign', str(cid), '--ids'] + [str(i) for i in ids]},
                         effect="空曝光槽", readback=readback_showcase)
    if sub == 'replace':
        gid = positive_int(args.ids[0] if isinstance(args.ids, list) else args.ids, "广告组ID")
        new = positive_int(args.to, "产品编号")
        group = next((g for g in groups if str(g['id']) == str(gid)), None)
        if group is None:
            raise Usage("展示广告组 ID 未列出：%s" % gid)
        old = group.get('productId')
        if str(old) == str(new):
            raise Usage("已有产品：%s" % new)
        data = {'adgroupStatus': 1, 'id': gid, 'oldEntityId': old, 'newEntityId': new}
        rows = [dict(field="广告组%s曝光产品" % gid, current=old, after=new)]
        return make_plan(action, target="展示柜 %s 插槽 %s" % (cid, gid), rows=rows,
                         requests=[post('replace', data)], reads=reads,
                         before={'adgroupId': gid, 'productId': old}, after={'productId': new},
                         restore={'argv': ['showcase', 'replace', '--campaign', str(cid), '--ids', str(gid),
                                           '--to', str(old)]},
                         effect="更改曝光产品", readback=readback_showcase)
    # sort
    gid = positive_int(args.ids[0] if isinstance(args.ids, list) else args.ids, "广告组ID")
    group = next((g for g in groups if str(g['id']) == str(gid)), None)
    if group is None:
        raise Usage("展示广告组 ID 未列出：%s" % gid)
    target_index = positive_int(args.to_index, "命令移动")
    if target_index > len(groups):
        raise Usage("--to-index 为 1~%d: %r" % (len(groups), args.to_index))
    data = {'onlineStatus': 1, 'id': gid, 'srcIndex': group['index'], 'targetIndex': target_index}
    rows = [dict(field="广告组 %s 订单" % gid, current=group['index'], after=target_index)]
    return make_plan(action, target="展示柜 %s 插槽 %s" % (cid, gid), rows=rows,
                     requests=[post('sort', data)], reads=reads,
                     before={'index': group['index'], 'adgroupId': gid}, after={'index': target_index},
                     restore={'argv': ['showcase', 'sort', '--campaign', str(cid), '--ids', str(gid),
                                       '--to-index', str(group['index'])]},
                     effect="曝光顺序", readback=readback_showcase)


def readback_showcase(session, plan):
    # 读取计划 从 URL 中提取活动 ID（从中读取计划，无需硬编码）。
    match = re.search(r'/api/campaign/(\d+)/adgroup', plan['reads'][0]['url']) if plan.get('reads') else None
    cid = int(match.group(1)) if match else showcase_campaign(session)
    groups = read_showcase_groups(session, cid)
    view = {'adgroups': [{'id': g['id'], 'productId': g['productId'], 'index': g['index']} for g in groups],
            'slots': '%d/%d' % (len(groups), SHOWCASE_SLOTS)}
    diff = {}
    if 'products' in plan['after']:
        have = [str(g['productId']) for g in groups]
        want = [str(p) for p in plan['after']['products']]
        if sorted(have) != sorted(want):
            diff["产品"] = {"期望": want, "实际的": have}
    if 'productId' in plan['after']:
        group = next((g for g in groups if str(g['id']) == str(plan['before'].get('adgroupId'))), None)
        got = None if group is None else group.get('productId')
        if str(got) != str(plan['after']['productId']):
            diff["产品"] = {"期望": plan['after']['productId'], "实际的": got}
    if 'index' in plan['after']:
        group = next((g for g in groups if str(g['id']) == str(plan['before'].get('adgroupId'))), None)
        if group is None or int(group['index']) != int(plan['after']['index']):
            diff["订单"] = {"期望": plan['after']['index'], "实际的": None if group is None else group['index']}
    return report_readback(plan, view, diff)


# ---- rfq ---------------------------------------------------------------------------------------

def search_list_read():
    return request('GET', SEARCH_LIST, {}, label="RFQ 保存的搜索列表")


def search_ajax(kind, params, label, **extra):
    """rfq_my_search_ajax(JSONP GET): params = 搜索条件 JSON 字符串，类型 = new|delete。
    发送时，从我的搜索屏幕（隐藏输入）读取并粘贴_csrf_token_·identityCode。"""
    query = {'params': compact(params), 'type': kind}
    query.update(extra)
    return request('GET', SEARCH_AJAX, query, label=label, referer=RFQ_PAGE, fill='rfq')


def pick_search(have, wanted):
    wanted = str(wanted or '').strip()
    chosen = [s for s in have if str(s['id']) == wanted] or \
             [s for s in have if (s.get('keyword') or '').lower() == wanted.lower()]
    if len(chosen) != 1:
        raise Usage("无法选择一项已保存的搜索：%r（找到的搜索：%s）"
                    % (wanted, ', '.join('%s(%s)' % (s.get('keyword'), s.get('id')) for s in have) or "无"))
    return chosen[0]


def rfq_plan(args, session):
    sub = args.sub
    if sub == 'search-add':
        keyword = str(args.keyword or '').strip()
        if not keyword:
            raise Usage("rfq search-add：需要 --keyword")
        have = read_saved_searches(session)
        if any((s.get('keyword') or '').lower() == keyword.lower() for s in have):
            raise Usage("已保存搜索：%s" % keyword)
        params = {'keyword': keyword, 'categoryId': '', 'dateApproved': '', 'region': '', 'country': '',
                  'quantityMin': '', 'quantityMax': ''}
        rows = [dict(field="保存搜索", current="%d" % len(have), after=keyword)]
        return make_plan('rfq.search-add', target="搜索词 %r" % keyword, rows=rows,
                         requests=[search_ajax('new', params, 'rfq_my_search_ajax(type=new)')],
                         reads=[search_list_read()], before={'searches': len(have)}, after={'keyword': keyword},
                         restore={'argv': ['rfq', 'search-delete', '--search', keyword]}, effect="创建已保存的搜索",
                         warnings=["_csrf_token_·identityCode 是在发送时从我的搜索屏幕中读取并粘贴的。"],
                         readback=readback_searches)
    if sub == 'search-delete':
        have = read_saved_searches(session)
        if not have:
            raise Usage("没有保存的搜索（我的搜索 0）")
        item = pick_search(have, args.search)
        rows = [dict(field="清除保存搜索", current='%s(%s)' % (item.get('keyword'), item['id']), after="删除"),
                dict(field="已保存的搜索数量", current=len(have), after=len(have) - 1)]
        return make_plan('rfq.search-delete', target="保存搜索 %s" % item.get('keyword'), rows=rows,
                         requests=[search_ajax('delete', {'id': str(item['id'])}, 'rfq_my_search_ajax(type=delete)',
                                               tracelog='list_del_my_search')],
                         reads=[search_list_read()], before={'id': item['id'], 'keyword': item.get('keyword')},
                         after={'deleted': item['id']}, effect="删除已保存的搜索",
                         warnings=["_csrf_token_·identityCode 是在发送时从我的搜索屏幕中读取并粘贴的。"],
                         readback=readback_searches)
    if sub == 'search-notify':
        want = 'Y' if args.state == 'on' else 'N'
        previous = read_search_notify(session)
        if previous == want:
            raise Usage("已通知%s" % args.state)
        rows = [dict(field="我的搜索通知（TradeManager，帐户范围）", current=previous, after=want)]
        return make_plan('rfq.search-notify', target="我的搜索通知", rows=rows,
                         requests=[request('GET', SEARCH_NOTIFY, {'op': 'update', 'atm': want},
                                           label='RfqMySearchNotifyAjax(op=update)')],
                         reads=[request('GET', SEARCH_NOTIFY, {'op': 'view'}, label="通知当前值（op=view）")],
                         before={'atm': previous}, after={'atm': want},
                         restore={'argv': ['rfq', 'search-notify', 'on' if previous == 'Y' else 'off']},
                         effect="通知消息（卖家）", readback=readback_search_notify)
    if sub == 'quote':
        payload = quote_payload(args)
        req = request('POST', RFQPOST + '/quotation/ajax/rfq_quotation_post_ajax.do', {},
                      {'formData': compact(payload)}, label='rfq_quotation_post_ajax')
        rows = [dict(field='RFQ id', current=None, after=payload['rfqId']),
                dict(field="产品/价格", current=None,
                     after=payload['product'][0]['itemName'] + ' / ' + str(payload['product'][0]['price'])),
                dict(field="交货日期、付款方式、港口", current=None,
                     after='%s %s / %s / %s' % (args.leadtime_days, "工作", args.payment, args.port))]
        return make_plan('rfq.quote', target="RFQ %s 报价" % payload['rfqId'], rows=rows, requests=[req],
                         reads=[], before={}, after={'rfqId': payload['rfqId']},
                         effect="向买家发送报价 · 消耗一次报价权限",
                         grade_note="不可逆转 · 外部发货 — 发送给买方并使用一次报价权限",
                         warnings=["在捕获中，rfq{...}·uuid·pageId 值被遮盖——如果它是必需的值，服务器将拒绝它（以 1 结尾）。"])
    # quote-template save
    payload = quote_payload(args)
    req = request('POST', RFQPOST + '/quotation/ajax/rfq_quotation_draft_post_ajax.do', {},
                  {'formData': compact(payload), 'method': 'insert'}, label='rfq_quotation_draft_post_ajax')
    rows = [dict(field="报价单名称", current=None, after=args.name or payload['product'][0]['itemName']),
            dict(field="内容", current=None, after=payload['product'][0]['price'])]
    return make_plan('rfq.quote-template', target="报价单%s" % (args.name or ''), rows=rows, requests=[req],
                     reads=[], before={}, after={'name': args.name}, effect="无（模板）")


def quote_payload(args):
    rfq_id = positive_int(args.rfq, 'RFQ id')
    if not args.price:
        raise Usage("RFQ 报价：需要 --price")
    money(args.price, '--price')
    quantity = positive_int(args.quantity, '--quantity') if args.quantity else 1
    expiry = args.expiry or time.strftime('%Y-%m-%d')
    item = {'expiryFormatDate': expiry,
            'price': [{'quantity': quantity, 'fobPrice': float(args.price)}],
            'shippingTerms': args.shipping_terms or 'FOB',
            'quantityUnit': args.unit or 'Pieces',
            'fobPriceUnit': args.price_unit or 'USD',
            'paymentTerms': args.payment or 'T/T',
            'itemName': args.product_name or '',
            'remark': args.remark or '',
            'port': args.port or ''}
    return {'drafe': '', 'draftId': '', 'product': [item], 'other': {'details': args.remark or ''},
            'quoOpen': 'N', 'isMultiLang': 'N', 'industry': 'others', 'rfq': {'rfqId': rfq_id},
            'rfqId': rfq_id, 'umid_token': '', 'collina_ua': '', 'uuid': '', 'pageId': ''}


def readback_searches(session, plan):
    searches = read_saved_searches(session)
    view = {"已保存的搜索数量": len(searches), "搜索": [s.get('keyword') for s in searches]}
    diff = {}
    if 'keyword' in plan['after']:
        want = str(plan['after']['keyword']).lower()
        if not any((s.get('keyword') or '').lower() == want for s in searches):
            diff['keyword'] = {"期望": plan['after']['keyword'], "实际的": view["搜索"]}
    if 'deleted' in plan['after'] and any(str(s['id']) == str(plan['after']['deleted']) for s in searches):
        diff["删除"] = {"期望": "从列表中消失", "实际的": "仍有库存"}
    return report_readback(plan, view, diff)


def readback_search_notify(session, plan):
    got = read_search_notify(session)
    diff = {} if got == plan['after']['atm'] else {'atm': {"期望": plan['after']['atm'], "实际的": got}}
    return report_readback(plan, {'sendAtm': got}, diff)


# ---- promo -------------------------------------------------------------------------------------

def promo_plan(args, session):
    sub, sub2 = args.sub, getattr(args, 'sub2', None)
    if sub == 'coupon' and sub2 == 'create':
        if not args.name or not args.name.strip():
            raise Usage("促销优惠券创建：需要 --name")
        if args.shop:
            shop, shop_from = positive_int(args.shop, '--shop'), '--shop'
        else:
            shop, shop_from = read_shop_id(session), "屏幕值（context.json userInfo.adminAccountId）"
        start = args.start or time.strftime('%Y-%m-%d 00:00:00')
        end = args.end or time.strftime('%Y-%m-%d 23:59:59')
        money(args.start_money, '--start-money')
        money(args.discount_money, '--discount-money')
        total = positive_int(args.total or '10', '--total')
        params = {'name': args.name.strip(), 'applyPlace': '-1', 'activityStartTime': start,
                  'activityEndTime': end, 'couponRangeType': 'shop', 'couponPerson': 'all',
                  'publishType': args.publish or 'IMMEDIATELY', 'totalCount': total,
                  'couponType': args.coupon_type or 'FULL_REDUCE_COUPON',
                  'couponParticipateList': compact([{'rangeType': 'shop', 'participateId': shop}]),
                  'startMoney': int(round(float(args.start_money) * 100)),
                  'currencyCode': args.currency or 'USD',
                  'discountMoney': int(round(float(args.discount_money) * 100))}
        req = request('POST', MARKETING + '/coupon/v2/createSellerCouponAjax.do', {}, params,
                      label='createSellerCouponAjax')
        rows = [dict(field="优惠券名称", current=None, after=params['name']),
                dict(field="条件/折扣", current=None, after="%s %s以上 %s %s优惠"
                     % (params['currencyCode'], params['startMoney'] / 100, params['currencyCode'],
                        params['discountMoney'] / 100)),
                dict(field="期间/数量", current=None, after="%s ~ %s / %s" % (start, end, total)),
                dict(field="适用范围", current=None, after="存储整个（participateId 来源：%s）" % shop_from)]
        return make_plan('promo.coupon.create', target="优惠券%r" % params['name'], rows=rows, requests=[req],
                         reads=[request('GET', COUPON_LIST, COUPON_QUERY, label="优惠券清单")],
                         before={}, after={'name': params['name']},
                         restore={'note': "优惠券ID只有在创建后才能知道 - 促销优惠券停止--id <在优惠券列表中 "
                                         "以 couponTemplateId> 停止（在此之前没有什么可返回的）"},
                         effect="发放买家可见的折扣券（销售折扣）",
                         grade_note="成本/外部影响——买家消费时销售额会打折",
                         readback=readback_coupons)
    if sub == 'coupon' and sub2 == 'stop':
        cid = positive_int(args.id, "优惠券模板ID")
        req = request('GET', MARKETING + '/coupon/v2/terminateApplyAjax.do', {'couponTemplateId': cid}, None,
                      label='terminateApplyAjax')
        rows = [dict(field="优惠券模板 %s" % cid, current=None, after="暂停（终止发行）")]
        return make_plan('promo.coupon.stop', target="优惠券%s" % cid, rows=rows, requests=[req],
                         reads=[request('GET', COUPON_LIST, COUPON_QUERY, label="优惠券清单")],
                         before={}, after={'status': 'terminated'}, effect="优惠券发放结束",
                         readback=readback_coupons)
    if sub == 'discount' and sub2 == 'end':
        aid = positive_int(args.id, "折扣activityId")
        req = request('POST', MARKETING + '/promotion/earlyTerminateActivityAjax.do', {},
                      {'activityId': aid}, label='earlyTerminateActivityAjax')
        rows = [dict(field="折扣activityId", current=aid, after="提前结束")]
        return make_plan('promo.discount.end', target="折扣%s" % aid, rows=rows, requests=[req],
                         reads=[request('GET', ACTIVITY_LIST, ACTIVITY_QUERY, label="折扣清单")],
                         before={}, after={'activityId': aid, 'status': 'ended'}, effect="折扣结束",
                         readback=readback_activities)
    # event enroll
    topic = positive_int(args.topic, "事件 topicId")
    protocol = positive_int(args.protocol, "条款和条件 protocolId")
    req = request('GET', MARKETING + '/enroll/sign.do', {'topicId': topic, 'protocolId': protocol},
                  None, label='enroll/sign.do')
    rows = [dict(field="事件 topicId", current=None, after=topic),
            dict(field="条款和条件 protocolId", current=None, after=protocol),
            dict(field="效果", current=None, after="签署活动条款和条件（影响价格历史记录的文本）")]
    return make_plan('promo.event.enroll', target="事件 %s" % topic, rows=rows, requests=[req],
                     reads=[], before={}, after={'topicId': topic, 'protocolId': protocol},
                     effect="签署活动条款和条件 · 外部影响", readback=readback_skip)


def readback_coupons(session, plan):
    coupons = read_coupons(session)
    view = {"优惠券数量": len(coupons), "优惠券": [c.get('name') for c in coupons]}
    diff = {}
    if 'name' in plan['after']:
        if not any((c.get('name') or '') == plan['after']['name'] for c in coupons):
            diff["优惠券"] = {"期望": plan['after']['name'], "实际的": [c.get('name') for c in coupons]}
    if 'status' in plan['after']:
        cid = plan['target'].split()[-1]
        got = next((c.get('status') for c in coupons if str(c.get('id')) == str(cid)), None)
        if got is not None and 'TERMINAT' not in str(got).upper() and 'STOP' not in str(got).upper():
            diff['status'] = {"期望": "停止", "实际的": got}
    return report_readback(plan, view, diff)


def readback_activities(session, plan):
    activities = read_activities(session)
    aid = str(plan['after'].get('activityId'))
    got = next((a.get('status') for a in activities if str(a.get('id')) == aid), None)
    diff = {}
    if got is not None and 'END' not in str(got).upper() and 'TERMINAT' not in str(got).upper():
        diff['status'] = {"期望": "结尾", "实际的": got}
    return report_readback(plan, {"折扣数量": len(activities), aid: got}, diff)


# ---- shipping ----------------------------------------------------------------------------------

UPDATE_TEMPLATE = TEMPLATE + '/luyou/ggs/updateTemplate.json'
SET_DEFAULT = TEMPLATE + '/luyou/settemplateDefault.json'


def template_id(value):
    return int(value) if str(value).isdigit() else value


def default_request(ft, label):
    "捕获：JSON body {\"json\": \"{\"id\": <ftId number>}\"}。"
    return request('POST', SET_DEFAULT, {}, {'json': compact({'id': template_id(ft)})}, encoding='json', label=label)


# 发货模板屏幕（标题旁边的 global_seller_spa p_shipping-templates-entry-index.js、card-title-edit 弹出窗口）是
# 如果是isSmart(templateType === 'smartEntrust')，则名称输入框被禁用，即使提交，名称也按原名称发送。
# （`name: isSmart ? defaultName : 输入值`）。智能模板名称无法在屏幕上更改。
SMART_NAME_FIXED = ("智能（smartEntrust）模板名称固定：如果屏幕上弹出的名称编辑是智能模板，则在输入字段中输入。 "
                    "禁用并重新发送原始名称（发货模板屏幕捆绑包 p_shipping-templates-entry-index.js）。 "
                    "服务器也会忽略updateTemplate的标题（{“code”：0}，顾名思义，真实账户2026-11-18）")


def shipping_plan(args, session):
    sub = args.sub
    templates = read_templates(session)
    if sub == 'add-template':
        title = str(args.title or '').strip()
        if not title:
            raise Usage("运输 add-template：需要 --title")
        if any(t['title'] == title for t in templates):
            raise Usage("已存在同名模板：%s" % title)
        body = new_template_body(args, title)
        req = request('POST', TEMPLATE + '/luyou/ggs/addTemplate.json', {}, {'json': compact(body)},
                      label='addTemplate.json')
        rows = [dict(field="新模板名称", current=[t['title'] for t in templates], after=title),
                dict(field="templateType型", current=None, after='ordinary'),
                dict(field="发货国家", current=None, after=args.countries)]
        return make_plan('shipping.add-template', target="模板%r" % title, rows=rows, requests=[req],
                         reads=[request('GET', TEMPLATE_LIST, {}, label="模板列表")],
                         before={'templates': [t['title'] for t in templates]}, after={'title': title},
                         effect="新的运输模板", readback=readback_templates)
    name = str(args.template or '').strip()
    match = [t for t in templates if t['title'] == name or str(t['ftId']) == name]
    if len(match) != 1:
        raise Usage("无法决定一个模板：%r（有一个模板：%s）"
                    % (name, ', '.join('%s(%s)' % (t['title'], t['ftId']) for t in templates) or "无"))
    current = match[0]
    overview = read_template_body(session, current)
    body = template_update_body(overview)
    fares = unverified_fares(body)
    fare_block = ("%s，一家带有费率表（按重量、数量和订单）的送货公司 — 捕获文本在其前面被剪切，因此格式未验证。 "
                  "您必须在屏幕上更改它。" % ', '.join(fares)) if fares else None
    original = {'requests': [request('POST', UPDATE_TEMPLATE, {}, {'json': compact(body)},
                                     label="updateTemplate（恢复原值）")],
                'action': 'shipping.restore', 'target': "模板%r" % current['title']}
    reads = [request('GET', TEMPLATE_OVERVIEW, {'ftId': str(current['ftId']),
                                                'dispatchLocation': current.get('dispatchLocation') or ''},
                     label='getTemplateInfoOverview')]
    update = lambda new_body: request('POST', UPDATE_TEMPLATE, {}, {'json': compact(new_body)},
                                      label='updateTemplate.json')
    kept = dict(field="其余字段", current="保持原有价值", after="按照屏幕上所示的方式从读取的原件 (getTemplateInfoOverview) 进行组装")
    smart = current.get('templateType') == 'smartEntrust'
    unconfirmed = ["智能（smartEntrust）模板中反映的updateTemplate未确认为真实账户（名称固定在屏幕上） "
                   "服务器忽略标题 - 确保检查其他字段的回读）。"] if smart else []
    target = "模板%r(%s)" % (current['title'], current['ftId'])

    if sub == 'rename':
        to = str(args.to or '').strip()
        if not to:
            raise Usage("运输重命名：--to 需要")
        if any(t['title'] == to for t in templates):
            raise Usage("已存在同名模板：%s" % to)
        rows = [dict(field="模板名称标题", current=body['title'], after=to), kept]
        smart_block = SMART_NAME_FIXED if smart else None
        return make_plan('shipping.rename', target=target, rows=rows, requests=[update(dict(body, title=to))],
                         reads=reads, before={'ftId': current['ftId'], 'title': body['title']},
                         after={'ftId': current['ftId'], 'title': to}, restore=original, effect="无（仅名称）",
                         blocked=smart_block or fare_block, readback=readback_templates)
    if sub == 'default':
        if current['isDefault']:
            raise Usage("已默认模板：%s" % current['title'])
        previous = next((t for t in templates if t['isDefault']), None)
        rows = [dict(field="默认模板", current=previous['title'] if previous else "（无）", after=current['title'])]
        restore = {'requests': [default_request(previous['ftId'], "settemplateDefault（恢复原值）")],
                   'action': 'shipping.restore', 'target': "默认模板%r" % previous['title']} if previous else \
            {'note': "否：此时没有默认模板 - 未捕获默认请求格式"}
        return make_plan('shipping.default', target=target, rows=rows,
                         requests=[default_request(current['ftId'], 'settemplateDefault.json')],
                         reads=[request('GET', TEMPLATE_LIST, {}, label="模板列表")],
                         before={'ftId': current['ftId'], 'previousDefault': previous and previous['ftId']},
                         after={'ftId': current['ftId'], 'default': current['title']},
                         restore=restore, effect="产品基本模板", readback=readback_templates)
    if sub == 'price-ratio':
        ratio = int(round(money(args.ratio, '--ratio') * 100))
        if ratio == body.get('discount'):
            raise Usage("已调价幅度%s" % ratio)
        rows = [dict(field="价格调整率折扣（100 = 原样）", current=body.get('discount'), after=ratio), kept]
        return make_plan('shipping.price-ratio', target=target, rows=rows,
                         requests=[update(dict(body, discount=ratio))], reads=reads,
                         before={'ftId': current['ftId'], 'discount': body.get('discount')},
                         after={'ftId': current['ftId'], 'discount': ratio}, restore=original, effect="显示运费",
                         blocked=fare_block, readback=readback_templates, warnings=unconfirmed)
    if sub == 'auto-route':
        want = args.state == 'on'
        rows = [dict(field="自动反映新航线 insertCarriers", current=body.get('insertCarriers'), after=want)]
        return make_plan('shipping.auto-route', target=target, rows=rows, requests=[], reads=reads,
                         before={'insertCarriers': body.get('insertCarriers')}, after={'insertCarriers': want},
                         effect="送货路线", warnings=unconfirmed,
                         blocked="更改开关的捕获文本在费率表前面被截断，因此无法确认更改的空间（格式未验证） "
                                 "— 你必须在屏幕上更改它")
    # carrier add
    countries = [c.strip().upper() for c in str(args.countries or '').split(',') if c.strip()]
    if not countries:
        raise Usage("承运人添加：--countries CA，US，...需要")
    entry = new_carrier_entry(args, body, countries)
    before_codes = [c['carrierCode'] for c in body['carrierList']]
    new_body = dict(body, carrierList=[entry] + body['carrierList'])     # 捕获：走在最前沿的新航母
    rows = [dict(field="要添加的运营商", current=before_codes, after=entry['carrierCode']),
            dict(field="国家", current=None, after=countries), kept]
    return make_plan('shipping.carrier-add', target=target, rows=rows,
                     requests=[request('POST', TEMPLATE + '/web/ggs/logistics/shippingTemplates/verify.json', {},
                                       {'json': {'basicRule': entry}}, encoding='json', label='verify.json'),
                               update(new_body)], reads=reads,
                     before={'ftId': current['ftId'], 'carrierList': before_codes},
                     after={'ftId': current['ftId'], 'carrierList': [entry['carrierCode']] + before_codes},
                     restore=original, effect="可用的运送国家/价格", readback=readback_templates,
                     blocked="verify.json的basicRule的主体仅包含捕获中的列名（格式未验证）"
                             + ('; ' + fare_block if fare_block else ''))


def new_carrier_entry(args, body, countries):
    return {'carrierCode': 'GGS_SELLER_LOGISTICS_OTHER',
            'dispatchZipCode': body.get('dispatchZipCode') or '',
            'dispatchLocation': body.get('dispatchLocation') or '',
            'hasSurcharge': False,
            'detailList': [{'freightType': args.freight_type or 'byWeight', 'countries': countries,
                            'minFreightTime': int(args.min_days or 3), 'maxFreightTime': int(args.max_days or 10),
                            'shippingType': None, 'isAliCarrier': False, 'destinations': None,
                            'enableDeliveryGuarantee': None, 'id': None,
                            'freightDetailsDTO': {'currency': 'USD', 'discount': 100}}],
            'dropShipping': None, 'tradeTerm': 'DAP'}


def new_template_body(args, title):
    countries = [c.strip().upper() for c in str(args.countries or '').split(',') if c.strip()]
    if not countries:
        raise Usage("发货add-template：--countries CA，US，…需要")
    return {'title': title, 'ftId': None, 'dispatchLocation': args.location or 'KR',
            'dispatchZipCode': args.zip or '',
            'templateType': 'ordinary',
            'carrierList': [{'carrierCode': 'GGS_SELLER_LOGISTICS_OTHER',
                             'dispatchZipCode': args.zip or '', 'dispatchLocation': args.location or 'KR',
                             'hasSurcharge': False,
                             'detailList': [{'freightType': 'byWeight', 'countries': countries,
                                             'minFreightTime': int(args.min_days or 3),
                                             'maxFreightTime': int(args.max_days or 10),
                                             'shippingType': None, 'isAliCarrier': False,
                                             'destinations': None, 'enableDeliveryGuarantee': None, 'id': None,
                                             'freightDetailsDTO': {'currency': 'USD', 'discount': 100}}],
                             'dropShipping': None, 'tradeTerm': 'DAP'}]}


def readback_templates(session, plan):
    templates = read_templates(session)
    view = [{'ftId': t['ftId'], 'title': t['title'], 'isDefault': t['isDefault']} for t in templates]
    after, diff = plan['after'], {}
    if 'title' in after and not any(t['title'] == after['title'] for t in templates):
        diff["标题"] = {"期望": after['title'], "实际的": [t['title'] for t in templates]}
    if after.get('default'):
        got = [t['title'] for t in templates if t['isDefault']]
        if got != [after['default']]:
            diff["默认"] = {"期望": after['default'], "实际的": got}
    if 'discount' in after or 'carrierList' in after:
        template = next((t for t in templates if str(t['ftId']) == str(after['ftId'])), None)
        if template is None:
            diff["模板"] = {"期望": after['ftId'], "实际的": None}
        else:
            body = template_update_body(read_template_body(session, template))
            if 'discount' in after and body.get('discount') != after['discount']:
                diff['discount'] = {"期望": after['discount'], "实际的": body.get('discount')}
            codes = [c['carrierCode'] for c in body['carrierList']]
            if 'carrierList' in after and sorted(codes) != sorted(after['carrierList']):
                diff["送货公司"] = {"期望": after['carrierList'], "实际的": codes}
    return report_readback(plan, view, diff)


# ---- store -------------------------------------------------------------------------------------

def pick_version(versions, wanted):
    wanted = str(wanted or '').strip()
    chosen = [v for v in versions if str(v['pageId']) == wanted] or [v for v in versions if v['name'] == wanted]
    if len(chosen) != 1:
        listing = ', '.join('%s(%s%s)' % (v['name'], v['pageId'], " 直播" if v['live'] else '') for v in versions)
        raise Usage("%s：%r（版本：%s）" % ("有多个同名版本 - 使用 pageId 表示 --version" if chosen
                                          else "版本未列出", wanted, listing or "无"))
    return chosen[0]


def store_plan(args, session):
    sub2 = getattr(args, 'sub2', None)
    versions = read_versions(session)
    current = pick_version(versions, args.version)
    reads = [request('GET', VERSION_LIST, {'pagePackageId': current['packageId']}, label="版本列表")]
    page = {'pageType': VERSION_HOME_TYPE, 'pageId': current['pageId']}
    target = "版本%r(%s)" % (current['name'], current['pageId'])
    if sub2 == 'rename':
        to = str(args.to or '').strip()
        if not to:
            raise Usage("商店版本重命名：--to 需要")
        if to == current['name']:
            raise Usage("名字已经是：%s" % to)
        req = request('POST', SITEADMIN + '/page/editPage', {}, dict(page, pageName=to), label='page/editPage')
        rows = [dict(field="版本名称 pageName", current=current['name'], after=to)]
        return make_plan('store.version.rename', target=target, rows=rows, requests=[req], reads=reads,
                         before={'pageId': current['pageId'], 'pageName': current['name']},
                         after={'pageId': current['pageId'], 'pageName': to},
                         restore={'argv': ['store', 'version', 'rename', '--version', str(current['pageId']),
                                           '--to', current['name']]},
                         effect="无", readback=readback_versions)
    if sub2 == 'delete':
        if current['live']:
            raise Usage("直播（发布）版本无法删除：%s" % target)
        if not current['deletable']:
            raise Usage("屏幕阻止删除的版本（deletable=false）：%s" % target)
        req = request('POST', SITEADMIN + '/page/deletePage', {}, page, label='page/deletePage')
        rows = [dict(field="擦除版本", current=target, after="删除（无法恢复）"),
                dict(field="版本号", current=len(versions), after=len(versions) - 1)]
        return make_plan('store.version.delete', target=target, rows=rows, requests=[req], reads=reads,
                         before={'pageId': current['pageId'], 'pageName': current['name']},
                         after={'pageId': current['pageId'], 'deleted': True},
                         effect="永久删除版本", readback=readback_versions)
    # 发布：仅查询，无正文（cToken·csrf 附加到会话中）
    if current['live']:
        raise Usage("已上线版本：%s" % target)
    live = next((v for v in versions if v['live'] and v['packageId'] == current['packageId']), None)
    req = request('POST', SITEADMIN + '/publish', dict(page, commonPageType=current['commonPageType']), None,
                  label='publish')
    restore = {'argv': ['store', 'version', 'publish', '--version', str(live['pageId'])]} if live \
        else {'note': "目前无法从列表中选择实时版本。"}
    rows = [dict(field="现场版", current='%s(%s)' % (live['name'], live['pageId']) if live else "（无）",
                 after='%s(%s)' % (current['name'], current['pageId']))]
    return make_plan('store.version.publish', target=target, rows=rows, requests=[req], reads=reads,
                     before={'pageId': live and live['pageId']},
                     after={'pageId': current['pageId'], 'live': True},
                     restore=restore, effect="买家看到的商店正在发生变化",
                     grade_note="可恢复 · 外部曝光 — 通过重新发布之前的实时版本来恢复",
                     readback=readback_versions)


def readback_versions(session, plan):
    versions = read_versions(session)
    view = [{'pageId': v['pageId'], 'name': v['name'], 'live': v['live']} for v in versions]
    after = plan['after']
    got = next((v for v in versions if str(v['pageId']) == str(after['pageId'])), None)
    diff = {}
    if after.get('deleted'):
        if got is not None:
            diff["删除"] = {"期望": "从列表中消失", "实际的": "仍有库存"}
    elif got is None:
        diff["版本"] = {"期望": after['pageId'], "实际的": None}
    elif 'pageName' in after and got['name'] != after['pageName']:
        diff["姓名"] = {"期望": after['pageName'], "实际的": got['name']}
    elif after.get('live') and not got['live']:
        diff["直播"] = {"期望": True, "实际的": False}
    return report_readback(plan, view, diff)


# ---- settings ----------------------------------------------------------------------------------

MESSAGE_UPDATE = MESSAGE + '/feedbackset/index.htm'
PRIVACY_UPDATE = PROFILE + '/ajax/privacy/privacy_setting_update.do'


def message_request(params, label):
    return request('POST', MESSAGE_UPDATE, {}, {'json': compact({'cmd': 'updateForm', 'params': params})},
                   label=label, fill='message')


def settings_plan(args, session):
    if args.sub == 'message':
        current = read_message_settings(session)
        original = current['params']
        params = json.loads(json.dumps(original))
        changed = []
        if args.contact:
            contact = positive_int(args.contact, '--contact')
            if contact not in current['members']:
                raise Usage("--contact是memberSeq的询价经销商之一：%s"
                            % ', '.join(str(m) for m in current['members']))
            params['defaultContact'] = contact
        for flag, keys in (('cc', ('cc', 'tmCc')), ('sync_to_im', ('syncRuleToIm', 'syncAutoTurnToIm'))):
            state = getattr(args, flag, None)
            if state is not None:
                for key in keys:
                    params[key] = state == 'on'
        if getattr(args, 'auto_distribute', None) is not None:
            params['adminFeedback']['autoDistribute'] = args.auto_distribute == 'on'
        flat = lambda p: dict({k: v for k, v in p.items() if k != 'adminFeedback'},
                              autoDistribute=p['adminFeedback']['autoDistribute'])
        before, after = flat(original), flat(params)
        changed = [dict(field=k, current=before[k], after=after[k]) for k in after if before[k] != after[k]]
        if not changed:
            raise Usage("设置消息：没有要更改的字段（--contact/--cc/--auto-distribute/--sync-to-im）")
        return make_plan('settings.message', target="消息设置", rows=changed,
                         requests=[message_request(params, 'feedbackset(updateForm)')],
                         reads=[request('GET', MESSAGE_SETTINGS_PAGE, {'source': 'portal'}, label="消息设置屏幕")],
                         before={k: before[k] for k in after if before[k] != after[k]},
                         after={k: after[k] for k in after if before[k] != after[k]},
                         restore={'requests': [message_request(original, "Feedbackset（恢复原始值）")],
                                  'action': 'settings.message', 'target': "消息设置"},
                         effect="查询分发/复制电子邮件", readback=readback_message,
                         warnings=["params中的_csrf_token_在发送时从消息设置屏幕（csrfTokenVal）读取并粘贴。"])
    privacy = read_privacy(session)
    original, setting = privacy['setting'], json.loads(json.dumps(privacy['setting']))
    rows = []
    for item in args.set or []:
        key, _, value = str(item).partition('=')
        options = privacy['options'].get(key.strip())
        if options is None:
            raise Usage("隐私设置 --set：无条目 %r（条目：%s）" % (key, ', '.join(sorted(privacy['options']))))
        if value.strip() not in options:
            raise Usage("隐私设置 --set %s：值为 %s 之一" % (key, ', '.join(sorted(options))))
        key, value = key.strip(), value.strip()
        setting[key] = {value: options[value]}
        rows.append(dict(field="商品 %s" % key, current=next(iter(original.get(key) or {}), None), after=value))
    if not rows:
        raise Usage("隐私设置：--set 项目=所需值（项目：%s）" % ', '.join(sorted(privacy['options'])))
    if setting == original:
        raise Usage("隐私设置：没有可更改的字段")
    update = lambda value, label: request('POST', PRIVACY_UPDATE, {}, {'privaceSetting': compact(value)}, label=label)
    return make_plan('settings.privacy', target="隐私设置", rows=rows,
                     requests=[update(setting, 'privacy_setting_update')],
                     reads=[request('GET', PRIVACY_PAGE, {}, label="个人信息设定画面")],
                     before={'privaceSetting': original}, after={'privaceSetting': setting},
                     restore={'requests': [update(original, "Privacy_setting_update（恢复原始值）")],
                              'action': 'settings.privacy', 'target': "隐私设置"},
                     effect="个人资料可见性", readback=readback_privacy)


def readback_message(session, plan):
    params = read_message_settings(session)['params']
    got = dict(params, autoDistribute=params['adminFeedback']['autoDistribute'])
    diff = {k: {"期望": v, "实际的": got.get(k)} for k, v in plan['after'].items() if got.get(k) != v}
    return report_readback(plan, {k: got.get(k) for k in plan['after']}, diff)


def readback_privacy(session, plan):
    got = read_privacy(session)['setting']
    want = plan['after']['privaceSetting']
    diff = {k: {"期望": v, "实际的": got.get(k)} for k, v in want.items() if got.get(k) != v}
    return report_readback(plan, {k: next(iter(v), None) for k, v in got.items()}, diff)


# ---- reviews -----------------------------------------------------------------------------------

def review_plan(args, session):
    order = positive_int(args.order, "订单号")
    comment = args.comment if args.comment is not None else ''
    req = request('POST', FB + '/review/action/inviteReviewAction.do',
                  {'reviewEntity': 'TAOrder', 'entityId': order}, {'inviteComment': comment},
                  label='inviteReviewAction')
    rows = [dict(field="订单号 entityId", current=None, after=order),
            dict(field="请求文本 inviteComment", current=None, after=comment or "（空值）")]
    return make_plan('reviews.invite', target="订购%s" % order, rows=rows, requests=[req], reads=[],
                     before={}, after={'entityId': order}, effect="向买家发送审核请求电子邮件",
                     grade_note="不可逆转 · 外部交付 — 电子邮件发送给买家")


# ---- restore / backups -------------------------------------------------------------------------

RESTORE_READBACK = {
    'settings.message': readback_message,
    'settings.privacy': readback_privacy,
    'shipping.rename': readback_templates,
    'shipping.price-ratio': readback_templates,
}


def restore_plan(args, session):
    try:
        record = json.loads(Path(args.file).read_text(encoding='utf-8'))
    except (OSError, ValueError) as error:
        raise Usage("无法读取备份文件：%s (%s)" % (args.file, error))
    if not isinstance(record, dict) or not record.get('action'):
        raise Usage("不是备份格式（需要 action/before/restore）：%s" % args.file)
    restore = record.get('restore') or {}
    print("恢复至：%s / %s / 备份 %s (%s)"
          % (record['action'], record.get('target'), args.file, record.get('createdAt')))
    if restore.get('note'):
        raise Unverified('%s — %s' % (record['action'], restore['note']))
    if restore.get('argv'):
        plan = plan_for(restore['argv'], session)
        plan['rows'] = [dict(field="恢复原来的值", current=plan['before'], after=plan['after'])] + plan['rows']
        return plan
    if restore.get('requests'):
        action = restore.get('action') or record['action']
        source = ACTIONS.get(action, (REVERSIBLE, 'captured'))
        # 仅当备份之前与操作之后相同时才会回读原始值（其余仅检查发送的请求）。
        readback = RESTORE_READBACK.get(action) if record.get('before') else None
        return {'action': action, 'grade': REVERSIBLE, 'source': source[1], 'readback': readback,
                'target': restore.get('target') or record.get('target'), 'rows':
                    [dict(field="重新发送原始请求正文", current=None, after="备份点值")],
                'requests': restore['requests'], 'reads': [], 'before': record.get('after'),
                'after': record.get('before') if readback else record.get('after'),
                'restore': {'note': "否：没有可恢复恢复请求的格式"},
                'effect': "恢复到备份值", 'grade_note': None, 'warnings': [], 'blocked': None}
    raise Usage("备份中没有恢复信息（请求或命令）：%s" % args.file)


def show_backups(account, args):
    rows = list_backups(account)
    if not rows:
        print("无备份：%s" % backup_root(account))
        return 0
    print('%-19s %-26s %-34s %s' % ("时间", "操作", "目标", "文件"))
    for row in rows:
        print('%-19s %-26s %-34s %s' % (row.get('createdAt') or '?', row.get('action') or '?',
                                        row.get('target') or '', row.get('file')))
    return 0


# ---- CLI ---------------------------------------------------------------------------------------

def positive_int(value, what):
    if not re.fullmatch(r'[1-9][0-9]*', str(value)):
        raise Usage("%s是大于或等于1的整数：%r" % (what, value))
    return int(value)


MONEY = re.compile(r'[0-9]+(\.[0-9]+)?')


def money(value, what):
    if value is None or not MONEY.fullmatch(str(value)) or float(value) <= 0:
        raise Usage("%s 是大于 0 的数字：%r" % (what, value))
    return float(value)


GLOBAL = argparse.ArgumentParser(add_help=False, conflict_handler='resolve')


def sub_parser(parent, name, **kwargs):
    return parent.add_parser(name, parents=[GLOBAL], **kwargs)


def build_parser():
    if not GLOBAL._actions:
        GLOBAL.add_argument('--account')
        GLOBAL.add_argument('--config')
    ap = argparse.ArgumentParser(prog='alibaba-manage', description=__doc__.splitlines()[0], parents=[GLOBAL])
    sub = ap.add_subparsers(dest='group')

    def group(name, help_text):
        return sub.add_parser(name, help=help_text).add_subparsers(dest='sub')

    products = group('products', "产品展示（在线/离线）/分组/删除")
    for name in ('offline', 'online', 'delete'):
        p = sub_parser(products, name)
        p.add_argument('--ids', nargs='+', required=True, help="产品编号")
    pgroup = sub_parser(products, 'group')
    pgroup.add_argument('--ids', nargs='+', required=True)
    pgroup.add_argument('--group', dest='group_name', required=True, help="组名")

    showcase = group('showcase', "展示柜添加/删除/更换/订购")
    for name in ('add', 'remove'):
        p = sub_parser(showcase, name)
        p.add_argument('--ids', nargs='+', required=True, help="产品编号")
        p.add_argument('--campaign', help="展示活动 ID（默认：通过阅读查找）")
    preplace = sub_parser(showcase, 'replace')
    preplace.add_argument('--ids', nargs=1, required=True, metavar='ADGROUP_ID')
    preplace.add_argument('--to', required=True, help="新产品编号")
    preplace.add_argument('--campaign')
    psort = sub_parser(showcase, 'sort')
    psort.add_argument('--ids', nargs=1, required=True, metavar='ADGROUP_ID')
    psort.add_argument('--to-index', dest='to_index', required=True)
    psort.add_argument('--campaign')

    rfq = group('rfq', "RFQ 保存搜索/通知/报价")
    padd = sub_parser(rfq, 'search-add')
    padd.add_argument('--keyword', required=True)
    pdelete = sub_parser(rfq, 'search-delete')
    pdelete.add_argument('--search', required=True, help="保存搜索关键字或 ID")
    pnotify = sub_parser(rfq, 'search-notify', help="我的搜索通知（一个帐户范围内的切换）")
    pnotify.add_argument('state', choices=('on', 'off'))
    pquote = sub_parser(rfq, 'quote')
    quote_args(pquote)
    ptemplate = sub_parser(rfq, 'quote-template').add_subparsers(dest='sub2')
    psave = sub_parser(ptemplate, 'save')
    quote_args(psave, template=True)

    promo = group('promo', "优惠券/折扣/活动")
    coupon = promo.add_parser('coupon').add_subparsers(dest='sub2')
    pcreate = sub_parser(coupon, 'create')
    pcreate.add_argument('--name', required=True)
    pcreate.add_argument('--shop', help="优惠券适用商店ID（participateId）。如果没有的话，就像屏幕context.json"
                         "读取并填写userInfo.adminAccountId")
    pcreate.add_argument('--start')
    pcreate.add_argument('--end')
    pcreate.add_argument('--total')
    pcreate.add_argument('--start-money', dest='start_money', default='100')
    pcreate.add_argument('--discount-money', dest='discount_money', default='5')
    pcreate.add_argument('--currency', default='USD')
    pcreate.add_argument('--coupon-type', dest='coupon_type', default='FULL_REDUCE_COUPON')
    pcreate.add_argument('--publish', default='IMMEDIATELY')
    pstop = sub_parser(coupon, 'stop')
    pstop.add_argument('--id', required=True, help='couponTemplateId')
    discount = promo.add_parser('discount').add_subparsers(dest='sub2')
    pend = sub_parser(discount, 'end')
    pend.add_argument('--id', required=True, help='activityId')
    event = promo.add_parser('event').add_subparsers(dest='sub2')
    penroll = sub_parser(event, 'enroll')
    penroll.add_argument('--topic', required=True)
    penroll.add_argument('--protocol', required=True)

    shipping = group('shipping', "运输模板（名称、默认、折扣率、承运商、新模板）")
    prename = sub_parser(shipping, 'rename')
    prename.add_argument('--template', required=True)
    prename.add_argument('--to', required=True)
    pdefault = sub_parser(shipping, 'default')
    pdefault.add_argument('--template', required=True)
    pratio = sub_parser(shipping, 'price-ratio')
    pratio.add_argument('--template', required=True)
    pratio.add_argument('--ratio', required=True, help="调价倍数（1.2=120%%，1=原样）")
    proute = sub_parser(shipping, 'auto-route')
    proute.add_argument('state', choices=('on', 'off'))
    proute.add_argument('--template', required=True)
    carrier = shipping.add_parser('carrier').add_subparsers(dest='sub2')
    pcarrier = sub_parser(carrier, 'add')
    pcarrier.add_argument('--template', required=True)
    pcarrier.add_argument('--countries', required=True)
    pcarrier.add_argument('--freight-type', dest='freight_type', default='byWeight')
    pcarrier.add_argument('--min-days', dest='min_days')
    pcarrier.add_argument('--max-days', dest='max_days')
    paddt = sub_parser(shipping, 'add-template')
    paddt.add_argument('--title', required=True)
    paddt.add_argument('--countries', required=True)
    paddt.add_argument('--location')
    paddt.add_argument('--zip')
    paddt.add_argument('--min-days', dest='min_days')
    paddt.add_argument('--max-days', dest='max_days')

    store = group('store', "存储版本名称/发布/删除")
    version = store.add_parser('version').add_subparsers(dest='sub2')
    for name in ('rename', 'publish', 'delete'):
        p = sub_parser(version, name)
        p.add_argument('--version', required=True, help="版本名称或 pageId（如果名称重叠则为 pageId）")
        if name == 'rename':
            p.add_argument('--to', required=True)

    settings = group('settings', "消息/个人信息设置")
    pmessage = sub_parser(settings, 'message')
    pmessage.add_argument('--contact')
    pmessage.add_argument('--cc', choices=('on', 'off'))
    pmessage.add_argument('--auto-distribute', dest='auto_distribute', choices=('on', 'off'))
    pmessage.add_argument('--sync-to-im', dest='sync_to_im', choices=('on', 'off'))
    pprivacy = sub_parser(settings, 'privacy')
    pprivacy.add_argument('--set', action='append', dest='set', metavar='KEY=VALUE',
                          help="Item(data-key)=选择的值(单选值)，可以出现多次")

    reviews = group('reviews', "请求买家评论")
    pinvite = sub_parser(reviews, 'invite')
    pinvite.add_argument('--order', required=True)
    pinvite.add_argument('--comment')

    restore_p = sub_parser(sub, 'restore')
    restore_p.add_argument('file')
    sub_parser(sub, 'backups')
    return ap


def quote_args(parser, template=False):
    parser.add_argument('--rfq', required=True, help='RFQ id')
    parser.add_argument('--price', required=True, help="单价fobPrice")
    parser.add_argument('--quantity')
    parser.add_argument('--unit', help="数量单位（默认Pieces）")
    parser.add_argument('--price-unit', dest='price_unit', help="货币（默认USD）")
    parser.add_argument('--payment', help="付款方式（默认T/T）")
    parser.add_argument('--shipping-terms', dest='shipping_terms', help="国际贸易术语解释通则（默认 FOB）")
    parser.add_argument('--port')
    parser.add_argument('--leadtime-days', dest='leadtime_days', type=int)
    parser.add_argument('--product-name', dest='product_name')
    parser.add_argument('--remark')
    parser.add_argument('--expiry', help="报价生效日期 YYYY-MM-DD")
    if template:
        parser.add_argument('--name', help="表格名称")


def plan_for(argv, session):
    args = build_parser().parse_args(list(argv))
    return plan_from_args(args, session)


def plan_from_args(args, session):
    if args.group == 'products':
        return product_plan(args, session)
    if args.group == 'showcase':
        return showcase_plan(args, session)
    if args.group == 'rfq':
        return rfq_plan(args, session)
    if args.group == 'promo':
        return promo_plan(args, session)
    if args.group == 'shipping':
        return shipping_plan(args, session)
    if args.group == 'store':
        return store_plan(args, session)
    if args.group == 'settings':
        return settings_plan(args, session)
    if args.group == 'reviews':
        return review_plan(args, session)
    raise Usage("所需命令：产品|展示|rfq|促销|运输|商店|设置|评论|恢复 |备份")


def execute_plan(session, plan, account, dry_run):
    "打印计划，--yes备份→传输→回读。"
    return show_plan_or_run(account, plan, session, dry_run=dry_run)


def run(argv, session=None, *, dry_run=True):
    try:
        args = build_parser().parse_args(list(argv))
    except SystemExit as exit_:
        if exit_.code in (None, 0):
            raise
        raise Usage("参数解释失败（检查所需的参数/子命令）")
    if args.group is None:
        raise Usage("所需命令：产品|展示|rfq|促销|运输|商店|设置|评论|恢复 |备份")
    if args.group in ('products', 'showcase', 'rfq', 'promo', 'shipping', 'store', 'settings', 'reviews') \
            and getattr(args, 'sub', None) is None:
        raise Usage("%s：需要子命令" % args.group)
    if args.group in ('promo', 'store') and getattr(args, 'sub2', None) is None:
        raise Usage("%s %s：需要子命令" % (args.group, args.sub))
    if not args.account:
        raise Usage("你需要--account")
    if args.account in BLOCKED_ACCOUNTS:
        raise Blocked(args.account)
    if not args.config:
        args.config = DEFAULT_CONFIG
    account = load_account(args.config, args.account)
    if account['name'] in BLOCKED_ACCOUNTS:
        raise Blocked(account['name'])
    account['outDir'] = account.get('outDir') or str(Path(args.config).resolve().parent)
    if args.group == 'backups':
        return show_backups(account, args)
    session = session or ApiSession(account, args.config, refresh_saved=False)
    if args.group == 'restore':
        plan = restore_plan(args, session)
    else:
        plan = plan_from_args(args, session)
    return execute_plan(session, plan, account, dry_run)


def cli(argv=None, session=None):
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
    except SystemExit as exit_:
        return 0 if exit_.code in (None, 0) else 1


if __name__ == '__main__':
    sys.exit(cli())
