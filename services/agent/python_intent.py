"""Bounded structured intent fallback; only question text leaves the process."""
import json
import re
import urllib.request

SOURCES = {
    'symbol_jira': ('GIT','JIRA'), 'file_history': ('GIT',),
    'symbol': ('GIT',), 'symbol_references': ('SOURCE_CODE',),
    'symbol_impact': ('SOURCE_CODE','GIT','JIRA','DOCUMENTS','MAPPING','QA'),
    'historical_topic': ('GIT',), 'requirements': ('JIRA','DOCUMENTS'),
    'attribute_listing': ('SOURCE_CODE',), 'current_attribute': ('SOURCE_CODE',),
    'qa_test_cases': ('QA',), 'attribute_mapping': ('MAPPING',),
    'requirement_gap_analysis': ('JIRA','DOCUMENTS','SOURCE_CODE'),
    'jira_details': ('GIT','JIRA','DOCUMENTS'),
    'topic_jira_history': ('JIRA','GIT','DOCUMENTS'),
    'mapping_gap_analysis': ('MAPPING',), 'jira_comparison': ('GIT','JIRA'),
    'jira_code_comparison': ('GIT','JIRA','SOURCE_CODE'),
    'jira_regression_comparison': ('GIT','JIRA','SOURCE_CODE','MAPPING','QA'),
}

def classify(question):
    from config import settings
    prompt = (
        'You are a retrieval planner, not an answer generator. Return only JSON with intent,target,owner. '
        'Allowed intents: '+', '.join(SOURCES)+'. Choose by requested operation, not topic words. '
        'A question about whether a field exists, its current value, declaration, or source evidence is current_attribute. '
        'Listing all fields is attribute_listing; use target="*" and owner only for an explicitly named class. '
        'A repository or product name is context, not a field or class; omit it from target. '
        'For symbol intents extract just the identifier; use owner for an explicitly named class, otherwise empty. '
        'Historical JIRAs related to a specific source identifier use symbol_jira; historical JIRAs related to a business capability or rule use topic_jira_history with the natural-language topic. '
        'Complete impact of an attribute is symbol_impact. Changes over time or introduction date of a field use symbol (Git), even when the identifier is written as separate words or in camelCase. Conceptual behavior without a field identifier uses historical_topic. '
        'Methods using a field use symbol_references; effects of modifying it use symbol_impact. '
        'Historical QA scenarios and existing test cases use qa_test_cases with the requested topic or issue key, NEVER "*". '
        'Mapping documents use attribute_mapping; gaps, missing, unconfirmed or conflicting mapping rules use mapping_gap_analysis. '
        'Requirement versus implementation uses requirement_gap_analysis. Requirements is for business requirements only. File history requires a Python path. '
        'For document, QA and business topic intents retain the requested topic in natural language, not a guessed source identifier. '
        'Exact ticket implementation details use jira_details with the ticket key. '
        'For commits or file changes between two distinct JIRAs use jira_comparison. '
        'For comparing methods, functions or attributes changed by two JIRAs use jira_code_comparison. '
        'For comparing existing QA/test cases between two JIRAs or identifying possible regression candidates of one JIRA due to the other, use jira_regression_comparison. '
        'For all three comparison intents target contains exactly two explicit ticket keys separated by a comma. For regression comparison order the existing-test ticket first and the change ticket second, as requested; otherwise use the stated order. Never invent a ticket. '
        'A single-ticket QA request remains qa_test_cases; a commits-between-JIRAs question remains jira_comparison. '
        'Examples: "Is account number available in Billing?" -> {"intent":"current_attribute","target":"account_number","owner":""}; '
        '"What fields are available in Billing?" -> {"intent":"attribute_listing","target":"*","owner":""}; '
        '"Is accountNumber in the Invoice class?" -> {"intent":"current_attribute","target":"account_number","owner":"Invoice"}; '
        '"When was account number introduced?" -> {"intent":"symbol","target":"account_number","owner":""}; "Show the history of account number" -> {"intent":"symbol","target":"account_number","owner":""}; '
        '"Show source evidence for account number" -> {"intent":"current_attribute","target":"account_number","owner":""}; '
        '"Show all test cases related to address validation" -> {"intent":"qa_test_cases","target":"address validation","owner":""}; '
        '"Find historical JIRAs related to address validation" -> {"intent":"topic_jira_history","target":"address validation","owner":""}; '
        '"Show complete implementation details of APP-12" -> {"intent":"jira_details","target":"APP-12","owner":""}; '
        '"Show commits between APP-12 and APP-15" -> {"intent":"jira_comparison","target":"APP-12,APP-15","owner":""}. '
        '"Compare methods and attributes changed by APP-12 and APP-15" -> {"intent":"jira_code_comparison","target":"APP-12,APP-15","owner":""}; '
        '"If I implement APP-15 which existing APP-12 test cases could be impacted?" -> {"intent":"jira_regression_comparison","target":"APP-12,APP-15","owner":""}. '
        'Do not invent entities. Question: '+json.dumps(question))
    provider = (settings.LLM_PROVIDER or 'ollama').lower()
    if provider == 'ollama':
        url = settings.OLLAMA_BASE_URL+'/api/chat'
        payload = dict(model=settings.OLLAMA_MODEL,messages=[dict(role='user',content=prompt)],stream=False,format='json',options=dict(temperature=0,num_predict=220))
        headers = {}
    elif provider == 'openai' and settings.OPENAI_API_KEY:
        url='https://api.openai.com/v1/chat/completions'
        payload=dict(model=settings.OPENAI_MODEL,messages=[dict(role='user',content=prompt)],response_format={'type':'json_object'},max_tokens=250)
        headers={'Authorization':'Bearer '+settings.OPENAI_API_KEY}
    else:
        raise ValueError('Intent provider unavailable')
    # Retry malformed/invalid plans once, never replace them with an invented target.
    for attempt in range(2):
        request=urllib.request.Request(url,data=json.dumps(payload).encode(),headers={'Content-Type':'application/json',**headers})
        try:
            with urllib.request.urlopen(request,timeout=15) as response:
                body=json.load(response)
            data = json.loads(body['message']['content'] if provider=='ollama' else body['choices'][0]['message']['content'])
            intent,target,owner=validate(data,question)
            return dict(intent=intent,target=target,owner=owner)
        except (ValueError, KeyError, IndexError, TypeError):
            if attempt: raise
            payload['messages']=[dict(role='user',content=prompt+'\nPrevious response invalid. Return a supported intent and the explicit requested target; only attribute_listing can use a wildcard.')]
    raise ValueError('Invalid intent response')

def validate(data, question=None):
    if not isinstance(data, dict): raise ValueError('Invalid intent response')
    intent,target,owner=data.get('intent'),data.get('target'),data.get('owner') or ''
    if intent not in SOURCES or not isinstance(target,str) or not 0<len(target)<=200 or not isinstance(owner,str): raise ValueError('Invalid intent')
    target=target.strip()
    if not target or (target=='*' and intent!='attribute_listing'):
        raise ValueError('Invalid target')
    if intent in ('jira_details','jira_comparison','jira_code_comparison','jira_regression_comparison'):
        from services.agent.history_index import KEY
        keys=[k.strip().upper() for k in target.split(',')]
        if len(keys)!=(1 if intent=='jira_details' else 2) or len(set(keys))!=len(keys) or not all(KEY.fullmatch(k) for k in keys):
            raise ValueError('Invalid ticket target')
        if question is not None and not set(keys)<=set(KEY.findall(question.upper())):
            raise ValueError('Ticket not present in question')
        if intent in ('jira_code_comparison','jira_regression_comparison') and question is not None and set(keys)!=set(KEY.findall(question.upper())):
            raise ValueError('Comparison requires exactly the two requested ticket keys')
        if intent in ('jira_code_comparison','jira_regression_comparison'): owner=''
        target=','.join(keys)
    if intent in ('symbol','symbol_jira','symbol_references','symbol_impact','current_attribute'):
        target = '_'.join(target.strip().split())
        if '.' in target and not owner:
            owner, target = target.rsplit('.', 1)
        if not re.fullmatch(r'[A-Za-z_]\w*',target) or (owner and not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*',owner)): raise ValueError('Invalid symbol')
        from services.agent.python_history_search import variants
        names = variants(target)
        target = next((n for n in names if n == n.lower()), target)
    if intent == 'attribute_listing':
        if target != '*' or (owner and not re.fullmatch(r'[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*',owner)): raise ValueError('Invalid listing scope')
    if intent=='file_history' and not target.lower().endswith('.py'): raise ValueError('Invalid file')
    return intent,target,owner
