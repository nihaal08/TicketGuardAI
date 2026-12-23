"""TicketGuard demo web app — Flask + SQLite + vanilla JS frontend."""
from functools import wraps
from pathlib import Path
import json
import sqlite3
import sys
import uuid
from datetime import datetime

from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, session, url_for)
from werkzeug.security import check_password_hash

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'ml_pipelines') not in sys.path:
    sys.path.insert(0, str(ROOT / 'ml_pipelines'))

from db import DB_PATH, init_db  # noqa: E402
from services import bot_service, category_service, fraud_rule, priority_service, routing_service  # noqa: E402
from services.duplicate_service import DuplicateChecker  # noqa: E402

app = Flask(__name__)
app.secret_key = 'ticketguard-demo-secret-change-me'
app.config['DATABASE'] = DB_PATH

OPEN_STATUSES = tuple(routing_service.open_statuses())
PRIORITY_ORDER = {'Critical': 0, 'High': 1, 'Medium': 2, 'Low': 3}
DEFAULT_AGENT_CAPACITY = 10


# ---------------------------------------------------------------------------
# db helpers
# ---------------------------------------------------------------------------
def get_db():
    if 'db' not in g:
        conn = sqlite3.connect(app.config['DATABASE'])
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
        g.db = conn
    return g.db


@app.teardown_appcontext
def close_db(exc):
    conn = g.pop('db', None)
    if conn is not None:
        conn.close()


# ---------------------------------------------------------------------------
# auth
# ---------------------------------------------------------------------------
def fetch_user(conn):
    if session.get('user_type') == 'customer':
        r = conn.execute('SELECT id,name,email,created_at,status FROM customers WHERE id=?',
                         (session.get('user_id'),)).fetchone()
        if r:
            return {'user_type': 'customer', 'id': r['id'], 'name': r['name'],
                    'email': r['email'], 'role': 'customer', 'department': None}
    elif session.get('user_type') == 'staff':
        r = conn.execute('SELECT id,name,email,role,department,max_open,status FROM agents WHERE id=?',
                         (session.get('user_id'),)).fetchone()
        if r:
            return {'user_type': 'staff', 'id': r['id'], 'name': r['name'],
                    'email': r['email'], 'role': r['role'], 'department': r['department'],
                    'max_open': r['max_open']}
    return None


def login_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        user = fetch_user(get_db())
        if not user:
            session.clear()
            return redirect(url_for('login'))
        g.user = user
        return f(*args, **kwargs)
    return wrapper


def customer_required(f):
    @wraps(f)
    @login_required
    def wrapper(*args, **kwargs):
        if g.user['user_type'] != 'customer':
            abort(403)
        return f(*args, **kwargs)
    return wrapper


def staff_required(*roles):
    def deco(f):
        @wraps(f)
        @login_required
        def wrapper(*args, **kwargs):
            if g.user['user_type'] != 'staff' or g.user['role'] not in roles:
                abort(403)
            return f(*args, **kwargs)
        return wrapper
    return deco


def home_for(user):
    if user['user_type'] == 'customer':
        return url_for('customer_dashboard')
    if user['role'] == 'agent':
        return url_for('agent_dashboard')
    return url_for('supervisor_dashboard')


# ---------------------------------------------------------------------------
# duplicate index (rebuilt on writes)
# ---------------------------------------------------------------------------
_DUP_CHECKER = None


def open_ticket_rows(conn):
    marks = ','.join('?' * len(OPEN_STATUSES))
    rows = conn.execute(
        f"SELECT ticketno,custid,subject,description,created_at,status FROM tickets "
        f"WHERE status IN ({marks}) ORDER BY created_at DESC LIMIT 5000", OPEN_STATUSES
    ).fetchall()
    return [{
        'ticket_id': r['ticketno'],
        'ticketno': r['ticketno'],
        'custid': r['custid'],
        'text': f"{r['subject']} {r['description']}",
        'submitdate': r['created_at'],
        'status': r['status'],
    } for r in rows]


def get_dup_checker(conn):
    global _DUP_CHECKER
    if _DUP_CHECKER is None:
        _DUP_CHECKER = DuplicateChecker()
        _DUP_CHECKER.build(open_ticket_rows(conn))
    return _DUP_CHECKER


def refresh_dup_index():
    global _DUP_CHECKER
    _DUP_CHECKER = None


def dept_by_short(conn, short_name):
    return conn.execute('SELECT * FROM departments WHERE short_name=?', (short_name,)).fetchone()


def full_text(subject, description):
    return f"{subject}\n{description}".strip()


def analyze_ticket_text(conn, custid, subject, description, submitdate=None):
    text = full_text(subject, description)
    checker = get_dup_checker(conn)
    dup = checker.check(text=text, custid=custid, submitdate=submitdate or datetime.now().isoformat(timespec='seconds'))
    cat = category_service.predict_category(text)
    fraud = fraud_rule.flag_fraud(text)
    dept_short = 'Fraud' if fraud['flag'] else cat['department']
    dept = dept_by_short(conn, dept_short) or dept_by_short(conn, 'General Inquiry')
    pri = priority_service.predict(text, hours_open=0.0, sla_hours=float(dept['sla_target_hours']))
    return {'text': text, 'duplicate': dup, 'category': cat, 'fraud': fraud,
            'department': dept_short, 'deptid': dept['id'], 'priority': pri}


def store_duplicate_candidates(conn, new_ticket_id, dup_result):
    hits = []
    for h in dup_result.get('rule_hits', []):
        hits.append({'ticket_id': h.get('ticket_id'), 'jaccard': h.get('jaccard'),
                     'cosine': None, 'stage': h.get('stage'), 'matched_text': None})
    for p in dup_result.get('ml_proposals', []):
        hits.append({'ticket_id': p.get('ticket_id'), 'jaccard': p.get('jaccard'),
                     'cosine': p.get('cosine'), 'stage': p.get('stage'),
                     'matched_text': p.get('matched_text')})
    seen = set()
    for h in hits:
        ticketno = h.get('ticket_id')
        if not ticketno or ticketno in seen:
            continue
        seen.add(ticketno)
        cand = conn.execute('SELECT id,ticketno FROM tickets WHERE ticketno=?', (ticketno,)).fetchone()
        if not cand or cand['id'] == new_ticket_id:
            continue
        exists = conn.execute(
            'SELECT id FROM duplicate_candidates WHERE new_ticket_id=? AND candidate_ticket_id=? AND status=\'pending\'',
            (new_ticket_id, cand['id'])).fetchone()
        if exists:
            continue
        conn.execute(
            'INSERT INTO duplicate_candidates(new_ticket_id,candidate_ticket_id,candidate_ticketno,jaccard,cosine,stage,window_days,matched_text,status) '
            'VALUES(?,?,?,?,?,?,?,?,\'pending\')',
            (new_ticket_id, cand['id'], cand['ticketno'], h.get('jaccard'), h.get('cosine'),
             h.get('stage'), dup_result.get('window_days'), h.get('matched_text')))


def budget_row(conn):
    row = conn.execute("SELECT * FROM review_budget WHERE budget_date=date('now')").fetchone()
    if not row:
        conn.execute("INSERT INTO review_budget(budget_date,limit_n,used_n) VALUES(date('now'),20,0)")
        conn.commit()
        row = conn.execute("SELECT * FROM review_budget WHERE budget_date=date('now')").fetchone()
    return row


def ticket_context(conn, ticketno):
    t = conn.execute(
        "SELECT t.*, c.name customer_name, c.email customer_email, a.name agent_name, d.name department_name, d.sla_target_hours "
        "FROM tickets t JOIN customers c ON c.id=t.custid "
        "LEFT JOIN agents a ON a.id=t.assigned_agent_id "
        "LEFT JOIN departments d ON d.id=t.deptid WHERE t.ticketno=?", (ticketno,)).fetchone()
    if not t:
        return None
    messages = conn.execute(
        "SELECT m.*, COALESCE(c.name,a.name) sender_name FROM ticket_messages m "
        "LEFT JOIN customers c ON c.id=m.sender_id AND m.sender_type='customer' "
        "LEFT JOIN agents a ON a.id=m.sender_id AND m.sender_type IN ('agent','supervisor','admin') "
        "WHERE m.ticket_id=? ORDER BY m.created_at, m.id", (t['id'],)).fetchall()
    dup_candidates = conn.execute(
        "SELECT dc.*, nt.ticketno new_ticketno, nt.subject new_subject, ct.ticketno candidate_ticketno, ct.subject candidate_subject, ct.description candidate_description "
        "FROM duplicate_candidates dc JOIN tickets nt ON nt.id=dc.new_ticket_id LEFT JOIN tickets ct ON ct.id=dc.candidate_ticket_id "
        "WHERE dc.new_ticket_id=? ORDER BY dc.created_at DESC", (t['id'],)).fetchall()
    bot = conn.execute('SELECT * FROM bot_scores WHERE ticket_id=? ORDER BY id DESC LIMIT 1', (t['id'],)).fetchone()
    bot_review = None
    if bot:
        bot_review = conn.execute('SELECT * FROM bot_reviews WHERE bot_score_id=?', (bot['id'],)).fetchone()
    return {'ticket': t, 'messages': messages, 'dup_candidates': dup_candidates,
            'bot_score': bot, 'bot_review': bot_review}


def can_act_ticket(user, ticket):
    if user['user_type'] != 'staff':
        return False
    if user['role'] in ('supervisor', 'admin'):
        return True
    if ticket['assigned_agent_id'] == user['id']:
        return True
    return (ticket['status'] == 'Submitted' and ticket['assigned_agent_id'] is None
            and ticket['department'] == user['department'])


def sort_tickets(rows):
    return sorted(rows, key=lambda r: (PRIORITY_ORDER.get(r['priority'], 9), r['created_at'] or ''))


# ---------------------------------------------------------------------------
# public routes
# ---------------------------------------------------------------------------
@app.route('/')
def index():
    if 'user_id' in session:
        user = fetch_user(get_db())
        if user:
            return redirect(home_for(user))
    return render_template('index.html')


@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        conn = get_db()
        name = request.form.get('name', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        if not name or not email or len(password) < 6:
            flash('Please provide name, email and a password of at least 6 characters.', 'danger')
            return render_template('register.html')
        exists = conn.execute('SELECT id FROM customers WHERE email=?', (email,)).fetchone()
        if exists:
            flash('An account with that email already exists.', 'danger')
            return render_template('register.html')
        from werkzeug.security import generate_password_hash
        conn.execute('INSERT INTO customers(name,email,password_hash,status) VALUES(?,?,?,\'APPROVED\')',
                     (name, email, generate_password_hash(password)))
        conn.commit()
        flash('Account created. Please log in.', 'success')
        return redirect(url_for('login'))
    return render_template('register.html')


@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        conn = get_db()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        cust = conn.execute('SELECT * FROM customers WHERE email=?', (email,)).fetchone()
        if cust and check_password_hash(cust['password_hash'], password):
            session.update({'user_type': 'customer', 'user_id': cust['id']})
            return redirect(url_for('customer_dashboard'))
        agent = conn.execute('SELECT * FROM agents WHERE email=?', (email,)).fetchone()
        if agent and check_password_hash(agent['password_hash'], password) and agent['status'] == 'APPROVED':
            session.update({'user_type': 'staff', 'user_id': agent['id']})
            return redirect(home_for({'user_type': 'staff', 'role': agent['role']}))
        flash('Invalid email or password.', 'danger')
    return render_template('login.html')


@app.route('/logout')
def logout():
    session.clear()
    return redirect(url_for('index'))


# ---------------------------------------------------------------------------
# customer routes
# ---------------------------------------------------------------------------
@app.route('/dashboard')
@customer_required
def customer_dashboard():
    conn = get_db()
    tickets = conn.execute(
        'SELECT * FROM tickets WHERE custid=? ORDER BY created_at DESC LIMIT 50', (g.user['id'],)).fetchall()
    stats = {
        'total': len(tickets),
        'open': sum(1 for t in tickets if t['status'] in ('Submitted', 'Under Review', 'In Progress')),
        'in_progress': sum(1 for t in tickets if t['status'] == 'In Progress'),
        'resolved': sum(1 for t in tickets if t['status'] in ('Resolved', 'Closed')),
        'duplicates': conn.execute('SELECT COUNT(*) c FROM tickets WHERE custid=? AND duplicate_flag=1', (g.user['id'],)).fetchone()['c'],
    }
    status_order = ['Submitted', 'Under Review', 'In Progress', 'Resolved', 'Closed']
    prio_order = ['Critical', 'High', 'Medium', 'Low']
    status_counts = {s: sum(1 for t in tickets if t['status'] == s) for s in status_order}
    prio_counts = {p: sum(1 for t in tickets if t['priority'] == p) for p in prio_order}
    return render_template('customer_dashboard.html', tickets=tickets, stats=stats,
                           status_counts=status_counts, prio_counts=prio_counts)


@app.route('/tickets/new', methods=['GET', 'POST'])
@customer_required
def create_ticket():
    conn = get_db()
    if request.method == 'POST':
        subject = request.form.get('subject', '').strip()
        description = request.form.get('description', '').strip()
        if not subject or not description:
            flash('Subject and description are required.', 'danger')
            return render_template('create_ticket.html')
        now_iso = datetime.now().isoformat(timespec='seconds')
        analysis = analyze_ticket_text(conn, g.user['id'], subject, description, submitdate=now_iso)
        ticketno = 'TG-' + uuid.uuid4().hex[:8].upper()
        cur = conn.execute(
            "INSERT INTO tickets(ticketno,custid,subject,description,status,priority,priority_reason,category_topic,department,deptid,"
            "duplicate_flag,fraud_flag,fraud_rule,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
            (ticketno, g.user['id'], subject, description, 'Submitted', analysis['priority']['priority'],
             analysis['priority']['reason'], analysis['category']['topic'], analysis['department'], analysis['deptid'],
             int(bool(analysis['duplicate']['flag_for_review'])), int(analysis['fraud']['flag']), analysis['fraud']['matched_rule'], now_iso))
        ticket_id = cur.lastrowid
        conn.commit()
        refresh_dup_index()
        store_duplicate_candidates(conn, ticket_id, analysis['duplicate'])

        bot = bot_service.score_customer(conn, g.user['id'])
        conn.execute('UPDATE tickets SET bot_score=? WHERE id=?', (bot['score'], ticket_id))
        review_status = 'none'
        if bot['review']:
            b = budget_row(conn)
            if b['used_n'] < b['limit_n']:
                bs_id = bot_service.store_score(conn, ticket_id, bot, review_status='pending')
                conn.execute(
                    'INSERT INTO bot_reviews(bot_score_id,reviewer_id,decision,note,created_at) VALUES(?,?,NULL,?,datetime(\'now\'))',
                    (bs_id, None, f"auto-flagged score={bot['score']:.3f}"))
                conn.execute("UPDATE review_budget SET used_n=used_n+1 WHERE budget_date=date('now')")
                conn.execute("UPDATE tickets SET bot_review_status='pending' WHERE id=?", (ticket_id,))
                review_status = 'pending'
            else:
                bot_service.store_score(conn, ticket_id, bot, review_status='none')
        else:
            bot_service.store_score(conn, ticket_id, bot, review_status='none')
        conn.commit()

        msg = 'Ticket submitted.'
        if analysis['duplicate']['flag_for_review']:
            msg += ' Possible duplicate found for supervisor review.'
        if analysis['fraud']['flag']:
            msg += ' Routed for security review.'
        flash(msg, 'warning' if (analysis['duplicate']['flag_for_review'] or analysis['fraud']['flag']) else 'success')
        return redirect(url_for('ticket_detail', ticketno=ticketno))
    return render_template('create_ticket.html')


@app.route('/tickets')
@customer_required
def my_tickets():
    conn = get_db()
    tickets = conn.execute('SELECT * FROM tickets WHERE custid=? ORDER BY created_at DESC', (g.user['id'],)).fetchall()
    return render_template('my_tickets.html', tickets=tickets)


@app.route('/tickets/<ticketno>', methods=['GET', 'POST'])
@customer_required
def ticket_detail(ticketno):
    conn = get_db()
    ctx = ticket_context(conn, ticketno)
    if not ctx or ctx['ticket']['custid'] != g.user['id']:
        abort(404)
    if request.method == 'POST':
        body = request.form.get('body', '').strip()
        if body:
            conn.execute(
                'INSERT INTO ticket_messages(ticket_id,sender_type,sender_id,body,created_at) VALUES(?,?,?,?,datetime(\'now\'))',
                (ctx['ticket']['id'], 'customer', g.user['id'], body))
            conn.execute("UPDATE tickets SET updated_at=datetime('now') WHERE id=?", (ctx['ticket']['id'],))
            conn.commit()
            flash('Reply sent.', 'success')
        return redirect(url_for('ticket_detail', ticketno=ticketno))
    return render_template('ticket_detail.html', ctx=ctx, view_role='customer', can_act=False)


# ---------------------------------------------------------------------------
# staff routes (agent / supervisor / admin)
# ---------------------------------------------------------------------------
@app.route('/agent/dashboard')
@staff_required('agent')
def agent_dashboard():
    conn = get_db()
    me = g.user['id']
    assigned = conn.execute(
        "SELECT * FROM tickets WHERE assigned_agent_id=? ORDER BY created_at DESC LIMIT 100", (me,)).fetchall()
    claimable = conn.execute(
        "SELECT * FROM tickets WHERE status='Submitted' AND assigned_agent_id IS NULL AND department=? "
        "ORDER BY created_at", (g.user['department'],)).fetchall()
    stats = {
        'assigned_open': sum(1 for t in assigned if t['status'] in ('Submitted', 'Under Review', 'In Progress')),
        'assigned_total': len(assigned),
        'claimable': len(claimable),
        'capacity': g.user['max_open'] if g.user['max_open'] else DEFAULT_AGENT_CAPACITY,
    }
    return render_template('agent_dashboard.html', assigned=sort_tickets(assigned),
                           claimable=sort_tickets(claimable), stats=stats)


@app.route('/agent/tickets/<ticketno>', methods=['GET', 'POST'])
@staff_required('agent', 'supervisor', 'admin')
def agent_ticket_detail(ticketno):
    conn = get_db()
    ctx = ticket_context(conn, ticketno)
    if not ctx:
        abort(404)
    ticket = ctx['ticket']
    can_act = can_act_ticket(g.user, ticket)
    if request.method == 'POST':
        action = request.form.get('action')
        body = request.form.get('body', '').strip()
        if action == 'reply' and body:
            conn.execute(
                'INSERT INTO ticket_messages(ticket_id,sender_type,sender_id,body,created_at) VALUES(?,?,?,?,datetime(\'now\'))',
                (ticket['id'], g.user['role'], g.user['id'], body))
            conn.commit()
            flash('Reply sent.', 'success')
            return redirect(url_for('agent_ticket_detail', ticketno=ticketno))
        if action in ('claim', 'start', 'resolve', 'close'):
            if not can_act:
                flash('You cannot act on this ticket.', 'danger')
                return redirect(url_for('agent_ticket_detail', ticketno=ticketno))
            if action == 'claim':
                if ticket['assigned_agent_id'] not in (None, g.user['id']):
                    flash('Ticket is already assigned.', 'danger')
                else:
                    conn.execute("UPDATE tickets SET assigned_agent_id=?, status='Under Review', updated_at=datetime('now') WHERE id=?",
                                 (g.user['id'], ticket['id']))
                    if body:
                        conn.execute('INSERT INTO ticket_messages(ticket_id,sender_type,sender_id,body,created_at) VALUES(?,?,?,?,datetime(\'now\'))',
                                     (ticket['id'], g.user['role'], g.user['id'], body))
                    conn.commit()
                    refresh_dup_index()
                    flash('Ticket claimed.', 'success')
            elif action == 'start':
                conn.execute("UPDATE tickets SET status='In Progress', updated_at=datetime('now') WHERE id=?", (ticket['id'],))
                conn.commit()
                flash('Ticket moved to In Progress.', 'success')
            elif action == 'resolve':
                conn.execute("UPDATE tickets SET status='Resolved', resolved_at=datetime('now'), updated_at=datetime('now') WHERE id=?", (ticket['id'],))
                if body:
                    conn.execute('INSERT INTO ticket_messages(ticket_id,sender_type,sender_id,body,created_at) VALUES(?,?,?,?,datetime(\'now\'))',
                                 (ticket['id'], g.user['role'], g.user['id'], body))
                conn.commit()
                refresh_dup_index()
                flash('Ticket resolved.', 'success')
            elif action == 'close':
                conn.execute("UPDATE tickets SET status='Closed', resolved_at=COALESCE(resolved_at,datetime('now')), updated_at=datetime('now') WHERE id=?", (ticket['id'],))
                conn.commit()
                refresh_dup_index()
                flash('Ticket closed.', 'success')
            return redirect(url_for('agent_ticket_detail', ticketno=ticketno))
    return render_template('ticket_detail.html', ctx=ctx, view_role='staff', can_act=can_act)


@app.route('/supervisor/dashboard')
@staff_required('supervisor', 'admin')
def supervisor_dashboard():
    conn = get_db()
    stats = {
        'waiting': conn.execute("SELECT COUNT(*) c FROM tickets WHERE status='Submitted' AND assigned_agent_id IS NULL AND COALESCE(needs_supervisor,0)=0").fetchone()['c'],
        'unassigned': conn.execute("SELECT COUNT(*) c FROM tickets WHERE COALESCE(needs_supervisor,0)=1 AND status IN ('Submitted','Under Review','In Progress')").fetchone()['c'],
        'pending_duplicates': conn.execute("SELECT COUNT(*) c FROM duplicate_candidates WHERE status='pending'").fetchone()['c'],
        'pending_bot': conn.execute("SELECT COUNT(*) c FROM bot_reviews br JOIN bot_scores bs ON bs.id=br.bot_score_id JOIN tickets t ON t.id=bs.ticket_id WHERE t.bot_review_status='pending'").fetchone()['c'],
        'open_tickets': conn.execute(f"SELECT COUNT(*) c FROM tickets WHERE status IN ({','.join('?'*len(OPEN_STATUSES))})", OPEN_STATUSES).fetchone()['c'],
    }
    budget = budget_row(conn)
    batches = conn.execute('SELECT * FROM routing_batches ORDER BY id DESC LIMIT 5').fetchall()

    def grouped(sql, order=None):
        rows = conn.execute(sql).fetchall()
        d = {r[0]: r[1] for r in rows}
        if order:
            return [{'label': k, 'count': d.get(k, 0)} for k in order]
        return [{'label': k, 'count': v} for k, v in sorted(d.items(), key=lambda kv: -kv[1])]

    charts = {
        'by_department': grouped('SELECT department, COUNT(*) FROM tickets GROUP BY department',
                                 ['Technical', 'Billing', 'Account', 'General Inquiry', 'Fraud']),
        'by_priority': grouped('SELECT priority, COUNT(*) FROM tickets GROUP BY priority',
                               ['Critical', 'High', 'Medium', 'Low']),
        'by_status': grouped("SELECT status, COUNT(*) FROM tickets GROUP BY status",
                             ['Submitted', 'Under Review', 'In Progress', 'Resolved', 'Closed']),
    }
    open_map = routing_service.open_map(conn)
    workload = [{'label': r['name'], 'count': open_map.get(r['id'], 0),
                 'capacity': r['max_open'] or DEFAULT_AGENT_CAPACITY}
                for r in conn.execute(
                    "SELECT id,name,max_open FROM agents WHERE role='agent' AND status='APPROVED' "
                    "ORDER BY department,name").fetchall()]
    return render_template('supervisor_dashboard.html', stats=stats, budget=budget, batches=batches,
                           charts=charts, workload=workload)


@app.route('/supervisor/tickets')
@staff_required('supervisor', 'admin')
def supervisor_tickets():
    conn = get_db()
    tickets = conn.execute(
        'SELECT t.*, c.name customer_name, a.name agent_name FROM tickets t JOIN customers c ON c.id=t.custid '
        'LEFT JOIN agents a ON a.id=t.assigned_agent_id ORDER BY t.created_at DESC LIMIT 200').fetchall()
    return render_template('supervisor_tickets.html', tickets=tickets)


@app.route('/supervisor/duplicates')
@staff_required('supervisor', 'admin')
def supervisor_duplicates():
    conn = get_db()
    rows = conn.execute(
        "SELECT dc.*, nt.ticketno new_ticketno, nt.subject new_subject, nt.description new_description, nt.created_at new_created, "
        "ct.ticketno candidate_ticketno, ct.subject candidate_subject, ct.description candidate_description, ct.created_at candidate_created, "
        "ag.name reviewer_name FROM duplicate_candidates dc "
        "JOIN tickets nt ON nt.id=dc.new_ticket_id LEFT JOIN tickets ct ON ct.id=dc.candidate_ticket_id "
        "LEFT JOIN agents ag ON ag.id=dc.reviewer_id WHERE dc.status='pending' ORDER BY dc.jaccard DESC, dc.created_at DESC").fetchall()
    return render_template('supervisor_duplicates.html', rows=rows)


@app.route('/supervisor/duplicates/<int:cid>/decision', methods=['POST'])
@staff_required('supervisor', 'admin')
def duplicate_decision(cid):
    conn = get_db()
    decision = request.form.get('decision')
    if decision not in ('approved', 'rejected', 'unsure'):
        decision = 'unsure'
    conn.execute(
        "UPDATE duplicate_candidates SET status=?, decision=?, reviewer_id=?, created_at=created_at WHERE id=?",
        (decision, decision, g.user['id'], cid))
    conn.commit()
    flash('Duplicate proposal updated.', 'success')
    return redirect(url_for('supervisor_duplicates'))


@app.route('/supervisor/bot-reviews')
@staff_required('supervisor', 'admin')
def supervisor_bot_reviews():
    conn = get_db()
    budget = budget_row(conn)
    rows = [dict(r) for r in conn.execute(
        "SELECT br.*, bs.score, bs.features_json, bs.ticket_id, t.ticketno, t.subject, t.description, c.name customer_name "
        "FROM bot_reviews br JOIN bot_scores bs ON bs.id=br.bot_score_id JOIN tickets t ON t.id=bs.ticket_id "
        "JOIN customers c ON c.id=t.custid WHERE t.bot_review_status='pending' "
        "ORDER BY bs.score DESC LIMIT ?", (max(0, budget['limit_n'] - budget['used_n']) + 10,)).fetchall()]
    for r in rows:
        try:
            r['features'] = json.loads(r.get('features_json') or '{}')
        except Exception:
            r['features'] = {}
    return render_template('supervisor_bot_reviews.html', rows=rows, budget=budget)


@app.route('/supervisor/bot-reviews/<int:rid>/decision', methods=['POST'])
@staff_required('supervisor', 'admin')
def bot_review_decision(rid):
    conn = get_db()
    decision = request.form.get('decision')
    note = request.form.get('note', '').strip()
    if decision not in ('legit', 'bot', 'unsure'):
        decision = 'unsure'
    br = conn.execute('SELECT * FROM bot_reviews WHERE id=?', (rid,)).fetchone()
    if not br:
        abort(404)
    conn.execute('UPDATE bot_reviews SET decision=?, note=?, reviewer_id=? WHERE id=?',
                 (decision, note, g.user['id'], rid))
    conn.execute("UPDATE bot_scores SET review_status='reviewed' WHERE id=?", (br['bot_score_id'],))
    conn.execute(
        "UPDATE tickets SET bot_review_status='reviewed' WHERE id=(SELECT ticket_id FROM bot_scores WHERE id=?)",
        (br['bot_score_id'],))
    conn.commit()
    flash('Bot review saved.', 'success')
    return redirect(url_for('supervisor_bot_reviews'))


@app.route('/supervisor/routing')
@staff_required('supervisor', 'admin')
def supervisor_routing():
    conn = get_db()
    waiting = conn.execute(
        "SELECT t.*, c.name customer_name FROM tickets t JOIN customers c ON c.id=t.custid "
        "WHERE t.status='Submitted' AND t.assigned_agent_id IS NULL AND COALESCE(t.needs_supervisor,0)=0 "
        "ORDER BY t.created_at LIMIT 100").fetchall()
    unassigned = conn.execute(
        "SELECT t.*, c.name customer_name FROM tickets t JOIN customers c ON c.id=t.custid "
        "WHERE COALESCE(t.needs_supervisor,0)=1 AND t.status IN ('Submitted','Under Review','In Progress') "
        "ORDER BY t.created_at LIMIT 100").fetchall()
    agents = [dict(r) for r in conn.execute("SELECT * FROM agents WHERE role='agent' AND status='APPROVED' ORDER BY department, name").fetchall()]
    open_counts = routing_service.open_map(conn)
    for a in agents:
        a['open_count'] = open_counts.get(a['id'], 0)
    batches = conn.execute('SELECT * FROM routing_batches ORDER BY id DESC LIMIT 10').fetchall()
    preview = routing_service.dry_run(conn, limit=20)
    return render_template('supervisor_routing.html', waiting=sort_tickets(waiting), unassigned=sort_tickets(unassigned),
                           agents=agents, batches=batches, preview=preview)


@app.route('/supervisor/routing/run', methods=['POST'])
@staff_required('supervisor', 'admin')
def routing_run():
    conn = get_db()
    result = routing_service.run_batch(conn)
    if result.get('ran'):
        flash(f"Routing batch {result['batch_id']}: {result['status']} — assigned {len(result['assigned'])}, unassigned {len(result['unassigned'])}.", 'success')
    else:
        flash(f"Routing batch not run: {result.get('reason')}", 'warning')
    refresh_dup_index()
    return redirect(url_for('supervisor_routing'))


@app.route('/supervisor/routing/batch/<int:bid>')
@staff_required('supervisor', 'admin')
def supervisor_batch(bid):
    conn = get_db()
    batch = conn.execute('SELECT * FROM routing_batches WHERE id=?', (bid,)).fetchone()
    if not batch:
        abort(404)
    rows = conn.execute(
        "SELECT ta.*, t.ticketno, t.subject, t.priority, t.department, t.status ticket_status, "
        "a.name agent_name FROM ticket_assignments ta "
        "JOIN tickets t ON t.id = ta.ticket_id "
        "LEFT JOIN agents a ON a.id = ta.agent_id "
        "WHERE ta.batch_id=? ORDER BY ta.id", (bid,)).fetchall()
    return render_template('supervisor_batch.html', batch=batch, rows=rows)


@app.route('/supervisor/report')
@staff_required('supervisor', 'admin')
def supervisor_report():
    conn = get_db()
    lines = ['TicketGuard — operations report',
             'Generated: ' + datetime.now().strftime('%Y-%m-%d %H:%M:%S'), '']

    def section(title, sql, label='label'):
        lines.append(title)
        for r in conn.execute(sql).fetchall():
            lines.append(f'  {r[label]:<28} {r["c"]}')
        lines.append('')

    section('Tickets by status', "SELECT status AS label, COUNT(*) c FROM tickets GROUP BY status")
    section('Tickets by priority', "SELECT priority AS label, COUNT(*) c FROM tickets GROUP BY priority")
    section('Tickets by department', "SELECT department AS label, COUNT(*) c FROM tickets GROUP BY department")
    section('Review queues',
            "SELECT 'pending duplicate candidates' AS label, COUNT(*) c FROM duplicate_candidates WHERE status='pending' "
            "UNION ALL SELECT 'pending bot reviews', COUNT(*) FROM bot_reviews WHERE decision IS NULL")
    b = conn.execute('SELECT COUNT(*) c, COALESCE(SUM(assigned_count),0) a, COALESCE(SUM(unassigned_count),0) u '
                     'FROM routing_batches').fetchone()
    lines += [f'Routing batches: {b["c"]} run | total assigned {b["a"]} | total unassigned {b["u"]}', '']
    open_map = routing_service.open_map(conn)
    lines.append('Agent workload (open / capacity):')
    for r in conn.execute("SELECT id,name,max_open,department FROM agents WHERE role='agent' ORDER BY department,name").fetchall():
        lines.append(f'  {r["name"]:<24} {r["department"] or "-":<18} {open_map.get(r["id"],0)}/{r["max_open"] or DEFAULT_AGENT_CAPACITY}')
    lines.append('')
    lines.append('Note: all AI outputs are advisory; humans approve duplicates, bot reviews and routing exceptions.')
    text = '\n'.join(lines)
    return Response(text, mimetype='text/plain',
                    headers={'Content-Disposition': 'attachment; filename=ticketguard_report.txt'})


@app.route('/supervisor/routing/assign', methods=['POST'])
@staff_required('supervisor', 'admin')
def routing_assign():
    conn = get_db()
    ticket_id = request.form.get('ticket_id')
    agent_id = request.form.get('agent_id')
    t = conn.execute('SELECT * FROM tickets WHERE id=?', (ticket_id,)).fetchone()
    a = conn.execute("SELECT * FROM agents WHERE id=? AND role='agent' AND status='APPROVED'", (agent_id,)).fetchone()
    if not t or not a:
        flash('Invalid ticket or agent.', 'danger')
        return redirect(url_for('supervisor_routing'))
    conn.execute("UPDATE tickets SET assigned_agent_id=?, needs_supervisor=0, updated_at=datetime('now') WHERE id=?", (a['id'], t['id']))
    conn.execute('INSERT INTO ticket_assignments(batch_id,ticket_id,agent_id,deptid,created_at) VALUES(NULL,?,?,?,datetime(\'now\'))',
                 (t['id'], a['id'], t['deptid']))
    conn.commit()
    flash(f"Assigned {t['ticketno']} to {a['name']}.", 'success')
    return redirect(url_for('supervisor_routing'))


# ---------------------------------------------------------------------------
# JSON helpers for the vanilla JS frontend
# ---------------------------------------------------------------------------
@app.route('/api/ai-preview', methods=['POST'])
@login_required
def api_ai_preview():
    data = request.get_json(force=True, silent=True) or {}
    subject = str(data.get('subject') or '').strip()
    description = str(data.get('description') or '').strip()
    if not subject and not description:
        return jsonify({'error': 'subject or description required'}), 400
    conn = get_db()
    custid = g.user['id'] if g.user['user_type'] == 'customer' else None
    result = analyze_ticket_text(conn, custid, subject, description)
    dup = result['duplicate']
    return jsonify({
        'category': result['category'],
        'department': result['department'],
        'priority': result['priority'],
        'fraud': result['fraud'],
        'duplicate': {
            'flag_for_review': dup['flag_for_review'],
            'self_duplicate': dup['self_duplicate'],
            'rule_hits': dup['rule_hits'],
            'ml_proposals': dup['ml_proposals'][:3],
            'window_days': dup['window_days'],
        },
    })


@app.route('/api/tickets/<ticketno>/ai')
@staff_required('agent', 'supervisor', 'admin')
def api_ticket_ai(ticketno):
    conn = get_db()
    ctx = ticket_context(conn, ticketno)
    if not ctx:
        abort(404)
    t = ctx['ticket']
    return jsonify({
        'ticketno': t['ticketno'],
        'category_topic': t['category_topic'],
        'department': t['department'],
        'deptid': t['deptid'],
        'priority': t['priority'],
        'priority_reason': t['priority_reason'],
        'duplicate_flag': bool(t['duplicate_flag']),
        'duplicate_candidates': [dict(r) for r in ctx['dup_candidates']],
        'fraud_flag': bool(t['fraud_flag']),
        'fraud_rule': t['fraud_rule'],
        'bot_score': dict(ctx['bot_score']) if ctx['bot_score'] else None,
        'bot_review': dict(ctx['bot_review']) if ctx['bot_review'] else None,
    })


# ---------------------------------------------------------------------------
with app.app_context():
    init_db()

if __name__ == '__main__':
    app.run(debug=True, port=5000)
