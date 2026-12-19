"""Find committed configuration defaults linked to field declarations.

Do not import/execute repository code, read runtime environment, or infer a
numeric value from another same-named field. Multiple source values are kept.
"""
import ast
import configparser
import subprocess
from pathlib import PurePosixPath
from time import monotonic

GETTERS={'get','getint','getfloat','getboolean'}
MAX_CONFIG_FILES=60
MAX_CONFIG_BYTES=2_000_000


def _name(node):
    return node.id if isinstance(node,ast.Name) else node.attr if isinstance(node,ast.Attribute) else ''


def _literal_pair(call):
    if not isinstance(call,ast.Call): return None
    args=call.args[:2]
    if len(args)!=2:
        kw={k.arg:k.value for k in call.keywords}
        args=[kw.get('section'),kw.get('key',kw.get('option'))]
    if all(isinstance(a,ast.Constant) and isinstance(a.value,str) and a.value for a in args):
        return tuple(a.value for a in args)
    return None


def declaration_links(declarations):
    links=[]
    seen=set()
    for decl in declarations:
        try: tree=ast.parse(decl.get('expression',''))
        except (SyntaxError,ValueError): continue
        for n in ast.walk(tree):
            if not isinstance(n,ast.Call): continue
            choices=[]
            if _name(n.func) in GETTERS:
                choices.append((n,'CONFIG_GETTER_ARGUMENTS'))
            for kw in n.keywords:
                if kw.arg in ('factory','default_factory','default') and isinstance(kw.value,ast.Call):
                    choices.append((kw.value,'CONFIG_GETTER_ARGUMENTS' if _name(kw.value.func) in GETTERS else 'FACTORY_ARGUMENTS_CANDIDATE'))
            for call,basis in choices:
                pair=_literal_pair(call)
                if not pair: continue
                identity=(decl.get('path'),decl.get('line'),pair)
                if identity in seen: continue
                seen.add(identity)
                links.append(dict(section=pair[0],key=pair[1],lookup=ast.unparse(call),lookup_basis=basis,
                    declaration_path=decl.get('path'),declaration_line=decl.get('line'),owner=decl.get('owner')))
    return links


def _test_path(path):
    return any(part.casefold() in ('test','tests','testing','fixtures','mocks','benchmarks') for part in PurePosixPath(path).parts[:-1])


def yaml_values(raw,section,key):
    import yaml
    from yaml.nodes import MappingNode,ScalarNode
    def fields(node,name):
        return [value for k,value in node.value if isinstance(k,ScalarNode) and k.value==name] if isinstance(node,MappingNode) else []
    # Accept a section at the top level or under a configuration container;
    # require exact section AND option, not loose key mentions.
    root=yaml.compose(raw,Loader=yaml.SafeLoader)
    for container in [root]+fields(root,'configuration')+fields(root,'config'):
        for sect in fields(container,section):
            for scope in [sect]+fields(sect,'options'):
                for option in fields(scope,key):
                    for value,kind in [(x,'DECLARED_DEFAULT') for x in fields(option,'default')]+([(option,'COMMITTED_CONFIG_VALUE')] if isinstance(option,ScalarNode) else []):
                        if isinstance(value,ScalarNode):
                            # Retain the source literal and its actual location.
                            yield dict(value=value.value,value_kind=kind,line=value.start_mark.line+1)


def ini_values(raw,section,key):
    parser=configparser.ConfigParser(interpolation=None,strict=True)
    parser.optionxform=str
    parser.read_string(raw)
    if not parser.has_section(section) or key not in parser._sections[section]: return
    active=False
    for line_no,line in enumerate(raw.splitlines(),1):
        text=line.strip()
        if text.startswith('[') and text.endswith(']'):
            active=text[1:-1]==section
        if active and any(text.partition(sep)[0].strip()==key and sep in text for sep in ('=',':')):
            yield dict(value=parser.get(section,key,raw=True),value_kind='COMMITTED_CONFIG_VALUE',line=line_no)
            return


def resolve_configuration_defaults(repo,evidence,budget=15):
    links=declaration_links(evidence.get('declarations',[]))
    sha=evidence.get('commit')
    if not links or not sha: return []
    import yaml
    deadline=monotonic()+budget
    def remaining():
        left=deadline-monotonic()
        if left<=0: raise TimeoutError('Configuration evidence budget exceeded')
        return min(left,5)
    results=[]; cache={}
    for link in links:
        section,key=link['section'],link['key']
        pair=(section,key)
        if pair not in cache:
            values=[];complete=True
            try:
                scan=subprocess.run(['git','-C',str(repo),'grep','-lz','-F','-e',key,sha,'--','*.yml','*.yaml','*.ini','*.cfg'],capture_output=True,timeout=remaining())
                if scan.returncode not in (0,1): raise ValueError('Configuration search failed')
                paths=sorted({p.decode('utf-8').split(':',1)[1] for p in scan.stdout.split(b'\0') if p})
                # Test fixture values do not establish application defaults.
                paths=[p for p in paths if not _test_path(p)]
                if len(paths)>MAX_CONFIG_FILES: complete=False
                for path in paths[:MAX_CONFIG_FILES]:
                    try:
                        data=subprocess.check_output(['git','-C',str(repo),'show',sha+':'+path],stderr=subprocess.DEVNULL,timeout=remaining())
                        if len(data)>MAX_CONFIG_BYTES: complete=False;continue
                        raw=data.decode('utf-8-sig')
                        parse=yaml_values if path.lower().endswith(('.yaml','.yml')) else ini_values
                        values.extend(dict(v,path=path,commit=sha) for v in parse(raw,section,key))
                    except (OSError,subprocess.SubprocessError,UnicodeError,ValueError,configparser.Error,yaml.YAMLError,RecursionError):
                        complete=False
            except (OSError,subprocess.SubprocessError,UnicodeError,ValueError):
                complete=False
            cache[pair]=(values,complete)
        values,complete=cache[pair]
        explicit=[v for v in values if v['value_kind']=='DECLARED_DEFAULT']
        candidates=explicit or values
        distinct={v['value'] for v in candidates}
        status=('PARTIAL' if not complete else 'NOT_FOUND' if not distinct else
                'AMBIGUOUS' if len(distinct)>1 else 'DECLARED_DEFAULT_FOUND' if explicit else 'CONFIG_VALUE_CANDIDATE')
        results.append(dict(link,status=status,values=values,search_complete=complete,
            repository_default=next(iter(distinct)) if status=='DECLARED_DEFAULT_FOUND' else None,
            scope='Committed configuration evidence; factory arguments are candidates unless directly resolved; runtime overrides not verified'))
    return results
