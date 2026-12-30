"""Local console recovery; requires access to the container's private data."""
from getpass import getpass
import app

def main():
    with app.connection() as c:
        c.execute('BEGIN IMMEDIATE')
        user=app.accounts.admin(c)
        if not user:raise SystemExit('Use initial administrator setup in the browser first.')
        print('Recovering administrator:',user['email'])
        digest=app.accounts.password(getpass('New password: '),getpass('Confirm new password: '))
        c.execute('UPDATE users SET password_hash=? WHERE id=?',(digest,user['id']))
        c.execute('DELETE FROM user_sessions WHERE user_id=?',(user['id'],))
        c.execute('DELETE FROM user_resets WHERE user_id=?',(user['id'],))
        c.execute("UPDATE account_mail SET state='cancelled',cipher='' WHERE user_id=? AND state='pending'",(user['id'],))
        app.accounts.audit(c,'administrator_console_recovery',user['id'],user['id'])
    print('Password changed. Sign in again; existing administrator sessions were revoked.')

if __name__=='__main__':main()
