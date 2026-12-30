import json,os,time,unittest
from concurrent.futures import ThreadPoolExecutor
from urllib.request import Request,urlopen
from urllib.error import HTTPError
from unittest.mock import patch,MagicMock
import app,user_accounts as accounts
import test_invoice_email as fixture

class AccountTests(unittest.TestCase):
    tearDown=fixture.InvoiceEmailTests.tearDown
    request=fixture.InvoiceEmailTests.request
    post=fixture.InvoiceEmailTests.post
    state=fixture.InvoiceEmailTests.state
    raw=fixture.InvoiceEmailTests.raw
    job=fixture.InvoiceEmailTests.job
    def setUp(self):
        fixture.InvoiceEmailTests.setUp(self);os.environ['PUBLIC_URL']=self.url
        worker=patch('user_accounts.kick');worker.start();self.addCleanup(worker.stop)
        self.post('/api/contacts',dict(kind='customer',name='Dad',email='dad@example.com',address='Dad address'))
        self.dad=next(c for c in self.state()['contacts'] if c['name']=='Dad')
        self.post('/api/users',dict(action='business_contact',contact_id=self.dad['id']))
        self.post('/api/contacts',dict(kind='customer',name='Client',address='Saved address',email='client@example.com',separate_numbering=True,invoice_prefix='LEA',next_invoice_number=70))
        for name,owner in [('Client property',self.contact['id']),('Other property',self.dad['id'])]:self.post('/api/contacts',dict(kind='venue',name=name,address=name+' address',assigned_contact_id=owner))
        self.venue=next(c for c in self.state()['contacts'] if c['name']=='Client property')
        self.other=next(c for c in self.state()['contacts'] if c['name']=='Other property')
    def client(self,path,body=None,auth=None):
        req=Request(self.url+path,data=None if body is None else json.dumps(body).encode(),headers={**(auth or {}),**({'Content-Type':'application/json'} if body is not None else {})})
        try:
            with urlopen(req,timeout=10) as r:
                data=r.read();return r.status,json.loads(data) if r.headers['Content-Type']=='application/json' else data,dict(r.headers)
        except HTTPError as r:return r.code,json.load(r),dict(r.headers)
    def user(self,address='worker@example.com',prefix='JS-'):
        profile={**app.DEFAULTS,'business':'Worker Business','address':'Worker address','account_name':'Worker bank','account_number':'12345678','sort_code':'11-22-33','email':address}
        self.post('/api/users',dict(action='create',email=address,prefix=prefix,profile=profile))
        with app.connection() as c:
            row=dict(c.execute('SELECT * FROM users WHERE email=?',(address,)).fetchone())
            c.execute('UPDATE users SET password_hash=? WHERE id=?',(accounts.password('a-long-worker-password'),row['id']))
            token,csrf=accounts.new_session(c,row['id']);return row,{'Cookie':accounts.COOKIE+'='+token,'X-CSRF-Token':csrf}
    def draft(self,token='one',dad=False,venue=None,email=False):
        raw=self.raw(token,email=email);raw['customer']='Dad' if dad else 'Client'
        if dad:raw.update(email_contact_id=self.dad['id'],email_recipient='dad@example.com')
        raw['lines'][0].update(venue_id=(venue or self.venue)['id']);return raw
    def preauth(self):
        code,state,headers=self.client('/api/auth/state');self.assertEqual(code,200)
        return state,{'Cookie':headers['Set-Cookie'].split(';')[0],'X-CSRF-Token':state['csrf']}
    def test_public_routes_and_csrf(self):
        for path in ['/api/state','/api/users','/api/backup','/app.js','/api/invoices/1/pdf']:self.assertEqual(self.client(path)[0],401,path)
        self.assertEqual(self.client('/api/invoices',self.raw())[0],401)
        self.assertEqual(self.client('/api/contacts',{}, {'Cookie':self.auth['Cookie']})[0],403)
        self.assertEqual(self.client('/login')[0],200)
        state,_=self.preauth();self.assertTrue(state['configured']);self.assertIsNone(state['user']);self.assertNotIn('profile',state)
    def test_login_rotation_remember_logout_and_disabled_user(self):
        row,auth=self.user();_,anon=self.preauth()
        self.assertEqual(self.client('/api/auth/login',dict(email=row['email'],password='wrong'),anon)[0],400)
        code,result,headers=self.client('/api/auth/login',dict(email=row['email'].upper(),password='a-long-worker-password',remember=True),anon)
        self.assertEqual(code,200,result);cookie=headers['Set-Cookie'];self.assertIn('HttpOnly',cookie);self.assertIn('Max-Age=2592000',cookie)
        signed={'Cookie':cookie.split(';')[0],'X-CSRF-Token':result['csrf']}
        self.assertNotEqual(signed['Cookie'],anon['Cookie']);self.assertEqual(self.client('/api/state',auth=anon)[0],401)
        self.assertEqual(self.client('/api/state',auth=signed)[0],200)
        self.assertEqual(self.client('/api/auth/logout',{},signed)[0],200)
        self.assertEqual(self.client('/api/state',auth=signed)[0],401)
        self.post('/api/users',dict(action='disable',id=row['id']))
        self.assertEqual(self.client('/api/state',auth=auth)[0],401)
        _,anon=self.preauth();self.assertEqual(self.client('/api/auth/login',dict(email=row['email'],password='a-long-worker-password'),anon)[0],400)
    def test_role_and_invoice_isolation(self):
        _,a=self.user();_,b=self.user('second@example.com','AB-')
        result=self.client('/api/invoices',self.draft(email=True),a)[1];self.assertIn('id',result,result)
        self.assertEqual(self.client('/api/state',auth=b)[1]['invoices'],[])
        self.assertEqual(len(self.client('/api/state',auth=a)[1]['invoices']),1);self.assertEqual(len(self.state()['invoices']),1)
        self.assertEqual(self.client('/api/invoices/'+str(result['id'])+'/pdf',auth=b)[0],404)
        self.assertEqual(self.client('/api/invoices/'+str(result['id'])+'/pdf',auth=a)[0],200)
        self.assertEqual(self.client('/api/invoices/email-retry',dict(id=result['id'],recipient='client@example.com',confirmed=True),b)[0],404)
        for path in ['/api/backup','/api/users','/api/venues/csv-template']:self.assertEqual(self.client(path,auth=a)[0],403,path)
        for path in ['/api/settings','/api/users','/api/email-template','/api/microsoft/start','/api/contacts/delete','/api/venues/csv-import','/api/invoices/remove-latest-test']:self.assertEqual(self.client(path,{},a)[0],403,path)
        state=self.client('/api/state',auth=a)[1]
        for field in ['microsoft','email_template','email_fields']:self.assertNotIn(field,state)
        self.assertNotIn('password_hash',json.dumps(state));self.assertEqual(state['settings']['account_number'],'12345678')
        self.assertEqual(self.client('/api/contacts',dict(kind='customer',name='Client',email='hijack@example.com'),a)[0],403)
    def test_shared_client_and_separate_user_counters(self):
        _,a=self.user();_,b=self.user('second@example.com','AB-')
        for auth,expected,token in [(a,'JS-LEA0070','same'),(b,'AB-LEA0071','same'),(self.auth,'LEA0072','admin')]:
            code,result,_=self.client('/api/invoices',self.draft(token),auth);self.assertLess(code,300,result);self.assertEqual(result['number'],expected)
        for auth,expected,token in [(a,'JS-0001','dad1'),(b,'AB-0001','dad1'),(a,'JS-0002','dad2')]:
            code,result,_=self.client('/api/invoices',self.draft(token,dad=True,email=True),auth);self.assertLess(code,300,result);self.assertEqual(result['number'],expected);self.assertEqual(result['email']['recipient'],'dad@example.com')
        state=self.state();self.assertEqual(state['next'],'0001');self.assertEqual(next(c for c in state['contacts'] if c['name']=='Client')['next_invoice_number'],73)
    def test_concurrent_counter_and_scoped_duplicate_tokens(self):
        _,a=self.user();_,b=self.user('second@example.com','AB-')
        with ThreadPoolExecutor(max_workers=4) as pool:results=list(pool.map(lambda auth:self.client('/api/invoices',self.draft('identical'),auth),[a,b,a,b]))
        self.assertTrue(all(r[0]<300 for r in results),results)
        numbers={r[1]['number'] for r in results};self.assertEqual(len(numbers),2);self.assertEqual({int(n[-4:]) for n in numbers},{70,71})
    def test_venue_access_preview_save_inline_and_free_text(self):
        _,a=self.user()
        for path in ['/api/preview','/api/invoices']:
            self.assertEqual(self.client(path,self.draft(venue=self.other),a)[0],400)
            self.assertEqual(self.client(path,self.draft(dad=True,venue=self.other),a)[0]//100,2)
        raw=self.draft('inline');raw['lines'][0].pop('venue_id');raw['lines'][0]['new_venue']=dict(name='New job',address='3 Road',contact_id=self.contact['id'])
        self.assertEqual(self.client('/api/preview',raw,a)[0],200)
        self.assertFalse(any(c['name']=='New job' for c in self.state()['contacts']))
        self.assertEqual(self.client('/api/invoices',raw,a)[0],201)
        venue=next(c for c in self.state()['contacts'] if c['name']=='New job');self.assertEqual(venue['assigned_contact_id'],self.contact['id'])
        raw=self.draft('spoof');raw['lines'][0].pop('venue_id');self.assertEqual(self.client('/api/invoices',raw,a)[0],400)
    def test_profile_bank_snapshot_and_shared_sender(self):
        os.environ['BUSINESS_NAME']='Dad Business';row,a=self.user()
        result=self.client('/api/invoices',self.draft(email=True),a)[1]
        with app.connection() as c:
            saved=c.execute('SELECT * FROM invoices WHERE number=?',(result['id'],)).fetchone();profile=json.loads(saved['settings'])
            self.assertEqual(profile['business'],'Worker Business');self.assertEqual(profile['account_name'],'Worker bank');self.assertEqual(json.loads(saved['body'])['customer_address'],'Saved address')
            content=dict(c.execute('SELECT * FROM invoice_email_content WHERE invoice_id=?',(result['id'],)).fetchone());self.assertIn('Worker Business',content['html']);self.assertNotIn('Dad Business',content['html'])
        import invoice_mail
        smtp=MagicMock();smtp.send_message.return_value={}
        with patch('invoice_mail.smtplib.SMTP',return_value=smtp):invoice_mail.deliver(self.job(result['id']),b'%PDF saved',result['number'],profile)
        message=smtp.send_message.call_args.args[0];self.assertEqual(message['From'],'sender@example.com');self.assertEqual(message['To'],'client@example.com')
        worker=next(u for u in self.request('/api/users')[1]['users'] if u['id']==row['id']);worker['profile']['account_number']='87654321'
        body=dict(action='update',id=row['id'],version=worker['version'],email=row['email'],prefix=row['prefix'],profile=worker['profile'])
        self.post('/api/users',body);self.assertEqual(self.request('/api/users',body)[0],400)
        body['version']+=1;body['prefix']='AB-';self.user('second@example.com','AB-');self.assertEqual(self.request('/api/users',body)[0],400)
        with app.connection() as c:self.assertEqual(json.loads(c.execute('SELECT settings FROM invoices WHERE number=?',(result['id'],)).fetchone()[0])['account_number'],'12345678')
    def test_password_link_encryption_delivery_expiry_single_use_and_revocation(self):
        row,a=self.user()
        with app.connection() as c:
            token=accounts.issue_link(c,row['id']);record=c.execute('SELECT * FROM user_resets').fetchone();mail=dict(c.execute("SELECT * FROM account_mail WHERE state='pending'").fetchone())
            self.assertEqual(record['token_hash'],accounts.hashed(token));self.assertNotIn(token,mail['cipher'])
        received=[];self.assertTrue(accounts.LOCK.acquire(False))
        with patch('user_accounts.send_notice',side_effect=lambda *args:received.append(args)):accounts.drain(app.connection)
        self.assertEqual(received[0],(row['email'],self.url+'/auth/link#'+token,'reset'))
        _,anon=self.preauth();body=dict(token=token,password='new-long-worker-password',confirmation='new-long-worker-password')
        code,result,headers=self.client('/api/auth/reset',body,anon);self.assertEqual(code,200);self.assertEqual(self.client('/api/state',auth=a)[0],401)
        anon={'Cookie':headers['Set-Cookie'].split(';')[0],'X-CSRF-Token':result['csrf']}
        self.assertEqual(self.client('/api/auth/reset',body,anon)[0],400)
        self.assertEqual(self.client('/api/auth/login',dict(email=row['email'],password='new-long-worker-password'),anon)[0],200)
        with app.connection() as c:
            expired=accounts.issue_link(c,row['id']);c.execute('UPDATE user_resets SET expires=?',(time.time()-1,))
        _,anon=self.preauth();body['token']=expired;self.assertEqual(self.client('/api/auth/reset',body,anon)[0],400)
    def test_reset_while_signed_in_can_immediately_log_in_again(self):
        row,auth=self.user()
        with app.connection() as c:token=accounts.issue_link(c,row['id'])
        code,result,headers=self.client('/api/auth/reset',dict(token=token,password='replacement-long-password',confirmation='replacement-long-password'),auth)
        self.assertEqual(code,200,result)
        anon={'Cookie':headers['Set-Cookie'].split(';')[0],'X-CSRF-Token':result['csrf']}
        self.assertEqual(self.client('/api/auth/login',dict(email=row['email'],password='replacement-long-password'),anon)[0],200)
    def test_forgot_generic_throttled_and_no_secret_in_admin_api(self):
        row,_=self.user();_,anon=self.preauth()
        found=self.client('/api/auth/forgot',dict(email=row['email']),anon);missing=self.client('/api/auth/forgot',dict(email='missing@example.com'),anon);self.assertEqual(found[0:2],missing[0:2])
        for i in range(4):self.client('/api/auth/forgot',dict(email=row['email']),anon)
        with app.connection() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM auth_attempts WHERE kind='reset'").fetchone()[0],3);self.assertEqual(c.execute("SELECT COUNT(*) FROM account_mail WHERE state='pending'").fetchone()[0],1)
        public=json.dumps(self.request('/api/users')[1])
        for field in ['token_hash','cipher','password_hash']:self.assertNotIn(field,public)
        self.post('/api/users',dict(action='disable',id=row['id']))
        with app.connection() as c:self.assertIsNone(c.execute('SELECT * FROM user_resets WHERE user_id=?',(row['id'],)).fetchone())
    def test_session_expiry_secure_cookie_and_password_validation(self):
        _,a=self.user();token=a['Cookie'].split('=')[1]
        with app.connection() as c:c.execute('UPDATE user_sessions SET seen=? WHERE token_hash=?',(time.time()-3601,accounts.hashed(token)))
        self.assertEqual(self.client('/api/state',auth=a)[0],401)
        os.environ['PUBLIC_URL']='https://invoice.example.com';self.assertIn('; Secure',accounts.cookie('x'))
        for bad in ['short',123,'x'*257]:
            with self.assertRaises(ValueError):accounts.password(bad)
    def test_admin_removal_restores_correct_counter(self):
        row,a=self.user()
        for dad in (False,True):
            result=self.client('/api/invoices',self.draft('remove'+str(dad),dad=dad),a)[1];self.post('/api/invoices/remove-latest-test',dict(id=result['id'],confirm=result['number']))
        with app.connection() as c:
            self.assertEqual(c.execute('SELECT dad_next FROM users WHERE id=?',(row['id'],)).fetchone()[0],1);self.assertEqual(c.execute('SELECT next_invoice_number FROM contacts WHERE id=?',(self.contact['id'],)).fetchone()[0],70)
    def test_setup_key_legacy_ownership_and_no_second_setup(self):
        self.post('/api/invoices',self.draft())
        with app.connection() as c:c.executescript('DELETE FROM users;DELETE FROM user_sessions;DELETE FROM invoice_ownership;')
        os.environ['ADMIN_SETUP_KEY']='a-private-setup-key-of-24-characters';_,anon=self.preauth()
        body=dict(email='newadmin@example.com',password='a-long-admin-password',confirmation='a-long-admin-password',setup_key='wrong')
        self.assertEqual(self.client('/api/auth/setup',body,anon)[0],400);body['setup_key']=os.environ['ADMIN_SETUP_KEY'];self.assertEqual(self.client('/api/auth/setup',body,anon)[0],200)
        with app.connection() as c:self.assertEqual(c.execute('SELECT user_id FROM invoice_ownership').fetchone()[0],accounts.admin(c)['id'])
        _,anon=self.preauth();self.assertEqual(self.client('/api/auth/setup',body,anon)[0],400)
    def test_outbox_failure_is_not_auto_retried(self):
        self.user();self.assertTrue(accounts.LOCK.acquire(False))
        with patch('user_accounts.send_notice',side_effect=RuntimeError('secret')) as send:accounts.drain(app.connection)
        self.assertEqual(send.call_count,1);self.assertTrue(accounts.LOCK.acquire(False))
        with patch('user_accounts.send_notice') as send:accounts.drain(app.connection)
        send.assert_not_called()
        with app.connection() as c:self.assertEqual(tuple(c.execute('SELECT state,cipher FROM account_mail').fetchone()),('failed',''))

    def test_deleted_client_prefix_cannot_be_reused_after_worker_invoices(self):
        _,auth=self.user();self.assertEqual(self.client('/api/invoices',self.draft(),auth)[0],201)
        self.post('/api/contacts/delete',dict(id=self.contact['id'],confirm_name='Client',confirmed=True))
        code,result=self.request('/api/contacts',dict(kind='customer',name='Replacement',separate_numbering=True,invoice_prefix='LEA',next_invoice_number=1))
        self.assertEqual(code,400,result);self.assertIn('prefix',result['error'])
    def test_account_email_uses_existing_graph_connection(self):
        import bootstrap
        from email import policy
        from email.parser import BytesParser
        options={'client_id':'shared-registration','sender':'dad@outlook.com'}
        with patch.dict(os.environ,{'EMAIL_PROVIDER':'microsoft_graph'}),patch('bootstrap.config',return_value=options),patch('microsoft_graph.send_mime',return_value=202) as send:
            bootstrap.deliver_account_message('worker@example.com',self.url+'/auth/link#private-token','invite')
        message=BytesParser(policy=policy.default).parsebytes(send.call_args.args[1])
        self.assertEqual(send.call_args.args[0],'shared-registration');self.assertEqual(message['From'],'dad@outlook.com');self.assertEqual(message['To'],'worker@example.com')
        self.assertIn('/auth/link#private-token',message.get_body(preferencelist=('plain',)).get_content())
        self.assertEqual(len(list(message.iter_attachments())),0)
        with patch.dict(os.environ,{'EMAIL_PROVIDER':'microsoft_graph'}),patch('bootstrap.config',return_value=options),patch('microsoft_graph.send_mime',return_value=403):
            with self.assertRaises(ValueError):bootstrap.deliver_account_message('worker@example.com',self.url+'/auth/link#private-token','reset')
    def test_account_links_have_transport_safe_encoding_for_graph_and_smtp(self):
        import bootstrap
        from email import policy
        from email.parser import BytesParser
        from html.parser import HTMLParser
        class Links(HTMLParser):
            def __init__(self):super().__init__();self.urls=[]
            def handle_starttag(self,tag,attrs):
                if tag=='a':self.urls.extend(value for name,value in attrs if name=='href')
        link='http://192.168.1.144:8085/auth/link#'+'a'*64
        variants=[link,'https://invoices.example.test/auth/link#'+'b'*64]
        for transport in ('microsoft_graph','smtp'):
            for purpose in ('invite','reset'):
                for url in variants:
                    with self.subTest(transport=transport,purpose=purpose,url_length=len(url)):
                        if transport=='microsoft_graph':
                            with patch.dict(os.environ,{'EMAIL_PROVIDER':transport}),patch('bootstrap.config',return_value={'client_id':'shared-registration','sender':'dad@outlook.com'}),patch('microsoft_graph.send_mime',return_value=202) as send:
                                bootstrap.deliver_account_message('worker@example.com',url,purpose)
                            wire=send.call_args.args[1]
                        else:
                            smtp=MagicMock();smtp.send_message.return_value={}
                            with patch.dict(os.environ,{'EMAIL_PROVIDER':'smtp'}),patch('bootstrap.smtplib.SMTP',return_value=smtp):
                                bootstrap.deliver_account_message('worker@example.com',url,purpose)
                            wire=smtp.send_message.call_args.args[0].as_bytes()
                        self.assertNotRegex(wire,br'(?<!\r)\n')
                        self.assertNotRegex(wire,br'\r(?!\n)')
                        message=BytesParser(policy=policy.default).parsebytes(wire)
                        self.assertEqual(message.defects,[])
                        for part in message.walk():
                            if part.get_content_maintype()=='text':self.assertEqual(part['Content-Transfer-Encoding'],'base64')
                        plain=message.get_body(preferencelist=('plain',)).get_content()
                        html=message.get_body(preferencelist=('html',)).get_content();links=Links();links.feed(html)
                        self.assertIn(url,plain);self.assertIn(url,links.urls)
                        self.assertTrue(all(value==url for value in links.urls))
                        self.assertFalse(list(message.iter_attachments()))
    def test_unconfigured_invitation_rolls_back_user_and_prefix(self):
        os.environ['PUBLIC_URL']=''
        code,result=self.request('/api/users',dict(action='create',email='new@example.com',prefix='NEW-',profile={'business':'New Business'}))
        self.assertEqual(code,400,result)
        with app.connection() as c:self.assertIsNone(c.execute("SELECT * FROM users WHERE email='new@example.com'").fetchone())

if __name__=='__main__':unittest.main()
