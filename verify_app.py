"""End-to-end verification for the TicketGuard demo web app.

Uses a TEMPORARY SQLite database (does not touch database/ticketguard.db),
seeds it through the normal app init path, then exercises customer, agent and
supervisor flows plus the ML-backed fields.

Run:  venv\\Scripts\\python.exe verify_app.py
"""
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

# Point the app at a throwaway DB BEFORE importing app.py (which seeds on import).
import db as db_module
_tmp = Path(tempfile.mkdtemp(prefix='ticketguard_verify_')) / 'verify.db'
db_module.DB_PATH = _tmp
_tmp.parent.mkdir(parents=True, exist_ok=True)

import app as app_module  # noqa: E402  (imports db.DB_PATH = temp path)

FAILS = []
PASSES = []


def check(name, cond, extra=''):
    if cond:
        PASSES.append(name)
        print(f'PASS  {name}')
    else:
        FAILS.append((name, extra))
        print(f'FAIL  {name} {extra}')


def login(client, email):
    return client.post('/login', data={'email': email, 'password': 'password123'},
                       follow_redirects=True)


def q(sql, args=()):
    conn = sqlite3.connect(app_module.app.config['DATABASE'])
    conn.row_factory = sqlite3.Row
    try:
        return conn.execute(sql, args).fetchall()
    finally:
        conn.close()


def one(sql, args=()):
    rows = q(sql, args)
    return rows[0] if rows else None


def main():
    app = app_module.app
    client = app.test_client()

    # --- public pages -------------------------------------------------------
    check('GET / landing', client.get('/').status_code == 200)
    check('GET /login', client.get('/login').status_code == 200)
    check('GET /register', client.get('/register').status_code == 200)

    # --- customer registration + login -------------------------------------
    email = 'verify.customer@example.com'
    r = client.post('/register', data={'name': 'Verify Customer', 'email': email,
                                       'password': 'password123'}, follow_redirects=True)
    check('register customer', r.status_code == 200 and b'Login' in r.data)
    r = login(client, email)
    check('customer login -> dashboard', r.request.path == '/dashboard')
    check('GET /dashboard', client.get('/dashboard').status_code == 200)
    check('GET /tickets/new', client.get('/tickets/new').status_code == 200)
    check('GET /tickets', client.get('/tickets').status_code == 200)

    # --- AI preview API ------------------------------------------------------
    r = client.post('/api/ai-preview', json={'subject': 'VPN drops',
                                             'description': 'The VPN keeps disconnecting every 5 minutes during meetings.'})
    data = r.get_json() if r.status_code == 200 else {}
    check('api ai-preview 200 + fields', r.status_code == 200 and
          {'category', 'department', 'priority', 'fraud', 'duplicate'} <= set(data),
          f'status={r.status_code}')
    check('api ai-preview priority valid', data.get('priority', {}).get('priority') in
          ('Low', 'Medium', 'High', 'Critical'))
    r = client.post('/api/ai-preview', json={})
    check('api ai-preview empty -> 400', r.status_code == 400)

    # --- submit a normal ticket ---------------------------------------------
    r = client.post('/tickets/new', data={
        'subject': 'Ergonomic keyboard setup',
        'description': 'Need help configuring a newly purchased ergonomic keyboard and mouse for video editing.'},
        follow_redirects=False)
    loc = r.headers.get('Location', '')
    check('submit normal ticket redirect', r.status_code == 302 and '/tickets/' in loc, loc)
    ticketno = loc.rsplit('/', 1)[-1]
    t = one('SELECT * FROM tickets WHERE ticketno=?', (ticketno,))
    check('ticket stored Submitted', t and t['status'] == 'Submitted')
    check('ticket has category/department/priority', t and t['category_topic'] and t['department'] and t['priority'])
    check('ticket has bot_score', t and t['bot_score'] is not None)
    check('normal ticket not duplicate/fraud', t and t['duplicate_flag'] == 0 and t['fraud_flag'] == 0)
    check('bot_scores row exists', one('SELECT COUNT(*) c FROM bot_scores WHERE ticket_id=?', (t['id'],))['c'] == 1)

    # customer detail + reply
    check('customer ticket detail', client.get(f'/tickets/{ticketno}').status_code == 200)
    r = client.post(f'/tickets/{ticketno}', data={'body': 'Any update?'}, follow_redirects=True)
    check('customer reply', r.status_code == 200 and one(
        "SELECT COUNT(*) c FROM ticket_messages WHERE ticket_id=? AND sender_type='customer'", (t['id'],))['c'] >= 1)

    # --- duplicate detection -------------------------------------------------
    # seeded TG-1001 belongs to second.customer; demo customer submits same text -> cross-account ML hit
    login(client, 'customer@ticketguard.local')
    r = client.post('/tickets/new', data={
        'subject': 'Laptop will not turn on',
        'description': 'My laptop will not turn on after the windows update, blue screen every boot.'},
        follow_redirects=False)
    dup_ticketno = r.headers.get('Location', '').rsplit('/', 1)[-1]
    dup_t = one('SELECT * FROM tickets WHERE ticketno=?', (dup_ticketno,))
    check('cross-account duplicate flagged', dup_t and dup_t['duplicate_flag'] == 1)
    cand = one("SELECT * FROM duplicate_candidates WHERE new_ticket_id=? AND status='pending'", (dup_t['id'],))
    check('duplicate candidate stored', cand and cand['candidate_ticketno'] == 'TG-1001',
          f"cand={dict(cand) if cand else None}")

    # same customer re-submit -> rule:self_account or ml hit
    login(client, 'second.customer@ticketguard.local')
    r = client.post('/tickets/new', data={
        'subject': 'Laptop will not turn on',
        'description': 'My laptop will not turn on after the windows update, blue screen every boot.'},
        follow_redirects=False)
    self_ticketno = r.headers.get('Location', '').rsplit('/', 1)[-1]
    self_t = one('SELECT * FROM tickets WHERE ticketno=?', (self_ticketno,))
    check('same-account duplicate flagged', self_t and self_t['duplicate_flag'] == 1)

    # --- fraud rule -----------------------------------------------------------
    login(client, 'alex.morgan@customer.com')
    r = client.post('/tickets/new', data={
        'subject': 'Unauthorized charge on my card',
        'description': 'There is an unauthorized charge and I need to verify my account urgently before it is suspended.'},
        follow_redirects=False)
    fraud_ticketno = r.headers.get('Location', '').rsplit('/', 1)[-1]
    fraud_t = one('SELECT * FROM tickets WHERE ticketno=?', (fraud_ticketno,))
    check('fraud keyword flagged', fraud_t and fraud_t['fraud_flag'] == 1 and fraud_t['department'] == 'Fraud',
          f"dept={fraud_t['department'] if fraud_t else None} rule={fraud_t['fraud_rule'] if fraud_t else None}")

    # --- force one pending bot review for queue workflow ----------------------
    conn = sqlite3.connect(app_module.app.config['DATABASE'])
    conn.row_factory = sqlite3.Row
    bs = conn.execute(
        "INSERT INTO bot_scores(ticket_id,features_json,score,threshold_used,review_status,created_at) "
        "VALUES(?, '{}', 0.97, 0.60, 'pending', datetime('now'))", (fraud_t['id'],)).lastrowid
    conn.execute(
        "INSERT INTO bot_reviews(bot_score_id,reviewer_id,decision,note,created_at) VALUES(?,NULL,NULL,'verify_app',datetime('now'))", (bs,))
    conn.execute("UPDATE tickets SET bot_score=0.97, bot_review_status='pending' WHERE id=?", (fraud_t['id'],))
    conn.execute("UPDATE review_budget SET used_n=used_n+1 WHERE budget_date=date('now')")
    conn.commit(); conn.close()

    # --- agent flow on seeded TG-1001 -----------------------------------------
    login(client, 'tech.agent@ticketguard.local')
    check('agent dashboard', client.get('/agent/dashboard').status_code == 200)
    check('agent ticket detail', client.get('/agent/tickets/TG-1001').status_code == 200)
    r = client.post('/agent/tickets/TG-1001', data={'action': 'claim'}, follow_redirects=True)
    t1 = one('SELECT * FROM tickets WHERE ticketno=?', ('TG-1001',))
    check('agent claim TG-1001', t1['assigned_agent_id'] is not None and t1['status'] == 'Under Review')
    client.post('/agent/tickets/TG-1001', data={'action': 'start'}, follow_redirects=True)
    client.post('/agent/tickets/TG-1001', data={'action': 'reply', 'body': 'Looking into it.'}, follow_redirects=True)
    client.post('/agent/tickets/TG-1001', data={'action': 'resolve'}, follow_redirects=True)
    client.post('/agent/tickets/TG-1001', data={'action': 'close'}, follow_redirects=True)
    t1 = one('SELECT * FROM tickets WHERE ticketno=?', ('TG-1001',))
    check('agent lifecycle to Closed', t1['status'] == 'Closed' and t1['resolved_at'])

    # --- supervisor flows ------------------------------------------------------
    login(client, 'supervisor@ticketguard.local')
    check('supervisor dashboard', client.get('/supervisor/dashboard').status_code == 200)
    check('supervisor duplicates page', client.get('/supervisor/duplicates').status_code == 200)
    check('supervisor bot reviews page', client.get('/supervisor/bot-reviews').status_code == 200)
    check('supervisor routing page', client.get('/supervisor/routing').status_code == 200)
    check('supervisor tickets page', client.get('/supervisor/tickets').status_code == 200)

    did = one("SELECT id FROM duplicate_candidates WHERE status='pending' ORDER BY id LIMIT 1")
    if did:
        client.post(f"/supervisor/duplicates/{did['id']}/decision", data={'decision': 'approved'}, follow_redirects=True)
        d = one('SELECT * FROM duplicate_candidates WHERE id=?', (did['id'],))
        check('duplicate decision saved', d['status'] == 'approved' and d['reviewer_id'] is not None)
    else:
        check('duplicate decision saved', False, 'no pending duplicate candidate')

    brid = one("SELECT id FROM bot_reviews WHERE decision IS NULL LIMIT 1")
    if brid:
        client.post(f"/supervisor/bot-reviews/{brid['id']}/decision", data={'decision': 'legit'}, follow_redirects=True)
        br = one('SELECT * FROM bot_reviews WHERE id=?', (brid['id'],))
        bsrow = one('SELECT * FROM bot_scores WHERE id=?', (br['bot_score_id'],))
        check('bot review decision saved', br['decision'] == 'legit' and bsrow['review_status'] == 'reviewed')
    else:
        check('bot review decision saved', False, 'no pending bot review')

    r = client.post('/supervisor/routing/run', follow_redirects=True)
    batch = one('SELECT * FROM routing_batches ORDER BY id DESC LIMIT 1')
    check('routing batch ran', batch is not None, f'status={r.status_code}')
    check('routing batch optimal/fallback recorded', batch and batch['status'] in ('Optimal', 'Fallback'))

    # --- new pages: batch detail + report export --------------------------------
    check('batch detail page', batch and client.get(f"/supervisor/routing/batch/{batch['id']}").status_code == 200)
    check('batch detail 404 for bad id', client.get('/supervisor/routing/batch/999999').status_code == 404)
    rep = client.get('/supervisor/report')
    check('report download', rep.status_code == 200 and b'TicketGuard' in rep.data and
          b'Agent workload' in rep.data, f'status={rep.status_code}')
    check('supervisor dashboard has workload chart',
          b'Agent workload fairness' in client.get('/supervisor/dashboard').data)

    staff_ai = client.get(f'/api/tickets/{dup_ticketno}/ai')
    ai = staff_ai.get_json() if staff_ai.status_code == 200 else {}
    check('staff ai endpoint', staff_ai.status_code == 200 and ai.get('department') and ai.get('priority'),
          f'status={staff_ai.status_code}')

    # --- permission checks -----------------------------------------------------
    login(client, 'customer@ticketguard.local')
    check('customer blocked from agent dashboard', client.get('/agent/dashboard').status_code == 403)
    login(client, 'tech.agent@ticketguard.local')
    check('agent blocked from supervisor dashboard', client.get('/supervisor/dashboard').status_code == 403)
    check('agent blocked from create ticket', client.get('/tickets/new').status_code == 403)

    print('\n' + '=' * 60)
    print(f'RESULT: {len(PASSES)} passed, {len(FAILS)} failed')
    if FAILS:
        for name, extra in FAILS:
            print(' -', name, extra)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
