"""Offline Git, exact ticket routing and existing QA comparison tests."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from services.agent.jira_range import compare_jiras
from services.agent.jira_symbol_comparison import compare_symbols, syntax_entities
from services.agent.python_ask_dsl import compile_query
from services.agent.python_intent import validate
from services.agent.traceability import parse_question
from services.knowledge.implementation_gap import is_gap_question
from services.knowledge.jira_regression_comparison import compare_existing_qa


def row(project,doc,chunk,**fields):
    return dict(project=project,document=doc,version='v1',chunk=chunk,content='Worksheet: cases\n'+json.dumps(fields))

def qa(project,doc,chunk,key,testid,scenario,**fields):
    return row(project,doc,chunk,**{'Test ID':testid,'JIRA':key,'Scenario':scenario,'Input':'1','Expected result':'Accept','Execution status':'Not executed',**fields})

def mapping(project,doc,chunk,key,field,target,**fields):
    return row(project,doc,chunk,**{'Mapping ID':'MAP-'+str(chunk),'JIRA':key,'Source attribute':field,'Target attribute':target,**fields})


class GitComparisonTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo=Path(self.tmp.name)
        self.git('init','-q')
        self.git('config','user.name','Test')
        self.git('config','user.email','test@example.invalid')
        self.write('model.py','''class Model:
    postalCode: str = Field(min_length=2)
    phoneCode: str = Field(min_length=2)
    @field_validator("postalCode")
    def validate_postal(self,value):
        return value
    def separate(self):
        return 0
''')
        self.write('unrelated.py','class Model:\n    def validate_postal(self,value):\n        return 0\n')
        self.commit('Initial')
        self.modify('model.py','postalCode: str = Field(min_length=2)','postalCode: str = Field(min_length=3)')
        self.modify('model.py','return value','return value.strip()')
        self.a=self.commit('APP-1 postal')
        self.modify('model.py','return 0','return 99')
        self.third=self.commit('APP-3 unrelated')
        self.modify('model.py','return value.strip()','return value.strip().upper()')
        self.modify('unrelated.py','return 0','return 1')
        self.write('second.py','class Other:\n    phoneCode=3\n')
        self.b=self.commit('APP-2 postal again')
    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.repo),*args],stderr=subprocess.DEVNULL).decode()
    def write(self,path,content):
        p=self.repo/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(content,encoding='utf-8')
    def modify(self,path,a,b):
        p=self.repo/path;p.write_text(p.read_text().replace(a,b),encoding='utf-8')
    def commit(self,msg):
        self.git('add','-A');self.git('commit','-qm',msg);return self.git('rev-parse','HEAD').strip()
    def compare(self,keys=('APP-1','APP-2'),**kw):
        scope=compare_jiras(self.repo,*keys,ticket_scope_only=True)
        return compare_symbols(self.repo,scope,keys,**kw)

    def test_symbol_identity_and_exact_ticket_membership(self):
        result=self.compare()
        self.assertEqual(result['status'],'FOUND')
        self.assertEqual(result['common_methods'],[{'kind':'METHOD','path':'model.py','symbol':'Model.validate_postal'}])
        self.assertEqual(result['common_attributes'],[{'kind':'ATTRIBUTE','path':'model.py','symbol':'Model.postalCode'}])
        self.assertEqual({(x['path'],x['symbol']) for x in result['unique_methods']['APP-2']},{('unrelated.py','Model.validate_postal')})
        changes=[x for t in result['by_jira'].values() for k in ('attributes','methods') for r in t[k] for x in r['changes']]
        self.assertEqual({x['sha'] for x in changes},{self.a,self.b})
        self.assertFalse(any('separate' in x['symbol'] for x in changes))
        self.assertFalse(any('phoneCode' in x['symbol'] and x['path']=='model.py' for x in changes))
        first=result['by_jira']['APP-1']['methods'][0]['changes'][0]
        self.assertEqual(first['sha'],self.a)
        self.assertIn('return value\n',first['before'][0]['excerpt']+'\n')
        self.assertIn('return value.strip()',first['after'][0]['excerpt'])
        self.assertEqual(self.git('status','--porcelain'),'')
        self.assertEqual(self.git('rev-parse','HEAD').strip(),self.b)

    def test_ticket_scope_does_not_collect_interval_patches(self):
        with patch('services.agent.jira_range.MAX_TICKET_PATCHES',0):
            scope=compare_jiras(self.repo,'APP-1','APP-2',ticket_scope_only=True)
        self.assertEqual(scope['status'],'FOUND')
        self.assertNotIn('diff',scope['comparison'])
        result=compare_symbols(self.repo,scope,['APP-1','APP-2'])
        self.assertEqual(result['status'],'FOUND')
        self.assertTrue(result['common_methods'])

    def test_formatting_only_and_unrelated_entity_not_changed(self):
        self.modify('model.py','return value.strip().upper()','return ( value.strip().upper() ) # comment')
        self.commit('APP-4 format')
        r=self.compare(('APP-1','APP-4'))
        self.assertEqual(r['by_jira']['APP-4']['methods'],[])
        self.assertEqual(r['by_jira']['APP-4']['attributes'],[])

    def test_root_added_deleted_and_shared_ticket_commits(self):
        self.write('added.py','class Added:\n    def go(self):\n        self.value=1\n')
        self.commit('APP-4 APP-5 add')
        r=self.compare(('APP-4','APP-5'))
        self.assertEqual(len(r['common_methods']),1)
        self.assertEqual(len(r['common_attributes']),1)
        self.assertEqual(r['by_jira']['APP-4']['attributes'][0]['changes'][0]['change'],'ADDED')
        (self.repo/'added.py').unlink()
        self.commit('APP-6 delete')
        r=self.compare(('APP-4','APP-6'))
        self.assertEqual(r['by_jira']['APP-6']['attributes'][0]['changes'][0]['change'],'REMOVED')

    def test_partial_budget_and_unparseable_blob(self):
        r=self.compare(max_files=0)
        self.assertEqual(r['status'],'PARTIAL')
        self.assertFalse(r['coverage_complete'])
        self.write('bad.py','def bad(:')
        self.commit('APP-9 malformed')
        r=self.compare(('APP-1','APP-9'))
        self.assertEqual(r['status'],'PARTIAL')
        self.assertTrue(any(x['path']=='bad.py' for x in r['skipped_files']))
        self.assertEqual(r['by_jira']['APP-9']['methods'],[])

    def test_comparison_across_merged_branch_tickets(self):
        # Both commits are reachable from HEAD, but there is no linear range.
        branch=self.git('branch','--show-current').strip()
        self.git('checkout','-qb','alternate',self.a)
        self.write('alternate.py','def other():\n    return 1\n')
        self.commit('APP-4 branch')
        self.git('checkout','-q',branch)
        self.git('merge','--no-edit','alternate')
        self.assertEqual(compare_jiras(self.repo,'APP-2','APP-4')['status'],'AMBIGUOUS_BOUNDARY')
        r=self.compare(('APP-2','APP-4'))
        self.assertEqual(r['status'],'FOUND')
        self.assertEqual(r['unique_methods']['APP-4'][0]['symbol'],'other')

    def test_qa_budget_reports_partial(self):
        p=str(self.repo)
        r=compare_existing_qa(p,('APP-1','APP-2'),[qa(p,'q.xlsx#s:1',1,'APP-1','TC-1','postal code')],self.compare(),budget=0)
        self.assertEqual(r['status'],'PARTIAL')
        self.assertFalse(r['coverage_complete'])

    def test_missing_ticket_is_unavailable(self):
        r=self.compare(('APP-1','APP-99'))
        self.assertEqual(r['status'],'UNAVAILABLE')
        self.assertFalse(r['coverage_complete'])

    def test_qa_candidates_from_matching_source_and_mapping(self):
        p=str(self.repo);suite='tests.xlsx#cases'
        chunks=[
            qa(p,suite+':1',1,'APP-1','TC-1','Postal code is optional'),
            qa(p,suite+':2',2,'APP-2','TC-1','Postal code uppercase'),
            qa(p,suite+':3',3,'APP-1','TC-2','Unqualified scenario'),
            qa(p,suite+':4',4,'APP-2','TC-3','Other existing case'),
            qa(p,'other.xlsx#cases:1',5,'APP-2','TC-2','Different suite'),
            qa('other-project',suite+':6',6,'APP-1','TC-999','wrong project'),
            mapping(p,'mapping.xlsx#attrs:1',7,'APP-1','postalCode','postal_code'),
        ]
        result=compare_existing_qa(p,('APP-1','APP-2'),chunks,self.compare())
        self.assertEqual(result['status'],'FOUND')
        self.assertEqual([x['test_id'] for x in result['common_tests']],['TC-1'])
        self.assertEqual(result['common_tests'][0]['definition_status'],'DIFFERING_DEFINITIONS')
        self.assertEqual([x['test_id'] for x in result['unique_tests']['APP-1']],['TC-2'])
        self.assertEqual({x['test_id'] for x in result['regression_candidates']},{'TC-1','TC-2'})
        self.assertTrue(any(y['basis']=='TICKET_MAPPING_ASSOCIATION' for x in result['regression_candidates'] for y in x['reasons']))
        self.assertFalse(result['execution_verified'])
        self.assertFalse(result['definition_order_verified'])
        self.assertFalse(any(x['test_id']=='TC-999' for x in result['by_jira']['APP-1']))
        self.assertTrue(all(not x['coverage_verified'] for x in result['regression_candidates']))

    def test_no_code_or_no_matching_field_cannot_assert_no_regression(self):
        p=str(self.repo)
        chunks=[qa(p,'tests.xlsx#cases:1',1,'APP-1','TC-1','Completely different feature'),
                qa(p,'tests.xlsx#cases:2',2,'APP-2','TC-2','Postal code')]
        result=compare_existing_qa(p,('APP-1','APP-2'),chunks,self.compare())
        self.assertEqual(result['regression_candidates'],[])
        unavailable=compare_existing_qa(p,('APP-1','APP-9'),chunks,self.compare(('APP-1','APP-9')))
        self.assertEqual(unavailable['status'],'PARTIAL')
        self.assertFalse(unavailable['code_coverage_complete'])
        self.assertTrue(unavailable['has_indexed_tests']['APP-1'])
        self.assertFalse(unavailable['has_indexed_tests']['APP-9'])

    def test_test_file_changes_not_production_candidates(self):
        self.write('tests/test_postal.py','class Test:\n    def validate_postal(self):\n        self.postalCode=1\n')
        self.commit('APP-7 tests')
        result=self.compare(('APP-1','APP-7'))
        self.assertTrue(result['by_jira']['APP-7']['attributes'][0]['is_test'])
        p=str(self.repo)
        qa_result=compare_existing_qa(p,('APP-1','APP-7'),[qa(p,'q.xlsx#s:1',1,'APP-1','TC-1','postal code')],result)
        self.assertEqual(qa_result['regression_candidates'],[])


class RoutingTests(unittest.TestCase):
    def test_new_intents_and_existing_range(self):
        for q,intent,target in [
            ('Compare code changes implemented for APP-1 and APP-2 at method and attribute level.','jira_code_comparison','APP-1,APP-2'),
            ('If I implement APP-2 which existing APP-1 test cases could be impacted?','jira_regression_comparison','APP-1,APP-2'),
            ('Compare existing QA test cases linked to APP-1 and APP-2.','jira_regression_comparison','APP-1,APP-2'),
            ('Show commits between APP-1 and APP-2.','jira_comparison','APP-1,APP-2'),
        ]:
            with self.subTest(q=q), patch('services.agent.python_intent.classify',return_value=dict(intent=intent,target=target,owner='')):
                plan=compile_query(q,parse_question(q),is_gap_question(q))
                self.assertEqual((plan.intent,plan.target),(intent,target))
                self.assertEqual(plan.origin,'LLM')
    def test_invalid_or_invented_ticket_pair(self):
        for target in ['APP-1','APP-1,APP-1','APP-1,APP-99']:
            with self.assertRaises(ValueError):
                validate(dict(intent='jira_regression_comparison',target=target),'Compare APP-1 and APP-2')
    def test_single_ticket_gap_unchanged(self):
        q='Is the APP-1 requirement correctly implemented?'
        plan=compile_query(q,parse_question(q),is_gap_question(q))
        self.assertEqual(plan.intent,'requirement_gap_analysis')


@unittest.skipUnless(os.environ.get('CI_ACCEPTANCE_REPO') and os.environ.get('CI_JIRA_COMPARISON_EVIDENCE_DIR'),'Optional real Organization Details fixture')
class OrganizationComparisonTests(unittest.TestCase):
    def test_real_disjoint_and_shared_tickets(self):
        repo=os.environ['CI_ACCEPTANCE_REPO']
        chunks={}
        project=None
        for path in Path(os.environ['CI_JIRA_COMPARISON_EVIDENCE_DIR']).glob('codeintelligence-evidence*.json'):
            d=json.loads(path.read_text(encoding='utf-8-sig'))
            if 'organization-details' not in d.get('project',''):continue
            project=d['project']
            for x in d.get('business_evidence',[]):
                chunks[x['document'],x.get('version'),x.get('chunk')]=x
        self.assertIsNotNone(project)
        for pair,shared,expected in [
            (('ORG-2','ORG-5'),False,set()),
            (('ORG-2','ORG-7'),True,{'TC-003','TC-004'}),
            (('ORG-1','ORG-8'),True,{'TC-001','TC-002'}),
        ]:
            with self.subTest(pair=pair):
                r=compare_symbols(repo,compare_jiras(repo,*pair,ticket_scope_only=True),pair)
                self.assertEqual(r['status'],'FOUND')
                self.assertEqual(bool(r['common_attributes']),shared)
                qa_result=compare_existing_qa(project,pair,chunks.values(),r)
                self.assertEqual(qa_result['status'],'FOUND')
                self.assertEqual({x['test_id'] for x in qa_result['regression_candidates']},expected)
                if not shared:
                    self.assertEqual({x['test_id'] for x in qa_result['by_jira']['ORG-2']},{'TC-003','TC-004'})
                    self.assertEqual({x['test_id'] for x in qa_result['by_jira']['ORG-5']},{'TC-007','TC-008'})

if __name__=='__main__':
    unittest.main()
