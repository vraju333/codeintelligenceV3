"""Offline regression tests for large-repository impact latency and partial evidence."""
import subprocess
import unittest
from unittest.mock import patch
from time import perf_counter

from test_large_repo_reliability import GitFixture
from services.agent.code_evidence_queries import source_references
from services.agent.python_operation_evidence import operation_evidence
from services.agent.source_snapshot import attach_diffs


class ImpactPerformanceTests(GitFixture):
    def test_large_source_and_route_scans_use_batched_git_reads(self):
        # Large enough to catch one subprocess per source or route file.
        for i in range(240):
            self.write(f'models/model_{i:03}.py', f'''class Model{i}:
    max_items: int = {i}
    def check(self):
        if self.max_items > 0:
            return self.max_items
''')
        for i in range(80):
            self.write(f'routers/route_{i:03}.py', f'''from fastapi import APIRouter
router = APIRouter(prefix="/items/{i}")
@router.get(path="")
def list_items(body):
    return body.max_items
@router.get(path="/unrelated")
def unrelated():
    return 1
''')
        self.write('routers/indirect.py', '''from fastapi import APIRouter
router = APIRouter(prefix="/indirect")
@router.post(path="")
def validate(body):
    return service.check(body)
''')
        sha=self.commit('fixture')
        commands=[]
        original=subprocess.Popen
        def track(args,*a,**kw):
            commands.append(list(args))
            return original(args,*a,**kw)
        tick=perf_counter()
        with patch('subprocess.Popen',side_effect=track):
            evidence=source_references(self.repo,'max_items')
            operations=operation_evidence(self.repo,evidence)
        self.assertEqual(evidence['status'],'FOUND')
        self.assertEqual(evidence['candidate_files'],320)
        self.assertEqual(evidence['commit'],sha)
        self.assertEqual(len(evidence['declarations']),240)
        self.assertTrue(any(r['conditions']==['self.max_items > 0'] for r in evidence['references'] if r.get('conditions')))
        self.assertEqual(operations['status'],'FOUND')
        self.assertEqual(len(operations['operations']),81)
        self.assertIn(('GET','/items/79'),{(r['method'],r['path']) for r in operations['operations']})
        self.assertIn(('POST','/indirect'),{(r['method'],r['path']) for r in operations['operations']})
        self.assertTrue(all('/unrelated' not in r['path'] for r in operations['operations']))
        self.assertEqual(sum('cat-file' in cmd for cmd in commands),2)
        self.assertEqual(sum('show' in cmd for cmd in commands),0)
        self.assertLessEqual(len(commands),6)
        self.assertEqual(self.git('rev-parse','HEAD').strip(),sha)
        self.assertEqual(self.git('status','--porcelain'),'')
        print(f'320 source candidates + route discovery: {perf_counter()-tick:.3f}s, {len(commands)} Git child processes')

    def test_direct_routes_survive_broad_discovery_timeout(self):
        self.write('routes.py','''from fastapi import APIRouter
router=APIRouter(prefix="/items")
@router.get(path="")
def list_items(body):
    return body.max_items
''')
        self.commit()
        evidence=source_references(self.repo,'max_items')
        original=subprocess.run
        def slow_grep(args,*a,**kw):
            if 'grep' in args:
                raise subprocess.TimeoutExpired(args,kw['timeout'])
            return original(args,*a,**kw)
        with patch('services.agent.python_operation_evidence.subprocess.run',side_effect=slow_grep):
            result=operation_evidence(self.repo,evidence)
        self.assertEqual(result['status'],'PARTIAL')
        self.assertFalse(result['search_complete'])
        self.assertEqual([(r['method'],r['path']) for r in result['operations']],[('GET','/items')])

    def test_source_budget_reports_unknown_not_absent(self):
        self.write('model.py','class Model:\n    max_items = 1\n')
        self.commit()
        result=source_references(self.repo,'max_items',budget=0)
        self.assertEqual(result['status'],'UNABLE_TO_VERIFY')
        self.assertFalse(result['search_complete'])

    def test_route_budget_reports_partial_not_absent(self):
        self.write('routes.py','''from fastapi import APIRouter
router=APIRouter()
@router.get(path="/items")
def list_items(body):
    return body.max_items
''')
        self.commit()
        evidence=source_references(self.repo,'max_items')
        result=operation_evidence(self.repo,evidence,budget=0)
        self.assertEqual(result['status'],'PARTIAL')
        self.assertFalse(result['search_complete'])
        self.assertEqual(result['skipped_files'],['routes.py'])

    def test_patch_budget_preserves_indexed_matches(self):
        self.write('model.py','max_items = 1\n')
        sha=self.commit()
        match={'path':'model.py','line':'+max_items = 1'}
        row={'sha':sha,'matches':[match]}
        with patch('services.agent.source_snapshot.subprocess.check_output') as run:
            attach_diffs(self.repo,[row],budget=0)
            run.assert_not_called()
        self.assertEqual(row['matches'],[match])
        self.assertEqual(row['git_diffs'][0]['status'],'UNAVAILABLE')
        self.assertIn('budget',row['git_diffs'][0]['reason'])
        attach_diffs(self.repo,[row])
        self.assertEqual(row['git_diffs'][0]['status'],'AVAILABLE')
        self.assertIn('+max_items = 1',row['git_diffs'][0]['diff'])

    def test_incomplete_source_does_not_claim_complete_operations(self):
        self.write('routes.py','''from fastapi import APIRouter
router=APIRouter()
@router.get(path="/items")
def list_items(body):
    return body.max_items
''')
        self.commit()
        evidence=source_references(self.repo,'max_items')
        evidence['status']='PARTIAL'
        result=operation_evidence(self.repo,evidence)
        self.assertEqual(result['status'],'PARTIAL')
        self.assertTrue(result['operations'])


if __name__=='__main__':
    unittest.main()
