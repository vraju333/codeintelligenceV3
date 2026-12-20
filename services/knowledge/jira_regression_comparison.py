"""Compare existing scoped QA rows and suggest static regression review candidates."""
import json
from collections import defaultdict
from time import monotonic
from services.knowledge.cross_source_relevance import row_data, ticket_keys
from services.agent.python_ask_dsl import mentions, normalized

SCOPE=('Indexed structured test rows with explicit ticket references. Test identity is document/sheet + Test ID; '
       'different suites are never merged on ID alone. Definition differences are not chronological changes. '
       'Regression candidates link existing tests to changed source symbols directly or via a ticket-linked mapping; '
       'no test generation, execution, baseline, or runtime coverage verification.')
TEST_FIELDS=('Scenario','Input','Expected result','Attribute','Test case','Preconditions','Steps','Method','Function')
MAX_LINKED_ROWS=2000
MAX_CANDIDATES=250


def _suite(document):
    # Structured workbook rows have "document.xlsx#Sheet:row"; do not
    # collapse distinct sheets, filenames or namespaces.
    base,sep,row=str(document).rpartition(':')
    return base if sep and '#' in base and row.isdigit() else str(document)


def _id(value): return str(value or '').strip()


def _definition(row):
    # Execution status and ticket linkage are provenance, not test definition.
    ignored={'Test ID','Requirement ID','JIRA','Execution status','Actual result','Version / status'}
    return json.dumps({k:v for k,v in row.items() if k not in ignored},ensure_ascii=False,sort_keys=True,default=str)


def _evidence(item,row):
    return dict(document=item.get('document'),version=item.get('version'),chunk=item.get('chunk'),
                row=row,execution_verified=False,implementation_verified=False)


def _short(group):
    return dict(suite=group['suite'],test_id=group['test_id'])


def _matches_field(text, field):
    # Full normalized field token only; don't retrieve a different field
    # just because it has a shared prefix or suffix.
    return bool(field and mentions(str(text or ''),field))


def _field_leaf(value):
    # Explicit mapping source/target may be qualified (a.b or a/b).
    # No inference of the receiver type or global field identity.
    value=str(value or '').strip()
    return value.replace('/','.').rsplit('.',1)[-1]


def _symbol_ref(group):
    return dict(path=group['path'],symbol=group['symbol'],kind=group['kind'],
                shas=sorted({c['sha'] for c in group.get('changes',[])}))


def compare_existing_qa(project, keys, chunks, symbols, *, max_rows=MAX_LINKED_ROWS, budget=10):
    first,second=keys
    keys=[first,second]
    result=dict(status='NOT_FOUND',scope=SCOPE,requested_jira_keys=keys,
                existing_test_ticket=first,change_ticket=second,by_jira={k:[] for k in keys},
                common_tests=[],unique_tests={k:[] for k in keys},regression_candidates=[],
                code_status=symbols.get('status','UNAVAILABLE'),execution_verified=False,
                definition_order_verified=False,coverage_complete=True)
    deadline=monotonic()+budget
    groups={k:{} for k in keys}
    mappings=[]
    seen=set()
    for item in chunks:
        if monotonic()>=deadline:
            result['coverage_complete']=False
            break
        if item.get('project')!=project: continue
        row=row_data(item)
        if not isinstance(row,dict): continue
        refs=ticket_keys(item)&set(keys)
        if not refs or not (_id(row.get('Test ID')) or _id(row.get('Mapping ID'))):continue
        identity=(item.get('document'),item.get('version'),item.get('chunk'))
        if identity in seen:continue
        if len(seen)>=max_rows:
            result['coverage_complete']=False
            break
        seen.add(identity)
        if _id(row.get('Mapping ID')):
            mappings.append((refs,row,_evidence(item,row)))
        if not _id(row.get('Test ID')):continue
        identifier=(_suite(item.get('document')),_id(row['Test ID']))
        for key in sorted(refs):
            group=groups[key].setdefault(identifier,dict(suite=identifier[0],test_id=identifier[1],records=[]))
            group['records'].append(_evidence(item,row))
    for key in keys:
        result['by_jira'][key]=[groups[key][i] for i in sorted(groups[key])]
    a,b=set(groups[first]),set(groups[second])
    for identity in sorted(a&b):
        group=groups[first][identity]
        same={_definition(e['row']) for e in group['records']}=={_definition(e['row']) for e in groups[second][identity]['records']}
        result['common_tests'].append(dict(_short(group),definition_status='SAME_DEFINITION' if same else 'DIFFERING_DEFINITIONS'))
    result['unique_tests']={first:[_short(groups[first][i]) for i in sorted(a-b)],second:[_short(groups[second][i]) for i in sorted(b-a)]}
    # Only production symbols whose actual AST changed on the requested change
    # ticket. An unrelated interval commit cannot create a candidate.
    change=symbols.get('by_jira',{}).get(second,{})
    fields=[g for g in change.get('attributes',[]) if not g.get('is_test')]
    methods=[g for g in change.get('methods',[]) if not g.get('is_test')]
    first_maps=[(r,e) for refs,r,e in mappings if first in refs]
    mapped_pairs={tuple(sorted({normalized(_field_leaf(r.get(k))) for k in ('Source attribute','Target attribute') if _field_leaf(r.get(k))})) for r,_ in first_maps}
    mapped_pairs.discard(())
    maps_by_field=defaultdict(list)
    for mapping,evidence in first_maps:
        mapped=[_field_leaf(mapping.get(k)) for k in ('Source attribute','Target attribute')]
        mapped=[x for x in mapped if x]
        for leaf in {normalized(x) for x in mapped}:
            maps_by_field[leaf].append((mapping,evidence,mapped))
    def expired():
        if monotonic()>=deadline:
            result['coverage_complete']=False
            return True
        return False
    for group in result['by_jira'][first]:
        if expired():break
        reasons={}
        def add(basis,g,mapping=None):
            ref=_symbol_ref(g)
            identity=(basis,ref['path'],ref['symbol'],mapping.get('document') if mapping else None,mapping.get('chunk') if mapping else None)
            reasons.setdefault(identity,dict(basis=basis,symbol=ref,**({'mapping':mapping} if mapping else {})))
        for test in group['records']:
            if expired():break
            row=test['row']
            descriptive=' '.join(str(row.get(f) or '') for f in TEST_FIELDS)
            attribute=normalized(row.get('Attribute') or '')
            for field in fields:
                if expired():break
                leaf=field['symbol'].rsplit('.',1)[-1]
                # A simple unqualified identifier is only a static field-name
                # association, never a guarantee of class/type binding.
                if attribute and attribute in (normalized(leaf),normalized(field['symbol'])) or (len(leaf)>=4 and _matches_field(descriptive,leaf)):
                    add('DIRECT_FIELD_NAME',field)
                for mapping,evidence,mapped in maps_by_field.get(normalized(leaf),[]):
                    if expired():break
                    if any(_matches_field(descriptive,x) for x in mapped):
                        add('QA_MAPPING_FIELD_MATCH',field,evidence)
                    elif (mapping.get('Requirement ID') and _id(mapping['Requirement ID'])==_id(row.get('Requirement ID'))) or len(mapped_pairs)==1:
                        # The linked ticket's only mapped field pair (or explicit
                        # shared requirement) supports a conservative ticket-level
                        # review candidate, not proof that every case covers it.
                        add('TICKET_MAPPING_ASSOCIATION',field,evidence)
            for method in methods:
                if expired():break
                leaf=method['symbol'].rsplit('.',1)[-1]
                explicit=normalized(row.get('Method') or row.get('Function') or '')
                # For business prose require full qualified method or a
                # distinctive identifier, never a bare generic short verb.
                qualified=method['symbol']
                if (explicit and explicit in (normalized(leaf),normalized(qualified))) or ('.' in qualified and qualified in descriptive):
                    add('DIRECT_METHOD_NAME',method)
                elif ('_' in leaf and len(leaf)>=7 and _matches_field(descriptive,leaf)):
                    add('DIRECT_METHOD_NAME',method)
        if reasons:
            if len(result['regression_candidates'])>=MAX_CANDIDATES:
                result['coverage_complete']=False
                break
            listed=list(reasons.values())
            result['regression_candidates'].append(dict(_short(group),records=group['records'],reasons=listed[:50],
                reasons_truncated=len(listed)>50,status='REVIEW_CANDIDATE',execution_verified=False,coverage_verified=False))
            if len(listed)>50:result['coverage_complete']=False
    # Missing QA evidence is not evidence of missing tests or absence of impact.
    result['has_indexed_tests']={k:bool(groups[k]) for k in keys}
    result['code_coverage_complete']=bool(symbols.get('coverage_complete'))
    result['status']='PARTIAL' if not result['coverage_complete'] or not result['code_coverage_complete'] else ('FOUND' if a or b else 'NOT_FOUND')
    return result
