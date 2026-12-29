"""Revocable application keys: hashed at rest, isolated UI OCR jobs, no admin access."""
import hashlib
import re
import secrets
import sqlite3
import time
import uuid
from contextlib import closing

from database import _get_conn
from fastapi import HTTPException
from starlette.responses import JSONResponse


def init_client_keys():
    with closing(_get_conn()) as db, db:
        db.executescript('''
            CREATE TABLE IF NOT EXISTS client_api_keys (
                id TEXT PRIMARY KEY, label TEXT NOT NULL UNIQUE,
                key_hash TEXT NOT NULL UNIQUE, enabled INTEGER NOT NULL DEFAULT 1,
                created_at REAL NOT NULL, last_used_at REAL
            );
            CREATE TABLE IF NOT EXISTS client_job_owners (
                job_id TEXT PRIMARY KEY REFERENCES jobs(job_id) ON DELETE CASCADE,
                client_key_id TEXT NOT NULL REFERENCES client_api_keys(id),
                reserved_pages INTEGER NOT NULL DEFAULT 0
            );
            CREATE INDEX IF NOT EXISTS idx_client_job_key ON client_job_owners(client_key_id);
        ''')


def register_key_hash(label, key_hash):
    if not isinstance(label, str) or not 1 <= len(label) <= 80 or not re.fullmatch(r'[a-f0-9]{64}', key_hash):
        raise ValueError('Invalid application key metadata')
    init_client_keys()
    key_id = str(uuid.uuid4())
    with closing(_get_conn()) as db, db:
        db.execute('INSERT INTO client_api_keys(id,label,key_hash,created_at) VALUES(?,?,?,?)',
                   (key_id, label, key_hash, time.time()))
    return key_id


def resolve_key(token):
    if not token.startswith('spk_') or len(token) > 200:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    with closing(_get_conn()) as db, db:
        row = db.execute('SELECT id FROM client_api_keys WHERE key_hash=? AND enabled=1', (digest,)).fetchone()
        if not row:
            return None
        db.execute('UPDATE client_api_keys SET last_used_at=? WHERE id=? AND (last_used_at IS NULL OR last_used_at<?)',
                   (time.time(), row['id'], time.time()-60))
        return row['id']


def is_owned(job_id, key_id):
    with closing(_get_conn()) as db:
        return db.execute('SELECT 1 FROM client_job_owners WHERE job_id=? AND client_key_id=?',
                          (job_id, key_id)).fetchone() is not None


def attach_job(request, job_id):
    key_id = getattr(request.state, 'ocr_client_key', None)
    if not key_id:
        return
    with closing(_get_conn()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        used = db.execute('''SELECT COUNT(*) FROM client_job_owners o JOIN jobs j ON j.job_id=o.job_id
                             WHERE o.client_key_id=? AND j.created_at>?''', (key_id, time.time()-86400)).fetchone()[0]
        if used >= 100:
            raise HTTPException(429, 'Application limit: 100 uploads per 24 hours')
        db.execute('INSERT INTO client_job_owners(job_id,client_key_id) VALUES(?,?)', (job_id, key_id))


def reserve_pages(request, job_id, pages):
    key_id = getattr(request.state, 'ocr_client_key', None)
    if not key_id:
        return
    if pages > 150:
        raise HTTPException(400, 'Application limit: 150 pages per document')
    with closing(_get_conn()) as db, db:
        db.execute('BEGIN IMMEDIATE')
        used = db.execute('''SELECT COALESCE(SUM(o.reserved_pages),0) FROM client_job_owners o
                             JOIN jobs j ON j.job_id=o.job_id WHERE o.client_key_id=? AND j.created_at>?''',
                          (key_id, time.time()-86400)).fetchone()[0]
        if used + pages > 1500:
            raise HTTPException(429, 'Application limit: 1500 uploaded pages per 24 hours')
        db.execute('UPDATE client_job_owners SET reserved_pages=? WHERE job_id=? AND client_key_id=?',
                   (pages, job_id, key_id))


def install_client_key_guard(app, master_key):
    @app.middleware('http')
    async def application_key_guard(request, call_next):
        token = request.headers.get('X-API-Key', '')
        master = master_key()
        if not token.startswith('spk_') or (master and secrets.compare_digest(token.encode(), master.encode())):
            return await call_next(request)
        try:
            key_id = resolve_key(token)
            if not key_id:
                return JSONResponse({'detail': 'Invalid or revoked application key'}, status_code=401)
            path, method = request.url.path, request.method
            allowed = method == 'POST' and path == '/api/upload'
            if allowed:
                with closing(_get_conn()) as db:
                    used = db.execute('''SELECT COUNT(*),COALESCE(SUM(o.reserved_pages),0)
                        FROM client_job_owners o JOIN jobs j ON j.job_id=o.job_id
                        WHERE o.client_key_id=? AND j.created_at>?''', (key_id,time.time()-86400)).fetchone()
                if used[0] >= 100 or used[1] >= 1500:
                    return JSONResponse({'detail':'Application upload budget exhausted'},status_code=429)
            match = re.fullmatch(r'/api/(jobs|ocr)/([A-Za-z0-9_-]{1,100})', path)
            if match and ((match[1] == 'jobs' and method == 'GET') or (match[1] == 'ocr' and method == 'POST')):
                if not is_owned(match[2], key_id):
                    return JSONResponse({'detail': 'Job not found'}, status_code=404)
                allowed = True
            if not allowed:
                return JSONResponse({'detail': 'Application key has no permission for this endpoint'}, status_code=403)
            request.state.ocr_client_key = key_id
        except sqlite3.Error:
            return JSONResponse({'detail': 'Application key registry unavailable'}, status_code=503)
        return await call_next(request)
