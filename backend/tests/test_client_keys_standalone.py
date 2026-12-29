"""Run with python -m unittest; no OCR models, paid providers or production data."""
import hashlib
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

import client_keys
import database
import httpx
from fastapi import FastAPI, HTTPException, Request


class ClientKeyTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.previous = database.DB_PATH
        database.DB_PATH = Path(self.temp.name)/'test.db'
        database.init_db()
        client_keys.init_client_keys()
        self.key = 'spk_test_application_one'
        self.other = 'spk_test_application_two'
        self.key_id = client_keys.register_key_hash('quiz-test', hashlib.sha256(self.key.encode()).hexdigest())
        self.other_id = client_keys.register_key_hash('other-test', hashlib.sha256(self.other.encode()).hexdigest())
        with database._get_conn() as db:
            db.execute('INSERT INTO jobs(job_id,filename,filepath,created_at) VALUES(?,?,?,?)',('own-job','a.pdf','/test',time.time()))
        fake = SimpleNamespace(state=SimpleNamespace(ocr_client_key=self.key_id))
        client_keys.attach_job(fake,'own-job')
        client_keys.reserve_pages(fake,'own-job',2)
        app = FastAPI()
        client_keys.install_client_key_guard(app,lambda:'master-test')
        @app.api_route('/{path:path}', methods=['GET','POST','DELETE','PUT'])
        async def endpoint(request:Request,path:str):
            return {'ok':True,'principal':getattr(request.state,'ocr_client_key',None)}
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test')

    async def asyncTearDown(self):
        await self.http.aclose()
        database.DB_PATH = self.previous
        self.temp.cleanup()

    async def test_own_job_and_upload_allowed(self):
        for method,path in [('POST','/api/upload'),('GET','/api/jobs/own-job'),('POST','/api/ocr/own-job')]:
            r=await self.http.request(method,path,headers={'X-API-Key':self.key})
            self.assertEqual(r.status_code,200)
            self.assertEqual(r.json()['principal'],self.key_id)

    async def test_foreign_and_nonexistent_jobs_hidden(self):
        for path in ['/api/jobs/own-job','/api/jobs/missing','/api/ocr/own-job']:
            r=await self.http.request('POST' if '/ocr/' in path else 'GET',path,headers={'X-API-Key':self.other})
            self.assertEqual(r.status_code,404)

    async def test_no_admin_list_delete_or_v1_permission(self):
        for method,path in [('GET','/api/jobs'),('DELETE','/api/jobs/own-job'),('POST','/api/auth/login'),('GET','/api/health/details'),('POST','/api/v1/ocr'),('GET','/api/download/own-job')]:
            r=await self.http.request(method,path,headers={'X-API-Key':self.key})
            self.assertEqual(r.status_code,403)

    async def test_invalid_and_revoked_keys(self):
        self.assertEqual((await self.http.post('/api/upload',headers={'X-API-Key':'spk_invalid'})).status_code,401)
        with database._get_conn() as db:
            db.execute('UPDATE client_api_keys SET enabled=0 WHERE id=?',(self.key_id,))
        self.assertEqual((await self.http.get('/api/jobs/own-job',headers={'X-API-Key':self.key})).status_code,401)

    async def test_master_key_and_sessions_not_intercepted(self):
        self.assertEqual((await self.http.get('/api/jobs',headers={'X-API-Key':'master-test'})).status_code,200)
        self.assertEqual((await self.http.get('/api/jobs')).status_code,200)
        self.assertEqual((await self.http.get('/api/jobs',headers={'X-API-Key':self.key},cookies={'session':'anything'})).status_code,403)

    async def test_job_updates_preserve_ownership_and_page_results(self):
        with database._get_conn() as db:
            db.execute('INSERT INTO page_results(job_id,page_num,text) VALUES(?,?,?)',('own-job',1,'retained OCR'))
        job=SimpleNamespace(job_id='own-job',filename='a.pdf',filepath='/test',status=SimpleNamespace(value='completed'),
            total_pages=2,selected_pages=[1,2],created_at=time.time(),started_at=time.time(),completed_at=time.time(),error=None)
        database.save_job(job)
        self.assertTrue(client_keys.is_owned('own-job',self.key_id))
        with database._get_conn() as db:
            self.assertEqual(db.execute('SELECT text FROM page_results WHERE job_id=?',('own-job',)).fetchone()[0],'retained OCR')
        self.assertEqual((await self.http.get('/api/jobs/own-job',headers={'X-API-Key':self.key})).status_code,200)

    async def test_page_budget_and_hash_only_storage(self):
        fake=SimpleNamespace(state=SimpleNamespace(ocr_client_key=self.key_id))
        with self.assertRaises(HTTPException):
            client_keys.reserve_pages(fake,'own-job',151)
        with database._get_conn() as db:
            row=db.execute('SELECT * FROM client_api_keys WHERE id=?',(self.key_id,)).fetchone()
            self.assertNotIn(self.key,str(dict(row)))
            db.execute('UPDATE client_job_owners SET reserved_pages=1500 WHERE job_id=?',('own-job',))
        self.assertEqual((await self.http.post('/api/upload',headers={'X-API-Key':self.key})).status_code,429)

if __name__ == '__main__':
    unittest.main()
