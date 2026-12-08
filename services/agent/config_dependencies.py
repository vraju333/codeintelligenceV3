"""Bounded static candidate links from HEAD validators to imported constants."""
import ast
import subprocess
from pathlib import PurePosixPath

def imported_constants(project, groups):
    owners={(m['path'],m['hunk'].split('[CI_AST_OWNER:',1)[1].split(']',1)[0]) for c in groups.values() for m in c['matches'] if m['kind']=='VALIDATOR_ASSOCIATION' and '[CI_AST_OWNER:' in m['hunk']}
    links=set()
    for path,owner in sorted(owners)[:30]:
        try:
            source=subprocess.check_output(['git','-C',str(project),'show','HEAD:'+path],stderr=subprocess.DEVNULL,timeout=5).decode('utf-8')
            tree=ast.parse(source)
        except (OSError,subprocess.SubprocessError,UnicodeError,SyntaxError): continue
        imports={}
        for node in tree.body:
            if isinstance(node,ast.ImportFrom) and node.module and not node.level:
                module=node.module.replace('.','/')
                for alias in node.names:
                    if alias.name.isupper(): imports[alias.asname or alias.name]=(module+'.py',alias.name)
        for cls in tree.body:
            if not isinstance(cls,ast.ClassDef): continue
            for fn in cls.body:
                if not isinstance(fn,(ast.FunctionDef,ast.AsyncFunctionDef)) or cls.name+'.'+fn.name!=owner: continue
                for n in ast.walk(fn):
                    if isinstance(n,ast.Name) and isinstance(n.ctx,ast.Load) and n.id in imports:
                        module,constant=imports[n.id]; links.add((module,constant,path,owner))
    return sorted(links)[:30]
