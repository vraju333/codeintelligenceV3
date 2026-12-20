import json
import pathlib
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlsplit,parse_qs
from performance_benchmark import PROFILES, summarize, run_request, percentile95, summarize_runs, save_report

class MockHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        params=parse_qs(urlsplit(self.path).query)
        if self.path.startswith('/timeout'):
            self.send_error(504)
            return
        payload={
            'project':params['project_path'][0], 'question':params['question'][0],
            'intent':'current_attribute','retrieval_dsl':{'target':'max_active_runs','owner':'DAG'},
            'source_evidence':{'status':'FOUND','search_complete':True,'references':[{
                'path':'dag.py','owner':'DAG','line':2,'reference_kind':'DECLARATION','expression':'max_active_runs: int = 16'}]}
        }
        raw=json.dumps(payload).encode()
        self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
    def log_message(self,*a): pass

class BenchmarkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),MockHandler)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
        cls.endpoint=f'http://127.0.0.1:{cls.server.server_port}'
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join()
    def test_http_and_repeat_identity(self):
        project,cases=PROFILES['airflow']
        case=cases[0]
        r=[run_request(self.endpoint+'/ask',project,case,i,2) for i in (1,2)]
        self.assertEqual([x['outcome'] for x in r],['OK','OK'])
        self.assertEqual(r[0]['signature'],r[1]['signature'])
        self.assertTrue(summarize_runs(r,[case])[0]['repeat_evidence_consistent'])
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d);save_report(p,r,{'cases':summarize_runs(r,[case])})
            self.assertEqual(len(json.loads((p/'report.json').read_text())['requests']),2)
            self.assertTrue((p/'requests.csv').is_file())
    def test_gateway_timeout(self):
        p,c=PROFILES['airflow']
        r=run_request(self.endpoint+'/timeout',p,c[0],1,2)
        self.assertEqual((r['outcome'],r['http_status']),('FAIL',504))
    def test_incomplete_status_not_lost(self):
        _,cases=PROFILES['airflow'];c=cases[4]
        payload={'question':c[1],'intent':'symbol','history':{'status':'FOUND','total_commits':2,'assignment_search_complete':False}}
        self.assertEqual(summarize(payload,c)['outcome'],'OK_PARTIAL')
        payload['intent']='historical_topic'
        self.assertEqual(summarize(payload,c)['outcome'],'FAIL')
    def test_no_fake_percentile(self):
        self.assertIsNone(percentile95([1,2,3]))
        self.assertEqual(percentile95(list(range(1,21))),19)
    def test_negative_case(self):
        _,cases=PROFILES['airflow'];c=cases[-1]
        d={'question':c[1],'intent':'symbol_impact','source_evidence':{'status':'NOT_FOUND'},'history':{'status':'NOT_FOUND','total_commits':0}}
        self.assertEqual(summarize(d,c)['outcome'],'OK')
        d['source_evidence']['references']=[{'path':'false.py'}]
        self.assertEqual(summarize(d,c)['outcome'],'FAIL')

if __name__=='__main__': unittest.main()
