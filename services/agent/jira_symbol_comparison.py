"""Compare syntax entities from actual ticket commit-parent Python blobs.

No index changes, no interval attribution, and no assertion of runtime impact.
"""
import ast
import hashlib
import io
import subprocess
import tokenize
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import PurePosixPath
from time import monotonic
from services.agent.history_batch import HistoricalSources

SCOPE = ('Exact subject-linked ticket commits reachable from committed HEAD, each against its first parent. '
         'Functions/methods and explicit class fields, self assignments, properties and validator associations only. '
         'Syntax changes are not verified behavior changes; shared commit subjects can associate a change with both tickets. '
         'Identities are file path + qualified name; file renames and dynamic/aliased attributes are not resolved.')
MAX_FILE_BYTES = 2_000_000
MAX_FILE_CHANGES = 150
MAX_SYMBOL_CHANGES = 800
MAX_EXCERPT = 320


def is_test(path):
    p=PurePosixPath(path.lower())
    return any(x in {'test','tests','testing','fixtures','mocks','benchmarks'} for x in p.parts[:-1]) or p.stem.startswith('test_') or p.stem.endswith('_test') or p.stem in {'tests','conftest'}


def _name(node):
    if isinstance(node,ast.Name): return node.id
    if isinstance(node,ast.Attribute): return node.attr
    return ''


def _targets(nodes):
    for node in nodes:
        if isinstance(node,(ast.Tuple,ast.List)):
            yield from _targets(node.elts)
        else:
            yield node


def syntax_entities(raw):
    """Map (kind, qualified name) to exact, content-based AST records.

    Attribute associations are intentionally conservative: an expression such
    as other.field cannot establish the type of other, and is not a declaration.
    """
    if len(raw)>MAX_FILE_BYTES: raise ValueError('Python blob exceeds verification size budget')
    encoding,_=tokenize.detect_encoding(io.BytesIO(raw).readline)
    source=raw.decode(encoding)
    tree=ast.parse(source)
    lines=source.splitlines()
    entities=defaultdict(list)
    stack=[]
    def record(kind,name,node,basis):
        start=min([node.lineno]+[d.lineno for d in getattr(node,'decorator_list',[])])
        end=node.end_lineno
        text='\n'.join(lines[start-1:end])
        fp=hashlib.sha256((basis+'\0'+ast.dump(node,include_attributes=False)).encode()).hexdigest()
        entities[(kind,name)].append(dict(fingerprint=fp,line=start,end_line=end,basis=basis,
                                         excerpt=text[:MAX_EXCERPT],excerpt_truncated=len(text)>MAX_EXCERPT))
    def owner(): return '.'.join(n for _,n in stack)
    class Visitor(ast.NodeVisitor):
        def visit_ClassDef(self,node):
            stack.append(('class',node.name));self.generic_visit(node);stack.pop()
        def visit_FunctionDef(self,node):
            kind='METHOD' if stack and stack[-1][0]=='class' else 'FUNCTION'
            prefix=owner()
            qualified='.'.join(filter(None,(prefix,node.name)))
            record(kind,qualified,node,'FUNCTION_SYNTAX')
            if kind=='METHOD':
                for decorator in node.decorator_list:
                    # Pydantic / attrs explicit field association; not runtime dataflow.
                    if isinstance(decorator,ast.Call) and _name(decorator.func) in ('field_validator','validator'):
                        fields=[a.value for a in decorator.args if isinstance(a,ast.Constant) and isinstance(a.value,str) and a.value.isidentifier()]
                        for name in set(fields):
                            record('ATTRIBUTE',prefix+'.'+name,node,'VALIDATOR_ASSOCIATION')
                    elif isinstance(decorator,ast.Attribute) and isinstance(decorator.value,ast.Name) and decorator.attr in ('validator','setter','deleter','getter'):
                        record('ATTRIBUTE',prefix+'.'+decorator.value.id,node,'VALIDATOR_ASSOCIATION' if decorator.attr=='validator' else 'PROPERTY_ACCESSOR')
                    elif _name(decorator)=='property':
                        record('ATTRIBUTE',prefix+'.'+node.name,node,'PROPERTY_ACCESSOR')
            stack.append(('function',node.name));self.generic_visit(node);stack.pop()
        visit_AsyncFunctionDef=visit_FunctionDef
        def assignment(self,node,targets):
            for target in _targets(targets):
                if stack and stack[-1][0]=='class' and isinstance(target,ast.Name):
                    record('ATTRIBUTE',owner()+'.'+target.id,node,'CLASS_FIELD')
                elif (len(stack)>=2 and stack[-1][0]=='function' and stack[-2][0]=='class'
                      and isinstance(target,ast.Attribute) and isinstance(target.value,ast.Name)
                      and target.value.id=='self'):
                    prefix='.'.join(n for _,n in stack[:-1])
                    record('ATTRIBUTE',prefix+'.'+target.attr,node,'INSTANCE_ASSIGNMENT')
            self.generic_visit(node)
        def visit_Assign(self,node): self.assignment(node,node.targets)
        def visit_AnnAssign(self,node): self.assignment(node,[node.target])
        def visit_AugAssign(self,node): self.assignment(node,[node.target])
    Visitor().visit(tree)
    return dict(entities)


def _changed_records(before,after):
    # Preserve only actual differing syntax records, never an unchanged
    # declaration just because an associated validator has changed.
    def difference(a,b):
        available=Counter(r['fingerprint'] for r in b)
        result=[]
        for record in a:
            fp=record['fingerprint']
            if available[fp]:
                available[fp]-=1
            else:
                result.append({k:v for k,v in record.items() if k!='fingerprint'})
        return result
    a,b=difference(before,after),difference(after,before)
    if not a and not b and [r['fingerprint'] for r in before]!=[r['fingerprint'] for r in after]:
        # Duplicate definitions can be order-sensitive. Retain both ordered sides.
        a=[{k:v for k,v in r.items() if k!='fingerprint'} for r in before]
        b=[{k:v for k,v in r.items() if k!='fingerprint'} for r in after]
    return a,b


def changes_for_file(before,after,path,item):
    for identity in sorted(set(before)|set(after)):
        old,new=before.get(identity,[]),after.get(identity,[])
        if [x['fingerprint'] for x in old]==[x['fingerprint'] for x in new]: continue
        a,b=_changed_records(old,new)
        if not a and not b: continue
        kind,name=identity
        yield dict(kind=kind,symbol=name,path=path,is_test=is_test(path),
                   sha=item['sha'],subject=item.get('subject',''),jira_keys=list(item.get('jira_keys',[])),
                   change='ADDED' if not old else 'REMOVED' if not new else 'MODIFIED',
                   before=a[:8],after=b[:8],evidence_truncated=len(a)>8 or len(b)>8)


def compare_symbols(repo, scope, keys, *, budget=25, max_files=MAX_FILE_CHANGES, max_changes=MAX_SYMBOL_CHANGES):
    """Use complete verified membership, not display-limited diff patches."""
    keys=list(keys)
    result=dict(status='UNAVAILABLE',scope=SCOPE,requested_jira_keys=keys,
                by_jira={k:dict(methods=[],attributes=[],scanned_file_commits=0) for k in keys},
                common_methods=[],common_attributes=[],unique_methods={k:[] for k in keys},
                unique_attributes={k:[] for k in keys},skipped_files=[],coverage_complete=False)
    c=scope.get('comparison',{})
    membership=c.get('ticket_file_comparison',{})
    if scope.get('status')!='FOUND' or membership.get('status')!='FOUND':
        result['reason']=c.get('reason') or membership.get('reason') or 'Verified ticket commit/file membership unavailable: '+str(scope.get('status'))
        return result
    result['head']=c.get('head')
    result['ticket_commits']=c.get('ticket_commits',{})
    deadline=monotonic()+budget
    # Process each commit/path once; shared ticket commits retain both associations.
    work={}
    for key in keys:
        for path,items in membership['by_jira'].get(key,{}).items():
            if not path.endswith('.py'): continue
            for item in items:
                entry=work.setdefault((item['sha'],path),[item,set()])
                entry[1].add(key)
    result['candidate_file_commits']=len(work)
    total=0
    scanned=0
    partial=False
    by_key={k:{} for k in keys}
    with HistoricalSources(repo) as reader:
        @lru_cache(maxsize=24)
        def snapshot(revision,path):
            _,raw=reader.read_blob(revision,path,deadline=deadline)
            return syntax_entities(raw)
        for i,((sha,path),(item,associated)) in enumerate(work.items()):
            if i>=max_files or total>=max_changes or monotonic()>=deadline:
                partial=True
                result['unscanned_file_commits']=len(work)-i
                break
            try:
                status=item.get('status','')
                if status not in ('A','M','D'):
                    raise ValueError('Unsupported Git file status: '+status)
                # Add/delete membership comes from exact Git name-status. Do not
                # interpret a failed blob read as a missing file.
                old={} if status=='A' else snapshot(sha+'^',path)
                new={} if status=='D' else snapshot(sha,path)
                records=list(changes_for_file(old,new,path,dict(item,jira_keys=sorted(associated))))
            except (OSError,ValueError,SyntaxError,UnicodeError,subprocess.SubprocessError,RecursionError) as exc:
                partial=True
                if len(result['skipped_files'])<50:
                    result['skipped_files'].append(dict(path=path,sha=sha,reason=str(exc)[:240]))
                continue
            scanned+=1
            for key in associated: result['by_jira'][key]['scanned_file_commits']+=1
            for record in records:
                if total>=max_changes:
                    partial=True
                    break
                total+=1
                ident=(record['kind'],record['path'],record['symbol'])
                for key in associated:
                    group=by_key[key].setdefault(ident,dict(kind=record['kind'],path=path,symbol=record['symbol'],is_test=record['is_test'],changes=[]))
                    group['changes'].append(record)
    result['scanned_file_commits']=scanned
    for key in keys:
        for ident,group in sorted(by_key[key].items()):
            result['by_jira'][key]['attributes' if ident[0]=='ATTRIBUTE' else 'methods'].append(group)
    for label in ('methods','attributes'):
        keep=lambda ident:(ident[0]=='ATTRIBUTE')==(label=='attributes')
        aset,bset=({x for x in by_key[k] if keep(x)} for k in keys)
        short=lambda ident:dict(kind=ident[0],path=ident[1],symbol=ident[2])
        result['common_'+label]=[short(x) for x in sorted(aset&bset)]
        result['unique_'+label]={keys[0]:[short(x) for x in sorted(aset-bset)],keys[1]:[short(x) for x in sorted(bset-aset)]}
    result['coverage_complete']=not partial
    result['status']='PARTIAL' if partial else 'FOUND' if total else 'NOT_FOUND'
    return result
