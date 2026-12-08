"""Import explicitly selected Jira Cloud tickets, never credentials from UI."""
import re
from urllib.parse import urlsplit
import httpx


def description_text(value):
    if isinstance(value,str): return value
    if not isinstance(value,dict): return ''
    if value.get('type')=='text': return value.get('text','')
    parts=[description_text(v) for v in value.get('content',[])]
    return ('\n' if value.get('type') in ('doc','bulletList','orderedList','listItem') else '').join(parts)


def fetch_tickets(base,email,token,keys):
    url=urlsplit(base)
    if url.scheme!='https' or not url.hostname or not url.hostname.endswith('.atlassian.net') or url.username or url.password or url.path not in ('','/') or url.query or url.fragment or url.port not in (None,443):
        raise ValueError('Configure an HTTPS Atlassian Cloud base URL')
    if not email or not token: raise ValueError('Configure JIRA_EMAIL and JIRA_API_TOKEN locally')
    keys=list(dict.fromkeys(k.strip().upper() for k in keys))
    if not 1<=len(keys)<=100 or any(not re.fullmatch(r'[A-Z][A-Z0-9_]*-\d+',k) for k in keys): raise ValueError('Supply 1–100 valid ticket keys')
    rows=[]
    with httpx.Client(auth=(email,token),timeout=30,follow_redirects=False) as client:
        for key in keys:
            r=client.get(base.rstrip('/')+'/rest/api/3/issue/'+key,params={'fields':'summary,description'},headers={'Accept':'application/json'})
            if r.status_code!=200: raise ValueError(f'Jira returned HTTP {r.status_code} for {key}')
            issue=r.json(); fields=issue['fields']; title=fields.get('summary') or ''; requirement=description_text(fields.get('description')).strip()
            if issue.get('key')!=key or len(requirement)<3: raise ValueError(f'{key}: missing description or mismatched ticket key')
            rows.append((key,title,requirement))
    return rows
