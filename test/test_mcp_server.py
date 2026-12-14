from hashlib import sha256
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import call, patch


PATH = Path(__file__).resolve().parents[1] / 'accio' / 'gateway-server' / 'mcp_server.py'
SPEC = importlib.util.spec_from_file_location('seller_mcp_server', PATH)
MCP = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MCP)
sys.path.insert(0, str(PATH.parents[2] / 'engine'))
import auth_reasons


def body(answer):
    return json.loads(answer['content'][0]['text'])


def tool(name, **arguments):
    return MCP.dispatch({'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})


class McpCoverage(unittest.TestCase):
    def run_isolated_server(self, root, config=None):
        server = Path(root) / 'gateway' / 'mcp_server.py'
        server.parent.mkdir(parents=True)
        shutil.copy2(PATH, server)
        config_path = Path(root) / 'gateway-config.json'
        if config is not None:
            config_path.write_text(json.dumps(config), encoding='utf-8')
        request = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/list'}) + '\n'
        env = {'SELLER_GW_CONFIG': str(config_path)}
        return subprocess.run([sys.executable, str(server)], input=request, text=True,
                              capture_output=True, cwd=PATH.parents[2], env=env, check=False)

    def test_standalone_server_without_registry_starts_and_lists_tools(self):
        with tempfile.TemporaryDirectory() as td:
            proc = self.run_isolated_server(td)
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout)['result']['tools'])
        self.assertEqual(proc.stderr.count('warning: auth reason registry unavailable'), 1)

    def test_server_finds_registry_via_configured_seller_cli(self):
        with tempfile.TemporaryDirectory() as td:
            proc = self.run_isolated_server(td, {'SELLER_CLI': str(PATH.parents[2] / 'bin' / 'alibaba-data.mjs')})
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout)['result']['tools'])
        self.assertEqual(proc.stderr, '')

    def test_nonliteral_registry_warns_but_server_starts(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / 'seller'
            (root / 'engine').mkdir(parents=True)
            (root / 'bin').mkdir()
            (root / 'engine' / 'auth_reasons.py').write_text('AUTH_REASONS = dict()\n', encoding='utf-8')
            proc = self.run_isolated_server(Path(td) / 'install',
                                            {'SELLER_CLI': str(root / 'bin' / 'alibaba-data.mjs')})
        self.assertEqual(proc.returncode, 0)
        self.assertTrue(json.loads(proc.stdout)['result']['tools'])
        self.assertEqual(proc.stderr.count('warning: auth reason registry unavailable'), 1)

    def test_node_marker_and_mcp_ast_read_identical_registry(self):
        script = "import('./lib/cli.mjs').then(m => console.log(JSON.stringify(m.authReasons())))"
        node = subprocess.run(['node', '-e', script], cwd=PATH.parents[2], text=True,
                              capture_output=True, check=True)
        registry = json.loads(node.stdout)
        self.assertEqual(MCP.AUTH_REASON_NEXT,
                         {reason: fields['next'] for reason, fields in registry.items()})

    def test_execute_cli_extracts_machine_readable_auth_failure(self):
        contract = {"auth_reason": "no_browser_session", "account": "fixture", "next": "浏览器登录"}
        proc = subprocess.CompletedProcess([], 3, "", "detail\n" + json.dumps(contract, ensure_ascii=False) + "\n")
        with patch.object(MCP.subprocess, "run", return_value=proc):
            got = MCP.execute_cli(["node", str(PATH)])
        self.assertEqual(got["rc"], 3)
        self.assertEqual(got["auth_reason"], "no_browser_session")
        self.assertEqual(got["next"], auth_reasons.AUTH_REASONS["no_browser_session"]["next"])

    def test_auth_contract_requires_failure_and_registered_reason(self):
        registered = json.dumps({"auth_reason": "no_browser_session", "next": "untrusted"})
        unknown = json.dumps({"auth_reason": "invented", "next": "untrusted"})
        self.assertEqual(MCP.auth_failure(registered, 0), {})
        self.assertEqual(MCP.auth_failure(unknown, 3), {})
        self.assertNotEqual(MCP.auth_failure(registered, 3)["next"], "untrusted")
        for invalid in ([], {}, 7, None):
            with self.subTest(invalid=invalid):
                line = json.dumps({"auth_reason": invalid})
                self.assertEqual(MCP.auth_failure(line, 3), {})

    def test_missing_registry_forwards_reason_without_next(self):
        line = json.dumps({'auth_reason': 'no_browser_session', 'next': 'untrusted'})
        with patch.object(MCP, 'AUTH_REASON_NEXT', {}):
            self.assertEqual(MCP.auth_failure(line, 3), {'auth_reason': 'no_browser_session'})

    def test_weekly_report_missing_registry_rejects_string_reason(self):
        stderr = json.dumps({'auth_reason': 'standalone_reason', 'next': 'untrusted'})
        with patch.object(MCP, 'AUTH_REASON_NEXT', {}):
            auth = MCP.auth_failure(stderr, 3)
        failed = {'success': False, 'rc': 3, 'data': {'account_day': []},
                  'stderr': stderr, **auth}
        ok = {'success': True, 'rc': 0, 'data': {}, 'stderr': ''}
        with patch.object(MCP, 'execute_cli', side_effect=[failed, ok, ok]):
            report = MCP.weekly_report('node', 'fixture', account='fixture',
                                       start='2026-01-04', end='2026-01-10')
        section = report['data']['sections']['account_day']
        self.assertEqual(section['reason'], 'incomplete_or_auth')
        for value in (section, report):
            self.assertNotIn('auth_reason', value)
            self.assertNotIn('next', value)

    def test_stdio_weekly_report_missing_registry_rejects_string_reason(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            server = root / 'gateway' / 'mcp_server.py'
            server.parent.mkdir()
            shutil.copy2(PATH, server)
            (server.parent / 'commands.json').write_text(json.dumps([
                'ads report', 'store summary', 'inquiries stats']), encoding='utf-8')
            cli = root / 'bin' / 'alibaba-data.py'
            cli.parent.mkdir()
            cli.write_text(
                "import json, sys\n"
                "print(json.dumps({'auth_reason': 'anything_unregistered'}), file=sys.stderr)\n"
                "print('{}')\n"
                "raise SystemExit(3)\n", encoding='utf-8')
            config = root / 'gateway-config.json'
            config.write_text(json.dumps({'SELLER_CLI': str(cli), 'NODE': sys.executable}),
                              encoding='utf-8')
            request = json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
                'name': 'seller_weekly_report', 'arguments': {
                    'account': 'fixture', 'start': '2026-01-04', 'end': '2026-01-10'}}}) + '\n'
            proc = subprocess.run(
                [sys.executable, str(server)], input=request, text=True, capture_output=True,
                cwd=root, env={'SELLER_GW_CONFIG': str(config)}, check=False, timeout=10)
        self.assertEqual(proc.returncode, 0)
        report = json.loads(json.loads(proc.stdout)['result']['content'][0]['text'])
        section = report['data']['sections']['account_day']
        self.assertEqual(section['reason'], 'incomplete_or_auth')
        for value in (section, report):
            self.assertNotIn('auth_reason', value)
            self.assertNotIn('next', value)

    def test_read_tools_preserve_auth_contract_and_redact_secrets(self):
        failure = {"success": False, "rc": 3, "auth_reason": "no_browser_session",
                   "next": "synthetic operator action", "data": None, "stderr": ""}
        rendered = MCP.result(failure, True)
        with patch.object(MCP, "read", return_value=rendered):
            answers = [
                tool("seller_weekly_ads", account="fixture", start="2026-01-04", end="2026-01-10"),
                tool("seller_central_read", command="ads campaigns", account="fixture"),
            ]
        responses = [dict(failure, data=None),
                     {"success": True, "rc": 0, "data": {"store_summary": []}, "stderr": ""},
                     {"success": True, "rc": 0, "data": {"inquiry_stats": []}, "stderr": ""}]
        with patch.object(MCP, "read_commands", return_value={x[0] for x in MCP.WEEKLY_REPORT_SOURCES}), \
             patch.object(MCP, "cli_argv", return_value=("node", str(PATH))), \
             patch.object(MCP, "execute_cli", side_effect=responses), \
             patch.object(MCP, "start_job", side_effect=lambda job, name, operation, *args: (job, MCP.result(operation(*args), True))):
            answers.append(tool("seller_weekly_report", account="fixture", start="2026-01-04", end="2026-01-10"))
        for answer in answers:
            value = body(answer)
            self.assertEqual(value["auth_reason"], "no_browser_session")
            self.assertTrue(value["next"])
            text = json.dumps(value, ensure_ascii=False)
            for secret in ("FAKE_SECRET_VALUE", "private@example.test", "FAKE_COOKIE_STRING"):
                self.assertNotIn(secret, text)
    def test_mcp_value_flags_equal_cli_flags_with_value_single_source(self):
        source = Path(__file__).resolve().parents[1] / 'lib' / 'flags-with-value.json'
        expected = set(json.loads(source.read_text(encoding='utf-8')))
        self.assertEqual(set(MCP.VALUE_FLAGS), expected)
        script = "import('./lib/cli.mjs').then(m => console.log(JSON.stringify([...m.FLAGS_WITH_VALUE])))"
        actual = json.loads(subprocess.check_output(['node', '-e', script], cwd=source.parents[1], text=True))
        self.assertEqual(set(actual), expected)

    def test_tools_list_has_each_cli_group_and_async_result(self):
        tools = MCP.dispatch({'method': 'tools/list'})['tools']
        names = {tool['name'] for tool in tools}
        expected = {'seller_central_read', 'seller_cli', 'seller_central_result',
                    'seller_onboarding_status', 'seller_onboarding_guidance', 'seller_weekly_ads',
                    'seller_weekly_report', 'seller_campaigns', 'seller_inquiry_list',
                    'seller_inquiry_messages', 'seller_inquiry_draft'}
        expected.update(tool['name'] for tool in MCP.seller_ops_definitions())
        self.assertEqual(names, expected)
        self.assertIn('setup_company_init', names)
        self.assertEqual(len(tools), len(names))
        for entry in tools:
            if entry['name'] in MCP.TASK_TOOLS:
                self.assertTrue(entry['annotations']['readOnlyHint'])
                self.assertFalse(entry['inputSchema']['additionalProperties'])
        programs = next(t for t in tools if t['name'] == 'seller_cli')['inputSchema']['properties']['program']['enum']
        self.assertEqual(set(programs), {'data', 'inquiry', 'manage', 'accio', 'ads'})
        schema = next(t for t in tools if t['name'] == 'seller_cli')['inputSchema']['properties']
        self.assertNotIn('confirm_token', schema)

    def test_ads_writes_require_confirm_and_use_the_normal_cli_path(self):
        refused = MCP.grouped_cli({'program': 'ads', 'command': 'campaign create',
                                   'account': 'fixture', 'confirm': False})
        self.assertTrue(refused['isError'])
        self.assertEqual(body(refused)['reason'], 'confirm_true_required')
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP.os.path, 'isfile', return_value=True), \
             patch.object(MCP, 'started', return_value=('job', MCP.result({'ok': True}))) as started:
            answer = MCP.grouped_cli({'program': 'ads', 'command': 'campaign create',
                                      'account': 'fixture', 'confirm': True})
            self.assertFalse(answer['isError'])
            argv = started.call_args.args[1]
            self.assertIn('campaign', argv)
            self.assertIn('create', argv)
            self.assertIn('--yes', argv)

    def test_write_groups_require_literal_confirm_true(self):
        for program, command in (('manage', 'products hide'), ('inquiry', 'reply'),
                                 ('inquiry', 'flow'), ('data', 'auth refresh')):
            answer = MCP.grouped_cli({'program': program, 'command': command,
                                      'account': 'fixture', 'confirm': False})
            self.assertTrue(answer['isError'])
            self.assertEqual(body(answer)['reason'], 'confirm_true_required')

    def test_inquiry_write_bypass_spellings_are_detected_and_never_get_yes(self):
        cases = [('template', ['send']), ('tag', ['remove', '--tag', 'Fixture']),
                 ('flow', ['run', 'fixture-flow'])]
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP.os.path, 'isfile', return_value=True), \
             patch.object(MCP, 'started', return_value=('job', MCP.result({'ok': True}))) as started:
            for command, extra in cases:
                answer = MCP.grouped_cli({'program': 'inquiry', 'command': command, 'args': extra,
                                          'account': 'fixture', 'confirm': True,
                                          'confirm_token': 'agent-visible-token', 'send': True})
                self.assertFalse(answer['isError'])
                argv = started.call_args.args[1]
                self.assertNotIn('--yes', argv)
                self.assertNotIn('--send', argv)
                self.assertNotIn('agent-visible-token', argv)
                self.assertIn('--dry-run', argv)
                self.assertIn('CLI', answer['content'][-1]['text'])

    def test_send_and_approval_flags_are_refused_before_any_cli_execution(self):
        cases = [
            ('inquiry', 'flow run', ['fixture-flow', '--send', '--confirm-token', 'token']),
            ('inquiry', 'flow run --send', []),
            ('inquiry', 'reply --confirm-token=token', []),
            ('inquiry', 'flow run', ['fixture-flow', '--send=true']),
            ('inquiry', 'reply', ['--confirm-token=token']),
            ('inquiry', 'reply', ['--dry-run=false']),
            ('manage', 'products hide', ['--yes']),
            ('data', 'store summary --yes=true', []),
            ('manage', 'products hide', ['--flow-token=token']),
        ]
        with patch.object(MCP, 'started') as started:
            for program, command, extra in cases:
                answer = MCP.grouped_cli({'program': program, 'command': command, 'args': extra,
                                          'account': 'fixture', 'confirm': True})
                self.assertTrue(answer['isError'], (program, command, extra))
                self.assertEqual(body(answer)['reason'], 'send_flag_refused_via_mcp')
            started.assert_not_called()

    def test_grouped_cli_parser_bypasses_are_refused_before_execute_cli(self):
        cases = [
            ('-- reply', ['--send']),
            ('--limit 5 reply', ['--send']),
            ('reply', ['--', '--send']),
            ('--account x -- --send', []),
            ('reply', ['-y']),
            ('reply', ['--yes=1']),
            ('reply', ['--no-dry-run']),
            ('reply', ['--dry-run=false']),
        ]
        completed = subprocess.CompletedProcess([], 0, json.dumps({'ok': True}), '')
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP.os.path, 'isfile', return_value=True), \
             patch.object(MCP.subprocess, 'run', return_value=completed) as run:
            for command, extra in cases:
                answer = MCP.grouped_cli({'program': 'inquiry', 'command': command, 'args': extra,
                                          'account': 'fixture', 'confirm': True})
                self.assertTrue(answer['isError'], (command, extra))
                self.assertEqual(body(answer)['reason'], 'send_flag_refused_via_mcp')
            run.assert_not_called()

    def test_grouped_cli_to_execute_cli_allows_reads_and_flag_like_text_values(self):
        completed = subprocess.CompletedProcess([], 0, json.dumps({'ok': True}), '')
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP.os.path, 'isfile', return_value=True), \
             patch.object(MCP.subprocess, 'run', return_value=completed) as run:
            reads = MCP.grouped_cli({'program': 'inquiry', 'command': 'list',
                                     'account': 'fixture'})
            text = MCP.grouped_cli({'program': 'inquiry', 'command': 'reply',
                                    'args': ['--text', '--yes, please'], 'account': 'fixture',
                                    'confirm': True})
            self.assertFalse(reads['isError'])
            self.assertFalse(text['isError'])
            self.assertEqual(run.call_count, 2)
            self.assertIn('--yes, please', run.call_args_list[1].args[0])
            self.assertEqual(run.call_args_list[1].args[0][-1], '--dry-run')

    def test_flag_like_message_values_are_data_but_option_spellings_are_guarded(self):
        self.assertFalse(MCP.has_send_flag(['reply', '--text', '--yes, please']))
        self.assertFalse(MCP.has_send_flag(['reply', '--text=--send this quotation']))
        self.assertFalse(MCP.has_send_flag(['reply', '--text', '--confirm-token']))
        for tokens in (['products', 'hide', '-y'], ['products', 'hide', '--ye'],
                       ['reply', '--no-dry-run'], ['reply', '--dry-run=false']):
            self.assertTrue(MCP.has_send_flag(tokens), tokens)

    def test_inquiry_unblock_is_never_reachable_through_mcp(self):
        with patch.object(MCP, 'started') as started:
            for command in ('unblock', 'inquiry unblock', 'unblock --key fixture',
                            'inquiry unblock --key fixture'):
                answer = MCP.grouped_cli({'program': 'inquiry', 'command': command,
                                          'args': ['--reason', 'fixture'], 'account': 'fixture', 'confirm': True})
                self.assertTrue(answer['isError'])
                self.assertEqual(body(answer)['reason'], 'inquiry_unblock_refused_via_mcp')
            started.assert_not_called()

    def test_command_tokens_determine_write_status_and_safe_read_still_executes(self):
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP.os.path, 'isfile', return_value=True), \
             patch.object(MCP, 'started', return_value=('job', MCP.result({'ok': True}))) as started:
            refused = MCP.grouped_cli({'program': 'inquiry', 'command': 'reply --text preview',
                                       'account': 'fixture', 'confirm': False})
            self.assertEqual(body(refused)['reason'], 'confirm_true_required')
            read = MCP.grouped_cli({'program': 'data', 'command': 'store summary',
                                    'account': 'fixture', 'confirm': False})
            self.assertFalse(read['isError'])
            dry_run = MCP.grouped_cli({'program': 'inquiry', 'command': 'reply --dry-run',
                                       'account': 'fixture', 'confirm': True})
            self.assertFalse(dry_run['isError'])
            self.assertEqual(started.call_count, 2)

    def test_ads_backups_stays_a_read_without_confirm(self):
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP.os.path, 'isfile', return_value=True), \
             patch.object(MCP, 'started', return_value=('job', MCP.result({'ok': True}))) as started:
            answer = MCP.grouped_cli({'program': 'ads', 'command': 'backups',
                                      'account': 'fixture', 'confirm': False})
            self.assertFalse(answer['isError'])
            self.assertNotIn('--yes', started.call_args.args[1])


class SellerTasks(unittest.TestCase):
    week = {'account': 'fixture', 'start': '2026-01-04', 'end': '2026-01-10'}

    def test_onboarding_uses_only_certification_read_and_guidance_uses_no_cli(self):
        fixture = {'certifications_list': [{'certStatus': 'fixture-status', 'certExistStatus': 'fixture-exists'}]}
        with patch.object(MCP, 'read', return_value=MCP.result({'data': fixture})) as read:
            self.assertEqual(body(tool('seller_onboarding_status', account='fixture'))['data'], fixture)
            read.assert_called_once_with({'command': 'certifications list', 'account': 'fixture'})
        with patch.object(MCP, 'cli_argv') as cli:
            guidance = body(tool('seller_onboarding_guidance'))
            self.assertTrue(guidance['success'])
            self.assertEqual(guidance['skill_uri'], 'skill://seller-onboarding/SKILL.md')
            self.assertIn('Compliance 管理', guidance['guidance'])
            cli.assert_not_called()

    def test_ads_uses_only_ads_report_for_the_given_week(self):
        with patch.object(MCP, 'read', return_value=MCP.result({'state': 'running', 'job_id': 'aaaaaaaaaaaa'})) as read:
            self.assertEqual(body(tool('seller_weekly_ads', **self.week))['state'], 'running')
            read.assert_called_once_with({'command': 'ads report', **self.week}, require_full_week=True)

    def test_ads_accepts_any_consecutive_seven_days_and_preserves_dates(self):
        monday_week = {'account': 'fixture', 'start': '2026-11-30', 'end': '2026-12-06'}
        with patch.object(MCP, 'read', return_value=MCP.result({'state': 'running', 'job_id': 'aaaaaaaaaaaa'})) as read:
            self.assertEqual(body(tool('seller_weekly_ads', **monday_week))['state'], 'running')
            read.assert_called_once_with({'command': 'ads report', **monday_week}, require_full_week=True)

    def test_clipped_ads_week_is_an_error_that_preserves_rows_inline_and_on_disk(self):
        fixture = {'account_day': [{'date': self.week['start'], 'clicks': 4}]}
        proc = subprocess.CompletedProcess([], 0, json.dumps(fixture), "注：结束日期已被截断，因为尚未计算。")
        self.addCleanup(MCP.JOBS.clear)
        with tempfile.TemporaryDirectory() as runs, \
             patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP, 'RUNS', runs), \
             patch.object(MCP.subprocess, 'run', return_value=proc):
            for limit in (MCP.INLINE_LIMIT, 1):
                with self.subTest(inline_limit=limit), patch.object(MCP, 'INLINE_LIMIT', limit):
                    answer = tool('seller_weekly_ads', **self.week)
                    contents = body(answer)
                    self.assertTrue(answer['isError'])
                    self.assertEqual(contents['state'], 'done')
                    self.assertFalse(contents['success'])
                    self.assertEqual(contents['reason'], 'period_clipped')
                    saved = json.loads((Path(runs) / (contents['job_id'] + '.json')).read_text(encoding='utf-8'))
                    self.assertEqual(saved['data'], fixture)
                    self.assertEqual(saved['reason'], 'period_clipped')
                    if limit == 1:
                        self.assertEqual(contents['result_file'], str(Path(runs) / (contents['job_id'] + '.json')))
                    else:
                        self.assertEqual(contents['data'], fixture)

    def test_missing_date_metadata_is_primary_full_week_failure_signal(self):
        fixture = {'account_day': [], 'missing_dates': ['2026-01-10'], 'incomplete': True,
                   'reason': 'partial_period'}
        proc = subprocess.CompletedProcess([], 0, json.dumps(fixture), '')
        with patch.object(MCP.subprocess, 'run', return_value=proc):
            out = MCP.execute_cli(['node', str(PATH)], require_full_week=True)
        self.assertFalse(out['success'])
        self.assertTrue(out['incomplete'])
        self.assertEqual(out['reason'], 'partial_period')

    def test_tasks_refuse_extra_missing_and_malformed_arguments_before_cli_lookup(self):
        with patch.object(MCP, 'cli_argv') as cli:
            self.assertEqual(body(tool('seller_onboarding_status'))['reason'], 'bad_arguments')
            self.assertEqual(body(tool('seller_onboarding_status', account='fixture', confirm=True))['reason'],
                             'bad_arguments')
            self.assertEqual(body(tool('seller_weekly_ads', **dict(self.week, account='--yes')))['reason'],
                             'account_refused')
            for end in ('2026-1-10', '2026-01-11', '2026-01-01', '2026-02-30'):
                for name in ('seller_weekly_ads', 'seller_weekly_report'):
                    self.assertEqual(body(tool(name, **dict(self.week, end=end)))['reason'],
                                     'seven_day_range_required')
            cli.assert_not_called()

    def test_report_refuses_a_missing_allowlist_source(self):
        with patch.object(MCP, 'read_commands', return_value={'ads report', 'inquiries stats'}), \
             patch.object(MCP, 'cli_argv') as cli:
            answer = tool('seller_weekly_report', **self.week)
            self.assertTrue(answer['isError'])
            self.assertEqual(body(answer)['reason'], 'not_a_read_command')
            cli.assert_not_called()

    def test_report_runs_the_fixed_sources_and_keeps_partial_failures(self):
        ads = [{'date': '2026-01-04', 'clicks': 0}]
        responses = [
            {'success': True, 'rc': 0, 'data': {'account_day': ads, 'campaign_day': []}, 'stderr': ''},
            {'success': False, 'rc': 5, 'data': {'store_summary': []}},
            {'success': True, 'rc': 0, 'data': {'inquiry_stats': []}, 'stderr': ''},
        ]
        with tempfile.TemporaryDirectory() as runs, \
             patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP, 'RUNS', runs), \
             patch.object(MCP, 'execute_cli', side_effect=responses) as run:
            try:
                answer = tool('seller_weekly_report', **self.week)
                contents = body(answer)
                self.assertEqual(contents['state'], 'done')
                self.assertTrue(answer['isError'])
                self.assertEqual(contents['data']['requested_period'], {'start': self.week['start'], 'end': self.week['end']})
                self.assertEqual(contents['data']['sections'], {
                    'account_day': {'source': 'ads report', 'success': True, 'rc': 0, 'rows': ads,
                                    'account_spend_basis': 'campaign_day sum (account tables overlap by source_table)',
                                    'campaign_day': []},
                    'store_summary': {'source': 'store summary', 'success': False, 'rc': 5,
                                      'rows': None, 'reason': 'read_failed'},
                    'inquiry_stats': {'source': 'inquiries stats', 'success': True, 'rc': 0, 'rows': []},
                })
                flags = ['--account', 'fixture', '--transport', 'api', '--json',
                         '--start', self.week['start'], '--end', self.week['end']]
                self.assertEqual(run.call_args_list, [
                    call(['node', str(PATH), 'ads', 'report', *flags]),
                    call(['node', str(PATH), 'store', 'summary', *flags]),
                    call(['node', str(PATH), 'inquiries', 'stats', *flags]),
                ])
                self.assertEqual(body(tool('seller_central_result', job_id=contents['job_id'])), contents)
            finally:
                MCP.JOBS.clear()

    def test_report_passes_a_monday_to_sunday_period_to_every_source(self):
        monday_week = {'account': 'fixture', 'start': '2026-11-30', 'end': '2026-12-06'}
        response = {'success': True, 'rc': 0, 'data': {}, 'stderr': ''}
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP, 'start_job', return_value=('job', MCP.result({'state': 'running'}))) as start:
            self.assertEqual(body(tool('seller_weekly_report', **monday_week))['state'], 'running')
            start.assert_called_once_with(unittest.mock.ANY, 'seller_weekly_report', MCP.weekly_report,
                                          'node', str(PATH), 'fixture', '2026-11-30', '2026-12-06')
        with patch.object(MCP, 'execute_cli', return_value=response) as run:
            MCP.weekly_report('node', str(PATH), **monday_week)
        flags = ['--account', 'fixture', '--transport', 'api', '--json',
                 '--start', '2026-11-30', '--end', '2026-12-06']
        self.assertEqual(run.call_args_list, [
            call(['node', str(PATH), 'ads', 'report', *flags]),
            call(['node', str(PATH), 'store', 'summary', *flags]),
            call(['node', str(PATH), 'inquiries', 'stats', *flags]),
        ])

    def test_report_distinguishes_a_clipped_period_from_a_missing_table(self):
        responses = [
            {'success': True, 'rc': 0, 'data': {'account_day': []}, 'stderr': "注意：尚未统计"},
            {'success': True, 'rc': 0, 'data': {}, 'stderr': ''},
            {'success': True, 'rc': 0, 'data': {'inquiry_stats': []}, 'stderr': ''},
        ]
        with patch.object(MCP, 'execute_cli', side_effect=responses):
            out = MCP.weekly_report('node', 'fixture.mjs', **self.week)
        self.assertFalse(out['success'])
        self.assertEqual(out['data']['sections']['account_day']['reason'], 'period_clipped')
        self.assertEqual(out['data']['sections']['store_summary']['reason'], 'missing_table')

    def test_report_preserves_zero_notices_and_marks_rc3_incomplete(self):
        responses = [
            {'success': True, 'rc': 0, 'data': {'account_day': [], 'campaign_day': []},
             'stderr': "说明：广告日表第0行本期——无广告记录"},
            {'success': False, 'rc': 3, 'data': {'store_summary': []}, 'stderr': ''},
            {'success': True, 'rc': 0, 'data': {'inquiry_stats': []},
             'stderr': "信息：广告费/点击0"},
        ]
        with patch.object(MCP, 'execute_cli', side_effect=responses):
            out = MCP.weekly_report('node', 'fixture.mjs', **self.week)
        self.assertEqual(out['data']['sections']['account_day']['notices'],
                         ["说明：广告日表第0行本期——无广告记录"])
        self.assertEqual(out['data']['sections']['inquiry_stats']['notices'], ["信息：广告费/点击0"])
        self.assertEqual(out['data']['sections']['store_summary']['reason'], 'incomplete_or_auth')

    def test_consecutive_seven_days_are_allowed_regardless_of_weekday(self):
        with patch.object(MCP, 'cli_argv', return_value=('node', str(PATH))), \
             patch.object(MCP, 'start_job', return_value=('job', MCP.result({'state': 'running'}))) as start:
            answer = tool('seller_weekly_report', account='fixture', start='2026-01-05', end='2026-01-11')
            self.assertEqual(body(answer)['state'], 'running')
            start.assert_called_once()

    def test_sunday_to_saturday_preset_range_remains_allowed(self):
        sunday_week = {'account': 'fixture', 'start': '2026-11-29', 'end': '2026-12-05'}
        with patch.object(MCP, 'read', return_value=MCP.result({'state': 'running'})) as read:
            self.assertEqual(body(tool('seller_weekly_ads', **sunday_week))['state'], 'running')
            read.assert_called_once_with({'command': 'ads report', **sunday_week}, require_full_week=True)

    def test_six_and_eight_day_ranges_are_rejected(self):
        with patch.object(MCP, 'cli_argv') as cli:
            for end in ('2026-12-05', '2026-12-07'):
                for name in ('seller_weekly_ads', 'seller_weekly_report'):
                    with self.subTest(name=name, end=end):
                        answer = tool(name, account='fixture', start='2026-11-30', end=end)
                        self.assertEqual(body(answer)['reason'], 'seven_day_range_required')
            cli.assert_not_called()

    def test_campaign_task_joins_allowlisted_reads_by_campaign_id(self):
        responses = [
            {'success': True, 'rc': 0, 'data': {'campaigns': [{'campaign_id': 'c1', 'title': 'fixture'}]}, 'stderr': ''},
            {'success': True, 'rc': 0, 'data': {'campaign_day': [{'campaign_id': 'c1', 'clicks': 2}]}, 'stderr': ''},
        ]
        with patch.object(MCP, 'execute_cli', side_effect=responses):
            out = MCP.campaign_report('node', 'fixture.mjs', 'fixture', '2026-01-01', '2026-01-31')
        self.assertTrue(out['success'])
        self.assertEqual(out['data']['campaigns'][0]['campaign_day'][0]['clicks'], 2)
        self.assertEqual(out['data']['sources'], ['ads campaigns', 'ads report'])

    def test_campaign_without_daily_rows_has_unknown_spend(self):
        responses = [
            {'success': True, 'rc': 0, 'data': {'campaigns': [{'campaign_id': 'c1'}]}, 'stderr': ''},
            {'success': True, 'rc': 0, 'data': {'campaign_day': []}, 'stderr': ''},
        ]
        with patch.object(MCP, 'execute_cli', side_effect=responses):
            out = MCP.campaign_report('node', 'fixture.mjs', 'fixture', '2026-01-01', '2026-01-07')
        campaign = out['data']['campaigns'][0]
        self.assertIsNone(campaign['period_spend'])
        self.assertEqual(campaign['period_spend_reason'], 'no_raw_rows')

    def test_campaign_spend_is_currency_safe_and_timeout_is_preserved(self):
        responses = [
            {'success': True, 'rc': 0, 'data': {'campaigns': [{'campaign_id': 'c1'}]}, 'stderr': ''},
            {'success': True, 'rc': 0, 'data': {'campaign_day': [
                {'campaign_id': 'c1', 'spend': 10, 'spend_currency': 'USD'},
                {'campaign_id': 'c1', 'spend': 20, 'spend_currency': 'CNY'},
                {'campaign_id': 'c1', 'spend': None, 'spend_currency': ''}]}, 'stderr': ''},
        ]
        with patch.object(MCP, 'execute_cli', side_effect=responses):
            campaign = MCP.campaign_report('node', 'fixture', 'fixture', '2026-01-01', '2026-01-07')['data']['campaigns'][0]
        self.assertIsNone(campaign['period_spend'])
        self.assertEqual(campaign['period_spend_by_currency'], {'CNY': 20, 'USD': 10})
        self.assertEqual(campaign['period_spend_unknown_currency_rows'], 1)
        self.assertEqual(campaign['period_spend_missing_cost_rows'], 0)
        timeout = {'success': False, 'rc': 124, 'reason': 'timeout', 'stderr': 'fixture timeout', 'data': None}
        with patch.object(MCP, 'execute_cli', side_effect=[timeout, timeout]):
            out = MCP.campaign_report('node', 'fixture', 'fixture', '2026-01-01', '2026-01-07')
        self.assertEqual(out['data']['source_failures']['ads report'], {
            'success': False, 'rc': 124, 'reason': 'timeout', 'stderr': 'fixture timeout'})

    def test_rc3_reason_distinguishes_auth_range_and_unknown(self):
        for stderr, expected in [('{"auth_reason":"session_expired"}', 'auth_failed'),
                                 ('range tables short of totalRows: 1', 'incomplete'),
                                 ('{"rangeIncomplete" :  true}', 'incomplete'),
                                 ("在没有 --login 的情况下重新运行", 'incomplete_or_auth'),
                                 ('date range is fixture', 'incomplete_or_auth')]:
            failed = {'success': False, 'rc': 3, 'data': {'account_day': []}, 'stderr': stderr}
            if expected == 'auth_failed':
                failed.update(MCP.auth_failure(stderr, 3))
            ok = {'success': True, 'rc': 0, 'data': {}, 'stderr': ''}
            with patch.object(MCP, 'execute_cli', side_effect=[failed, ok, ok]):
                section = MCP.weekly_report('node', 'fixture', **self.week)['data']['sections']['account_day']
            self.assertEqual(section['reason'], expected)
            if expected == 'auth_failed':
                self.assertEqual(section['auth_reason'], 'session_expired')

    def test_rc3_rejects_unstructured_auth_reasons_without_forwarding_them(self):
        for value in (['session_expired'], {'reason': 'session_expired'}, 3, None,
                      'cookie_expired', 'Bad Reason!'):
            failed = {'success': False, 'rc': 3, 'data': {'account_day': []},
                      'stderr': json.dumps({'auth_reason': value})}
            ok = {'success': True, 'rc': 0, 'data': {}, 'stderr': ''}
            with self.subTest(value=value), patch.object(MCP, 'execute_cli', side_effect=[failed, ok, ok]):
                section = MCP.weekly_report('node', 'fixture', **self.week)['data']['sections']['account_day']
            self.assertEqual(section['reason'], 'incomplete_or_auth')
            self.assertNotIn('auth_reason', section)

    def test_missing_cost_is_structured_and_stderr_secrets_are_redacted(self):
        responses = [
            {'success': False, 'rc': 3, 'reason': 'fixture', 'data': {'campaigns': []},
             'stderr': r'C:\Users\alice\dump token=abc cookie = yummy secret=hush'},
            {'success': True, 'rc': 0, 'data': {'campaign_day': [
                {'campaign_id': 'c1', 'spend': 10, 'spend_currency': 'USD'},
                {'campaign_id': 'c1', 'spend': None, 'cost_reason': 'missing_cost'}]}, 'stderr': ''},
        ]
        with patch.object(MCP, 'execute_cli', side_effect=responses):
            out = MCP.campaign_report('node', 'fixture', 'fixture', '2026-01-01', '2026-01-07')
        campaign = next(row for row in out['data']['campaigns'] if row['campaign_id'] == 'c1')
        self.assertIsNone(campaign['period_spend'])
        self.assertEqual(campaign['period_spend_missing_cost_rows'], 1)
        stderr = out['data']['source_failures']['ads campaigns']['stderr']
        self.assertNotIn('alice', stderr)
        for secret in ('abc', 'yummy', 'hush'):
            self.assertNotIn(secret, stderr)


class JobFailures(unittest.TestCase):
    fixture_message = 'fixture exception text'
    job = 'bbbbbbbbbbbb'

    def assert_done_failure(self, response, reason):
        contents = body(response)
        self.assertTrue(response['isError'])
        self.assertEqual(contents['state'], 'done')
        self.assertFalse(contents['success'])
        self.assertEqual(contents['reason'], reason)
        self.assertNotIn('result_file', contents)
        self.assertNotIn(self.fixture_message, json.dumps(response))

    def test_operation_exception_completes_and_can_be_polled(self):
        def fail():
            raise RuntimeError(self.fixture_message)

        self.addCleanup(MCP.JOBS.clear)
        with tempfile.TemporaryDirectory() as runs, patch.object(MCP, 'RUNS', runs), patch.object(MCP, 'WAIT', 2):
            _, answer = MCP.start_job(self.job, 'fixture', fail)
            self.assert_done_failure(answer, 'RuntimeError')
            self.assertEqual(tool('seller_central_result', job_id=self.job), answer)
            saved = (Path(runs) / (self.job + '.json')).read_text(encoding='utf-8')
            self.assertEqual(json.loads(saved), body(answer))
            self.assertNotIn(self.fixture_message, saved)

    def test_result_persistence_exception_completes_without_a_partial_file(self):
        self.addCleanup(MCP.JOBS.clear)
        with tempfile.TemporaryDirectory() as runs, patch.object(MCP, 'RUNS', runs), patch.object(MCP, 'WAIT', 2), \
             patch.object(MCP.json, 'dump', side_effect=RuntimeError(self.fixture_message)):
            _, answer = MCP.start_job(self.job, 'fixture', lambda: {'success': True, 'data': ['fixture']})
            self.assert_done_failure(answer, 'RuntimeError')
            self.assertEqual(tool('seller_central_result', job_id=self.job), answer)
            self.assertEqual(list(Path(runs).iterdir()), [])

    def test_small_result_stays_inline_on_file_write_error(self):
        self.addCleanup(MCP.JOBS.clear)
        result = {'success': True, 'rc': 0, 'data': ['fixture']}
        with tempfile.TemporaryDirectory() as runs, patch.object(MCP, 'RUNS', runs), patch.object(MCP, 'WAIT', 2), \
             patch.object(MCP.os, 'replace', side_effect=PermissionError(self.fixture_message)):
            _, answer = MCP.start_job(self.job, 'fixture', lambda: result)
            contents = body(answer)
            self.assertFalse(answer['isError'])
            self.assertEqual(contents['state'], 'done')
            self.assertEqual({key: contents[key] for key in result}, result)
            self.assertNotIn('reason', contents)
            self.assertNotIn('result_file', contents)
            self.assertNotIn(self.fixture_message, json.dumps(answer))
            self.assertEqual(tool('seller_central_result', job_id=self.job), answer)
            self.assertEqual(list(Path(runs).iterdir()), [])

    def test_large_result_reports_file_write_error_without_a_file_reference(self):
        self.addCleanup(MCP.JOBS.clear)
        with tempfile.TemporaryDirectory() as runs, patch.object(MCP, 'RUNS', runs), patch.object(MCP, 'WAIT', 2), \
             patch.object(MCP, 'INLINE_LIMIT', 1), \
             patch.object(MCP.os, 'replace', side_effect=PermissionError(self.fixture_message)):
            _, answer = MCP.start_job(self.job, 'fixture', lambda: {'success': True, 'rc': 0, 'data': ['fixture']})
            self.assert_done_failure(answer, 'runs_file_failed')
            self.assertIsNone(body(answer)['rc'])
            self.assertEqual(tool('seller_central_result', job_id=self.job), answer)
            self.assertEqual(list(Path(runs).iterdir()), [])


class SkillsOverMcp(unittest.TestCase):
    def test_skill_discovery_get_and_read_over_stdio(self):
        skill_names = ('seller-onboarding', 'seller-weekly-ads', 'seller-weekly-report', 'seller-weekly-brief', 'seller-inquiry')
        uris = [f'skill://{name}/SKILL.md' for name in skill_names]
        requests = [
            ('initialize', {'protocolVersion': '2025-06-18'}),
            ('skills/list', {}),
            ('resources/list', {}),
            *((method, {'uri': uri}) for uri in uris for method in ('skills/get', 'resources/read')),
            ('skills/get', {'uri': 'skill://seller-onboarding'}),
            ('resources/read', {'uri': 'skill://seller-onboarding/../commands.json'}),
            ('resources/read', {'uri': []}),
        ]
        proc = subprocess.run(
            [sys.executable, str(PATH)], check=True, text=True, capture_output=True, timeout=10,
            input=''.join(json.dumps({'jsonrpc': '2.0', 'id': i, 'method': method, 'params': params}) + '\n'
                          for i, (method, params) in enumerate(requests)),
        )
        answers = [json.loads(line) for line in proc.stdout.splitlines()]
        self.assertEqual([answer['id'] for answer in answers], list(range(len(requests))))
        self.assertEqual(answers[0]['result']['capabilities'],
                         {'tools': {}, 'resources': {}, 'extensions': {'io.modelcontextprotocol/skills': {}}})
        skills = answers[1]['result']['skills']
        self.assertEqual([entry['uri'] for entry in skills], uris)
        self.assertEqual([entry['uri'] for entry in answers[2]['result']['resources']], uris)
        for i, (name, uri, entry) in enumerate(zip(skill_names, uris, skills)):
            self.assertEqual(answers[3 + 2 * i]['result']['skill'], entry)
            content, = answers[4 + 2 * i]['result']['contents']
            self.assertEqual(content['uri'], uri)
            self.assertEqual(content['mimeType'], 'text/markdown')
            raw = (PATH.parents[2] / 'skills' / name / 'SKILL.md').read_bytes()
            self.assertEqual(content['text'].encode('utf-8'), raw)
            head = content['text'].split('---', 2)[1].strip().splitlines()
            self.assertEqual(entry['frontmatter'], {key: json.loads(value) for key, value in
                                                    (line.split(': ', 1) for line in head)})
            self.assertEqual(set(entry['frontmatter']), {'name', 'description'})
            self.assertEqual(entry['frontmatter']['name'], name)
            self.assertEqual(entry['resources'], [{'uri': uri, 'digest': 'sha256:' + sha256(raw).hexdigest(),
                                                   'size': len(raw)}])
            self.assertNotRegex(content['text'], r'(?m)^\s*(allowed-tools|hooks|model):|!\x60|(^|\s)@[\w./-]+')
        self.assertEqual([answer['error']['code'] for answer in answers[-3:]], [-32602] * 3)


if __name__ == '__main__':
    unittest.main()
