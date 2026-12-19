"""Impact reference integrity; no live database, network, or reindex required."""
import json
import os
import unittest
from pathlib import Path

from services.knowledge.cross_source_relevance import row_data
from services.knowledge.impact_integrity import (
    NOT_CORROBORATED, reconcile_impact_references,
)


def jira(key, title, requirement=''):
    return dict(jira_id=key, title=title, requirement=requirement,
                relationship='DOCUMENT_REFERENCE')


def row(category, key, **fields):
    return dict(document=fields.get('Mapping ID', fields.get('Test ID')),
                version='v1', chunk=0, evidence_category=category,
                content='Worksheet: Sheet; Row: 2\n'+json.dumps(dict(fields, JIRA=key)),
                execution_verified=False, implementation_verified=False)


class ImpactIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.requirements = [jira('APP-1', 'Validate reference code'),
                             jira('APP-2', 'Read contact address')]
        self.documents = [
            row('MAPPING', 'APP-1', **{'Mapping ID':'M1','Target attribute':'referenceCode'}),
            row('MAPPING', 'APP-2', **{'Mapping ID':'M2','Source attribute':'reference_code'}),
            row('QA', 'APP-2', **{'Test ID':'T1','Scenario':'Valid length','Execution status':'Not executed'}),
            row('QA', 'APP-1', **{'Test ID':'T2','Scenario':'Invalid length'}),
        ]

    def test_preserves_rows_and_flags_only_uncorroborated_reference(self):
        outcome = reconcile_impact_references('reference_code', self.requirements, self.documents)
        self.assertEqual([r['jira_id'] for r in outcome['jira_reference_warnings']], ['APP-2'])
        self.assertEqual(outcome['requirements'][1]['corroboration_status'], NOT_CORROBORATED)
        self.assertEqual(outcome['requirements'][0], self.requirements[0])
        self.assertEqual([r['document'] for r in outcome['business_evidence']], ['M1','M2','T1','T2'])
        self.assertEqual([r['document'] for r in outcome['reference_conflicts']], ['M2','T1'])
        for before, after in zip(self.documents, outcome['business_evidence']):
            self.assertEqual(before, {k:after[k] for k in before})
            self.assertNotIn('corroboration_status', before)

    def test_requires_direct_document_anchor_not_only_reference(self):
        outcome = reconcile_impact_references('reference_code', self.requirements, [self.documents[2]])
        self.assertEqual(outcome['jira_reference_warnings'], [])
        self.assertEqual(outcome['business_evidence'], [self.documents[2]])

    def test_direct_qa_anchor(self):
        qa = row('QA','APP-2', **{'Test ID':'T3','Scenario':'Reject malformed reference code'})
        outcome = reconcile_impact_references('referenceCode', self.requirements, [qa])
        self.assertEqual(outcome['reference_conflicts'][0]['jira_id'], 'APP-2')

    def test_direct_requirement_anchor(self):
        doc = dict(document='spec.docx',evidence_category='REQUIREMENT',
                   content='REQ-1 | Reference code (APP-2)\nValidate the reference code.')
        outcome = reconcile_impact_references('reference_code', self.requirements, [doc])
        self.assertEqual(outcome['reference_conflicts'][0]['jira_id'], 'APP-2')

    def test_multi_ticket_row_has_per_ticket_status(self):
        doc = row('MAPPING','APP-1, APP-2', **{'Mapping ID':'M3','Target attribute':'referenceCode'})
        outcome = reconcile_impact_references('reference_code', self.requirements, [doc])
        evidence = outcome['business_evidence'][0]
        self.assertEqual(evidence['reference_conflict_jira_keys'], ['APP-2'])
        self.assertNotIn('corroboration_status', evidence)

    def test_normalized_title_or_requirement_matches(self):
        req = jira('APP-2','New validation','Require valid referenceCode.')
        outcome = reconcile_impact_references('Reference Code', [req], self.documents)
        self.assertEqual(outcome['jira_reference_warnings'], [])
        self.assertEqual(outcome['requirements'], [req])

    def test_no_match_does_not_invalidate_historical_ticket(self):
        req = dict(jira_id='APP-2',title='Read contact address',requirement='')
        outcome = reconcile_impact_references('reference_code', [req], self.documents)
        self.assertEqual(outcome['requirements'][0]['jira_id'], 'APP-2')
        self.assertEqual(outcome['requirements'][0]['corroboration_status'], NOT_CORROBORATED)

    def test_missing_indexed_jira_is_not_claimed_as_conflict(self):
        outcome = reconcile_impact_references('reference_code', [], self.documents)
        self.assertEqual(outcome['reference_conflicts'], [])
        self.assertEqual(outcome['business_evidence'], self.documents)

    def test_different_field_is_not_an_anchor(self):
        doc = row('MAPPING','APP-2', **{'Mapping ID':'M4','Target attribute':'referenceCodeAlias'})
        outcome = reconcile_impact_references('reference_code', self.requirements, [doc])
        self.assertEqual(outcome['jira_reference_warnings'], [])

    @unittest.skipUnless(os.environ.get('CI_IMPACT_EVIDENCE'), 'optional real export')
    def test_real_export(self):
        exported = json.loads(Path(os.environ['CI_IMPACT_EVIDENCE']).read_text(encoding='utf-8'))
        self.assertEqual(exported['intent'], 'symbol_impact')
        result = reconcile_impact_references(exported['retrieval_dsl']['target'],
                                             exported['requirements'], exported['business_evidence'])
        self.assertEqual([r['jira_id'] for r in result['jira_reference_warnings']], ['ORG-10'])
        self.assertEqual(len(result['requirements']), 2)
        self.assertEqual(len(result['business_evidence']), 9)
        self.assertEqual(len([r for r in result['business_evidence'] if r['evidence_category']=='MAPPING']), 2)
        self.assertEqual(len([r for r in result['business_evidence'] if r['evidence_category']=='QA']), 5)
        self.assertEqual({row_data(r).get('Mapping ID') or row_data(r).get('Test ID')
                          for r in result['reference_conflicts']},
                         {'MAP-07','TC-016','TC-017','TC-018'})
        self.assertTrue(all(r['jira_id']=='ORG-10' for r in result['reference_conflicts']))
        for before, after in zip(exported['business_evidence'], result['business_evidence']):
            self.assertEqual(before, {k:after[k] for k in before})


if __name__ == '__main__':
    unittest.main()
