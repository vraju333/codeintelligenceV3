"""Automated regression coverage runnable without DB, network or pytest.
Optional real fixture: CI_ACCEPTANCE_REPO points at the Organization Details repo.
"""
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from services.agent.python_ask_dsl import compile_query, row_match
from services.agent.python_intent import validate, classify
from services.agent.traceability import parse_question
from services.agent.jira_range import compare_jiras
from services.agent.source_snapshot import attach_diffs
from services.agent.change_classification import enrich_page
from services.agent.code_evidence_queries import source_references
from services.agent.scoped_history import ScopedHistory
from services.agent.python_operation_evidence import operation_evidence
from services.knowledge.business_trace import mapping_gaps, scoped_business_rows, topic_keys
from services.knowledge.cross_source_relevance import row_data, ticket_keys
from services.knowledge.implementation_gap import compare_sources


def doc(name, content, project='p'):
    return dict(project=project,document=name,version='v1',chunk=0,content=content)


def row(name, **values):
    return doc(name,'Worksheet: Sheet; Row: 2\n'+json.dumps(values))


class BusinessTests(unittest.TestCase):
    def setUp(self):
        self.docs=[
            doc('R1','REQ-1 | Address normalization (APP-1)\nNormalize primary address.'),
            doc('R2','REQ-2 | Address validation (APP-2)\nReject malformed secondary addresses.'),
            doc('R3','REQ-3 | Postal code (APP-3)\nSix digits only.'),
            row('M1',**{'Mapping ID':'M1','Source attribute':'primaryAddress','Target attribute':'primary_address','Mandatory':'Yes','Transformation / constraint':'Normalize','JIRA':'APP-1'}),
            row('M2',**{'Mapping ID':'M2','Source attribute':'secondaryAddress','Target attribute':'secondary_address','Mandatory':'Unconfirmed','Transformation / constraint':'Transformation to verify','JIRA':'APP-2'}),
            row('M3',**{'Mapping ID':'M3','Source attribute':'postalCode','Target attribute':'postal_code','Mandatory':'Yes','Transformation / constraint':'Six digits','JIRA':'APP-3'}),
            row('T1',**{'Test ID':'T1','Scenario':'Missing primary','JIRA':'APP-1','Execution status':'Not executed'}),
            row('T2',**{'Test ID':'T2','Scenario':'Malformed secondary','JIRA':'APP-2','Execution status':'Not executed'}),
            row('T3',**{'Test ID':'T3','Scenario':'ZIP length','JIRA':'APP-3','Execution status':'Not executed'}),
            doc('other','Worksheet: Sheet\n'+json.dumps({'Test ID':'T99','Scenario':'Address validation','JIRA':'APP-2'}),project='other')
        ]
    def retrieve(self,source,target):
        return scoped_business_rows('p',source,target,self.docs)
    def test_broad_mapping(self):
        self.assertEqual([x['document'] for x in self.retrieve('MAPPING','address')],['M1','M2'])
    def test_compound_mapping(self):
        self.assertEqual([x['document'] for x in self.retrieve('MAPPING','primaryAddress')],['M1'])
        self.assertIsNone(row_match({'Mapping ID':'x','Source attribute':'primaryAddressAlias'},'primaryAddress','MAPPING'))
    def test_qa_capability(self):
        result=self.retrieve('QA','address validation')
        self.assertEqual([x['document'] for x in result],['T1','T2'])
        self.assertTrue(all(not x['execution_verified'] and row_data(x)['Execution status']=='Not executed' for x in result))
    def test_exact_ticket(self):
        self.assertEqual([x['document'] for x in self.retrieve('QA','APP-3')],['T3'])
        self.assertEqual([x['document'] for x in self.retrieve('MAPPING','APP-3')],['M3'])
    def test_missing_scope(self):
        self.assertEqual(self.retrieve('QA','customer_id'),[])
        self.assertEqual(self.retrieve('MAPPING','customer_id'),[])
    def test_mapping_gap(self):
        result=mapping_gaps(self.retrieve('MAPPING','address'))
        self.assertEqual(result['checked_rows'],2)
        self.assertEqual([x['mapping_id'] for x in result['findings']],['M2'])
        self.assertEqual({x['field'] for x in result['findings'][0]['fields']},{'Mandatory','Transformation / constraint'})
    def test_topic_jira_keys(self):
        self.assertEqual(topic_keys('address validation',self.docs),{'APP-1','APP-2'})
        self.assertEqual(ticket_keys(self.docs[0]),{'APP-1'})
    def test_conflicting_ticket_does_not_promote_qa(self):
        rows=[dict(jira_id='APP-3',title='address retrieval',requirement='Address retrieval')]
        self.assertEqual([x['document'] for x in scoped_business_rows('p','QA','address retrieval',self.docs,rows)],[])
    def test_configuration_gap_still_detected(self):
        checks=compare_sources([{'jira_id':'APP-1','requirement':'Reject domains alpha.example and beta.example.'}],{'settings.py':'BLOCKED_DOMAINS={"alpha.example"}\nif domain in BLOCKED_DOMAINS: raise ValueError()'})
        self.assertEqual(checks[0]['missing'],['beta.example'])
        self.assertEqual(checks[0]['status'],'CONFIGURATION_GAP')


class IntentTests(unittest.TestCase):
    def test_wildcard_disallowed(self):
        with self.assertRaises(ValueError): validate(dict(intent='qa_test_cases',target='*'))
    def test_issue_grounding(self):
        self.assertEqual(validate(dict(intent='jira_details',target='app-1'),'Show details APP-1')[1],'APP-1')
        with self.assertRaises(ValueError): validate(dict(intent='jira_details',target='APP-2'),'Show details APP-1')
    def test_ticket_range_planner(self):
        question='Show commits between APP-1 and APP-2'
        with patch('services.agent.python_intent.classify',return_value=dict(intent='jira_comparison',target='APP-1,APP-2')):
            self.assertEqual(compile_query(question,parse_question(question)).intent,'jira_comparison')
    def test_existing_history_route(self):
        self.assertEqual(parse_question('Git commits related to APP-2 page 2'),('jira','APP-2',2))
        self.assertEqual(parse_question('Find historical changes to the item_code attribute'),('symbol','item_code',1))
    def test_llm_topic_and_qa(self):
        for intent in ('topic_jira_history','qa_test_cases','mapping_gap_analysis'):
            question='Please inspect related evidence'
            with patch('services.agent.python_intent.classify',return_value=dict(intent=intent,target='address validation')):
                self.assertEqual(compile_query(question,parse_question(question)).target,'address validation')
    def test_paginated_fallback(self):
        question='Show all business history for the address validation page 3'
        self.assertEqual(parse_question(question)[2],3)
    def test_llm_retry_invalid_wildcard(self):
        import sys,types,io
        settings=types.SimpleNamespace(LLM_PROVIDER='ollama',OLLAMA_BASE_URL='http://localhost',OLLAMA_MODEL='fake')
        def response(obj):
            return io.BytesIO(json.dumps({'message':{'content':json.dumps(obj)}}).encode())
        with patch.dict(sys.modules,{'config':types.SimpleNamespace(settings=settings)}),patch('urllib.request.urlopen',side_effect=[response(dict(intent='qa_test_cases',target='*')),response(dict(intent='qa_test_cases',target='address validation'))]) as call:
            self.assertEqual(classify('Show QA scenarios for address validation')['target'],'address validation')
            self.assertEqual(call.call_count,2)


class GitTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.repo=Path(self.tmp.name)
        self.git('init','-q')
        self.git('config','user.name','Test');self.git('config','user.email','test@example.com')
        self.write('class A:\n    value_code = 1\nclass B:\n    value_code = 9\n')
        self.root=self.commit('APP-1 Initial')
        self.write('class A:\n    value_code = 2\nclass B:\n    value_code = 9\n')
        self.start=self.commit('APP-1 Update A')
        self.write('class A:\n    value_code = 3\nclass B:\n    value_code = 9\n')
        self.middle=self.commit('APP-3 Intermediate')
        self.write('class A:\n    value_code = 4\nclass B:\n    value_code = 9\n')
        self.end=self.commit('APP-2 Final')
    def tearDown(self): self.tmp.cleanup()
    def git(self,*args): return subprocess.check_output(['git','-C',str(self.repo),*args],text=True,stderr=subprocess.DEVNULL).strip()
    def write(self,value): (self.repo/'model.py').write_text(value)
    def commit(self,msg):
        self.git('add','.');self.git('commit','-qm',msg);return self.git('rev-parse','HEAD')
    def test_range_exact_boundaries_and_actual_diff(self):
        r=compare_jiras(self.repo,'APP-1','APP-2')
        self.assertEqual(r['status'],'FOUND')
        self.assertEqual(r['comparison']['start']['sha'],self.start)
        self.assertEqual(r['comparison']['end']['sha'],self.end)
        self.assertEqual(r['total_commits'],2)
        self.assertEqual({c['sha'] for c in r['commits']},{self.middle,self.end})
        self.assertIn('-    value_code = 2',r['comparison']['diff'])
        self.assertIn('+    value_code = 4',r['comparison']['diff'])
        self.assertEqual(r['comparison']['ticket_commits']['APP-1']['count'],2)
        self.assertTrue(all(c['git_diffs'][0]['status']=='AVAILABLE' for c in r['commits']))
    def test_reverse_order(self):
        self.assertTrue(compare_jiras(self.repo,'APP-2','APP-1')['comparison']['reversed_order'])
    def test_missing_ticket_not_prefix_match(self):
        self.assertEqual(compare_jiras(self.repo,'APP-1','APP-20')['status'],'TICKET_COMMITS_NOT_FOUND')
    def test_branch_ambiguity(self):
        branch=self.git('branch','--show-current')
        self.git('checkout','-qb','feature',self.start)
        (self.repo/'feature.py').write_text('enabled=True\n');self.commit('APP-2 Feature')
        self.git('checkout',branch);self.git('merge','--no-ff','feature','-m','Merge feature')
        self.assertEqual(compare_jiras(self.repo,'APP-1','APP-2')['status'],'AMBIGUOUS_BOUNDARY')
    def test_root_classification(self):
        commit=dict(sha=self.root,matches=[dict(path='model.py',line='+    value_code = 1',hunk='@@ -0,0 +1,4 @@')])
        enrich_page(self.repo,[commit]);self.assertEqual(commit['change_classification'],'ROOT_SNAPSHOT_ADDITION')
    def test_class_scope_without_reindex(self):
        diff=self.git('show','--format=','--no-renames','--no-ext-diff','--unified=0',self.root,'--','model.py')
        hunk=next(x for x in diff.splitlines() if x.startswith('@@'))
        scope=ScopedHistory(self.repo,'A')
        self.assertTrue(scope.matches(self.root,'model.py',hunk,'+    value_code = 1'))
        self.assertFalse(scope.matches(self.root,'model.py',hunk,'+    value_code = 9'))
        self.assertTrue(scope.complete)
    def test_current_attribute_scope(self):
        result=source_references(self.repo,'valueCode','A')
        self.assertEqual(result['declaration_status'],'FOUND')
        self.assertTrue(all(x['owner']=='A' for x in result['references']))
        self.assertEqual(source_references(self.repo,'not_present')['status'],'NOT_FOUND')
    def test_jira_file_diff(self):
        c=dict(sha=self.end,files=[dict(path='model.py')]);attach_diffs(self.repo,[c])
        self.assertIn('+    value_code = 4',c['git_diffs'][0]['diff'])
    def test_operation_candidate(self):
        (self.repo/'api.py').write_text('from fastapi import APIRouter\nrouter=APIRouter(prefix="/items")\n@router.get("")\ndef read():\n return model.value_code\n')
        self.commit('APP-4 Route')
        e=operation_evidence(self.repo,source_references(self.repo,'value_code'))
        self.assertEqual([(x['method'],x['path']) for x in e['operations']],[('GET','/items')])


@unittest.skipUnless(os.environ.get('CI_ACCEPTANCE_REPO'),'Optional real Git fixture')
class OrganizationFixtureTests(unittest.TestCase):
    def test_real_jira_range(self):
        repo=os.environ['CI_ACCEPTANCE_REPO']
        r=compare_jiras(repo,'ORG-2','ORG-5')
        self.assertEqual(r['status'],'FOUND')
        self.assertGreater(r['total_commits'],0)
        self.assertIn('schemas/address_schema.py',r['comparison']['diff'])
    def test_real_scoped_field(self):
        r=source_references(os.environ['CI_ACCEPTANCE_REPO'],'organizationCode','Organization')
        self.assertEqual(r['declaration_status'],'FOUND')
        self.assertTrue(all(x['owner']=='Organization' for x in r['declarations']))


@unittest.skipUnless(os.environ.get('CI_EVIDENCE_DIR'),'Optional exported evidence fixture')
class OrganizationEvidenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        chunks, requirements = {}, {}
        for path in Path(os.environ['CI_EVIDENCE_DIR']).rglob('codeintelligence-evidence*.json'):
            data=json.loads(path.read_text(encoding='utf-8-sig'))
            cls.project=data['project']
            for item in data.get('business_evidence',[])+data.get('document_candidates',[]):
                chunks[item['document'],item['version'],item['chunk']]=item
            for item in data.get('requirements',[])+data.get('qa_requirements',[]):
                requirements[item['jira_id']]=item
        cls.chunks=list(chunks.values())
        cls.requirements=list(requirements.values())
    def ids(self,source,target):
        result=scoped_business_rows(self.project,source,target,self.chunks,self.requirements)
        key='Mapping ID' if source=='MAPPING' else 'Test ID'
        return {row_data(x)[key] for x in result}
    def test_email_mapping_actual_evidence(self):
        self.assertEqual(self.ids('MAPPING','email'),{'MAP-01','MAP-02','MAP-03','MAP-05','MAP-06'})
    def test_email_qa_actual_evidence(self):
        self.assertEqual(self.ids('QA','email validation'),{f'TC-{i:03d}' for i in (1,2,3,4,5,6,9,10,11,12,13,14,15)})
    def test_postal_ticket_and_absent_org_code(self):
        self.assertEqual(self.ids('QA','ORG-5'),{'TC-007','TC-008'})
        self.assertEqual(self.ids('QA','organization_code'),set())
        self.assertEqual(self.ids('MAPPING','organization_code'),set())
    def test_mapping_gap_actual_evidence(self):
        rows=scoped_business_rows(self.project,'MAPPING','email',self.chunks,self.requirements)
        self.assertEqual([x['mapping_id'] for x in mapping_gaps(rows)['findings']],['MAP-03'])
    @unittest.skipUnless(os.environ.get('CI_ACCEPTANCE_REPO'),'Optional real Git fixture')
    def test_real_requirement_conflict(self):
        from services.knowledge.implementation_gap import analyze
        requirement=next(x for x in self.requirements if x['jira_id']=='ORG-8')
        checks=analyze(os.environ['CI_ACCEPTANCE_REPO'],[requirement])['checks']
        self.assertTrue(any(x['status']=='CONFIGURATION_GAP' and 'prohibited.example' in x.get('missing',[]) for x in checks))

    def test_topic_keys_actual_evidence(self):
        self.assertEqual(topic_keys('email_validation',self.chunks,self.requirements),{'ORG-1','ORG-2','ORG-3','ORG-4','ORG-6','ORG-7','ORG-8','ORG-9'})


if __name__=='__main__':
    unittest.main()
