from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from urllib.parse import urlparse
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import json, sqlite3, os, logging, re, tempfile, csv, io, hashlib, hmac, time
from documents import generate
import invoice_mail
import email_templates
import booking_import
import microsoft_graph
import user_accounts as accounts
BASE=Path(__file__).resolve().parent
DATA=Path(os.getenv('DATA_DIR','/data')); DATA.mkdir(parents=True,exist_ok=True)
DB=DATA/'invoices.sqlite3'
DEFAULTS=dict(name='',business='',address='',phone='',email='',website='',account_name='',account_number='',sort_code='',terms='Payment to be completed by bank transfer, within 7 days of the invoice date.')
def connection():
    c=sqlite3.connect(DB,timeout=120);c.row_factory=sqlite3.Row;return c
with connection() as c:
    c.executescript('''CREATE TABLE IF NOT EXISTS settings (id INTEGER PRIMARY KEY CHECK(id=1), body TEXT NOT NULL, next_number INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS retired_contact_ids (id INTEGER PRIMARY KEY);
CREATE TABLE IF NOT EXISTS contacts (id INTEGER PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, address TEXT NOT NULL DEFAULT '', UNIQUE(kind,name));
CREATE TABLE IF NOT EXISTS invoices (number INTEGER PRIMARY KEY, token TEXT UNIQUE NOT NULL, body TEXT NOT NULL, settings TEXT NOT NULL, pdf BLOB NOT NULL, created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);''')
    columns = {row['name'] for row in c.execute('PRAGMA table_info(contacts)')}
    for column in ('contact_name', 'email'):
        if column not in columns:
            c.execute(f"ALTER TABLE contacts ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
    for column, declaration in [('separate_numbering','INTEGER NOT NULL DEFAULT 0'),('invoice_prefix',"TEXT NOT NULL DEFAULT ''"),('next_invoice_number','INTEGER NOT NULL DEFAULT 1'),('has_assigned_venues','INTEGER NOT NULL DEFAULT 0'),('assigned_contact_id','INTEGER'),('payment_term_days','INTEGER')]:
        if column not in columns:
            c.execute(f'ALTER TABLE contacts ADD COLUMN {column} {declaration}')
    invoice_columns = {row['name'] for row in c.execute('PRAGMA table_info(invoices)')}
    for column, declaration in [('display_number','TEXT'),('sequence_number','INTEGER'),('contact_id','INTEGER'),('number_prefix',"TEXT NOT NULL DEFAULT ''")]:
        if column not in invoice_columns:
            c.execute(f'ALTER TABLE invoices ADD COLUMN {column} {declaration}')
    c.execute("UPDATE invoices SET display_number=printf('%04d',number),sequence_number=number WHERE display_number IS NULL")
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS invoice_display_number ON invoices(display_number)')
    c.execute('INSERT OR IGNORE INTO settings VALUES (1,?,1)',(json.dumps(DEFAULTS),))
    invoice_mail.migrate(c)
    booking_import.migrate(c)
    accounts.migrate(c)
def clean(value,limit=2000):
    if not isinstance(value,str) or len(value)>limit: raise ValueError('Invalid or overlong text field.')
    return value.strip()
def pence(v):
    try:
        x=Decimal(str(v))
        if not x.is_finite() or x<0 or x>1000000 or x.as_tuple().exponent < -2: raise ValueError('Amounts must be positive with at most two decimal places.')
        return int(x*100)
    except InvalidOperation: raise ValueError('Invalid amount.')
def valid_date(v):
    date.fromisoformat(v); return v

def next_contact_id(c):
    return c.execute('SELECT COALESCE(MAX(id),0)+1 FROM (SELECT id FROM contacts UNION ALL SELECT id FROM retired_contact_ids)').fetchone()[0]

def save_venue(c,raw):
    name=clean(raw.get('name',''),200);address=clean(raw.get('address',''),500)
    if not name:raise ValueError('Enter a venue name, such as the property address.')
    identifier=raw.get('id')
    existing=None
    if identifier is not None:
        if type(identifier) is not int or identifier<1:raise ValueError('Choose a valid venue to edit.')
        existing=c.execute("SELECT * FROM contacts WHERE id=? AND kind='venue'",(identifier,)).fetchone()
        if existing is None:raise ValueError('This venue no longer exists. Reload Venues; nothing was saved.')
        if 'expected' in raw:
            expected=raw['expected']
            actual={key:existing[key] for key in ('name','address','assigned_contact_id')}
            if not isinstance(expected,dict) or expected!=actual:
                raise ValueError('This venue changed after you opened it. Click Edit again to review the latest details.')
    # Older records may differ only in case. They remain editable by ID, but
    # adding a duplicate or renaming into another record is never an upsert.
    if existing is None or name!=existing['name']:
        conflicts=[row for row in c.execute("SELECT id,name FROM contacts WHERE kind='venue'")
                   if row['id']!=identifier and row['name'].strip().casefold()==name.casefold()]
        if conflicts:
            raise ValueError('A venue named "'+conflicts[0]['name']+'" already exists. Use Edit on that venue or enter a distinct property name. Nothing was overwritten.')
    owner=raw.get('assigned_contact_id',existing['assigned_contact_id'] if existing else None)
    if owner is not None and (type(owner) is not int or not c.execute("SELECT id FROM contacts WHERE kind='customer' AND id=?",(owner,)).fetchone()):
        raise ValueError('Choose a valid saved contact, or Available to all contacts.')
    if existing:
        c.execute("UPDATE contacts SET name=?,address=?,assigned_contact_id=? WHERE id=? AND kind='venue'",(name,address,owner,identifier))
    else:
        identifier=next_contact_id(c)
        c.execute("INSERT INTO contacts(id,kind,name,address,assigned_contact_id) VALUES(?,'venue',?,?,?)",(identifier,name,address,owner))
    if owner is not None:c.execute('UPDATE contacts SET has_assigned_venues=1 WHERE id=?',(owner,))
    return {'ok':True,'id':identifier,'created':existing is None}


def invoice(raw):
    result={'customer':clean(raw.get('customer','')),'customer_address':clean(raw.get('customer_address',''),500),'customer_contact_name':clean(raw.get('customer_contact_name',''),200),'customer_email':clean(raw.get('customer_email',''),254),'date':valid_date(raw.get('date','')),'deposit':pence(raw.get('deposit',0)), 'lines':[]}
    if not result['customer']: raise ValueError('Choose or enter an invoice recipient.')
    lines=raw.get('lines',[])
    if not isinstance(lines,list) or not lines: raise ValueError('Add at least one service row.')
    for l in lines:
        inline=l.get('new_venue')
        if inline is not None and (not isinstance(inline,dict) or l.get('venue_id') is not None):raise ValueError('Choose a saved venue or enter new venue details, not both.')
        venue_text=clean(l.get('venue',''),702 if l.get('venue_id') is not None else 500) if inline is None else ''
        row={'date':valid_date(l.get('date','')),'other_details':clean(l.get('other_details',''),1000),'work_order_number':clean(l.get('work_order_number',''),200),'venue':venue_text,'service':clean(l.get('service',''),500),'fee':pence(l.get('fee',''))}
        if inline is not None:
            name=clean(inline.get('name',''),200);address=clean(inline.get('address',''),500)
            if not name or not address:raise ValueError('Enter the new venue name and address.')
            owner=inline.get('contact_id')
            if type(owner) is not int:raise ValueError('Choose the invoice contact before adding a venue.')
            row['new_venue']={'name':name,'address':address,'contact_id':owner}
            row['venue']=name+', '+address
        if not row['venue'] or not row['service']: raise ValueError('Every row needs a venue and service.')
        if l.get('venue_id') is not None:
            row['venue_id']=int(l['venue_id'])
        result['lines'].append(row)
    if result['deposit']>sum(l['fee'] for l in result['lines']):raise ValueError('Deposit cannot exceed the fees.')
    return result
def contact_payment_terms(c,data):
    row=c.execute("SELECT payment_term_days FROM contacts WHERE kind='customer' AND name=?",(data['customer'],)).fetchone()
    days=row['payment_term_days'] if row else None
    data['payment_term_days']=days
    try:
        data['due_date']=(date.fromisoformat(data['date'])+timedelta(days=days)).isoformat() if days is not None else None
    except OverflowError:
        raise ValueError('The calculated due date falls outside the supported date range.')

def validate_venues(c,data,create=False,actor=None):
    contact=c.execute("SELECT id FROM contacts WHERE kind='customer' AND name=?",(data['customer'],)).fetchone()
    contact_id=contact['id'] if contact else None
    allow_all=accounts.own_business(c,contact)
    regular=actor is not None and actor['role']!='admin'
    drafts={}
    for line in data['lines']:
        inline=line.pop('new_venue',None)
        if inline is not None:
            if contact_id is None or inline['contact_id']!=contact_id:
                raise ValueError('The invoice contact changed. Select the contact and review the new venue details again.')
            name=inline['name'];address=inline['address'];key=name.casefold()
            if key in drafts and drafts[key]!=address:
                raise ValueError('The same new venue has different addresses in service rows. Use one address or distinct venue names.')
            drafts[key]=address
            matches=[r for r in c.execute("SELECT * FROM contacts WHERE kind='venue'") if r['name'].casefold()==key]
            if matches:
                if len(matches)!=1 or matches[0]['assigned_contact_id']!=contact_id or matches[0]['address']!=address:
                    raise ValueError('A venue with this name already exists. Choose the saved venue or manage its details and assignment in Venues.')
                line['venue_id']=matches[0]['id'];line['venue']=matches[0]['name']+(', '+matches[0]['address'] if matches[0]['address'] else '')
            elif create:
                identifier=next_contact_id(c)
                c.execute("INSERT INTO contacts(id,kind,name,address,assigned_contact_id) VALUES(?,'venue',?,?,?)",(identifier,name,address,contact_id))
                line['venue_id']=identifier
            if create:c.execute('UPDATE contacts SET has_assigned_venues=1 WHERE id=?',(contact_id,))
            elif 'venue_id' not in line:continue
        if 'venue_id' not in line:
            if regular:raise ValueError('Choose a saved venue for this customer.')
            continue  # Legacy/admin booking imports may use reviewed venue text.
        venue=c.execute("SELECT * FROM contacts WHERE kind='venue' AND id=?",(line['venue_id'],)).fetchone()
        if not venue or not (allow_all or venue['assigned_contact_id']==contact_id or not regular and venue['assigned_contact_id'] is None):
            raise ValueError('A selected venue is not available for this contact. Refresh and choose another venue.')
        line['venue']=venue['name']+(', '+venue['address'] if venue['address'] else '')

def invoice_file(number):
    if not re.fullmatch(r'[A-Za-z0-9_-]+',number):raise ValueError('Invalid invoice filename.')
    return DATA / 'invoices' / f'{number} Invoice.pdf'

def export_invoice(number,pdf):
    temporary=None
    try:
        target=invoice_file(number)
        target.parent.mkdir(parents=True,exist_ok=True)
        if target.exists():
            if target.read_bytes()==pdf:return None
            raise OSError('A different file already exists with this invoice filename.')
        with tempfile.NamedTemporaryFile(dir=target.parent,prefix='.invoice-',suffix='.tmp',delete=False) as output:
            temporary=Path(output.name);os.fchmod(output.fileno(),0o644);output.write(pdf);output.flush();os.fsync(output.fileno())
        os.replace(temporary,target)
        return None
    except (OSError,ValueError):
        logging.exception('Invoice folder copy failed for %s',number)
        return 'Invoice saved in History, but the folder copy failed. Check the Invoice PDF folder mapping, permissions and existing files. Download it from History if needed.'
    finally:
        if temporary is not None:
            try:temporary.unlink(missing_ok=True)
            except OSError:logging.exception('Temporary invoice copy cleanup failed')

def remove_export(number,pdf):
    try:
        target=invoice_file(number)
        if target.exists() and target.read_bytes()==pdf:target.unlink()
        elif target.exists():return 'Test invoice removed from History, but its folder copy was kept because the file had changed.'
    except (OSError,ValueError):
        logging.exception('Test invoice folder cleanup failed')
        return 'Test invoice removed from History, but its folder copy could not be removed. Delete that test PDF from the invoice folder before reusing its number.'
    return None

def saved_result(identifier,number,pdf,email=None):
    result={'id':identifier,'number':number}
    if email is not None:result['email']=email
    warning=export_invoice(number,pdf)
    if warning:result['warning']=warning
    return result

def save_invoice(c,raw,actor=None):
    actor=actor or accounts.admin(c)
    if not actor:raise ValueError('Complete administrator account setup before creating invoices.')
    token=clean(raw.get('token',''),100)
    if not token:raise ValueError('Missing save token')
    data=invoice(raw)
    contact=c.execute("SELECT * FROM contacts WHERE kind='customer' AND name=?",(data['customer'],)).fetchone()
    if actor['role']!='admin':
        if contact is None:raise ValueError('Choose a saved invoice contact.')
        data.update(customer_address=contact['address'],customer_contact_name=contact['contact_name'],customer_email=contact['email'])
    recipient=invoice_mail.requested_contact(c,raw,data)
    contact_payment_terms(c,data)
    validate_venues(c,data,create=True,actor=actor)
    system=c.execute('SELECT * FROM settings').fetchone()
    special=actor['role']!='admin' and accounts.own_business(c,contact)
    separate=not special and contact is not None and bool(contact['separate_numbering'])
    n=actor['dad_next'] if special else contact['next_invoice_number'] if separate else system['next_number']
    base_prefix=contact['invoice_prefix'] if separate else ''
    prefix=actor['prefix']+base_prefix
    display=f'{prefix}{n:04d}'
    if c.execute('SELECT 1 FROM invoices WHERE display_number=?',(display,)).fetchone():raise ValueError('This invoice number already exists. Ask the administrator to check the prefix/counter.')
    identifier=c.execute('SELECT COALESCE(MAX(number),0)+1 FROM invoices').fetchone()[0]
    settings=accounts.issuer(c,actor)
    pdf=generate(data,settings,display)
    c.execute('INSERT INTO invoices(number,token,body,settings,pdf,display_number,sequence_number,contact_id,number_prefix) VALUES (?,?,?,?,?,?,?,?,?)',
        (identifier,token,json.dumps(data),json.dumps(settings),pdf,display,n,contact['id'] if separate else None,prefix))
    c.execute('INSERT INTO invoice_ownership VALUES(?,?,?,?,?)',(identifier,actor['id'],'own_business' if special else 'client' if separate else 'main',base_prefix,actor['prefix']))
    if recipient is not None:invoice_mail.queue(c,identifier,recipient,pdf,time.time())
    if special:c.execute('UPDATE users SET dad_next=dad_next+1 WHERE id=?',(actor['id'],))
    elif separate:c.execute('UPDATE contacts SET next_invoice_number=? WHERE id=?',(n+1,contact['id']))
    else:c.execute('UPDATE settings SET next_number=? WHERE id=1',(n+1,))
    accounts.audit(c,'invoice_created',actor['id'],identifier)
    return identifier,display,pdf


def booking_reference(c,identifier):
    row=c.execute('SELECT reference FROM booking_invoices WHERE invoice_id=?',(identifier,)).fetchone()
    return row['reference'] if row else None

def venue_csv_plan(c,content):
    if not isinstance(content,str) or len(content.encode('utf-8'))>1024*1024:
        raise ValueError('Choose a CSV file up to 1 MB.')
    reader=csv.DictReader(io.StringIO(content.lstrip('\ufeff'),newline=''),strict=True)
    try:headings=reader.fieldnames or []
    except csv.Error as error:raise ValueError('Invalid CSV: '+str(error))
    normalized=[heading.strip().casefold() for heading in headings]
    expected=['venue name','address','company name']
    if len(normalized)!=3 or set(normalized)!=set(expected):
        raise ValueError('CSV headings must be Venue name, Address, Company name.')
    contacts={};venues={}
    for entry in c.execute('SELECT * FROM contacts'):
        target=contacts if entry['kind']=='customer' else venues
        target.setdefault(entry['name'].strip().casefold(),[]).append(dict(entry))
    rows=[];seen=set()
    try:
        for raw in reader:
            if len(rows)>=1000:raise ValueError('Import at most 1000 venues at a time.')
            values={heading.strip().casefold():raw.get(heading) for heading in headings}
            if all(value is not None and not value.strip() for value in values.values()) and None not in raw:continue
            row={'row':reader.line_num,'name':values['venue name'] or '', 'address':values['address'] or '', 'company':values['company name'] or '', 'action':'Create','error':''}
            rows.append(row)
            try:
                if None in raw or any(value is None for value in values.values()):raise ValueError('Row must contain exactly three columns.')
                row['name']=clean(row['name'],200);row['address']=clean(row['address'],500);row['company']=clean(row['company'],200)
                if not row['name']:raise ValueError('Venue name is required.')
                key=row['name'].casefold()
                if key in seen:raise ValueError('This venue is listed more than once in the CSV.')
                seen.add(key)
                matches=venues.get(key,[])
                if len(matches)>1:raise ValueError('Multiple saved venues match this name; resolve the duplicates first.')
                existing=matches[0] if matches else None
                owner=None
                if row['company']:
                    matches=contacts.get(row['company'].casefold(),[])
                    if not matches:raise ValueError('Company name does not match a saved contact.')
                    if len(matches)>1:raise ValueError('Multiple contacts match this company name.')
                    owner=matches[0];row['company']=owner['name']
                owner_id=owner['id'] if owner else None
                if existing and existing['assigned_contact_id'] not in (None,owner_id):
                    raise ValueError('Venue is assigned to another contact. Release it from that contact before importing.')
                row['venue_id']=existing['id'] if existing else None
                row['contact_id']=owner_id
                row['before']={'address':existing['address'],'owner':existing['assigned_contact_id']} if existing else None
                if existing:
                    row['name']=existing['name']
                    row['action']='Unchanged' if existing['address']==row['address'] and existing['assigned_contact_id']==owner_id else 'Update'
            except (ValueError,TypeError) as error:row['error']=str(error)
    except csv.Error as error:raise ValueError('Invalid CSV: '+str(error))
    if not rows:raise ValueError('The CSV contains no venue rows.')
    fingerprint=hashlib.sha256(json.dumps(rows,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
    return dict(rows=rows,preview_hash=fingerprint,can_import=not any(row['error'] for row in rows),counts={label:sum(row['action']==label and not row['error'] for row in rows) for label in ['Create','Update','Unchanged']},errors=sum(bool(row['error']) for row in rows))

def microsoft_status():
    result={'enabled':os.getenv('EMAIL_PROVIDER','smtp').strip().lower()=='microsoft_graph',
            'configured':False,'connected':False,'username':'','message':'Set MICROSOFT_CLIENT_ID and EMAIL_PROVIDER=microsoft_graph in the container.'}
    try:
        identifier=microsoft_graph.client_id()
        result['configured']=True
        identity=microsoft_graph.connection_info(identifier)
        if identity:result.update(connected=True,username=identity['username'])
        result['message']='Connected to '+identity['username']+'.' if identity else 'Ready to connect your Microsoft account.'
    except (ValueError,RuntimeError):pass
    return result


class Handler(BaseHTTPRequestHandler):
    def reply(self,status,body,kind='application/json',name=None):
        if kind=='application/json':body=json.dumps(body).encode()
        self.send_response(status); self.send_header('Content-Type',kind);self.send_header('Content-Length',str(len(body))); self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer');self.send_header('X-Frame-Options','DENY')
        if getattr(self,'auth_cookie',None):self.send_header('Set-Cookie',self.auth_cookie);self.auth_cookie=None
        if name:self.send_header('Content-Disposition',f'attachment; filename="{name}"')
        self.end_headers();self.wfile.write(body)
    def identity(self,csrf=False):
        with connection() as c:
            actor=accounts.require(c,self.headers,csrf)
            c.execute('UPDATE user_sessions SET seen=? WHERE token_hash=?',(time.time(),accounts.hashed(accounts.token_from(self.headers))))
            return actor
    def do_GET(self):
        path=urlparse(self.path).path
        if path in ('/login','/auth/link','/auth.js','/style.css'):
            file={'/login':'auth.html','/auth/link':'auth.html','/auth.js':'auth.js','/style.css':'style.css'}[path]
            return self.reply(200,(BASE/'static'/file).read_bytes(),'text/javascript; charset=utf-8' if path.endswith('.js') else 'text/css; charset=utf-8' if path.endswith('.css') else 'text/html; charset=utf-8')
        if path=='/health':
            invoice_mail.kick(connection);accounts.kick(connection)
            return self.reply(200,{'status':'ok','version':(BASE/'VERSION').read_text().strip()})
        if path=='/api/auth/state':
            try:
                with connection() as c:
                    c.execute('BEGIN IMMEDIATE');accounts.rate(c,'public_auth','',120,60)
                    state,self.auth_cookie=accounts.public_state(c,self.headers)
                return self.reply(200,state)
            except accounts.AccessError as error:return self.reply(error.status,{'error':str(error)})
        try:
            actor=self.identity()
            if path in ('/','/app.js','/email_editor.js','/users.js'):
                file={'/':'index.html','/app.js':'app.js','/email_editor.js':'email_editor.js','/users.js':'users.js'}[path]
                return self.reply(200,(BASE/'static'/file).read_bytes(),'text/html; charset=utf-8' if path=='/' else 'text/javascript; charset=utf-8')
            with connection() as c:
                if path=='/api/users':
                    accounts.require_admin(actor)
                    return self.reply(200,{'users':[accounts.public_user(c,dict(r)) for r in c.execute('SELECT * FROM users ORDER BY id')],
                        'business_contact_id':c.execute('SELECT business_contact_id FROM user_config').fetchone()[0],
                        'audit':[dict(r) for r in c.execute('SELECT * FROM account_audit ORDER BY id DESC LIMIT 100')],
                        'mail':[dict(r) for r in c.execute('SELECT user_id,state,expires FROM account_mail ORDER BY rowid DESC LIMIT 100')]})
                if path=='/api/state':
                    system=c.execute('SELECT * FROM settings').fetchone();admin=actor['role']=='admin'
                    usersettings=accounts.issuer(c,actor)
                    invoices=[]
                    for row in c.execute('SELECT i.* FROM invoices i LEFT JOIN invoice_ownership o ON o.invoice_id=i.number WHERE ? OR o.user_id=? ORDER BY i.number DESC',(int(admin),actor['id'])):
                        ownership=c.execute('SELECT user_id FROM invoice_ownership WHERE invoice_id=?',(row['number'],)).fetchone()
                        invoices.append(dict(**json.loads(row['body']),id=row['number'],number=row['display_number'],created=row['created'],
                            owner_id=ownership['user_id'] if ownership else None,email=invoice_mail.status(c,row['number']),booking_reference=booking_reference(c,row['number'])))
                    response={'user':{k:actor[k] for k in ('id','email','role','prefix','dad_next')},
                        'access':{'business_contact_id':c.execute('SELECT business_contact_id FROM user_config').fetchone()[0]},
                        'branding':{'business_name':usersettings.get('business','')},'settings':usersettings,
                        'smtp':invoice_mail.configuration_status() if admin else {'configured':invoice_mail.configuration_status()['configured'],'message':'Email uses the administrator’s connected sending account.'},
                        'next':f"{system['next_number']:04d}",'contacts':[dict(r) for r in c.execute('SELECT * FROM contacts ORDER BY name')],'invoices':invoices}
                    if admin:response.update(microsoft=microsoft_status(),email_template=email_templates.get(c),email_template_defaults={'subject':email_templates.DEFAULT_SUBJECT,'html':email_templates.DEFAULT_HTML},email_fields=email_templates.FIELDS)
                    return self.reply(200,response)
                match=re.fullmatch(r'/api/invoices/(\d+)/pdf',path)
                if match:
                    identifier=int(match[1])
                    if not accounts.owns(c,actor,identifier):raise accounts.AccessError('Invoice not found.',404)
                    row=c.execute('SELECT pdf,display_number FROM invoices WHERE number=?',(identifier,)).fetchone()
                    if row:return self.reply(200,row['pdf'],'application/pdf',f"{row['display_number']} Invoice.pdf")
                if path=='/api/venues/csv-template':
                    accounts.require_admin(actor);return self.reply(200,b'Venue name,Address,Company name\r\n','text/csv; charset=utf-8','venue-import-template.csv')
                if path=='/api/backup':
                    accounts.require_admin(actor)
                    with tempfile.TemporaryDirectory() as temporary:
                        target=Path(temporary)/'backup.sqlite3'
                        with sqlite3.connect(target) as out:c.backup(out)
                        return self.reply(200,target.read_bytes(),'application/octet-stream','no-alias-backup.sqlite3')
            return self.reply(404,{'error':'Not found'})
        except accounts.AccessError as error:
            if path=='/':
                self.send_response(303);self.send_header('Location','/login');self.end_headers();return
            return self.reply(error.status,{'error':str(error)})
    def auth_post(self,path,raw):
        with connection() as c:
            c.execute('BEGIN IMMEDIATE')
            try:result,self.auth_cookie=accounts.auth_action(c,self.headers,path,raw)
            except (accounts.AccessError,ValueError) as error:
                c.commit();return self.reply(error.status if isinstance(error,accounts.AccessError) else 400,{'error':str(error)})
        accounts.kick(connection)
        return self.reply(200,result)

    def booking_api(self,path):
        if self.headers.get('Origin') or not booking_import.authorized(self.headers.get('Authorization')):
            return self.reply(403,{'error':'Booking integration authorization required.'})
        try:
            if self.headers.get('Content-Type','').split(';')[0]!='application/json':raise ValueError('JSON required.')
            size=int(self.headers.get('Content-Length','0'))
            if not 0<size<=16384:raise ValueError('Booking request too large.')
            raw=json.loads(self.rfile.read(size))
            booking_import.identity(raw)
            with connection() as c:
                c.execute('BEGIN IMMEDIATE')
                clock=time.time()
                c.execute('DELETE FROM booking_api_requests WHERE requested<=?',(clock-60,))
                if c.execute('SELECT COUNT(*) FROM booking_api_requests').fetchone()[0]>=60:
                    c.commit();return self.reply(429,{'error':'Too many booking requests. Wait a minute.'})
                c.execute('INSERT INTO booking_api_requests VALUES(?)',(clock,));c.commit()
                c.execute('BEGIN IMMEDIATE')
                current=booking_import.status(c,raw,invoice_mail.status)
                if path=='/api/bookings/status':return self.reply(200,current)
                if path=='/api/bookings/contacts':
                    return self.reply(200,{'contacts':booking_import.contacts(c),'email_available':invoice_mail.configuration_status()['configured'],'invoice':current})
                if path not in ('/api/bookings/review','/api/bookings/create'):return self.reply(404,{'error':'Not found'})
                if current['created']:return self.reply(200,current)
                draft,selected,signature=booking_import.prepare(c,raw,invoice,invoice_mail.address)
                if draft['email_invoice'] and not invoice_mail.configuration_status()['configured']:
                    raise ValueError('Configure invoice email delivery before choosing email.')
                if path.endswith('/review'):
                    summary=invoice(draft);contact_payment_terms(c,summary)
                    return self.reply(200,{'review_token':signature,'contact':selected,'summary':summary,'email_recipient':selected['email'] if draft['email_invoice'] else ''})
                token=raw.get('review_token','')
                if not isinstance(token,str) or not hmac.compare_digest(token,signature):
                    raise ValueError('Invoice details or settings changed. Review again before creating.')
                if raw['contact']['mode']=='new':
                    identifier=next_contact_id(c)
                    c.execute("INSERT INTO contacts(id,kind,name,contact_name,email,address) VALUES(?,'customer',?,?,?,?)",
                        (identifier,selected['name'],selected['contact_name'],selected['email'],selected['address']))
                    draft['email_contact_id']=identifier
                identifier,display,pdf=save_invoice(c,draft)
                c.execute('INSERT INTO booking_invoices VALUES(?,?,?,?,?)',(raw['source'],raw['booking'],raw.get('reference',''),identifier,display))
                c.commit()
                result=saved_result(identifier,display,pdf,invoice_mail.status(c,identifier))
                result.update(created=True,removed=False)
            invoice_mail.kick(connection)
            return self.reply(201,result)
        except (ValueError,TypeError,KeyError) as error:return self.reply(400,{'error':str(error)})
        except Exception:
            logging.exception('Booking invoice import failed')
            return self.reply(500,{'error':'Invoice creation did not complete. Check status before retrying.'})

    def do_POST(self):
        if urlparse(self.path).path.startswith('/api/bookings/'):
            return self.booking_api(urlparse(self.path).path)
        # JSON + same-origin requests prevent cross-site form submissions.
        origin=self.headers.get('Origin')
        if origin and urlparse(origin).netloc != self.headers.get('Host'):return self.reply(403,{'error':'Invalid origin'})
        if self.headers.get('Content-Type','').split(';')[0]!='application/json':return self.reply(415,{'error':'JSON required'})
        try:
            path=urlparse(self.path).path
            size=int(self.headers.get('Content-Length','0'))
            limit=2*1024*1024 if path in ('/api/venues/csv-preview','/api/venues/csv-import') else 65536
            if not 0<size<=limit:raise ValueError('Invalid request size')
            raw=json.loads(self.rfile.read(size))
            if not isinstance(raw,dict):raise ValueError('Submit a JSON object.')
            if path.startswith('/api/auth/'):return self.auth_post(path.removeprefix('/api/auth/'),raw)
            actor=self.identity(csrf=True)
            if path not in ('/api/invoices','/api/preview','/api/invoices/email-retry','/api/contacts'):
                accounts.require_admin(actor)
            if path.startswith('/api/microsoft/'):
                if os.getenv('EMAIL_PROVIDER','smtp').strip().lower()!='microsoft_graph':
                    raise ValueError('Set EMAIL_PROVIDER=microsoft_graph in the container to use Microsoft sign-in.')
                identifier=microsoft_graph.client_id()
                owner=raw.get('owner')
                if path=='/api/microsoft/start':return self.reply(200,microsoft_graph.start(identifier,owner))
                if path=='/api/microsoft/status':return self.reply(200,microsoft_graph.poll(identifier,owner))
                if path=='/api/microsoft/cancel':return self.reply(200,microsoft_graph.cancel(owner))
                if path in ('/api/microsoft/confirm','/api/microsoft/disconnect'):
                    if raw.get('confirmed') is not True:raise ValueError('Confirm the Microsoft account action.')
                    with connection() as c:
                        c.execute('BEGIN IMMEDIATE')
                        if (c.execute("SELECT COUNT(*) FROM invoice_mail WHERE status IN ('pending','sending')").fetchone()[0]+c.execute("SELECT COUNT(*) FROM account_mail WHERE state IN ('pending','sending')").fetchone()[0]):
                            raise ValueError('Wait for queued or sending invoice emails to finish before changing the Microsoft connection.')
                        result=microsoft_graph.disconnect() if path.endswith('/disconnect') else microsoft_graph.confirm(identifier,owner,raw.get('username'))
                    return self.reply(200,result)
                return self.reply(404,{'error':'Not found'})
            with connection() as c:
                c.execute('BEGIN IMMEDIATE')
                actor=accounts.require(c,self.headers,True)
                if path not in ('/api/invoices','/api/preview','/api/invoices/email-retry','/api/contacts'):accounts.require_admin(actor)
                if path=='/api/users':
                    accounts.manage(c,actor,raw,DEFAULTS);c.commit();accounts.kick(connection)
                    return self.reply(200,{'ok':True})
                if path=='/api/email-template/clean':
                    return self.reply(200,{'html':email_templates.clean_html(raw.get('html'))})
                if path=='/api/email-template/preview':
                    return self.reply(200,email_templates.preview(raw.get('subject'),raw.get('html')))
                if path=='/api/email-template':
                    template=email_templates.save(c,raw)
                    c.commit()
                    return self.reply(200,template)
                if path in ('/api/venues/csv-preview','/api/venues/csv-import'):
                    plan=venue_csv_plan(c,raw.get('csv',''))
                    if path.endswith('csv-preview'):return self.reply(200,plan)
                    if not plan['can_import']:raise ValueError('Fix all CSV errors before importing. No venues were changed.')
                    if raw.get('preview_hash')!=plan['preview_hash']:
                        raise ValueError('The CSV or saved details changed after the preview. Preview again before importing.')
                    for row in plan['rows']:
                        if row['venue_id'] is None:
                            c.execute("INSERT INTO contacts(id,kind,name,address,assigned_contact_id) VALUES(?,'venue',?,?,?)",(next_contact_id(c),row['name'],row['address'],row['contact_id']))
                        else:
                            c.execute('UPDATE contacts SET address=?,assigned_contact_id=? WHERE id=?',(row['address'],row['contact_id'],row['venue_id']))
                        if row['contact_id'] is not None:
                            c.execute('UPDATE contacts SET has_assigned_venues=1 WHERE id=?',(row['contact_id'],))
                    c.commit()
                    return self.reply(200,{'counts':plan['counts']})
                if path=='/api/invoices/email-retry':
                    identifier=raw.get('id')
                    if type(identifier) is not int:raise ValueError('Choose a valid saved invoice.')
                    if not accounts.owns(c,actor,identifier):raise accounts.AccessError('Invoice not found.',404)
                    invoice_mail.retry(c,identifier,raw.get('recipient'),raw.get('confirmed'),time.time())
                    c.commit()
                    invoice_mail.kick(connection)
                    return self.reply(200,{'email':invoice_mail.status(c,identifier)})
                if path=='/api/invoices/remove-latest-test':
                    identifier=int(raw.get('id',raw.get('number',0)))
                    latest=c.execute('SELECT * FROM invoices ORDER BY number DESC LIMIT 1').fetchone()
                    if latest is None or identifier != latest['number']:
                        raise ValueError('Only the latest saved invoice can be removed. Refresh History.')
                    if raw.get('confirm') != latest['display_number']:
                        raise ValueError('Enter the invoice number to confirm removal.')
                    mail=invoice_mail.status(c,identifier)
                    if mail and mail['status'] in ('sending','uncertain'):
                        raise ValueError('An invoice currently sending or with uncertain delivery cannot be removed as a test invoice or have its number reused.')
                    sequence=latest['sequence_number']
                    ownership=c.execute('SELECT * FROM invoice_ownership WHERE invoice_id=?',(identifier,)).fetchone()
                    if ownership and ownership['counter_kind']=='own_business':
                        owner=c.execute('SELECT * FROM users WHERE id=?',(ownership['user_id'],)).fetchone()
                        if not owner or owner['prefix']!=ownership['user_prefix'] or owner['dad_next']!=sequence+1:raise ValueError('The user counter changed. It cannot be reset automatically.')
                        c.execute('UPDATE users SET dad_next=? WHERE id=?',(sequence,owner['id']))
                    elif latest['contact_id'] is None:
                        current=c.execute('SELECT next_number FROM settings WHERE id=1').fetchone()[0]
                        if current!=sequence+1:raise ValueError('The counter has changed since this invoice. It cannot be reset automatically.')
                        c.execute('UPDATE settings SET next_number=? WHERE id=1',(sequence,))
                    else:
                        contact=c.execute('SELECT * FROM contacts WHERE id=?',(latest['contact_id'],)).fetchone()
                        if not contact or contact['invoice_prefix']!=(ownership['base_prefix'] if ownership else latest['number_prefix']) or contact['next_invoice_number']!=sequence+1:
                            raise ValueError('The contact counter has changed since this invoice. It cannot be reset automatically.')
                        c.execute('UPDATE contacts SET next_invoice_number=? WHERE id=?',(sequence,latest['contact_id']))
                    c.execute('DELETE FROM invoice_ownership WHERE invoice_id=?',(identifier,))
                    c.execute('DELETE FROM invoice_email_content WHERE invoice_id=?',(identifier,))
                    c.execute('DELETE FROM invoice_mail_attempts WHERE invoice_id=?',(identifier,))
                    c.execute('DELETE FROM invoice_mail WHERE invoice_id=?',(identifier,))
                    c.execute('UPDATE booking_invoices SET invoice_id=0 WHERE invoice_id=?',(identifier,))
                    c.execute('DELETE FROM invoices WHERE number=?',(identifier,))
                    c.commit()
                    result={'next':latest['display_number']}
                    warning=remove_export(latest['display_number'],latest['pdf'])
                    if warning:result['warning']=warning
                    return self.reply(200,result)
                if path=='/api/contacts/delete':
                    entry=c.execute('SELECT * FROM contacts WHERE id=?',(int(raw.get('id',0)),)).fetchone()
                    if not entry:raise ValueError('This contact or venue no longer exists.')
                    if raw.get('confirm_name')!=entry['name'] or raw.get('confirmed') is not True:
                        raise ValueError('Both deletion confirmations are required.')
                    if accounts.own_business(c,entry):raise ValueError('Choose a different own-business contact in Users before deleting this contact.')
                    if entry['kind']=='customer':
                        c.execute("UPDATE contacts SET assigned_contact_id=NULL WHERE kind='venue' AND assigned_contact_id=?",(entry['id'],))
                    c.execute('INSERT OR IGNORE INTO retired_contact_ids(id) VALUES(?)',(entry['id'],))
                    c.execute('DELETE FROM contacts WHERE id=?',(entry['id'],))
                    c.commit()
                    return self.reply(200,{'deleted':entry['id']})
                if path=='/api/contacts':
                    kind=raw.get('kind');name=clean(raw.get('name',''),200);address=clean(raw.get('address',''),500)
                    if kind not in ('customer','venue') or not name:raise ValueError('Enter a name.')
                    contact_name=clean(raw.get('contact_name',''),200) if kind=='customer' else ''
                    email=clean(raw.get('email',''),254) if kind=='customer' else ''
                    if email:email=invoice_mail.address(email)
                    if actor['role']!='admin':
                        if raw.get('id') is not None or c.execute('SELECT 1 FROM contacts WHERE kind=? AND lower(name)=lower(?)',(kind,name)).fetchone():
                            raise accounts.AccessError('Ask the administrator to edit an existing contact or venue.',403)
                        if kind=='customer':
                            raw={**raw,'separate_numbering':False,'invoice_prefix':'','next_invoice_number':1,'payment_term_days':None,'has_assigned_venues':False,'assigned_venue_ids':[]}
                    if kind=='venue':
                        if actor['role']!='admin' and type(raw.get('assigned_contact_id')) is not int:raise ValueError('Choose the customer for this venue.')
                        result=save_venue(c,raw)
                        c.commit()
                        return self.reply(200,result)
                    existing=c.execute('SELECT * FROM contacts WHERE kind=? AND name=?',(kind,name)).fetchone()
                    enabled=bool(raw.get('separate_numbering',False)) if kind=='customer' else False
                    prefix=clean(raw.get('invoice_prefix',existing['invoice_prefix'] if existing else ''),30) if kind=='customer' else ''
                    next_number=int(raw.get('next_invoice_number',existing['next_invoice_number'] if existing else 1))
                    if prefix and not re.fullmatch(r'[A-Za-z0-9_-]+',prefix):raise ValueError('Use only letters, numbers, hyphens or underscores in the prefix.')
                    if enabled and (not prefix or not re.search(r'[A-Za-z_-]',prefix)):raise ValueError('Enter a prefix containing a letter, hyphen or underscore.')
                    if next_number<1 or next_number>99999999:raise ValueError('Enter a next invoice number between 1 and 99999999.')
                    contact_id=existing['id'] if existing else -1
                    if enabled:
                        conflict=c.execute('SELECT id FROM contacts WHERE id!=? AND separate_numbering=1 AND invoice_prefix=?',(contact_id,prefix)).fetchone()
                        used=c.execute('SELECT number FROM invoices WHERE (number_prefix=? OR number IN (SELECT invoice_id FROM invoice_ownership WHERE base_prefix=?)) AND (contact_id IS NULL OR contact_id!=?)',(prefix,prefix,contact_id)).fetchone()
                        if conflict or used:raise ValueError('This prefix is already used by another contact. Choose a different prefix.')
                        last=c.execute('SELECT COALESCE(MAX(sequence_number),0) FROM invoices WHERE contact_id=? AND (number_prefix=? OR number IN (SELECT invoice_id FROM invoice_ownership WHERE base_prefix=?))',(contact_id,prefix,prefix)).fetchone()[0]
                        if next_number<=last:raise ValueError('Next number must be higher than saved invoices for this contact and prefix.')
                    c.execute('INSERT INTO contacts(id,kind,name,address,contact_name,email,separate_numbering,invoice_prefix,next_invoice_number) VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(kind,name) DO UPDATE SET address=excluded.address, contact_name=excluded.contact_name, email=excluded.email, separate_numbering=excluded.separate_numbering, invoice_prefix=excluded.invoice_prefix,next_invoice_number=excluded.next_invoice_number',(existing['id'] if existing else next_contact_id(c),kind,name,address,contact_name,email,int(enabled),prefix,next_number))
                    if kind=='customer' and 'payment_term_days' in raw:
                        days=raw['payment_term_days']
                        if days in (None,''):days=None
                        elif type(days) is not int or not 0<=days<=3650:
                            raise ValueError('Payment term days must be a whole number between 0 and 3650, or blank.')
                        c.execute("UPDATE contacts SET payment_term_days=? WHERE kind='customer' AND name=?",(days,name))
                    if kind=='customer' and 'has_assigned_venues' in raw:
                        has_venues=bool(raw['has_assigned_venues'])
                        assigned=raw.get('assigned_venue_ids',[]) if has_venues else []
                        if not isinstance(assigned,list) or any(type(identifier) is not int for identifier in assigned):
                            raise ValueError('Choose valid saved venues.')
                        contact_id=c.execute("SELECT id FROM contacts WHERE kind='customer' AND name=?",(name,)).fetchone()[0]
                        for identifier in set(assigned):
                            venue=c.execute("SELECT * FROM contacts WHERE id=? AND kind='venue'",(identifier,)).fetchone()
                            if not venue:raise ValueError('A selected venue no longer exists. Refresh and try again.')
                            if venue['assigned_contact_id'] not in (None,contact_id):
                                raise ValueError('A selected venue is already assigned to another contact.')
                        c.execute('UPDATE contacts SET has_assigned_venues=? WHERE id=?',(int(has_venues),contact_id))
                        c.execute("UPDATE contacts SET assigned_contact_id=NULL WHERE kind='venue' AND assigned_contact_id=?",(contact_id,))
                        for identifier in set(assigned):
                            c.execute('UPDATE contacts SET assigned_contact_id=? WHERE id=?',(contact_id,identifier))
                    return self.reply(200,{'ok':True})
                if path=='/api/settings':
                    settings={k:clean(raw.get(k,'')) for k in DEFAULTS}
                    number=int(raw.get('next_number'))
                    last=c.execute("SELECT COALESCE(MAX(sequence_number),0) FROM invoices WHERE contact_id IS NULL AND number NOT IN (SELECT invoice_id FROM invoice_ownership WHERE counter_kind='own_business')").fetchone()[0]
                    if number<=last or number<1 or number>99999999:raise ValueError('Next number must be higher than all saved invoices.')
                    c.execute('UPDATE settings SET body=?,next_number=? WHERE id=1',(json.dumps(settings),number))
                    return self.reply(200,{'ok':True})
                if path in ('/api/preview','/api/invoices'):
                    data=invoice(raw)
                    if path=='/api/preview':
                        if actor['role']!='admin':
                            contact=c.execute("SELECT * FROM contacts WHERE kind='customer' AND name=?",(data['customer'],)).fetchone()
                            if not contact:raise ValueError('Choose a saved invoice contact.')
                            data.update(customer_address=contact['address'],customer_contact_name=contact['contact_name'],customer_email=contact['email'])
                        contact_payment_terms(c,data)
                        validate_venues(c,data,actor=actor)
                        settings=accounts.issuer(c,actor)
                        return self.reply(200,generate(data,settings,'DRAFT'),'application/pdf','Invoice-preview.pdf')
                    token=clean(raw.get('token',''),64)
                    if not token:raise ValueError('Missing save token')
                    raw=dict(raw,token='user:'+str(actor['id'])+':'+token)
                    token=raw['token']
                    old=c.execute('SELECT number,display_number,pdf FROM invoices WHERE token=?',(token,)).fetchone()
                    if old:
                        c.commit()
                        invoice_mail.kick(connection)
                        return self.reply(200,saved_result(old['number'],old['display_number'],old['pdf'],invoice_mail.status(c,old['number'])))
                    actor=accounts.require(c,self.headers,True)
                    identifier,display,pdf=save_invoice(c,raw,actor)
                    c.commit()
                    invoice_mail.kick(connection)
                    return self.reply(201,saved_result(identifier,display,pdf,invoice_mail.status(c,identifier)))
            self.reply(404,{'error':'Not found'})
        except accounts.AccessError as e:self.reply(e.status,{'error':str(e)})
        except (ValueError,TypeError,KeyError) as e:self.reply(400,{'error':str(e)})
        except Exception:
            logging.exception('Request failed');self.reply(500,{'error':'Unable to generate or save the invoice. Your number has not advanced. Check container logs.'})
if __name__=='__main__':
    logging.basicConfig(level=logging.INFO)
    invoice_mail.kick(connection)
    ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8080'))),Handler).serve_forever()
