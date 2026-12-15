import unittest
from services.agent.jira_evidence_links import enrich
from services.agent.python_impact_graph import build_graph

class JiraLinksTests(unittest.TestCase):
    def test_scoped_links(self):
        result={'requirements':[{'jira_id':'ABC-12'},{'jira_id':'OTHER-1'}], 'business_evidence':[{'content':'{"JIRA":"ABC-13"}'}], 'retrieval_dsl':{'intent':'jira_details','target':'ABC-12'}}
        source={'source_type':'JIRA','enabled':True,'config':{'project_key':'ABC','base_url':'https://example.atlassian.net/'}}
        enrich(result,[source])
        self.assertEqual(result['jira_links'],{'ABC-12':'https://example.atlassian.net/browse/ABC-12','ABC-13':'https://example.atlassian.net/browse/ABC-13'})
        self.assertNotIn('jira_url',result['requirements'][1])
        self.assertEqual(result['requirements'][0]['jira_url'],result['jira_links']['ABC-12'])
        self.assertEqual(build_graph(result)['nodes'][0]['url'],result['jira_links']['ABC-12'])
    def test_disabled_and_invalid(self):
        for enabled,base in [(False,'https://example.atlassian.net'),(True,'https://example.atlassian.net.evil.test'),(True,'https://user@example.atlassian.net')]:
            result={'requirements':[{'jira_id':'ABC-12'}]}
            enrich(result,[{'source_type':'JIRA','enabled':enabled,'config':{'project_key':'ABC','base_url':base}}])
            self.assertNotIn('jira_links',result)
