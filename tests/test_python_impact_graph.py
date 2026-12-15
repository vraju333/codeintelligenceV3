import unittest
from services.agent.python_impact_graph import build_graph

class GraphTests(unittest.TestCase):
    def test_source_edges(self):
        result={'retrieval_dsl':{'intent':'symbol_impact','target':'sampleValue'},'source_evidence':{'references':[{'path':'a.py','owner':'A.run','line':3,'owner_kind':'method'}]}}
        graph=build_graph(result)
        self.assertEqual(len(graph['nodes']),2)
        self.assertEqual(graph['edges'][0]['status'],'SOURCE_REFERENCE_ONLY')
    def test_unsupported(self):
        self.assertEqual(build_graph({'retrieval_dsl':{'intent':'file_history'}})['nodes'],[])
    def test_duplicate(self):
        row={'document':'a.xlsx','chunk':0,'evidence_category':'MAPPING'}
        graph=build_graph({'retrieval_dsl':{'intent':'attribute_mapping','target':'x'},'business_evidence':[row,row]})
        self.assertEqual(len(graph['edges']),1)
