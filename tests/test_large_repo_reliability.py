"""Regression coverage for configuration, normalized retrieval, class scope and APIs."""
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest
from unittest.mock import patch, MagicMock
from types import SimpleNamespace
import sys

from services.agent.assignment_history import recover_scoped
from services.agent.code_evidence_queries import source_references
from services.agent.configuration_defaults import declaration_links, resolve_configuration_defaults
from services.agent.historical_topic import attach_topic_patches
from services.agent.python_ask_dsl import compile_query
from services.agent.python_operation_evidence import operation_evidence
from services.agent.scoped_history import ScopedHistory


class GitFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo=Path(self.tmp.name)
        self.git('init','-q')
        self.git('config','user.name','Test')
        self.git('config','user.email','test@example.invalid')
    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.repo),*args],stderr=subprocess.DEVNULL).decode('utf-8')
    def write(self,path,text):
        p=self.repo/path;p.parent.mkdir(parents=True,exist_ok=True);p.write_text(text,encoding='utf-8')
    def commit(self,subject='fixture'):
        self.git('add','-A');self.git('commit','-qm',subject)
        return self.git('rev-parse','HEAD').strip()
    def changes(self,sha,path):
        raw=self.git('show','--format=','--no-renames','--unified=0',sha,'--',path)
        hunk=''
        for line in raw.splitlines():
            if line.startswith('@@'):hunk=line
            elif hunk and line.startswith(('+','-')):yield hunk,line


class ConfigurationTests(GitFixture):
    def setup_defaults(self):
        self.write('model.py',"""class Batch:
    max_items: int = attrs.field(factory=_integer_config_factory('processing', 'max_items_per_batch'), converter=attrs.converters.default_if_none(factory=_integer_config_factory('processing', 'max_items_per_batch')), validator=attrs.validators.instance_of(int))
class Other:
    max_items: int = 99
""")
        self.write('conf/defaults.yml','processing:\n  options:\n    max_items_per_batch:\n      default: "24"\n      description: maximum\nother:\n  max_items_per_batch:\n    default: "90"\n')
        self.write('tests/conf.yml','processing:\n  options:\n    max_items_per_batch:\n      default: "1"\n')
        self.commit()
    def test_config_default_exact_section_and_class(self):
        self.setup_defaults()
        evidence=source_references(self.repo,'max_items','Batch')
        rows=resolve_configuration_defaults(self.repo,evidence)
        self.assertEqual(len(rows),1)
        r=rows[0]
        self.assertEqual(r['repository_default'],'24')
        self.assertEqual(r['status'],'DECLARED_DEFAULT_FOUND')
        self.assertEqual(r['values'][0]['path'],'conf/defaults.yml')
        self.assertEqual(r['values'][0]['line'],4)
        self.assertEqual(r['lookup_basis'],'FACTORY_ARGUMENTS_CANDIDATE')
        self.assertIn('runtime overrides not verified',r['scope'])
    def test_conflicting_configuration_defaults_not_guessed(self):
        self.setup_defaults()
        self.write('other.yaml','processing:\n  max_items_per_batch:\n    default: 30\n')
        self.commit('conflicting defaults')
        r=resolve_configuration_defaults(self.repo,source_references(self.repo,'max_items','Batch'))[0]
        self.assertEqual(r['status'],'AMBIGUOUS')
        self.assertIsNone(r['repository_default'])
        self.assertEqual({v['value'] for v in r['values']},{'24','30'})
    def test_ini_value_not_claimed_declared_default(self):
        self.write('model.py','class Bucket:\n    limit=conf.getint("worker", "limit")\n')
        self.write('app.cfg','[worker]\nlimit = 7\n')
        self.commit()
        r=resolve_configuration_defaults(self.repo,source_references(self.repo,'limit','Bucket'))[0]
        self.assertEqual(r['status'],'CONFIG_VALUE_CANDIDATE')
        self.assertIsNone(r['repository_default'])
        self.assertEqual(r['values'][0]['value'],'7')
    def test_unrelated_literal_default_untouched(self):
        self.setup_defaults()
        self.assertEqual(resolve_configuration_defaults(self.repo,source_references(self.repo,'max_items','Other')),[])
    def test_missing_default_never_invented(self):
        self.write('model.py','class Bucket:\n    limit=conf.getint("worker", "limit")\n')
        self.write('app.cfg','[other]\nlimit = 7\n')
        self.commit()
        r=resolve_configuration_defaults(self.repo,source_references(self.repo,'limit','Bucket'))[0]
        self.assertEqual(r['status'],'NOT_FOUND')
        self.assertIsNone(r['repository_default'])


class NormalizationTests(GitFixture):
    def test_normalized_source_declaration_grounds_topic_history(self):
        self.write('model.py','class Bucket:\n    max_items: int = 3\n')
        self.commit()
        with patch('services.agent.python_intent.classify',return_value=dict(intent='historical_topic',target='max items',owner='')):
            r=compile_query('Show the history of max items',('requirements','',1),project=self.repo)
        self.assertEqual((r.intent,r.target,r.origin),('symbol','max_items','LLM'))
    def test_conceptual_topic_stays_topic(self):
        self.write('model.py','class Bucket:\n    max_items: int = 3\n')
        self.commit()
        with patch('services.agent.python_intent.classify',return_value=dict(intent='historical_topic',target='batch retry behavior',owner='')):
            r=compile_query('Show the history of batch retry behavior',('requirements','',1),project=self.repo)
        self.assertEqual((r.intent,r.target),('historical_topic','batch retry behavior'))
    def test_unavailable_source_keeps_original_topic_plan(self):
        with patch('services.agent.python_intent.classify',return_value=dict(intent='historical_topic',target='max items',owner='')), patch('services.agent.code_evidence_queries.source_references',side_effect=OSError('repository unavailable')):
            r=compile_query('Show the history of max items',('requirements','',1),project=self.repo)
        self.assertEqual((r.intent,r.target),('historical_topic','max items'))

    def test_test_only_declaration_not_promoted(self):
        self.write('tests/test_model.py','class Bucket:\n    max_items: int = 3\n')
        self.commit()
        with patch('services.agent.python_intent.classify',return_value=dict(intent='historical_topic',target='max items',owner='')):
            r=compile_query('Show the history of max items',('requirements','',1),project=self.repo)
        self.assertEqual(r.intent,'historical_topic')


class ScopeTests(GitFixture):
    def test_old_new_side_ownership_not_hunk_context(self):
        self.write('model.py','class Model:\n    value = 1\n\nclass Other:\n    value = 1\n')
        self.commit()
        self.write('model.py','class Model:\n    value = 2\n\nclass Other:\n    value = 3\n')
        sha=self.commit('two changes')
        with ScopedHistory(self.repo,'Model') as scope:
            rows=list(self.changes(sha,'model.py'))
           # Git may say class Model in the other hunk's context; exact side decides.
            found=[line for hunk,line in rows if scope.matches(sha,'model.py',hunk,line)]
            self.assertEqual(found,['-    value = 1','+    value = 2'])
            self.assertTrue(scope.complete)
    def test_root_class_scope_and_ambiguous_identical_lines(self):
        self.write('model.py','class Model:\n    value = 1\nclass Other:\n    value = 1\n')
        sha=self.commit()
        with ScopedHistory(self.repo,'Model') as scope:
            self.assertFalse(scope.matches(sha,'model.py','@@ -0,0 +1,4 @@','+    value = 1'))
            self.assertFalse(scope.complete)
            self.assertEqual(scope.reason_counts,{'AMBIGUOUS_LINE_OWNER':1})
    def test_tagged_owner_records_and_unverified_side_not_silent(self):
        self.write('model.py','class Model:\n    value = 1\n')
        sha=self.commit()
        with ScopedHistory(self.repo,'Model') as scope:
            rec=dict(path='model.py',hunk='@@ -0,0 +1,2 @@',line='+    value = 1')
            self.assertTrue(scope.verify_record(sha,rec))
            self.assertEqual(rec['verified_owner'],'Model')
            self.assertEqual(rec['owner_verification'],'COMMITTED_GIT_SIDE')
            self.assertFalse(scope.matches(sha,'model.py','@@ -0,0 +1,2 @@','+    value = 999'))
            self.assertFalse(scope.complete)
            self.assertFalse(scope.matches(sha,'model.py','[CI_AST_OWNER:Other.Model]','+    return value'))
            self.assertTrue(scope.matches(sha,'model.py','[CI_AST_OWNER:Model.run]','+    return value'))
    def test_many_source_candidates_share_one_read_only_batch_process(self):
        for i in range(220):
            self.write(f'modules/model_{i}.py',f'class Model:\n    value = {i}\n')
        sha=self.commit()
        with ScopedHistory(self.repo,'Model') as scope:
            for i in range(220):
                self.assertTrue(scope.matches(sha,f'modules/model_{i}.py','@@ -0,0 +1,2 @@',f'+    value = {i}'))
            self.assertTrue(scope.complete)
            self.assertIsNotNone(scope.reader.process)
            self.assertIsNone(scope.reader.process.poll())
        self.assertIsNone(scope.reader)

    def test_history_search_integration_keeps_scope_and_diffs(self):
        from services.agent import python_history_search as service
        self.write('model.py','class Model:\n    value = 1\n\nclass Other:\n    value = 2\n')
        self.commit('initial')
        self.write('model.py','class Model:\n    value = 4\n\nclass Other:\n    value = 5\n')
        sha=self.commit('modify both')
        indexed=[(sha,'modify both',2,'model.py',h,l) for h,l in self.changes(sha,'model.py')]
        def matched(*args):
            yield from indexed
        def file_rows(*args):
            yield from indexed
        engine=MagicMock()
        with patch.dict(sys.modules,{'database':SimpleNamespace(engine=engine)}), patch.object(service.index,'ensure_schema'), patch.object(service.index,'current',return_value=True), patch.object(service.index,'git_matching_rows',side_effect=matched), patch.object(service,'file_history_rows',side_effect=file_rows), patch.object(service,'location',return_value='local-project'), patch.object(service,'refs',return_value='refs'):
            result=service.search(self.repo,'value',owner_scope='Model')
        self.assertEqual(result['status'],'FOUND')
        self.assertTrue(result['owner_scope_verified'])
        self.assertTrue(result['assignment_search_complete'])
        self.assertEqual(result['total_commits'],1)
        matches=result['commits'][0]['matches']
        self.assertEqual({m['line'] for m in matches},{'-    value = 1','+    value = 4'})
        self.assertEqual({m['verified_owner'] for m in matches},{'Model'})
        self.assertIn('+    value = 4',result['commits'][0]['git_diffs'][0]['diff'])

    def test_scoped_assignment_recovery_keeps_only_owner(self):
        self.write('model.py','class Model:\n    items = [\n        1,\n    ]\n\nclass Other:\n    items = [\n        1,\n    ]\n')
        a=self.commit('initial')
        self.write('model.py','class Model:\n    items = [\n        1,\n        2,\n    ]\n\nclass Other:\n    items = [\n        1,\n        3,\n    ]\n')
        b=self.commit('add items')
        hunk,line=next((h,l) for h,l in self.changes(a,'model.py') if 'items =' in l)
        # The root has identical assignment headers in two classes; seed with
        # the exact method-tagged/class hunk from a later isolated change.
        self.write('model.py','class Model:\n    items = [  # declaration\n        1,\n        2,\n    ]\n\nclass Other:\n    items = [\n        1,\n        3,\n    ]\n')
        c=self.commit('declaration')
        hunk,line=next((h,l) for h,l in self.changes(c,'model.py') if l.startswith('+'))
        with ScopedHistory(self.repo,'Model') as scope:
            seed=dict(path='model.py',hunk=hunk,line=line,kind='ASSIGNMENT_CANDIDATE',matched_symbol='items')
            self.assertTrue(scope.verify_record(c,seed))
            groups={c:dict(matches=[seed])}
            def rows(*args):
                for sha in (c,b):
                    for h,l in self.changes(sha,'model.py'):
                        yield sha,'change',1,'model.py',h,l
            self.assertTrue(recover_scoped(None,'p',groups,['items'],rows,False,re.compile('APP-\\d+'),scope))
            self.assertEqual([m['line'] for m in groups[b]['matches']],['+        2,'])
            self.assertEqual(groups[b]['matches'][0]['verified_owner'],'Model')


class OperationAndTopicTests(GitFixture):
    def test_keyword_path_and_custom_router_direct_evidence(self):
        self.write('router.py',"""from fastapi import APIRouter as Router
public: Router = Router(prefix="/jobs")
custom = SpecializedRouter(prefix="/tasks")
@public.get(path="")
def list_items(limit):
    return limit
@public.post(path="/new")
def create_item(body):
    return body.limit
@custom.get(path="")
def custom_items(limit):
    return limit
@custom.get(path="/unrelated")
def unrelated():
    return 1
""")
        self.commit()
        r=operation_evidence(self.repo,source_references(self.repo,'limit'))
        self.assertEqual(r['status'],'FOUND')
        self.assertEqual({(o['method'],o['path']) for o in r['operations']},{('GET','/jobs'),('POST','/jobs/new'),('GET','/tasks')})
        custom=next(o for o in r['operations'] if o['path']=='/tasks')
        self.assertFalse(custom['router_type_verified'])
        self.assertEqual(custom['path_scope'],'ROUTER_LOCAL')
    def test_imported_router_candidate_without_guessed_prefix(self):
        self.write('handlers.py','from routes import job_router\n@job_router.get(path="/items")\ndef read(limit):\n    return limit\n')
        self.commit()
        ops=operation_evidence(self.repo,source_references(self.repo,'limit'))['operations']
        self.assertEqual(len(ops),1)
        self.assertEqual(ops[0]['path'],'/items')
        self.assertFalse(ops[0]['router_type_verified'])
        self.assertEqual(ops[0]['path_scope'],'DECLARED_PATH_ONLY')

    def test_dynamic_prefix_not_fabricated(self):
        self.write('router.py','from fastapi import APIRouter\nr=APIRouter(prefix=PREFIX)\n@r.get(path="/child")\ndef show(limit):\n    return limit\n')
        self.commit()
        r=operation_evidence(self.repo,source_references(self.repo,'limit'))['operations'][0]
        self.assertEqual(r['path'],'/child')
        self.assertEqual(r['path_scope'],'DECLARED_PATH_ONLY')
        self.assertFalse(r['prefix_resolved'])
    def test_topic_search_returns_patch_for_selected_page(self):
        from services.agent import historical_topic as service
        self.write('model.py','value=1\n');a=self.commit('retry task logic')
        self.write('model.py','value=2\n');b=self.commit('retry task change')
        engine=MagicMock()
        db=engine.begin.return_value.__enter__.return_value
        def sql(statement,args):
            return [(a,'retry task logic',1),(b,'retry task change',2)] if 'SELECT sha,subject' in statement else []
        db.exec_driver_sql.side_effect=sql
        with patch.dict(sys.modules,{'database':SimpleNamespace(engine=engine)}), patch.object(service.index,'ensure_schema'), patch.object(service.index,'current',return_value=True), patch.object(service,'location',return_value='p'), patch.object(service,'refs',return_value='snapshot'):
            result=service.search_topic(self.repo,'task retry behavior')
        self.assertEqual(result['total_commits'],2)
        self.assertEqual(result['commits'][0]['sha'],b)
        self.assertIn('-value=1',result['commits'][0]['git_diffs'][0]['diff'])
        self.assertIn('+value=2',result['commits'][0]['git_diffs'][0]['diff'])

    def test_topic_patches_real_parent_and_missing_git(self):
        self.write('model.py','value=1\n');a=self.commit('initial')
        self.write('model.py','value=2\n');b=self.commit('topic')
        rows=[dict(sha=b),dict(sha=a),dict(sha='f'*40)]
        attach_topic_patches(self.repo,rows)
        self.assertIn('-value=1',rows[0]['git_diffs'][0]['diff'])
        self.assertIn('+value=2',rows[0]['git_diffs'][0]['diff'])
        self.assertIn('+value=1',rows[1]['git_diffs'][0]['diff'])
        self.assertEqual(rows[2]['git_diffs'][0]['status'],'UNAVAILABLE')
        attach_topic_patches(self.repo,rows[:1],max_bytes=5)
        self.assertTrue(rows[0]['git_diffs'][0]['truncated'])


@unittest.skipUnless(os.environ.get('CI_AIRFLOW_EVIDENCE_DIR'),'Optional actual exported Airflow evidence')
class AirflowExportTests(unittest.TestCase):
    def load(self,filename):
        return json.loads((Path(os.environ['CI_AIRFLOW_EVIDENCE_DIR'])/filename).read_text(encoding='utf-8-sig'))
    def test_actual_declaration_factory_arguments(self):
        r=self.load('codeintelligence-evidence (11)(20261218-164528).json')
        links=declaration_links(r['source_evidence']['declarations'])
        self.assertEqual([(x['section'],x['key']) for x in links],[('core','max_active_runs_per_dag')])
        self.assertEqual(links[0]['owner'],'DAG')
    def test_actual_api_decorator_shape(self):
        r=self.load('codeintelligence-evidence (24)(10).json')
        paths={x['path'] for x in r['source_evidence']['references'] if any('path=' in d and ('router.get(' in d or 'router.post(' in d) for d in x.get('decorators',[]))}
        self.assertTrue(any(p.endswith('/routes/public/backfills.py') for p in paths))
        self.assertTrue(any(p.endswith('/routes/ui/backfills.py') for p in paths))


if __name__=='__main__':
    unittest.main()
