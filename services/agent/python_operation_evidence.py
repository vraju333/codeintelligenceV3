"""Read-only FastAPI route candidates from committed source references."""
import ast
import subprocess
from time import monotonic

HTTP_METHODS = {'get','post','put','patch','delete','head','options'}


def _name(node):
    if isinstance(node,ast.Name): return node.id
    if isinstance(node,ast.Attribute): return node.attr
    return ''


def _string(node):
    return node.value if isinstance(node,ast.Constant) and isinstance(node.value,str) else None


def _routers(tree):
    aliases={'APIRouter','FastAPI'}
    for n in tree.body:
        if isinstance(n,ast.ImportFrom) and n.module and n.module.split('.')[0]=='fastapi':
            aliases.update(a.asname or a.name for a in n.names if a.name in aliases)
    routers={}
    # A custom Router may be a project wrapper; retain as an unverified
    # candidate only, never claim the full mounted endpoint is known.
    for n in tree.body:
        if not isinstance(n,(ast.Assign,ast.AnnAssign)) or not isinstance(n.value,ast.Call): continue
        cls=_name(n.value.func)
        if cls not in aliases and not cls.lower().endswith('router'): continue
        prefix_node=next((k.value for k in n.value.keywords if k.arg=='prefix'),None)
        prefix=_string(prefix_node) if prefix_node is not None else ''
        for t in (n.targets if isinstance(n,ast.Assign) else [n.target]):
            if isinstance(t,ast.Name):
                routers[t.id]=(prefix,cls in aliases)
    return routers


def operation_evidence(repo, evidence, budget=30):
    from services.agent.history_batch import HistoricalSources
    deadline=monotonic()+budget
    operations=[]
    sha=evidence.get('commit')
    if not sha: return {'operations':operations,'status':'UNAVAILABLE'}
    refs=evidence.get('references',[])
    if not refs: return {'operations':operations,'status':'PARTIAL' if evidence.get('status')=='PARTIAL' else 'NOT_FOUND','skipped_files':[]}
    method_refs=[r for r in refs if r.get('owner_kind')=='method']
    owners={r.get('owner','').split('.')[-1] for r in method_refs}-{''}
    by_file={}
    for r in method_refs: by_file.setdefault(r.get('path'),[]).append(r)
    skipped=[]
    scan_complete=evidence.get('status')!='PARTIAL'
    seen=set()
    def scan_path(reader,path):
        try:
            _,raw=reader.read_blob(sha,path,deadline=deadline)
            tree=ast.parse(raw)
        except (OSError,subprocess.SubprocessError,SyntaxError,UnicodeError,ValueError,RecursionError):
            skipped.append(path)
            return
        routers=_routers(tree)
        if not routers and path not in by_file: return
        for n in ast.walk(tree):
            if not isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)): continue
            # Only HTTP-decorated functions can contribute operation evidence.
            # Avoid walking every ordinary (and nested) method's body.
            decorators=[d for d in n.decorator_list if isinstance(d,ast.Call)
                and isinstance(d.func,ast.Attribute) and isinstance(d.func.value,ast.Name)
                and d.func.attr in HTTP_METHODS]
            if not decorators: continue
            direct=any(r.get('owner','').split('.')[-1]==n.name and n.lineno<=r.get('line',0)<=n.end_lineno for r in by_file.get(path,[]))
            related=[]
            if not direct:
                calls={c.func.attr for c in ast.walk(n) if isinstance(c,ast.Call) and isinstance(c.func,ast.Attribute)}
                related=sorted(calls & owners)
                if not related: continue
            for d in decorators:
                router=d.func.value.id
                if router in routers:
                    prefix,known=routers[router]
                elif direct and router.lower().endswith('router'):
                    # An imported or custom router gives a direct HTTP decorator
                    # candidate; never guess its prefix.
                    prefix,known=None,False
                else:
                    continue
                if not known and not direct: continue
                endpoint=_string(d.args[0]) if d.args else _string(next((k.value for k in d.keywords if k.arg=='path'),None))
                if endpoint is None: continue
                route=(prefix or '')+endpoint
                ident=(path,n.lineno,d.func.attr,router,route)
                if ident in seen: continue
                seen.add(ident)
                reason='Direct source reference' if direct else 'Calls matching method name: '+', '.join(related)
                if not known: reason+='; custom router type not verified'
                if prefix is None: reason+='; dynamic router prefix unresolved'
                operations.append(dict(method=d.func.attr.upper(),path=route,file=path,line=n.lineno,
                    reason=reason,router=router,router_type_verified=known,
                    path_scope='ROUTER_LOCAL' if prefix is not None else 'DECLARED_PATH_ONLY',
                    prefix_resolved=prefix is not None))
    def scan_paths(reader,paths):
        for i,path in enumerate(paths):
            if monotonic()>=deadline:
                skipped.extend(paths[i:])
                return
            scan_path(reader,path)
    direct_paths=sorted(p for p in by_file if p and p.endswith('.py'))
    with HistoricalSources(repo) as reader:
        # Preserve the strongest evidence even if broad route discovery times out.
        scan_paths(reader,direct_paths)
        try:
            remaining=deadline-monotonic()
            if remaining<=0: raise subprocess.TimeoutExpired('route discovery',budget)
            scan=subprocess.run(['git','-C',str(repo),'grep','-lz','-E','APIRouter|FastAPI',sha,'--','*.py'],
                                capture_output=True,timeout=min(10,remaining))
            if scan.returncode not in (0,1): raise ValueError('Git route search failed')
            candidates={p.decode().split(':',1)[1] for p in scan.stdout.split(b'\0') if p}
            scan_paths(reader,sorted(candidates-set(direct_paths)))
        except (OSError,subprocess.SubprocessError,UnicodeError,ValueError):
            scan_complete=False
    return {'operations':operations,'status':'PARTIAL' if skipped or not scan_complete else ('FOUND' if operations else 'NOT_FOUND'),'skipped_files':skipped,'search_complete':scan_complete and not skipped,
            'scope':'Static router-local paths; mounted application prefixes and runtime calls are not verified'}
