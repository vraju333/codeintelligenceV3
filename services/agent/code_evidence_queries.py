"""Explicit code evidence routes; no runtime assertions."""
import ast
import re
import subprocess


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


def source_references(project, symbol):
    def git(*args):
        return subprocess.check_output(['git','-C',str(project),*args],timeout=20,stderr=subprocess.DEVNULL)
    result=dict(status='UNABLE_TO_VERIFY',scope='Committed HEAD; static reference candidates, not transitive impact',references=[])
    try:
        sha=git('rev-parse','HEAD').decode().strip()
        paths=[p.decode() for p in git('ls-tree','-r','--name-only','-z',sha).split(b'\0') if p.endswith(b'.py')]
        if len(paths)>500:
            return dict(result,reason='Static scan limit: 500 Python files')
        for path in paths:
            if int(git('cat-file','-s',sha+':'+path))>500000:
                return dict(result,reason='Static scan file size limit')
            tree=ast.parse(git('show',sha+':'+path).decode('utf-8-sig'))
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
                    self.owner.append(n.name); self.generic_visit(n); self.owner.pop()
                visit_AsyncFunctionDef=visit_FunctionDef
                def visit_AnnAssign(self,n):
                    if isinstance(n.target,ast.Name) and matches(n.target.id):
                        result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=symbol,expression=ast.unparse(n),reference_kind='DECLARATION'))
                        if n.value: self.visit(n.value)
                        self.visit(n.annotation)
                    else: self.generic_visit(n)
                def visit_Name(self,n):
                    if self.owner and (n.id in aliases or matches(n.id)):
                        result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.id, expression=ast.unparse(n)))
                def visit_keyword(self,n):
                    if self.owner and n.arg and matches(n.arg):
                        result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.arg,expression=ast.unparse(n),reference_kind='KEYWORD_ARGUMENT'))
                    self.generic_visit(n)
                def visit_Attribute(self,n):
                    if self.owner and matches(n.attr):
                        result['references'].append(dict(path=path,owner='.'.join(self.owner),line=n.lineno,symbol=n.attr, expression=ast.unparse(n)))
                    self.generic_visit(n)
            Visitor().visit(tree)
            for ref in result['references']:
                if ref['path'] != path:
                    continue
                owners = [n for n in ast.walk(tree) if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.lineno <= ref['line'] <= n.end_lineno]
                ref['owner_kind'] = 'method' if owners else 'declaration'
                if owners:
                    owner = min(owners,key=lambda n:n.end_lineno-n.lineno)
                    ref['decorators'] = [ast.unparse(d) for d in owner.decorator_list]
                    ref['conditions'] = [ast.unparse(n.test) for n in ast.walk(owner) if isinstance(n,ast.If) and n.lineno <= ref['line'] <= n.end_lineno and any(x.lineno == ref['line'] for x in ast.walk(n.test) if hasattr(x,'lineno'))]
        result.update(status='FOUND' if result['references'] else 'NOT_FOUND',commit=sha)
    except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError,ValueError):
        result.update(reason='Unable to scan complete committed snapshot')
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
