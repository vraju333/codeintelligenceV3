"""Row-preserving spreadsheet evidence; first nonempty row is the header."""
import csv
from io import BytesIO, StringIO
from pathlib import Path
import json

def records(name, raw):
    if Path(name).suffix.lower()=='.csv':
        sheets=[('CSV',csv.reader(StringIO(raw.decode('utf-8-sig'))))]
        book=None
    else:
        from openpyxl import load_workbook
        book=load_workbook(BytesIO(raw),read_only=True,data_only=True)
        sheets=[(s.title,s.values) for s in book]
    try:
        for sheet, rows in sheets:
            headers=None
            for number,row in enumerate(rows,1):
                if not any(v is not None and str(v).strip() for v in row): continue
                if headers is None:
                    headers=[str(v).strip() if v is not None else f'Column {i+1}' for i,v in enumerate(row)]
                    if len(set(headers))!=len(headers): raise ValueError('Duplicate spreadsheet headers')
                    continue
                yield sheet,number,{h:str(v) if v is not None else '' for h,v in zip(headers,row)}
    finally:
        if book: book.close()

def row_text(sheet, number, row):
    return f'Worksheet: {sheet}; Row: {number}\n'+json.dumps(row,ensure_ascii=False)
