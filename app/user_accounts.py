"""Administrator-managed accounts, revocable sessions and private recovery outbox."""
import base64,hashlib,hmac,json,logging,os,re,secrets,sqlite3,threading,time
from http.cookies import SimpleCookie
from pathlib import Path
from urllib.parse import urlsplit
from cryptography.fernet import Fernet

COOKIE='invoice_session'
FIELDS=('name','business','address','phone','email','website','account_name','account_number','sort_code','terms','logo')
LOCK=threading.Lock()

class AccessError(ValueError):
    def __init__(self,message='Please sign in.',status=401):super().__init__(message);self.status=status

def email(value):
    if not isinstance(value,str):raise ValueError('Enter an email address.')
    value=value.strip().lower()
    if len(value)>254 or not re.fullmatch(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,63}",value):raise ValueError('Enter one valid email address.')
    return value

def password(value,confirmation=None):
    if not isinstance(value,str) or not 12<=len(value)<=256:raise ValueError('Use a password from 12 to 256 characters.')
    if confirmation is not None and value!=confirmation:raise ValueError('Passwords do not match.')
    salt=secrets.token_bytes(16)
    digest=hashlib.scrypt(value.encode(),salt=salt,n=16384,r=8,p=1,maxmem=64*1024*1024)
    return salt.hex()+':'+digest.hex()

DUMMY=password('never-a-real-user-password')

def check_password(value,stored):
    if not isinstance(value,str) or len(value)>256:return False
    try:
        salt,digest=(bytes.fromhex(x) for x in stored.split(':'))
        return hmac.compare_digest(hashlib.scrypt(value.encode(),salt=salt,n=16384,r=8,p=1,maxmem=64*1024*1024),digest)
    except (ValueError,TypeError):return False

def hashed(value):return hashlib.sha256(value.encode()).hexdigest()

def migrate(c):
    c.executescript('''CREATE TABLE IF NOT EXISTS users (
        id INTEGER PRIMARY KEY AUTOINCREMENT,email TEXT NOT NULL UNIQUE,role TEXT NOT NULL,
        active INTEGER NOT NULL DEFAULT 1,password_hash TEXT NOT NULL DEFAULT '',profile TEXT NOT NULL,
        prefix TEXT NOT NULL DEFAULT '',dad_next INTEGER NOT NULL DEFAULT 1,version INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS user_config(id INTEGER PRIMARY KEY CHECK(id=1),business_contact_id INTEGER);
        INSERT OR IGNORE INTO user_config VALUES(1,NULL);
        CREATE TABLE IF NOT EXISTS user_sessions(token_hash TEXT PRIMARY KEY,user_id INTEGER,csrf TEXT NOT NULL,
        created REAL NOT NULL,seen REAL NOT NULL,expires REAL NOT NULL,remember INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS user_resets(user_id INTEGER PRIMARY KEY,token_hash TEXT NOT NULL UNIQUE,expires REAL NOT NULL,purpose TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS account_mail(ref TEXT PRIMARY KEY,user_id INTEGER NOT NULL,token_hash TEXT NOT NULL,
        cipher TEXT NOT NULL,expires REAL NOT NULL,purpose TEXT NOT NULL,state TEXT NOT NULL,started REAL);
        CREATE TABLE IF NOT EXISTS auth_attempts(stamp REAL NOT NULL,kind TEXT NOT NULL,target TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS account_audit(id INTEGER PRIMARY KEY,event TEXT NOT NULL,actor INTEGER,target INTEGER,stamp REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS invoice_ownership(invoice_id INTEGER PRIMARY KEY,user_id INTEGER NOT NULL,
        counter_kind TEXT NOT NULL,base_prefix TEXT NOT NULL,user_prefix TEXT NOT NULL);''')

def audit(c,event,actor=None,target=None):
    c.execute('INSERT INTO account_audit(event,actor,target,stamp) VALUES(?,?,?,?)',(event,actor,target,time.time()))
    c.execute('DELETE FROM account_audit WHERE id NOT IN (SELECT id FROM account_audit ORDER BY id DESC LIMIT 1000)')

def create_admin(c,address,secret):
    if c.execute('SELECT 1 FROM users').fetchone():raise ValueError('Administrator setup is already complete.')
    c.execute("INSERT INTO users(email,role,password_hash,profile) VALUES(?,'admin',?,'{}')",(email(address),password(secret)))
    identifier=c.execute('SELECT id FROM users').fetchone()[0]
    c.execute("INSERT OR IGNORE INTO invoice_ownership SELECT number,?,'legacy',number_prefix,'' FROM invoices",(identifier,))
    audit(c,'administrator_created',identifier,identifier)
    return identifier

def admin(c):
    row=c.execute("SELECT * FROM users WHERE role='admin' AND active=1 ORDER BY id LIMIT 1").fetchone()
    return dict(row) if row else None

def issuer(c,user):
    if user['role']=='admin':
        body=json.loads(c.execute('SELECT body FROM settings WHERE id=1').fetchone()[0]);body['business']=os.getenv('BUSINESS_NAME','').strip() or body.get('business','')
        body['logo']=os.getenv('COMPANY_LOGO','').strip();return body
    body=json.loads(user['profile']);body['_profile']=True;return body

def public_user(c,row):
    return {k:row[k] for k in ('id','email','role','active','prefix','dad_next','version')}|{'profile':issuer(c,row),'password_set':bool(row['password_hash'])}

def own_business(c,customer):
    row=c.execute('SELECT business_contact_id FROM user_config WHERE id=1').fetchone()
    return row['business_contact_id'] is not None and customer is not None and row['business_contact_id']==customer['id']

def owns(c,user,identifier):
    if user['role']=='admin':return True
    row=c.execute('SELECT user_id FROM invoice_ownership WHERE invoice_id=?',(identifier,)).fetchone()
    return bool(row and row['user_id']==user['id'])

def token_from(headers):
    try:
        cookie=SimpleCookie();cookie.load(headers.get('Cookie',''))
        value=cookie[COOKIE].value if COOKIE in cookie else ''
        return value if re.fullmatch(r'[0-9a-f]{64}',value) else ''
    except Exception:return ''

def session(c,token):
    if not token:return None
    clock=time.time();row=c.execute('SELECT * FROM user_sessions WHERE token_hash=?',(hashed(token),)).fetchone()
    if not row:return None
    idle=7*86400 if row['remember'] else 3600
    if row['expires']<=clock or row['seen']+idle<=clock:
        c.execute('DELETE FROM user_sessions WHERE token_hash=?',(hashed(token),));return None
    if row['user_id'] is not None:
        user=c.execute('SELECT * FROM users WHERE id=? AND active=1',(row['user_id'],)).fetchone()
        if not user:return None
    else:user=None
    return dict(row,user=dict(user) if user else None)

def new_session(c,identifier=None,remember=False,old=None):
    clock=time.time();token=secrets.token_hex(32);csrf=secrets.token_hex(32)
    if old:c.execute('DELETE FROM user_sessions WHERE token_hash=?',(hashed(old),))
    c.execute('DELETE FROM user_sessions WHERE expires<=?',(clock,))
    expires=clock+(30*86400 if remember else 12*3600 if identifier else 3600)
    c.execute('INSERT INTO user_sessions VALUES(?,?,?,?,?,?,?)',(hashed(token),identifier,csrf,clock,clock,expires,int(remember)))
    if identifier:
        c.execute('DELETE FROM user_sessions WHERE user_id=? AND token_hash NOT IN (SELECT token_hash FROM user_sessions WHERE user_id=? ORDER BY created DESC LIMIT 20)',(identifier,identifier))
    else:
        c.execute('DELETE FROM user_sessions WHERE user_id IS NULL AND token_hash NOT IN (SELECT token_hash FROM user_sessions WHERE user_id IS NULL ORDER BY created DESC LIMIT 1000)')
    return token,csrf

def cookie(token,remember=False):
    secure=os.getenv('COOKIE_SECURE','').lower()=='true' or os.getenv('PUBLIC_URL','').startswith('https://')
    return COOKIE+'='+token+'; Path=/; HttpOnly; SameSite=Strict'+('; Secure' if secure else '')+('; Max-Age=2592000' if remember else '')

def require(c,headers,csrf=False):
    token=token_from(headers);record=session(c,token)
    if not record or not record['user']:raise AccessError()
    if csrf and (not re.fullmatch(r'[0-9a-f]{64}',headers.get('X-CSRF-Token','')) or not hmac.compare_digest(headers.get('X-CSRF-Token',''),record['csrf'])):raise AccessError('Reload the page and try again.',403)
    return record['user']

def require_admin(user):
    if user['role']!='admin':raise AccessError('Administrator access required.',403)

def base_url():
    value=os.getenv('PUBLIC_URL','').strip().rstrip('/');url=urlsplit(value)
    if url.scheme not in ('http','https') or not url.hostname or url.username or url.password or url.path or url.query or url.fragment or any(ord(x)<33 for x in value):
        raise ValueError('Set PUBLIC_URL to the app address used for password links, including its port.')
    return value

def cipher():
    path=Path(os.getenv('DATA_DIR','/data'))/'account-mail-key'
    try:
        fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as stream:stream.write(Fernet.generate_key())
    except FileExistsError:pass
    path.chmod(0o600)
    return Fernet(path.read_bytes())

def issue_link(c,user_id,purpose='reset'):
    base_url();clock=time.time();raw=secrets.token_hex(32);digest=hashed(raw)
    c.execute('INSERT OR REPLACE INTO user_resets VALUES(?,?,?,?)',(user_id,digest,clock+1800,purpose))
    c.execute("UPDATE account_mail SET state='cancelled',cipher='' WHERE user_id=? AND state='pending'",(user_id,))
    c.execute('INSERT INTO account_mail VALUES(?,?,?,?,?,?,\'pending\',NULL)',(secrets.token_hex(12),user_id,digest,cipher().encrypt(raw.encode()).decode(),clock+1800,purpose))
    return raw

def rate(c,kind,target='',maximum=10,window=900):
    clock=time.time();c.execute('DELETE FROM auth_attempts WHERE stamp<?',(clock-3600,))
    count=c.execute('SELECT COUNT(*) FROM auth_attempts WHERE kind=? AND target=? AND stamp>?',(kind,target,clock-window)).fetchone()[0]
    if count>=maximum:raise AccessError('Too many attempts. Wait before trying again.',429)
    c.execute('INSERT INTO auth_attempts VALUES(?,?,?)',(clock,kind,target))

def public_state(c,headers):
    token=token_from(headers);record=session(c,token);new_cookie=None
    if not record:
        token,csrf=new_session(c);record={'csrf':csrf,'user':None};new_cookie=cookie(token)
    user=record['user'];configured=c.execute('SELECT 1 FROM users').fetchone() is not None
    return {'configured':configured,'setup_enabled':len(os.getenv('ADMIN_SETUP_KEY',''))>=24,'csrf':record['csrf'],
            'user':{k:user[k] for k in ('id','email','role')} if user else None},new_cookie

def auth_action(c,headers,path,raw):
    token=token_from(headers);record=session(c,token)
    if not record or not re.fullmatch(r'[0-9a-f]{64}',headers.get('X-CSRF-Token','')) or not hmac.compare_digest(headers.get('X-CSRF-Token',''),record['csrf']):raise AccessError('Reload the sign-in page and try again.',403)
    if path=='logout':
        c.execute('DELETE FROM user_sessions WHERE token_hash=?',(hashed(token),));return {'ok':True},COOKIE+'=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'
    if path=='setup':
        key=os.getenv('ADMIN_SETUP_KEY','')
        rate(c,'setup','',10,900)
        if len(key)<24 or not isinstance(raw.get('setup_key'),str) or not hmac.compare_digest(raw['setup_key'],key):raise ValueError('Check the initial administrator setup key in the container.')
        password(raw.get('password'),raw.get('confirmation'))
        identifier=create_admin(c,raw.get('email'),raw.get('password'))
    elif path=='login':
        target=hashed(str(raw.get('email','')).strip().lower())
        rate(c,'login_global','',30,900);rate(c,'login',target,10,900)
        try:address=email(raw.get('email'))
        except ValueError:address=''
        user=c.execute('SELECT * FROM users WHERE email=?',(address,)).fetchone()
        valid=check_password(raw.get('password'),user['password_hash'] if user and user['password_hash'] else DUMMY)
        if not valid or not user or not user['active']:raise ValueError('Email or password is incorrect.')
        identifier=user['id'];c.execute("DELETE FROM auth_attempts WHERE kind='login' AND target=?",(target,))
        audit(c,'login',identifier,identifier)
    elif path=='forgot':
        rate(c,'reset_global','',20,3600)
        try:address=email(raw.get('email'))
        except ValueError:address=''
        target=hashed(address);count=c.execute("SELECT COUNT(*) FROM auth_attempts WHERE kind='reset' AND target=? AND stamp>?",(target,time.time()-3600)).fetchone()[0]
        user=c.execute('SELECT * FROM users WHERE email=? AND active=1',(address,)).fetchone()
        if user and count<3:
            c.execute('INSERT INTO auth_attempts VALUES(?,?,?)',(time.time(),'reset',target))
            try:issue_link(c,user['id'])
            except (ValueError,OSError):logging.warning('Account recovery delivery is not configured')
        return {'ok':True,'message':'If the account is available, a password link will be emailed shortly.'},None
    elif path=='reset':
        rate(c,'reset_check','',30,900)
        value=raw.get('token','')
        if not isinstance(value,str) or not re.fullmatch(r'[0-9a-f]{64}',value):raise ValueError('This password link is invalid or expired.')
        reset=c.execute('SELECT r.*,u.active FROM user_resets r JOIN users u ON u.id=r.user_id WHERE token_hash=?',(hashed(value),)).fetchone()
        if not reset or not reset['active'] or reset['expires']<=time.time():raise ValueError('This password link is invalid or expired.')
        digest=password(raw.get('password'),raw.get('confirmation'))
        c.execute('UPDATE users SET password_hash=? WHERE id=?',(digest,reset['user_id']))
        c.execute('DELETE FROM user_sessions WHERE user_id=?',(reset['user_id'],));c.execute('DELETE FROM user_resets WHERE user_id=?',(reset['user_id'],))
        c.execute("UPDATE account_mail SET cipher='',state='cancelled' WHERE user_id=? AND state='pending'",(reset['user_id'],))
        audit(c,'password_changed',reset['user_id'],reset['user_id'])
        token,csrf=new_session(c,old=token)
        return {'ok':True,'csrf':csrf,'message':'Password saved. Sign in with your new password.'},cookie(token)
    else:raise AccessError('Not found',404)
    remember=raw.get('remember') is True
    token,csrf=new_session(c,identifier,remember,old=token)
    return {'ok':True,'csrf':csrf},cookie(token,remember)

def manage(c,actor,raw,defaults):
    require_admin(actor);action=raw.get('action')
    if action=='business_contact':
        identifier=raw.get('contact_id')
        if identifier is not None and (type(identifier) is not int or not c.execute("SELECT id FROM contacts WHERE id=? AND kind='customer'",(identifier,)).fetchone()):raise ValueError('Choose the contact representing your business.')
        if identifier is not None and c.execute('SELECT 1 FROM invoices WHERE contact_id=?',(identifier,)).fetchone():
            pass # Existing client numbering remains untouched; future user invoices use the special counter.
        c.execute('UPDATE user_config SET business_contact_id=? WHERE id=1',(identifier,));audit(c,'business_contact_changed',actor['id']);return
    identifier=raw.get('id')
    if action in ('invite','disable','enable'):
        user=c.execute('SELECT * FROM users WHERE id=?',(identifier,)).fetchone()
        if not user:raise ValueError('Choose an existing account.')
        if action=='invite':
            rate(c,'admin_links',str(identifier),3,3600);issue_link(c,identifier,'invite' if not user['password_hash'] else 'reset')
        else:
            if user['role']=='admin':raise ValueError('The administrator account cannot be disabled here.')
            c.execute('UPDATE users SET active=?,version=version+1 WHERE id=?',(int(action=='enable'),identifier))
            c.execute('DELETE FROM user_sessions WHERE user_id=?',(identifier,));c.execute('DELETE FROM user_resets WHERE user_id=?',(identifier,))
            c.execute("UPDATE account_mail SET state='cancelled',cipher='' WHERE user_id=? AND state='pending'",(identifier,))
        audit(c,'account_'+action,actor['id'],identifier);return
    if action not in ('create','update'):raise ValueError('Choose a valid account action.')
    address=email(raw.get('email'));prefix=raw.get('prefix','')
    if not isinstance(prefix,str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,20}',prefix):raise ValueError('Set a user invoice prefix of 1–20 letters, numbers, hyphens or underscores.')
    if not re.search('[A-Za-z_-]',prefix):raise ValueError('Include a letter, hyphen or underscore in the prefix.')
    body=raw.get('profile')
    if not isinstance(body,dict):raise ValueError('Enter the business profile.')
    profile={}
    for field in FIELDS:
        value=body.get(field,defaults.get(field,''))
        if not isinstance(value,str) or len(value)>2000:raise ValueError('Profile fields must be text up to 2000 characters.')
        profile[field]=value.strip()
    if not profile['business']:raise ValueError('Enter the user’s business name.')
    if profile['email']:profile['email']=email(profile['email'])
    if action=='update':
        old=c.execute("SELECT * FROM users WHERE id=? AND role='user'",(identifier,)).fetchone()
        if not old:raise ValueError('Choose an additional user to edit.')
        if raw.get('version')!=old['version']:raise ValueError('The account changed. Reload before editing.')
        if address!=old['email']:raise ValueError('Disable this account and create a new one to change its login email.')
    else:
        identifier=None
        if c.execute('SELECT COUNT(*) FROM users').fetchone()[0]>=100:raise ValueError('Account limit reached.')
    if c.execute('SELECT 1 FROM users WHERE lower(prefix)=lower(?) AND (? IS NULL OR id!=?)',(prefix,identifier,identifier)).fetchone() or c.execute('SELECT 1 FROM invoice_ownership WHERE lower(user_prefix)=lower(?) AND (? IS NULL OR user_id!=?)',(prefix,identifier,identifier)).fetchone():
        raise ValueError('This invoice prefix is already used by another account.')
    if action=='create':
        if c.execute('SELECT 1 FROM users WHERE email=?',(address,)).fetchone():raise ValueError('An account already uses this email.')
        c.execute("INSERT INTO users(email,role,profile,prefix) VALUES(?,'user',?,?)",(address,json.dumps(profile),prefix));identifier=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        issue_link(c,identifier,'invite')
    else:c.execute('UPDATE users SET profile=?,prefix=?,version=version+1 WHERE id=?',(json.dumps(profile),prefix,identifier))
    audit(c,'account_'+action,actor['id'],identifier)

def send_notice(recipient,link,purpose):raise ValueError('Email delivery is not configured.')

def drain(connection):
    try:
        for _ in range(5):
            with connection() as c:
                c.execute('BEGIN IMMEDIATE');clock=time.time()
                c.execute("UPDATE account_mail SET state='uncertain',cipher='' WHERE state='sending' AND started<?",(clock-120,))
                c.execute("UPDATE account_mail SET state='expired',cipher='' WHERE state='pending' AND expires<=?",(clock,))
                c.execute("DELETE FROM account_mail WHERE expires<? AND state!='sending'",(clock-86400,))
                row=c.execute("SELECT m.*,u.email,u.active,r.token_hash AS current_hash FROM account_mail m JOIN users u ON u.id=m.user_id LEFT JOIN user_resets r ON r.user_id=u.id WHERE m.state='pending' ORDER BY m.rowid LIMIT 1").fetchone()
                if not row:break
                if not row['active'] or row['current_hash']!=row['token_hash']:
                    c.execute("UPDATE account_mail SET state='cancelled',cipher='' WHERE ref=?",(row['ref'],));continue
                c.execute("UPDATE account_mail SET state='sending',started=? WHERE ref=?",(clock,row['ref']))
            state='sent'
            try:
                raw=cipher().decrypt(row['cipher'].encode()).decode();link=base_url()+'/auth/link#'+raw
                send_notice(row['email'],link,row['purpose'])
            except Exception:
                state='failed';logging.warning('Account email delivery failed; request a new link after checking provider settings')
            with connection() as c:c.execute("UPDATE account_mail SET state=?,cipher='' WHERE ref=? AND state='sending'",(state,row['ref']))
    finally:LOCK.release()

def kick(connection):
    if not LOCK.acquire(blocking=False):return
    try:threading.Thread(target=drain,args=(connection,),daemon=True).start()
    except Exception:LOCK.release();logging.warning('Account email worker could not start')
