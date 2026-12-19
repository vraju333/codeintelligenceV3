"""Verify class-scoped indexed history from the exact old/new Git blob."""
import ast
import re
import subprocess
from collections import OrderedDict
from time import monotonic

HUNK=re.compile(r'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')
OWNER=re.compile(r'\[CI_AST_OWNER:([^\]]+)\]')


def owner_matches(owner, scope):
    return owner==scope or owner.startswith(scope+'.') or ('.' not in scope and scope in owner.split('.'))


def class_lines(source):
    return _structure(ast.parse(source))[0]


def _structure(tree):
    classes=[];assignments=[]
    class Visitor(ast.NodeVisitor):
        def __init__(self): self.owner=[]
        def visit_ClassDef(self,node):
            self.owner.append(node.name)
            start=min([node.lineno]+[d.lineno for d in node.decorator_list])
            classes.append((start,node.end_lineno,'.'.join(self.owner)))
            self.generic_visit(node);self.owner.pop()
        def visit_FunctionDef(self,node):
            self.owner.append(node.name)
            self.generic_visit(node);self.owner.pop()
        visit_AsyncFunctionDef=visit_FunctionDef
        def record(self,node,targets):
            for target in targets:
                name=target.id if isinstance(target,ast.Name) else target.attr if isinstance(target,ast.Attribute) and isinstance(target.value,ast.Name) and target.value.id=='self' else None
                if name: assignments.append((node.lineno,node.end_lineno,name))
            self.generic_visit(node)
        def visit_Assign(self,node): self.record(node,node.targets)
        def visit_AnnAssign(self,node): self.record(node,[node.target])
    Visitor().visit(tree)
    return classes,assignments


class ScopedHistory:
    """Reuse indexed method tags and batch-read untagged line ownership.

    A Git hunk header is context, not a class declaration. For untagged
    changes verify the exact line on its own side of the hunk in the immutable
    blob. Identical lines that could belong to different classes stay out.
    """
    def __init__(self,repo,scope,budget=30):
        self.repo,self.scope=repo,scope
        self.remaining=budget
        self.cache=OrderedDict()
        self.blobs=OrderedDict()
        self.complete=True
        self.reader=None
        self.reason_counts={}
    def __enter__(self):
        from services.agent.history_batch import HistoricalSources
        self.reader=HistoricalSources(self.repo).__enter__()
        return self
    def __exit__(self,*args):
        if self.reader is not None:
            self.reader.__exit__(*args);self.reader=None
    def _incomplete(self,reason):
        self.complete=False
        self.reason_counts[reason]=self.reason_counts.get(reason,0)+1
    def _snapshot(self,revision,path):
        key=revision,path
        if key in self.cache:
            self.cache.move_to_end(key);return self.cache[key]
        started=monotonic()
        try:
            if self.remaining<=0: raise TimeoutError('Class scope verification budget exceeded')
            if self.reader is not None:
                oid,raw=self.reader.read_blob(revision,path,deadline=started+self.remaining)
            else:
                raw=subprocess.check_output(['git','-C',str(self.repo),'show',revision+':'+path],stderr=subprocess.DEVNULL,timeout=self.remaining)
                import hashlib
                oid=hashlib.sha256(raw).digest()
            if len(raw)>4_000_000: raise ValueError('Source snapshot too large')
            if oid not in self.blobs:
                # Let Python honor source encoding declarations.
                import io,tokenize
                encoding,_=tokenize.detect_encoding(io.BytesIO(raw).readline)
                source=raw.decode(encoding)
                classes,assignments=_structure(ast.parse(source)) if self.scope.rsplit('.',1)[-1] in source else ([],[])
                self.blobs[oid]=(source.splitlines(),classes,assignments)
                if len(self.blobs)>48:self.blobs.popitem(last=False)
            self.blobs.move_to_end(oid)
            result=self.blobs[oid]
        finally:
            self.remaining-=monotonic()-started
        self.cache[key]=result
        if len(self.cache)>48:self.cache.popitem(last=False)
        return result

    def _positions(self,sha,path,hunk,line,assignment_filter=None):
        match=HUNK.match(hunk)
        if not match or line[:1] not in ('+','-'): raise ValueError('No exact hunk position')
        added=line[0]=='+'
        start,count=(match.group(3),match.group(4)) if added else (match.group(1),match.group(2))
        start,count=int(start),int(count) if count is not None else 1
        lines,classes,assignments=self._snapshot(sha if added else sha+'^',path)
        if not count or start<1 or start+count-1>len(lines): raise ValueError('Invalid hunk range')
        if assignment_filter is not None and not any(name in assignment_filter and a<=start+count-1 and b>=start for a,b,name in assignments):
            return [],assignments
        numbers=[i for i in range(start,start+count) if lines[i-1]==line[1:]]
        if not numbers: raise ValueError('Indexed line not found on its Git side')
        def owner(i):
            candidates=[s for s in classes if s[0]<=i<=s[1]]
            return min(candidates,key=lambda x:x[1]-x[0])[2] if candidates else ''
        return [(i,owner(i)) for i in numbers],assignments

    def verify(self,sha,path,hunk,line):
        if not path.endswith('.py'): return None
        tagged=OWNER.findall(hunk)
        if tagged:
            # Method tags were created from the precise changed-line AST, not
            # the hunk context. A scope must be in the enclosing owner, not the
            # method's own name.
            matching=[o for o in tagged if '.' in o and owner_matches(o.rsplit('.',1)[0],self.scope)]
            if matching and len(matching)==len(tagged): return matching[0]
            if matching:self._incomplete('AMBIGUOUS_INDEX_OWNER')
            return None
        try:
            positions,_=self._positions(sha,path,hunk,line)
            owners={owner for _,owner in positions}
            matching={o for o in owners if owner_matches(o,self.scope)}
            if matching and matching==owners and len(matching)==1: return next(iter(matching))
            if matching:self._incomplete('AMBIGUOUS_LINE_OWNER')
        except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError,ValueError,RecursionError):
            self._incomplete('GIT_SIDE_UNVERIFIED')
        return None

    def matches(self,sha,path,hunk,line):
        return self.verify(sha,path,hunk,line) is not None

    def verify_record(self,sha,record):
        owner=self.verify(sha,record['path'],record['hunk'],record['line'])
        if owner is None:return False
        record['verified_owner']=owner
        record['owner_verification']='INDEXED_AST_OWNER' if OWNER.search(record['hunk']) else 'COMMITTED_GIT_SIDE'
        return True

    def assignment_names(self,sha,path,hunk,line,names):
        """Return only exact in-scope assignment/continuation ownership."""
        if not path.endswith('.py') or not line[1:].strip() or line[1:].lstrip().startswith('#'): return set()
        tagged=OWNER.findall(hunk)
        if tagged and not any('.' in o and owner_matches(o.rsplit('.',1)[0],self.scope) for o in tagged): return set()
        positions,assignments=self._positions(sha,path,hunk,line,assignment_filter=names)
        if not all(owner_matches(o,self.scope) for _,o in positions): return set()
        options=[{name for start,end,name in assignments if start<=i<=end and name in names} for i,_ in positions]
        return set.intersection(*options) if options else set()
