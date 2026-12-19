"""Final targeted regressions; no live PostgreSQL or LLM needed."""
import json
import os
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch, MagicMock

from services.agent.python_ask_dsl import compile_query
from services.agent.traceability import parse_question
from services.agent.jira_range import compare_jiras
from services.knowledge.business_trace import (
    historical_topic_keys, historical_topic_match, mapping_gaps, scoped_business_rows,
)
from services.knowledge.cross_source_relevance import row_data
from services.knowledge.digit_constraint import digit_rules, exact_digit_count
from services.knowledge.implementation_gap import analyze, compare_sources, has_supported_constraints, is_gap_question


def requirement(text, key='APP-3'):
    return dict(jira_id=key, requirement=text)


def source(pattern, field='referenceCode', owner='Request'):
    return ('from pydantic import BaseModel, Field\n'
            f'class {owner}(BaseModel):\n'
            f'    {field}: str = Field(pattern={pattern!r})\n')


class RelevanceTests(unittest.TestCase):
    def test_qualifier_blocks_field_only_ticket(self):
        records=[
            dict(jira_id='APP-1',title='Reference code validation',requirement='Validate the reference code'),
            dict(jira_id='APP-2',title='Reference code retrieval',requirement='Retrieve reference code from database'),
        ]
        self.assertEqual(historical_topic_keys('reference code validation',[],records),{'APP-1'})
        self.assertFalse(historical_topic_match('APP-2 Retrieve reference code','reference code validation'))

    def test_qualified_subject_accepts_inflection(self):
        self.assertTrue(historical_topic_match('APP-1 Validate optional reference code','reference code validation'))
        self.assertTrue(historical_topic_match('APP-1 Validate optional reference code','reference_code_validation'))

    def test_document_link_preserves_related_ticket(self):
        documents=[dict(content='RULE-1 | Reference code normalization (APP-3)\nNormalize the reference code.')]
        records=[dict(jira_id='APP-3',title='Normalize value',requirement='Trim value')]
        self.assertEqual(historical_topic_keys('reference code validation',documents,records),{'APP-3'})

    def test_explicit_ticket_and_broad_topic_preserved(self):
        self.assertEqual(historical_topic_keys('APP-3',[],[]),{'APP-3'})
        self.assertTrue(historical_topic_match('Retrieve reference from database','reference'))

    def test_mixed_topic_requires_both_components(self):
        self.assertFalse(historical_topic_match('Validate postal code','reference code validation'))
        self.assertFalse(historical_topic_match('Reference code retrieval','reference code validation'))


    def test_indexed_jira_history_qualifier_filter(self):
        import sys
        from types import SimpleNamespace
        from services.agent import traceability
        engine=MagicMock()
        conn=engine.begin.return_value.__enter__.return_value
        def execute(sql, args):
            if 'FROM ci_history_commits' in sql:
                self.assertEqual(args,('project-key',))
                return [
                    ('a'*40,'APP-1 Validate reference code',100),
                    ('b'*40,'APP-2 Retrieve reference code',90),
                    ('c'*40,'APP-3 Normalize value',80),
                ]
            return []
        conn.exec_driver_sql.side_effect=execute
        with patch.dict(sys.modules,{'database':SimpleNamespace(engine=engine)}), patch.object(traceability.index,'ensure_schema'), patch.object(traceability.index,'published_refs',return_value='snapshot'), patch.object(traceability,'refs',return_value='snapshot'), patch.object(traceability,'location',return_value='project-key'):
            result=traceability.jira_history('repo',{'APP-3'},topic='reference code validation')
            self.assertEqual(result['matched_jira_keys'],['APP-1','APP-3'])
            self.assertEqual(result['total_commits'],2)
            exact=traceability.jira_history('repo','APP-2')
            self.assertEqual(exact['matched_jira_keys'],['APP-2'])
            self.assertEqual(exact['total_commits'],1)


class ConstraintTests(unittest.TestCase):
    rule = 'Reference code must contain exactly six numeric digits'

    def test_generic_six_versus_seven(self):
        checks=compare_sources([requirement(self.rule)],{'schemas/request.py':source('^[0-9]{7}$')})
        self.assertEqual(len(checks),1)
        check=checks[0]
        self.assertEqual(check['status'],'REQUIREMENT_CONFLICT')
        self.assertEqual((check['expected_length'],check['implemented_length']),(6,7))
        self.assertEqual((check['symbol'],check['line'],check['path']),('Request.referenceCode',3,'schemas/request.py'))

    def test_matching_literal_pattern(self):
        check=compare_sources([requirement('Reference code shall be exactly 6 digits.')],{'schema.py':source(r'^\d{6}$')})[0]
        self.assertEqual(check['status'],'CONSTRAINT_MATCH')

    def test_qualified_import_alias(self):
        text='import pydantic as p\nclass Request(p.BaseModel):\n    value: str = p.Field(alias="referenceCode",pattern=r"^[0-9]{5}$")\n'
        check=compare_sources([requirement(self.rule)],{'schema.py':text})[0]
        self.assertEqual(check['status'],'REQUIREMENT_CONFLICT')
        self.assertEqual(check['implemented_length'],5)

    def test_no_fabrication_for_missing_unanchored_or_variable_pattern(self):
        cases=(
            {'schema.py':source('^[0-9]{7}$','differentCode')},
            {'schema.py':source('[0-9]{7}')},
            {'schema.py':source('^[0-9]{5,7}$')},
            {'schema.py':'from pydantic import BaseModel, Field\nP="^[0-9]{7}$"\nclass Request(BaseModel):\n    referenceCode: str = Field(pattern=P)\n'},
        )
        for sources in cases:
            with self.subTest(sources=sources):
                self.assertEqual(compare_sources([requirement(self.rule)],sources)[0]['status'],'UNABLE_TO_VERIFY')

    def test_multiple_class_constraints_not_silently_selected(self):
        checks=compare_sources([requirement(self.rule)],{'a.py':source('^[0-9]{6}$',owner='RequestA'),'b.py':source('^[0-9]{7}$',owner='RequestB')})
        self.assertEqual(checks[0]['status'],'UNABLE_TO_VERIFY')
        self.assertEqual(len(checks[0]['candidates']),2)

    def test_non_pydantic_not_interpreted(self):
        text='from other_module import Field\nclass Request:\n    referenceCode: str = Field(pattern="^[0-9]{7}$")'
        self.assertEqual(compare_sources([requirement(self.rule)],{'schema.py':text})[0]['status'],'UNABLE_TO_VERIFY')

    def test_no_claim_for_ambiguous_length_language(self):
        for text in ('Reference code length 6','Reference code must contain at least six digits','Reference code must not contain exactly six digits','If applicable reference code must contain exactly six digits'):
            self.assertFalse(digit_rules(text))
        self.assertIsNone(exact_digit_count(r'^[0-9]{6,7}$'))
        self.assertFalse(has_supported_constraints([requirement('Reference code must be populated')]))

    def test_existing_domain_comparison(self):
        req=requirement('Reject domains alpha.example and beta.example')
        sources={'settings.py':'DENIED_DOMAINS={"alpha.example"}','validator.py':'from settings import DENIED_DOMAINS\nif domain in DENIED_DOMAINS: raise ValueError()'}
        c=compare_sources([req],sources)[0]
        self.assertEqual((c['status'],c['missing']),('CONFIGURATION_GAP',['beta.example']))

    def test_existing_explicit_ticket_gap_intent(self):
        q='Is the APP-3 requirement correctly implemented?'
        plan=compile_query(q,parse_question(q),is_gap_question(q))
        self.assertEqual(plan.intent,'requirement_gap_analysis')


@unittest.skipUnless(os.environ.get('CI_RETEST_EVIDENCE_DIR') and os.environ.get('CI_ACCEPTANCE_REPO'),'Optional real repository and latest evidence exports')
class LatestOrganizationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.repo=os.environ['CI_ACCEPTANCE_REPO']
        cls.exports={}
        for path in Path(os.environ['CI_RETEST_EVIDENCE_DIR']).glob('codeintelligence-evidence*.json'):
            data=json.loads(path.read_text(encoding='utf-8-sig'))
            cls.exports[data['intent']]=data

    def test_historical_jira_relevance(self):
        d=self.exports['topic_jira_history']
        requirements=d['requirements']+d['requirements_without_confirmed_history']
        target=d['retrieval_dsl']['target']
        keys=historical_topic_keys(target,d['business_evidence'],requirements)
        self.assertEqual(keys,{'ORG-1','ORG-2','ORG-3','ORG-4','ORG-6','ORG-7','ORG-8','ORG-9'})
        subjects=subprocess.check_output(['git','-C',self.repo,'log','--format=%s','HEAD'],text=True).splitlines()
        from services.agent.history_index import KEY
        matches=[s for s in subjects if keys.intersection(KEY.findall(s)) or (KEY.search(s) and historical_topic_match(s,target))]
        self.assertEqual(len(matches),16)
        self.assertEqual({k for s in matches for k in KEY.findall(s)},keys-{'ORG-9'})

    def test_real_postal_conflict(self):
        d=self.exports['jira_details']
        r=analyze(self.repo,d['requirements'])
        c=r['checks'][0]
        self.assertEqual((c['status'],c['expected_length'],c['implemented_length']),('REQUIREMENT_CONFLICT',6,7))
        self.assertEqual(c['path'],'schemas/address_schema.py')

    def test_real_email_domain_gap(self):
        d=self.exports['topic_jira_history']
        r=analyze(self.repo,[q for q in d['requirements'] if q['jira_id']=='ORG-8'])
        self.assertTrue(any(c['status']=='CONFIGURATION_GAP' and c['missing']==['prohibited.example'] for c in r['checks']))

    def test_existing_mapping_and_qa(self):
        d=self.exports['topic_jira_history']
        chunks=d['business_evidence']
        requirements=d['requirements']+d['requirements_without_confirmed_history']
        maps=scoped_business_rows(d['project'],'MAPPING','email',chunks,requirements)
        qa=scoped_business_rows(d['project'],'QA','email validation',chunks,requirements)
        self.assertEqual(len(maps),5)
        self.assertEqual(len(qa),13)
        self.assertEqual([x['mapping_id'] for x in mapping_gaps(maps)['findings']],['MAP-03'])
        self.assertTrue(all(row_data(x)['Execution status']=='Not executed' for x in qa))

    def test_existing_range_exactly_preserved(self):
        d=self.exports['jira_comparison']
        r=compare_jiras(self.repo,'ORG-2','ORG-5')
        original=d['history']
        self.assertEqual(r['total_commits'],17)
        self.assertEqual(r['comparison']['diff'],original['comparison']['diff'])
        self.assertEqual(r['comparison']['changed_files'],original['comparison']['changed_files'])


if __name__=='__main__':
    unittest.main()
