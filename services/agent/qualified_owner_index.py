"""Derived owner postings from stored evidence, not Git; transactional backfill."""
import json
import re
import zlib
import logging
from time import perf_counter

OWNER = re.compile(r'\[CI_AST_OWNER:([^\]]+)\]')
logger = logging.getLogger('uvicorn.error')


def owner_prefixes(evidence):
    result = set()
    for hunk, _ in evidence:
        for owner in OWNER.findall(hunk):
            parts = owner.split('.')
            result.update('.'.join(parts[:i]) for i in range(1, len(parts)+1))
    return result


def ensure_ready(db, key, snapshot):
    # Caller holds the existing shared project publication lock. Serialize
    # derived-index writers independently; never upgrade the publication lock.
    db = db.execution_options(stream_results=False)
    if db.exec_driver_sql('SELECT refs FROM ci_history_owner_meta WHERE project_key=%s', (key,)).scalar() == snapshot:
        return
    db.exec_driver_sql('SELECT pg_advisory_xact_lock(hashtextextended(%s, 1436))', (key,))
    if db.exec_driver_sql('SELECT refs FROM ci_history_owner_meta WHERE project_key=%s', (key,)).scalar() == snapshot:
        return
    start = perf_counter()
    count = 0
    last = 0
    while True:
        rows = db.exec_driver_sql('SELECT f.id,f.payload FROM ci_history_files f JOIN ci_history_commits c ON c.project_key=f.project_key AND c.sha=f.sha WHERE f.project_key=%s AND c.reachable AND f.id>%s AND NOT EXISTS (SELECT 1 FROM ci_history_owner_files d WHERE d.file_id=f.id) ORDER BY f.id LIMIT 1000', (key,last)).fetchall()
        if not rows:
            break
        with db.connection.driver_connection.cursor() as cursor:
            with cursor.copy('COPY ci_history_owner_files(file_id) FROM STDIN') as copy:
                for fid, _ in rows:
                    copy.write_row((fid,))
            with cursor.copy('COPY ci_history_owner_postings(owner,file_id) FROM STDIN') as copy:
                for fid, payload in rows:
                    for owner in sorted(owner_prefixes(json.loads(zlib.decompress(payload)))):
                        copy.write_row((owner,fid))
        count += len(rows)
        last = rows[-1][0]
    db.exec_driver_sql('INSERT INTO ci_history_owner_meta(project_key,refs) VALUES (%s,%s) ON CONFLICT(project_key) DO UPDATE SET refs=excluded.refs', (key,snapshot))
    logger.info('CI_PROFILE owner_backfill files=%d total=%.3fs', count, perf_counter()-start)
