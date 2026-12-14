"""Allowlisted seller-menu reads; filter both saved responses and replayed dumps."""
import json
import re
import sys
from http_session import SessionError, compact, scrub

SUCCESS = (0, 200, '0', '200')
EMAIL = re.compile(r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+')
PHONE_CANDIDATE = re.compile(
    r'(?<![A-Za-z0-9_+])(?:\+\d[\d\s().-]{5,}\d|\(\d+\)\s?\d+(?:[ .-]\d+)+'
    r'|(?:\(?\d+\)?[ .-])+\d+)(?![A-Za-z0-9_])')
ISO_DATE = re.compile(r'(?<!\d)\d{4}-\d{2}-\d{2}(?!\d)')
ISO_TEMPORAL = re.compile(
    r'(?<!\d)(?:\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2})?)?'
    r'|\d{2}:\d{2}(?::\d{2})?)(?!\d)')


def redact_free_text(value):
    """Redact contact details without treating dates and opaque numeric IDs as phones."""
    if not isinstance(value, str):
        return value

    protected = []

    def protect_temporal(match):
        protected.append(match.group(0))
        return '\ue000%d\ue001' % (len(protected) - 1)

    def redact_phone(match):
        candidate = match.group(0)
        digits = re.sub(r'\D', '', candidate)
        # A leading + is an explicit international-phone signal. Otherwise require
        # a separator and 9--15 digits, while rejecting anything containing a date.
        is_phone = (candidate.startswith('+')
                    or (9 <= len(digits) <= 15 and ISO_DATE.search(candidate) is None))
        return '[phone]' if is_phone else candidate

    redacted = ISO_TEMPORAL.sub(protect_temporal, value)
    redacted = PHONE_CANDIDATE.sub(redact_phone, EMAIL.sub('[email]', redacted))
    for index, temporal in enumerate(protected):
        redacted = redacted.replace('\ue000%d\ue001' % index, temporal)
    return redacted


def failure(status, value, page=None):
    if not isinstance(value, dict):
        return {'http_status': status, 'code': None, 'message': "JSON 对象无响应"}
    codes = {k: value[k] for k in ('code', 'errorCode', 'responseCode') if k in value}
    bad = any(v not in (*SUCCESS, None, '') for v in codes.values())
    auth_center = (page or {}).get('menuRead', {}).get('successContract') == 'auth-center'
    acknowledged = value.get('hasError') is False if auth_center else any(v in SUCCESS for v in codes.values())
    if status != 200 or bad or value.get('hasError') is True or any(value.get(k) is False for k in ('success', 'ok', 'successed')) or not acknowledged:
        return {'http_status': status, **codes,
                **({'hasError': value['hasError']} if 'hasError' in value else {}),
                'message': next((value[k] for k in ('message', 'errorMsg', 'errorMessage', 'msg') if value.get(k) is not None), None)}
    return None


def parse_sse(text, module):
    """Only accept a complete stream with an acknowledged, successful requested module."""
    events, ack, complete, payload = [], False, False, None
    for block in text.replace('\r\n', '\n').split('\n\n'):
        event, data = '', []
        for line in block.splitlines():
            if line.startswith('event:'):
                event = line[6:].strip()
            elif line.startswith('data:'):
                data.append(line[5:].lstrip())
        if not data:
            continue
        try:
            value = json.loads('\n'.join(data))
        except ValueError:
            return {'code': None, 'message': "SSE JSON 格式错误"}
        if not isinstance(value, dict):
            return {'code': None, 'message': "SSE 无事件对象"}
        if event == 'complete':
            complete = True
        else:
            error = failure(200, value)
            if error:
                return {'code': value.get('code'), 'message': error['message']}
            if event == 'ack':
                ack = True
            if event == 'message' and value.get('name') == module:
                events.append(value)
                payload = value.get('payload')
    if not ack or not complete or len(events) != 1:
        return {'code': None, 'message': "SSE ack/complete/请求模块丢失或重复"}
    return {'code': events[0]['code'], 'message': events[0].get('message'), 'data': payload}


def _safe_field_value(value, trust_projection=False):
    """Retain simple values, but describe containers without retaining their leaves."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, dict):
        if (trust_projection and set(value) == {'type', 'count'} and value.get('type') == 'list'
                and type(value.get('count')) is int and value['count'] >= 0):
            return {'type': 'list', 'count': value['count']}
        if (trust_projection and set(value) in ({'type', 'keys'}, {'type', 'keys', 'keys_truncated'})
                and value.get('type') in ('object', 'list')
                and isinstance(value.get('keys'), list)
                and all(isinstance(key, str) for key in value['keys'])
                and (value.get('keys_truncated') is True or 'keys_truncated' not in value)):
            keys = sorted(set('#' if key.isdigit() else key for key in value['keys']))
            return {'type': value['type'], 'keys': keys[:20],
                    **({'keys_truncated': True} if len(keys) > 20 or value.get('keys_truncated') is True else {})}
        keys = ('#' if str(key).isdigit() else str(key) for key in value)
        keys = sorted(set(keys))
        return {'type': 'object', 'keys': keys[:20],
                **({'keys_truncated': True} if len(keys) > 20 else {})}
    if isinstance(value, list):
        return {'type': 'list', 'count': len(value)}
    return None


def project(value, page, observe_unknown_fields=False):
    """Keep only scalar leaves; an unexpected nested object never bypasses the allowlist."""
    from http_collect import get_path, set_path
    contract, job = page['menuRead'], page['requests'][0]
    rows = get_path(value, contract['path'])
    total = get_path(value, job.get('totalPath'))
    if rows is None and contract.get('nullRowsWhenTotalZero') and type(total) is int and total == 0:
        rows = []
    if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise ValueError("无响应列表路径/格式： " + contract['path'])
    safe = {k: value[k] for k in ('code', 'errorCode', 'responseCode', 'success', 'hasError', 'message', 'errorMsg') if k in value}
    clean = []
    for row in rows:
        item = {}
        for field in contract['fields']:
            val = get_path(row, field)
            # Preserve presence/null separately from missing fields.
            parent, _, leaf = field.rpartition('.')
            obj = get_path(row, parent) if parent else row
            if isinstance(obj, dict) and leaf in obj:
                if page['key'] == 'certifications-list':
                    safe_value = _safe_field_value(val, trust_projection=not observe_unknown_fields)
                    if field == 'verifyErrorMsg':
                        safe_value = redact_free_text(safe_value)
                else:
                    safe_value = val if val is None or isinstance(val, (str, int, float, bool)) else None
                    if safe_value is None and val is not None:
                        continue
                set_path(item, field, safe_value)
        if page['key'] == 'certifications-list':
            # Preserve only unexpected key names, never their values.
            has_prior = not observe_unknown_fields and isinstance(row.get('unknown_fields'), list)
            prior = row['unknown_fields'] if has_prior else []
            discovered = set(row) - set(contract['fields']) - set(contract.get('ignoredFields', []))
            if has_prior:
                discovered -= {'unknown_fields', 'unknown_fields_observed', 'keys_truncated'}
            observed = observe_unknown_fields or row.get('unknown_fields_observed') is True or has_prior
            unknown = sorted(set('#' if name.isdigit() else name
                                 for name in discovered | {name for name in prior if isinstance(name, str)}))
            item['unknown_fields'] = unknown[:20] if observed else None
            if observed and (len(unknown) > 20 or row.get('keys_truncated') is True):
                item['keys_truncated'] = True
            item['unknown_fields_observed'] = observed
        clean.append(item)
    set_path(safe, contract['path'], clean)
    if job.get('totalPath'):
        total = get_path(value, job['totalPath'])
        if not (type(total) is int and total >= 0 or isinstance(total, str) and total.isdigit()):
            raise ValueError("响应总计无路径/格式： " + job['totalPath'])
        set_path(safe, job['totalPath'], total)
    return safe


def prepare(page, jobs, session):
    if getattr(session, 'transport', None) != 'api':
        raise SessionError('menu_reads_require_api_transport')
    if not page['menuRead'].get('contextBinding'):
        return jobs
    from http_collect import parse
    response = session.request('GET', 'https://biz.alibaba.com/ggs/page/service/context.json')
    value = parse(response['text'])
    error = failure(response['status'], value)
    if error:
        raise SessionError(compact(scrub(error)))
    user = (value.get('data') or {}).get('userInfo') or {}
    tenant = user.get('tenantInfo') or {}
    if not all((tenant.get('site'), tenant.get('tenant'), user.get('memberType'), user.get('locale'), user.get('aliId'))):
        raise SessionError('seller_context_fields_missing')
    for job in jobs:
        if page['key'] == 'funds-settlements':
            job['query'].update(siteCode=tenant['site'], memberType=user['memberType'], locale=user['locale'])
        elif page['key'] == 'logistics-orders':
            job['query']['json'].update(tenantCountryCode=tenant['tenant'], sellerAliId=user['aliId'], locale=user['locale'])
    return jobs


def report_menu(dump, args, page):
    from http_collect import get_path
    rows, errors, coverage, seen = [], [], [], set()
    for directory in dump.dirs:
        meta = next((p for p in dump._manifest(directory).get('pages', []) if p.get('key') == page['key']), {})
        coverage.extend(meta.get('coverage', []))
        if meta and meta.get('status') != 'ok':
            errors.append({'status': meta.get('status'), 'message': '; '.join(meta.get('notes', []))})
    found = False
    for record in dump.records(page['key']):
        found = True
        value = record.get('json')
        error = record.get('error') or failure(record.get('status', 200), value, page)
        if not error:
            try:
                value = project(value, page)
            except ValueError as exc:
                error = {'message': str(exc)}
        if error:
            errors.append(error)
            continue
        signature = compact([record.get('url'), record.get('body'), value])
        if signature in seen:
            continue
        seen.add(signature)
        for item in get_path(value, page['menuRead']['path']):
            if page['key'] == 'certifications-list':
                rows.append(certification_row(item, page['menuRead']['fields']))
                continue
            row, reasons = {}, {}
            for field in page['menuRead']['fields']:
                val = get_path(item, field)
                row[field] = '' if val is None else val
                if val is None or val == '':
                    reasons[field] = "无响应字段/空" if val is None else "响应空字符串"
            row['_blank_reasons'] = compact(reasons) if reasons else ''
            rows.append(row)
    if not found:
        errors.append({'message': "未收集命令响应。"})
    print("说明：查看当前列表/状态； --start/--end/--days 不适用于服务器查询过滤器", file=sys.stderr)
    if not rows:
        print("指令：%s 第 0 行 — %s" % (page['key'], "未收到响应或出现错误" if errors else "服务器正常响应为空数组"), file=sys.stderr)
    tables = {page['key'].replace('-', '_'): rows}
    if coverage:
        tables['completeness'] = coverage
    if errors:
        tables['errors'], tables['_exit'] = errors, 5
        for error in errors:
            print("API错误： " + compact(scrub(error)), file=sys.stderr)
    return tables


def certification_row(item, fields):
    """Describe an Auth Center row without assigning undocumented semantics."""
    row = {('available_date' if field == 'availableDate' else field):
           (redact_free_text(item.get(field)) if field == 'verifyErrorMsg' else item.get(field))
           for field in fields}
    row['missing_fields'] = [field for field in fields if field not in item]
    observed = item.get('unknown_fields_observed') is True
    unknown = sorted(set('#' if key.isdigit() else key for key in (item.get('unknown_fields') or [])
                         if isinstance(key, str)))
    row['unknown_fields'] = unknown[:20] if observed else None
    if observed and (len(unknown) > 20 or item.get('keys_truncated') is True):
        row['keys_truncated'] = True
    row['unknown_fields_observed'] = observed
    row['status_meaning'] = 'unverified'
    row['available_date_note'] = "无有效期（未验证）"
    row['binding_product_count_note'] = ("此行中没有响应"
                                         if 'bindingProductCount' not in item else None)
    return row
