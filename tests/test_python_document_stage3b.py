from services.knowledge.document_chunks import chunks, digest
from services.knowledge.file_text_extractor import FileTextExtractor
import pytest


def test_chunks_preserve_offsets():
    source='0123456789'*300
    parts=list(chunks(source))
    assert parts[0][0]==0 and parts[-1][1]==len(source)
    assert all(source[a:b]==s for a,b,s in parts)
    assert parts[1][0]==parts[0][1]-150
    assert digest(source)!=digest(source+'x')


def test_document_extraction():
    extractor=FileTextExtractor()
    assert extractor.extract('requirements.md',b'Country code must be two letters')=='Country code must be two letters'
    assert 'country' in extractor.extract('requirements.json',b'{"country": "IN"}')
    with pytest.raises(ValueError):
        extractor.extract('bad.exe',b'abc')
