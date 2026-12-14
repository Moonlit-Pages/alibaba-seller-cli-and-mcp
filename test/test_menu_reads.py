# test-only: synthetic fixtures; no real account, buyer, product, money, or network.
import contextlib
import copy
import datetime as dt
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
import report
from http_collect import collect, get_path, set_path
from menu_reads import failure, parse_sse, project, redact_free_text

PAGES = [p for p in json.loads((Path(__file__).resolve().parents[1] / 'engine/pages.json').read_text())['pages'] if p.get('menuRead')]
CONTEXT = {'code': 200, 'data': {'userInfo': {'aliId': 'fixture-seller', 'memberType': 'fixture-member', 'locale': 'en_US', 'tenantInfo': {'site': 'ZZ', 'tenant': 'ZZ'}}}}


def args(max_pages=2):
    return SimpleNamespace(start_d=dt.date(2026, 1, 1), end_d=dt.date(2026, 1, 2),
                           tables='', extras='', max_pages=max_pages, max_passes=1, kw_pages=1)


def payload(page, rows, total=None):
    value = {'code': 200, 'responseCode': 200, 'success': True, 'buyerName': 'PRIVATE_SENTINEL'}
    if page['menuRead'].get('successContract') == 'auth-center':
        value = {'hasError': False, 'buyerName': 'PRIVATE_SENTINEL'}
    set_path(value, page['menuRead']['path'], rows)
    job = page['requests'][0]
    if job.get('totalPath'):
        set_path(value, job['totalPath'], len(rows) if total is None else total)
    return value


def sse(module, rows):
    return '\n\n'.join('event:'+event+'\ndata:'+json.dumps(value) for event, value in [
        ('ack', {'code': '200', 'message': 'success'}),
        ('message', {'code': '200', 'message': 'success', 'name': module, 'payload': rows}),
        ('complete', {})]) + '\n\n'


class Session:
    transport = 'api'
    def __init__(self, responses):
        self.responses, self.calls = iter(responses), []
        self.metrics = {'httpRequests': 0, 'asideCalls': 0}
    def request(self, *call):
        self.calls.append(call)
        self.metrics['httpRequests'] += 1
        value = next(self.responses)
        return value if 'text' in value else {'status': 200, 'text': json.dumps(value)}


class MenuReads(unittest.TestCase):
    def run_page(self, page, rows):
        responses = [CONTEXT] if page['menuRead'].get('contextBinding') else []
        if page['menuRead'].get('sseModule'):
            responses.append({'status': 200, 'text': sse(page['menuRead']['sseModule'], rows)})
        else:
            responses.append(payload(page, rows))
        return collect(page, args(), Session(responses), {})

    def test_every_command_empty_and_nonempty_are_projected_before_disk_and_on_replay(self):
        for page in PAGES:
            for empty in (False, True):
                with self.subTest(page=page['key'], empty=empty), tempfile.TemporaryDirectory() as tmp:
                    row = {'buyerName': 'PRIVATE_SENTINEL', 'address': 'PRIVATE_SENTINEL', 'payment': 'PRIVATE_SENTINEL'}
                    field = page['menuRead']['fields'][0]
                    set_path(row, field, 'fixture-raw')
                    # Missing fields must become blanks, with reasons, without invented values.
                    source_rows = [] if empty else [row]
                    result = self.run_page(page, source_rows)
                    self.assertEqual(result['status'], 'ok')
                    self.assertNotIn('PRIVATE_SENTINEL', json.dumps(result))
                    self.assertEqual(result['metrics']['asideCalls'], 0)
                    raw = Path(tmp) / 'raw'; raw.mkdir()
                    # Deliberately replay an older, unsanitized dump.
                    value = payload(page, source_rows)
                    (raw / (page['key']+'.jsonl')).write_text(json.dumps({'status': 200, 'json': value})+'\n')
                    with contextlib.redirect_stderr(io.StringIO()) as notice:
                        tables = report.COMMANDS[page['menuRead']['command']](report.Dump([tmp]), args())
                    output = tables[page['key'].replace('-', '_')]
                    self.assertNotIn('_exit', tables)
                    self.assertNotIn('PRIVATE_SENTINEL', json.dumps(tables))
                    self.assertEqual(len(output), len(source_rows))
                    if empty:
                        self.assertIn("第 0 行", notice.getvalue())
                    else:
                        self.assertEqual(output[0][field], 'fixture-raw')
                        if page['key'] == 'certifications-list':
                            self.assertIn(page['menuRead']['fields'][1], output[0]['missing_fields'])
                        else:
                            self.assertEqual(bool(output[0]['_blank_reasons']), len(page['menuRead']['fields']) > 1)

    def test_errors_and_empty_http_fail_with_original_codes(self):
        for page in PAGES:
            if page['menuRead'].get('sseModule'):
                continue
            for value in ({'code': 1000, 'message': 'fixture invalid'}, {'code': 1003, 'message': 'fixture denied'},
                          {'responseCode': 10000002, 'success': True, 'errorMsg': 'fixture error'},
                          {'status': 302, 'text': ''}, {'status': 200, 'text': ''}):
                responses = ([CONTEXT] if page['menuRead'].get('contextBinding') else []) + [value]
                result = collect(page, args(), Session(responses), {})
                self.assertEqual(result['status'], 'api_failed')
                error = json.loads(result['detail'])
                for key in ('code', 'responseCode'):
                    if key in value:
                        self.assertEqual(error[key], value[key])
                self.assertTrue(result['records'][0]['error'])

    def test_sse_requires_ack_complete_module_and_success(self):
        text = sse('fixture.module', [{'count': 0, 'selected': False}])
        self.assertEqual(parse_sse(text, 'fixture.module')['data'][0]['count'], 0)
        for bad in (text.replace('event:complete','event:other'), text.replace('event:ack','event:other'),
                    text.replace('fixture.module','other.module'), text.replace('"200"','"1003"')):
            self.assertIsNotNone(failure(200, parse_sse(bad, 'fixture.module')))

    def test_auth_center_requires_explicit_success_and_real_list_shape(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        good = {'hasError': False, 'content': {'certInfoVoList': []}}
        self.assertIsNone(failure(200, good, page))
        # This host's success envelope must not loosen other menu contracts.
        self.assertIsNotNone(failure(200, good))
        for value in ({'content': {'certInfoVoList': []}},
                      {'hasError': True, 'errorMessage': 'fixture denied'},
                      {'hasError': False, 'code': 500},
                      {'hasError': 'false', 'content': {'certInfoVoList': []}}):
            self.assertIsNotNone(failure(200, value, page))
        error = failure(200, {'hasError': True, 'errorMessage': 'fixture denied'}, page)
        self.assertEqual(error['message'], 'fixture denied')
        self.assertIs(error['hasError'], True)
        self.assertIsNotNone(failure(503, good, page))
        for content in ([], {}, {'certInfoVoList': None}):
            result = collect(page, args(), Session([{'hasError': False, 'content': content}]), {})
            self.assertEqual(result['status'], 'api_failed')

    def test_auth_center_projects_variable_synthetic_rows_without_interpretation(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        sample20 = dict.fromkeys(('availableDate bindProdAction bindingProductMaxCount canAmountNotBindProd '
                                  'canCertCategory certCategory certExistStatus certId certName certNo certOrg '
                                  'certType companyId createDate description isCompliance lastUpdDate memo origin '
                                  'verifyErrorMsg').split(), 'fixture-20')
        sample20.update(companyId='EXCLUDED-COMPANY-SENTINEL', memo='EXCLUDED-MEMO-SENTINEL',
                        description='EXCLUDED-DESC-SENTINEL',
                        verifyErrorMsg='contact private@example.test or +1 (415) 555-0123')
        sample23 = dict.fromkeys(('availableDate bindProdAction bindingProductMaxCount canAmountNotBindProd '
                                  'canCertCategory certCategory certExistStatus certId certName certNo certOrg '
                                  'certType companyId createDate description isCompliance lastUpdDate memo origin '
                                  'certStatus bindingProductCount relatedCategory productPostingCategories').split(), 'fixture-23')
        sample23.update(companyId='EXCLUDED-COMPANY-SENTINEL', memo='EXCLUDED-MEMO-SENTINEL',
                        description='EXCLUDED-DESC-SENTINEL',
                        relatedCategory={'privateLeaf': 'NESTED-SECRET-SENTINEL', 'categoryId': 7},
                        productPostingCategories=[{'nestedCode': 'NESTED-SECRET-SENTINEL'}],
                        bindProdAction={'actionName': 'NESTED-SECRET-SENTINEL'})
        partial = {'certId': 'fixture-partial', 'availableDate': 'fixture-date',
                   'brandNewServerKey': 'PRIVATE_SENTINEL'}
        result = self.run_page(page, [sample20, sample23, partial])
        self.assertEqual(result['status'], 'ok')
        forbidden = ('PRIVATE_SENTINEL', 'NESTED-SECRET-SENTINEL', 'EXCLUDED-COMPANY-SENTINEL',
                     'EXCLUDED-MEMO-SENTINEL', 'EXCLUDED-DESC-SENTINEL',
                     'private@example.test', '415) 555-0123')
        result_json = json.dumps(result)
        for marker in forbidden:
            self.assertNotIn(marker, result_json)
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'raw'; raw.mkdir()
            dump_path = raw / (page['key'] + '.jsonl')
            dump_path.write_text(''.join(json.dumps({**r, 'json': json.loads(r['text'])})+'\n' for r in result['records']))
            for marker in forbidden:
                self.assertNotIn(marker, dump_path.read_text())
            with contextlib.redirect_stderr(io.StringIO()):
                tables = report.COMMANDS[page['key']](report.Dump([tmp]), args())
            self.assertNotIn('_exit', tables)
            rows = tables['certifications_list']
            self.assertEqual(len(rows), 3)
            self.assertNotIn('companyId', json.dumps(rows))
            self.assertNotIn('memo', json.dumps(rows))
            self.assertNotIn('description', json.dumps(rows))
            self.assertIsNone(rows[0]['bindingProductCount'])
            self.assertIn('bindingProductCount', rows[0]['missing_fields'])
            self.assertEqual(rows[0]['binding_product_count_note'], "此行中没有响应")
            self.assertEqual(rows[2]['unknown_fields'], ['brandNewServerKey'])
            self.assertIs(rows[2]['unknown_fields_observed'], True)
            self.assertEqual(rows[2]['available_date'], 'fixture-date')
            self.assertEqual(rows[2]['available_date_note'], "无有效期（未验证）")
            self.assertEqual(rows[2]['status_meaning'], 'unverified')
            self.assertFalse(any('expir' in key.lower() for row in rows for key in row))
            self.assertEqual(rows[1]['relatedCategory'],
                             {'type': 'object', 'keys': ['categoryId', 'privateLeaf']})
            self.assertEqual(rows[1]['productPostingCategories'],
                             {'type': 'list', 'count': 1})
            self.assertEqual(rows[1]['bindProdAction'],
                             {'type': 'object', 'keys': ['actionName']})
            self.assertEqual(rows[0]['verifyErrorMsg'], 'contact [email] or [phone]')

            rendered = json.dumps(tables) + report.to_csv(rows) + report.to_table('certifications_list', rows)
            for marker in forbidden:
                self.assertNotIn(marker, rendered)
            self.assertIn('certName; certNo', report.to_csv([{'fields': ['certName', 'certNo']}]))
            out = Path(tmp) / 'out'
            emit_args = SimpleNamespace(out=str(out), format='table', limit=30,
                                        command='certifications-list')
            with contextlib.redirect_stdout(io.StringIO()) as stdout:
                report.emit(tables, emit_args)
            saved_csv = (out / 'certifications_list.csv').read_text()
            self.assertIn('; ', saved_csv)
            for marker in forbidden:
                self.assertNotIn(marker, saved_csv + stdout.getvalue())

    def test_verify_error_message_uses_contact_only_redaction(self):
        source = ('mail private@example.test, +82 10-1234-5678, (02) 123-4567; '
                  'date 2026-12-07 id 1601234567890; 2026-12-07 10:30:00; '
                  'expired 2026-12-07 2027-01-01; 2026-12-07T10:30:00+09:00; '
                  '010-1234-5678; +82 10-1234-5678; a@b.co')
        self.assertEqual(
            redact_free_text(source),
            'mail [email], [phone], [phone]; date 2026-12-07 id 1601234567890; '
            '2026-12-07 10:30:00; expired 2026-12-07 2027-01-01; '
            '2026-12-07T10:30:00+09:00; [phone]; [phone]; [email]')

    def test_phone_redaction_uses_ascii_boundaries_next_to_cjk_text(self):
        source = ("联系电话：010-1234-5678：+86 138-1234-5678 "
                  "号码是号码021-1234-5678 (02)123-4567。 "
                  "1601234567890 至 2026-12-07")
        self.assertEqual(redact_free_text(source),
                         "联系电话：[phone]：[phone] 号码是号码[phone] [phone]。 "
                         "1601234567890 至 2026-12-07")

    def test_collection_ignores_server_unknown_field_prior_values(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        secrets = ("随机句子", 'x@y.z')
        result = self.run_page(page, [{
            'certId': 'fixture', 'unknown_fields': list(secrets),
            'unknown_fields_observed': False,
        }])
        self.assertEqual(result['status'], 'ok')
        dumped = json.dumps(result, ensure_ascii=False)
        for secret in secrets:
            self.assertNotIn(secret, dumped)
        projected = json.loads(result['records'][0]['text'])
        row = get_path(projected, page['menuRead']['path'])[0]
        self.assertEqual(row['unknown_fields'], ['unknown_fields', 'unknown_fields_observed'])

    def test_non_certification_projection_still_drops_containers(self):
        page = next(p for p in PAGES if p['key'] == 'orders-refunds')
        row = {'id': ['fixture-id'], 'issueStatus': {'value': 'fixture-status'}}
        safe = project(payload(page, [row]), page)
        projected = get_path(safe, page['menuRead']['path'])[0]
        self.assertNotIn('id', projected)
        self.assertNotIn('issueStatus', projected)

    def test_certification_container_summaries_are_bounded_and_unspoofable(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        numeric_and_many = {str(i): 'private' for i in range(25)}
        numeric_and_many.update({f'key{i:02d}': 'private' for i in range(25)})
        rows = [{
            'relatedCategory': numeric_and_many,
            'productPostingCategories': ['private-a', 'private-b'],
            'bindProdAction': {'type': 'object', 'keys': ['spoofed-private-key']},
        }]
        safe = project(payload(page, rows), page, observe_unknown_fields=True)
        row = get_path(safe, page['menuRead']['path'])[0]
        self.assertEqual(row['productPostingCategories'], {'type': 'list', 'count': 2})
        self.assertLessEqual(len(row['relatedCategory']['keys']), 20)
        self.assertIs(row['relatedCategory']['keys_truncated'], True)
        self.assertIn('#', row['relatedCategory']['keys'])
        self.assertEqual(row['bindProdAction'], {'type': 'object', 'keys': ['keys', 'type']})
        self.assertNotIn('spoofed-private-key', json.dumps(row))

    def test_unknown_fields_are_bounded_normalized_and_marked_truncated(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        source = {str(i): 'private' for i in range(25)}
        source.update({f'newKey{i:02d}': 'private' for i in range(25)})
        safe = project(payload(page, [source]), page, observe_unknown_fields=True)
        row = get_path(safe, page['menuRead']['path'])[0]
        self.assertEqual(len(row['unknown_fields']), 20)
        self.assertIn('#', row['unknown_fields'])
        self.assertIs(row['keys_truncated'], True)

    def test_replay_rebounds_old_projected_container_and_unknown_key_summaries(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        many = [str(i) for i in range(25)] + [f'key{i:02d}' for i in range(25)]
        old = payload(page, [{
            'relatedCategory': {'type': 'object', 'keys': many},
            'unknown_fields': many,
            'unknown_fields_observed': True,
        }])
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'raw'; raw.mkdir()
            (raw / (page['key'] + '.jsonl')).write_text(
                json.dumps({'status': 200, 'json': old}) + '\n')
            with contextlib.redirect_stderr(io.StringIO()):
                tables = report.COMMANDS[page['key']](report.Dump([tmp]), args())
        row = tables['certifications_list'][0]
        self.assertEqual(len(row['relatedCategory']['keys']), 20)
        self.assertIn('#', row['relatedCategory']['keys'])
        self.assertIs(row['relatedCategory']['keys_truncated'], True)
        self.assertEqual(len(row['unknown_fields']), 20)
        self.assertIn('#', row['unknown_fields'])
        self.assertIs(row['keys_truncated'], True)

    def test_http_collect_dump_text_preserves_dates(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        result = self.run_page(page, [{'certId': '1601234567890', 'availableDate': '2026-12-07'}])
        self.assertEqual(result['status'], 'ok')
        self.assertIn('2026-12-07', result['records'][0]['text'])
        self.assertIn('1601234567890', result['records'][0]['text'])

    def test_legacy_certification_dump_marks_unknown_fields_unobserved(self):
        page = next(p for p in PAGES if p['key'] == 'certifications-list')
        legacy = payload(page, [{'certId': 'fixture-legacy'}])
        with tempfile.TemporaryDirectory() as tmp:
            raw = Path(tmp) / 'raw'; raw.mkdir()
            (raw / (page['key'] + '.jsonl')).write_text(
                json.dumps({'status': 200, 'json': legacy}) + '\n')
            with contextlib.redirect_stderr(io.StringIO()):
                tables = report.COMMANDS[page['key']](report.Dump([tmp]), args())
        row = tables['certifications_list'][0]
        self.assertIsNone(row['unknown_fields'])
        self.assertIs(row['unknown_fields_observed'], False)

    def test_compliance_draft_empty_is_observed_as_zero_rows(self):
        source = next(p for p in json.loads((Path(__file__).resolve().parents[1] / 'engine/pages.json').read_text())['pages']
                      if p['key'] == 'compliance-certs')
        page = copy.deepcopy(source)
        page['requests'] = [next(job for job in page['requests'] if job.get('reportObservedFieldsOnly'))]
        response = {'code': 200, 'content': {'list': [], 'total': 0}}
        result = collect(page, args(), Session([response]), {})
        self.assertEqual(result['status'], 'ok')
        coverage = result['coverage'][0]
        self.assertEqual(coverage['rows'], 0)
        self.assertIs(coverage['fields_observed'], False)
        self.assertEqual(coverage['observed_fields'], [])

    def test_pagination_completeness_and_bound_context(self):
        page = next(p for p in PAGES if p['key']=='logistics-orders')
        values = [CONTEXT, payload(page, [{'orderId': 'fixture-1'}], 2), payload(page, [{'orderId': 'fixture-2'}], 2)]
        session = Session(values)
        result = collect(page, args(), session, {})
        self.assertEqual(result['status'], 'ok')
        self.assertEqual([c[2]['json']['currentPage'] for c in session.calls[1:]], [1,2])
        self.assertEqual(session.calls[1][2]['json']['tenantCountryCode'], 'ZZ')
        self.assertEqual(result['coverage'][0]['rowsGot'], 2)
        result = collect(page, args(1), Session(values), {})
        self.assertEqual(result['status'], 'incomplete')

    def test_projection_rejects_bad_shapes_and_drops_nested_pii(self):
        page = next(p for p in PAGES if p['key']=='orders-refunds')
        value = payload(page, [{'id': {'buyerName': 'PRIVATE_SENTINEL'}, 'issueStatus': False, 'refundAmount': {'amount': '12.30', 'currencyCode': 'ZZZ', 'bank': 'PRIVATE_SENTINEL'}}])
        safe = project(value, page)
        self.assertNotIn('PRIVATE_SENTINEL', json.dumps(safe))
        self.assertEqual(get_path(safe, 'data.pageData.data')[0]['refundAmount']['amount'], '12.30')
        self.assertIs(get_path(safe, 'data.pageData.data')[0]['issueStatus'], False)
        for rows in (None, {}, ['not-an-object']):
            value = payload(page, [])
            set_path(value, page['menuRead']['path'], rows)
            with self.assertRaises(ValueError): project(value, page)

    def test_replay_error_is_nonzero_and_preserves_message(self):
        page = PAGES[1]
        with tempfile.TemporaryDirectory() as tmp:
            raw=Path(tmp)/'raw';raw.mkdir()
            (raw/(page['key']+'.jsonl')).write_text(json.dumps({'status':200,'json':{'code':1003,'message':'fixture error'}})+'\n')
            with contextlib.redirect_stderr(io.StringIO()):
                result=report.COMMANDS[page['key']](report.Dump([tmp]),args())
            self.assertEqual(result['_exit'],5)
            self.assertEqual(result['errors'][0]['message'],'fixture error')

    def test_invoice_null_rows_only_with_explicit_zero_total(self):
        page = next(p for p in PAGES if p['key'] == 'funds-invoice-history')
        value = payload(page, [], 0)
        set_path(value, page['menuRead']['path'], None)
        self.assertEqual(get_path(project(value, page), page['menuRead']['path']), [])
        set_path(value, 'data.total', 1)
        with self.assertRaises(ValueError): project(value, page)

    def test_non_api_never_collects(self):
        session=Session([]);session.transport='repl'
        result=collect(PAGES[0],args(),session,{})
        self.assertEqual(result['status'],'menu_reads_require_api_transport')
        self.assertFalse(session.calls)


if __name__ == '__main__': unittest.main()
