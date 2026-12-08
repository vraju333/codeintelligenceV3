import hashlib


def chunks(text, size=1000, overlap=150):
    if not 0 <= overlap < size:
        raise ValueError('Invalid chunk settings')
    for start in range(0, len(text), size-overlap):
        end = min(start+size, len(text))
        yield start, end, text[start:end]
        if end == len(text):
            break


def digest(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def structured_chunks(text, size=1000):
    """Keep explicit requirement blocks and spreadsheet rows intact when possible."""
    import re
    if text.startswith('Worksheet:'):
        yield 0, len(text), text
        return
    boundaries=[0]+[m.start() for m in re.finditer(r'(?m)^(?:[A-Z][A-Z0-9_]*-\d+\s*[|:–-]|\d+(?:\.\d+)*\.\s+|#{1,6}\s+)',text) if m.start()>0]+[len(text)]
    for a,b in zip(boundaries,boundaries[1:]):
        while a<b:
            end=min(a+size,b)
            if end<b:
                cut=max(text.rfind('\n',a+1,end+1),text.rfind(' ',a+1,end+1))
                if cut>a: end=cut+1
            if text[a:end].strip(): yield a,end,text[a:end]
            a=end
