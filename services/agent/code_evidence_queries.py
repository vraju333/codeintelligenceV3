"""Explicit code evidence routes; no runtime assertions."""
import ast
import re
import subprocess
from time import monotonic


def special_route(q):
    patterns = [
        (r'(?:show me |show |find |list )?(?:the )?(?:complete |full )?history of ([\w.-]+)', 'literal_history', ('GIT',)),
        (r'why was ([\w.-]+) removed', 'removal_reason', ('GIT','JIRA')),
        (r'is ([\w.-]+) currently blocked', 'current_domain', ('SOURCE_CODE','JIRA')),
        (r'which methods (?:are using|use) ([A-Za-z_]\w*)', 'symbol_references', ('SOURCE_CODE',)),
        (r'what functionality is impacted if i (?:modify|change) ([A-Za-z_]\w*)', 'symbol_impact', ('SOURCE_CODE','GIT','JIRA')),
        (r'what is the difference between the two latest ([A-Za-z][\w]*-\d+) commits', 'commit_comparison', ('GIT','JIRA')),
    ]
    for pattern, intent, sources in patterns:
        m = re.fullmatch(pattern, q, re.I)
        if m:
            if intent == 'literal_history' and '.' not in m[1]:
                continue  # preserve existing symbol route
            return intent, m[1].upper() if intent == 'commit_comparison' else m[1], sources
    return None


def literal_history(project, literal):
    from services.agent import compact_history_index as index
    from services.agent.history_index import location, refs
    from database import engine
    import re
    key, snapshot = location(project), refs(project)
    index.ensure_schema()
    groups = {}
    pattern = re.compile(r'(?<![\w.@-])'+re.escape(literal)+r'(?![\w.-])')
    with engine.begin() as db:
        db.exec_driver_sql('SELECT pg_advisory_xact_lock_shared(hashtextextended(%s, 1435))', (key,))
        if not index.current(db,key,snapshot):
            return {'status':'INDEX_REQUIRED','commits':[]}
        for sha,subject,stamp,path,hunk,line in index.git_matching_rows(db,re.findall(r'\w+',literal)[0],key):
            if line[:1] not in ('+','-') or not pattern.search(line[1:]) or line[1:].lstrip().startswith('#'):
                continue
            c=groups.setdefault(sha,dict(sha=sha,subject=subject,committed_epoch=stamp,matches=[]))
            c['matches'].append(dict(path=path,hunk=hunk,line=line,kind='SYMBOL_REFERENCE'))
    if refs(project)!=snapshot:
        return {'status':'INDEX_REQUIRED','commits':[]}
    commits=sorted(groups.values(),key=lambda c:(c['committed_epoch'],c['sha']))
    return dict(status='FOUND' if commits else 'NOT_FOUND',commits=commits[:100],total_commits=len(commits),truncated=len(commits)>100,scope='Indexed changed lines across local refs; chronological; not runtime evidence')


def source_references(project, symbol, owner_scope="", budget=40):
    from services.agent.history_batch import HistoricalSources
    deadline = monotonic() + budget
    def remaining():
        seconds = deadline - monotonic()
        if seconds <= 0:
            raise subprocess.TimeoutExpired("source evidence budget", budget)
        return seconds
    def git(*args):
        return subprocess.check_output(['git','-C',str(project),*args],timeout=min(20,remaining()),stderr=subprocess.DEVNULL)
    result=dict(status='UNABLE_TO_VERIFY',scope='Committed HEAD; static reference candidates, not transitive impact',references=[])
    try:
        sha=git('rev-parse','HEAD').decode().strip()
        # Native Git content search over the complete committed tree, then AST verification.
        from services.agent.python_history_search import variants
        names=variants(symbol)
        if not names or any(not n.isidentifier() for n in names): raise ValueError('Invalid symbol')
        pattern='(^|[^[:alnum:]_])('+'|'.join(names)+')([^[:alnum:]_]|$)'
        scan=subprocess.run(['git','-C',str(project),'grep','-ilz','-E',pattern,sha,'--','*.py'],capture_output=True,timeout=min(30,remaining()))
        if scan.returncode not in (0,1): raise ValueError('Git candidate search failed')
        paths=[p.decode().split(':',1)[1] for p in scan.stdout.split(b'\0') if p]
        skipped=[]
        with HistoricalSources(project) as reader:
            for i, path in enumerate(paths):
                if monotonic() >= deadline:
                    skipped.extend(paths[i:])
                    break
                try:
                    _, raw = reader.read_blob(sha,path,deadline=deadline)
                    tree=ast.parse(raw.decode('utf-8-sig'))
                except (OSError,SyntaxError,UnicodeError,subprocess.SubprocessError,ValueError,RecursionError):
                    skipped.append(path); continue
                normalize = lambda name: name.replace('_', '').casefold()
                matches = lambda name: normalize(name) == normalize(symbol)
                aliases={symbol}
                for n in ast.walk(tree):
                    if isinstance(n,ast.ImportFrom):
                        aliases.update(a.asname or a.name for a in n.names if matches(a.name))
                class Visitor(ast.NodeVisitor):
                    def __init__(self): self.owner=[]
                    def visit_ClassDef(self,n):
                        self.owner.append(n.name); self.generic_visit(n); self.owner.pop()
                    def visit_FunctionDef(self,n):
                        self.owner.append(n.name)
                        if matches(n.name):
                            result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.name,expression=ast.unparse(n).splitlines()[0],reference_kind='DECLARATION'))
                        self.generic_visit(n); self.owner.pop()
                    def visit_arg(self,n):
                        if matches(n.arg):
                            result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.arg,expression=ast.unparse(n),reference_kind='PARAMETER'))
                        self.generic_visit(n)
                    visit_AsyncFunctionDef=visit_FunctionDef
                    def visit_Assign(self,n):
                        for target in n.targets:
                            name = target.id if isinstance(target,ast.Name) else target.attr if isinstance(target,ast.Attribute) else ''
                            if matches(name):
                                result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=name,expression=ast.unparse(n),reference_kind='ASSIGNMENT',instance_assignment=isinstance(target,ast.Attribute) and isinstance(target.value,ast.Name) and target.value.id=='self'))
                        self.generic_visit(n)
                    def visit_AnnAssign(self,n):
                        instance=isinstance(n.target,ast.Attribute) and isinstance(n.target.value,ast.Name) and n.target.value.id=='self'
                        name=n.target.id if isinstance(n.target,ast.Name) else n.target.attr if instance else ''
                        if name and matches(name):
                            result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=name,expression=ast.unparse(n),reference_kind='DECLARATION',instance_assignment=instance))
                            if n.value: self.visit(n.value)
                            self.visit(n.annotation)
                        else: self.generic_visit(n)
                    def visit_Name(self,n):
                        if n.id in aliases or matches(n.id):
                            result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.id, expression=ast.unparse(n),reference_kind='WRITE' if isinstance(n.ctx,ast.Store) else 'READ'))
                    def visit_keyword(self,n):
                        if self.owner and n.arg and matches(n.arg):
                            result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.arg,expression=ast.unparse(n),reference_kind='KEYWORD_ARGUMENT'))
                        self.generic_visit(n)
                    def visit_Attribute(self,n):
                        if matches(n.attr):
                            result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.attr, expression=ast.unparse(n),reference_kind='WRITE' if isinstance(n.ctx,ast.Store) else 'READ'))
                        self.generic_visit(n)
                start=len(result['references'])
                try:
                    Visitor().visit(tree)
                    # Walk each file once for function boundaries, rather than
                    # walking its entire AST again for every matching reference.
                    funcs=[n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef))]
                    contexts={}
                    for ref in result['references'][start:]:
                        owners=[n for n in funcs if n.lineno <= ref['line'] <= n.end_lineno]
                        ref['owner_kind']='method' if owners else 'declaration'
                        if not owners: continue
                        owner=min(owners,key=lambda n:n.end_lineno-n.lineno)
                        if owner not in contexts:
                            conditions={}
                            for n in ast.walk(owner):
                                if isinstance(n,ast.If):
                                    for line in {x.lineno for x in ast.walk(n.test) if hasattr(x,'lineno')}:
                                        if n.lineno <= line <= n.end_lineno:
                                            conditions.setdefault(line,[]).append(ast.unparse(n.test))
                            contexts[owner]=([ast.unparse(d) for d in owner.decorator_list],conditions)
                        decorators,conditions=contexts[owner]
                        ref['decorators']=decorators
                        ref['conditions']=conditions.get(ref['line'],[])
                except (ValueError,RecursionError):
                    del result['references'][start:]
                    skipped.append(path)
        if owner_scope:
            result['references']=[r for r in result['references'] if r['owner']==owner_scope or r['owner'].startswith(owner_scope+'.') or ('.' not in owner_scope and owner_scope in r['owner'].split('.'))]
        # A bare usage or a parameter isn't evidence of a declared class field.
        refs=result['references']
        declarations=[r for r in refs if r['reference_kind'] in ('ASSIGNMENT','DECLARATION') and r['owner_kind']=='declaration']
        declarations += [r for r in refs if r['reference_kind'] in ('ASSIGNMENT','DECLARATION') and r['owner_kind']=='method' and r.get('instance_assignment')]
        result.update(status='PARTIAL' if skipped else 'FOUND' if refs else 'NOT_FOUND',commit=sha,candidate_files=len(paths),skipped_files=skipped,
                      declaration_status='FOUND' if declarations else ('PARTIAL' if skipped else 'NO_EXPLICIT_DECLARATION'),declarations=declarations, search_complete=not skipped)
        if skipped and monotonic() >= deadline:
            result['reason']='Source evidence time budget reached; unscanned files are listed in skipped_files.'
    except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError,ValueError):
        result.update(reason='Unable to scan complete committed snapshot',search_complete=False)
    return result


def compare_commits(history):
    result = dict(history)
    commits = history.get('commits', [])[:2]
    result.update(commits=commits, matched_ticket_commits=history.get('total_commits',len(commits)), total_commits=len(commits), page=1, page_size=2, has_next=False, comparison_scope='Individual changed lines; not endpoint-to-endpoint diff')
    summaries=[]
    for commit in commits:
        files=[]
        for f in commit.get('files',[]):
            lines=[pair[1] for pair in f.get('changes',[]) if isinstance(pair,(list,tuple)) and len(pair)>1]
            files.append(dict(path=f['path'], added=[x[1:].strip() for x in lines if x.startswith('+') and x[1:].strip()], removed=[x[1:].strip() for x in lines if x.startswith('-') and x[1:].strip()], truncated=f.get('truncated',False)))
        summaries.append(dict(sha=commit['sha'],subject=commit['subject'],files=files))
    result['comparison']=dict(status='AVAILABLE' if len(commits)==2 and history.get('status')=='FOUND' else 'INCOMPLETE',latest=summaries[0] if summaries else None,previous=summaries[1] if len(summaries)>1 else None,summary='Latest: '+summaries[0]['subject']+'; Previous: '+summaries[1]['subject'] if len(summaries)==2 else None)
    return result


def list_attributes(project, owner_scope=""):
    """Enumerate explicit class fields and self assignments in committed Python source."""
    def git(*args):
        return subprocess.check_output(['git','-C',str(project),*args],timeout=30,stderr=subprocess.DEVNULL)
    result=dict(status='UNABLE_TO_VERIFY',scope='Committed HEAD; explicit class and instance declarations only',references=[],skipped_files=[])
    try:
        sha=git('rev-parse','HEAD').decode().strip()
        paths=[p.decode() for p in git('ls-tree','-r','--name-only','-z',sha).split(b'\0') if p.endswith(b'.py')]
        result.update(commit=sha,candidate_files=len(paths))
        for path in paths:
            try: tree=ast.parse(git('show',sha+':'+path).decode('utf-8-sig'))
            except (SyntaxError,UnicodeError,subprocess.SubprocessError):
                result['skipped_files'].append(path); continue
            class Visitor(ast.NodeVisitor):
                def __init__(self): self.classes=[]; self.functions=[]
                def visit_ClassDef(self,node):
                    self.classes.append(node.name); self.generic_visit(node); self.classes.pop()
                def visit_FunctionDef(self,node):
                    self.functions.append(len(self.classes)); self.generic_visit(node); self.functions.pop()
                visit_AsyncFunctionDef=visit_FunctionDef
                def record(self,node,targets):
                    if not self.classes: return
                    owner='.'.join(self.classes)
                    if owner_scope and owner!=owner_scope and not owner.endswith('.'+owner_scope): return
                    in_method=bool(self.functions and self.functions[-1]==len(self.classes))
                    for target in targets:
                        name=target.id if isinstance(target,ast.Name) and not in_method else target.attr if isinstance(target,ast.Attribute) and in_method and isinstance(target.value,ast.Name) and target.value.id=='self' else None
                        if name and not name.startswith('__'):
                            result['references'].append(dict(path=path,owner=owner,line=node.lineno,symbol=name,expression=ast.unparse(node),reference_kind='DECLARATION',owner_kind='declaration'))
                def visit_Assign(self,node): self.record(node,node.targets); self.generic_visit(node)
                def visit_AnnAssign(self,node): self.record(node,[node.target]); self.generic_visit(node)
            Visitor().visit(tree)
        result['status']='PARTIAL' if result['skipped_files'] else 'FOUND' if result['references'] else 'NOT_FOUND'
    except (OSError,subprocess.SubprocessError,UnicodeError,ValueError): result['reason']='Unable to scan committed source'
    return result
