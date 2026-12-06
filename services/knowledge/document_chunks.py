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
