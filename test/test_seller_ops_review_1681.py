import json, os, tempfile, unittest
from pathlib import Path
from seller_ops.service import OpsError, SellerOps, call
from seller_ops.flows import validate
from seller_ops.mcp_tools import definitions
from test.seller_ops_test_utils import symlinks_supported

class Review1681(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        os.environ['SELLER_OPS_HOME']=self.tmp.name
        self.s=SellerOps('co'); self.addCleanup(self.s.close); self.s.company_init()
    def test_sales_watch_rejects_commands_outside_and_symlink(self):
        if not symlinks_supported():
            self.skipTest("symbolic links are not permitted for this user")
        outside=Path(self.tmp.name)/'outside.json'; outside.write_text('[]')
        inbox=Path(self.tmp.name)/'co'/'inbox'; inbox.mkdir()
        link=inbox/'escape.json'; link.symlink_to(outside)
        for value in ('echo owned; id', str(outside), str(link)):
            with self.assertRaises(OpsError): self.s.sales_watch(value)
    def test_file_roots_and_ads_report_never_returns_source(self):
        outside=Path(self.tmp.name)/'account.json'; outside.write_text(json.dumps({'secret':'private'}))
        with self.assertRaises(OpsError): self.s.ads_report(str(outside))
        imports=Path(self.tmp.name)/'co'/'imports'; imports.mkdir()
        report=imports/'report.json'; report.write_text(json.dumps({'campaigns':[{'id':'c1','secret':'private'}]}))
        result=self.s.ads_report(str(report))
        self.assertNotIn('private', json.dumps(result)); self.assertEqual(result['campaign_ids'], ['c1'])
    def test_notify_schema_rejects_additional_message(self):
        schema=next(x['inputSchema'] for x in definitions() if x['name']=='notify_send')
        self.assertFalse(schema['additionalProperties']); self.assertNotIn('message', schema['properties'])
    def test_full_flow_cycle(self):
        flow={'steps':[{'id':'a','kind':'condition','config':{'then':'b'}},{'id':'b','kind':'assign','config':{}}]}
        flow['steps'][0]['config']['then']='a'
        self.assertFalse(validate(flow)['valid'])
    def test_read_does_not_create_company(self):
        result=call('company_get', {'company_id':'missing'}, {'access':'read','tool_name':'setup_company_get','area':'setup'})
        self.assertFalse(result['ok']); self.assertFalse((Path(self.tmp.name)/'missing').exists())
