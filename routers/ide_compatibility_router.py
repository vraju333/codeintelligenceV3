"""Read-only IDE discovery contract shared with the Java edition."""
import re
from pathlib import Path
from urllib.parse import urlsplit
import httpx
from fastapi import APIRouter, HTTPException
from config import settings

router = APIRouter(prefix='/api')


def jira_client():
    base = settings.JIRA_BASE_URL or ''
    u = urlsplit(base)
    if (not settings.JIRA_LIVE_ENABLED or not settings.JIRA_EMAIL or not settings.JIRA_API_TOKEN
        or u.scheme != 'https' or not u.hostname or not u.hostname.endswith('.atlassian.net')
        or u.username or u.password or u.path not in ('', '/') or u.query or u.fragment
        or u.port not in (None, 443)):
        raise HTTPException(400, 'Configure Jira Cloud credentials in backend .env')
    return httpx.Client(base_url=base.rstrip('/'), auth=(settings.JIRA_EMAIL, settings.JIRA_API_TOKEN),
                        timeout=30, follow_redirects=False, headers={'Accept': 'application/json'})


def request_json(client, method, path, **kwargs):
    try:
        response = client.request(method, path, **kwargs)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError('Expected object')
        return data
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(502, 'Jira discovery request failed') from exc


@router.get('/knowledge-sync/jira/projects')
def jira_projects():
    projects = {}; start = 0
    with jira_client() as client:
        while True:
            data = request_json(client, 'GET', '/rest/api/3/project/search', params={'startAt': start, 'maxResults': 100})
            values = data.get('values', [])
            for p in values:
                if p.get('key'):
                    projects[p['key']] = {'key': p['key'], 'name': p.get('name') or p['key']}
            start += len(values)
            if data.get('isLast') is True or not values or (data.get('total') is not None and start >= data['total']):
                break
            if start >= 10000:
                raise HTTPException(502, 'Jira project discovery pagination limit exceeded')
    return {'projects': list(projects.values())}


@router.get('/knowledge-sync/jira/issues')
def jira_issues(project_key: str, query: str = ''):
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', project_key):
        raise HTTPException(400, 'Invalid Jira project key')
    key = project_key.upper()
    jql = f'project = "{key}"'
    if query.strip():
        safe = query.strip().replace('\\', '\\\\').replace('"', '\\"')
        jql += f' AND text ~ "{safe}"'
    body = {'jql': jql + ' ORDER BY updated DESC', 'fields': ['summary', 'attachment'], 'maxResults': 100}
    issues = {}; seen = set()
    with jira_client() as client:
        while True:
            data = request_json(client, 'POST', '/rest/api/3/search/jql', json=body)
            for item in data.get('issues', []):
                k = item.get('key', '')
                if not k.startswith(key + '-'):
                    raise HTTPException(502, 'Unexpected Jira project in response')
                fields = item.get('fields') or {}
                issues[k] = {'key': k, 'summary': fields.get('summary') or '', 'attachment_count': len(fields.get('attachment') or [])}
            token = data.get('nextPageToken')
            if data.get('isLast') is True or not token:
                break
            if token in seen or len(seen) >= 100:
                raise HTTPException(502, 'Jira issue discovery pagination limit exceeded')
            seen.add(token); body['nextPageToken'] = token
    return {'issues': list(issues.values())}


@router.get('/knowledge-sync/jira/issues/{issue_key}/attachments')
def jira_attachments(issue_key: str):
    if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*-\d+', issue_key):
        raise HTTPException(400, 'Invalid Jira issue key')
    with jira_client() as client:
        data = request_json(client, 'GET', '/rest/api/3/issue/' + issue_key.upper(), params={'fields': 'summary,attachment'})
    fields = data.get('fields') or {}
    # Python has no Jira attachment import endpoint yet; do not advertise import support.
    return {'issue': issue_key.upper(), 'summary': fields.get('summary') or '', 'attachments': [
        {'id': str(a['id']), 'filename': a.get('filename') or '', 'size': a.get('size'), 'supported': False}
        for a in fields.get('attachment') or [] if a.get('id') is not None]}


@router.get('/engineering-assistant/status')
def engineering_status():
    path = settings.PYTHON_PROJECT_PATH
    return {'status': 'READY' if path and Path(path).is_dir() else 'NO_ACTIVE_PROJECT',
            'project_path': Path(path).resolve().as_posix() if path else None,
            'capability': 'AI_ENGINEERING_ASSISTANT', 'supports': ['PYTHON_ASK', 'GIT_HISTORY', 'KNOWLEDGE_SYNC', 'JIRA_DISCOVERY'],
            'decision_policy': 'EVIDENCE_GROUNDED_NO_AUTOMATIC_APPROVAL'}
