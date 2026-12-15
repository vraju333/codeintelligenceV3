"""Resolve evidence ticket links from enabled, project-scoped Jira sources."""
import re
from urllib.parse import urlsplit

TICKET = re.compile(r'\b[A-Z][A-Z0-9_]*-\d+\b')


def resolve_links(result, sources):
    keys = set()
    def visit(value):
        if isinstance(value, dict):
            for k, v in value.items():
                if k in ('jira_id', 'jira_keys', 'related_ticket_keys', 'content', 'rule', 'subject', 'target'):
                    keys.update(TICKET.findall(str(v)))
                elif isinstance(v, (dict, list)):
                    visit(v)
        elif isinstance(value, list):
            for item in value:
                visit(item)
    visit(result)
    links = {}
    for source in sources:
        if source.get('source_type') != 'JIRA' or not source.get('enabled'):
            continue
        config = source.get('config') or {}
        prefix = config.get('project_key') or source.get('project_key')
        base = config.get('base_url') or ''
        try:
            u = urlsplit(base)
            if u.scheme != 'https' or not u.hostname or not u.hostname.endswith('.atlassian.net') or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment or u.port not in (None,443):
                continue
        except ValueError:
            continue
        for key in keys:
            if key.rsplit('-',1)[0] == prefix:
                links[key] = base.rstrip('/') + '/browse/' + key
    return links


def enrich(result, sources):
    links = resolve_links(result, sources)
    if links:
        result['jira_links'] = links
        for field in ('requirements', 'qa_requirements'):
            for row in result.get(field, []):
                if isinstance(row, dict) and row.get('jira_id') in links:
                    row['jira_url'] = links[row['jira_id']]
    return result


def attach_links(result):
    from routers.python_hub_router import rows
    return enrich(result, rows(result['project']))
