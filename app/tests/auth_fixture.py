import app

def administrator():
    with app.connection() as c:
        identifier=app.accounts.create_admin(c,'admin@example.com','a-long-test-password')
        token,csrf=app.accounts.new_session(c,identifier)
    return {'Cookie':app.accounts.COOKIE+'='+token,'X-CSRF-Token':csrf}
