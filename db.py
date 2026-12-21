"""SQLite database helper + schema/seed for the TicketGuard demo app."""
from pathlib import Path
import sqlite3
from datetime import datetime, timedelta

from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / 'database' / 'ticketguard.db'
DB_PATH.parent.mkdir(exist_ok=True)

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS departments (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    short_name TEXT NOT NULL UNIQUE,
    sla_target_hours INTEGER DEFAULT 24
);

CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now')),
    status TEXT DEFAULT 'APPROVED'
);

CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    email TEXT UNIQUE NOT NULL,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'agent' CHECK(role IN ('agent','supervisor','admin')),
    department TEXT,
    max_open INTEGER DEFAULT 10,
    available INTEGER DEFAULT 1,
    status TEXT DEFAULT 'APPROVED',
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS tickets (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticketno TEXT UNIQUE NOT NULL,
    custid INTEGER NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
    subject TEXT NOT NULL,
    description TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'Submitted' CHECK(status IN ('Submitted','Under Review','In Progress','Resolved','Closed')),
    priority TEXT NOT NULL DEFAULT 'Medium' CHECK(priority IN ('Low','Medium','High','Critical')),
    priority_reason TEXT,
    category_topic TEXT,
    department TEXT,
    deptid INTEGER REFERENCES departments(id),
    assigned_agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    needs_supervisor INTEGER DEFAULT 0,
    bot_score REAL,
    bot_review_status TEXT DEFAULT 'none',
    duplicate_flag INTEGER DEFAULT 0,
    fraud_flag INTEGER DEFAULT 0,
    fraud_rule TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    updated_at TEXT DEFAULT (datetime('now')),
    resolved_at TEXT
);

CREATE TABLE IF NOT EXISTS ticket_messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    sender_type TEXT NOT NULL CHECK(sender_type IN ('customer','agent','supervisor','admin')),
    sender_id INTEGER,
    body TEXT NOT NULL,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS duplicate_candidates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    new_ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    candidate_ticket_id INTEGER REFERENCES tickets(id) ON DELETE SET NULL,
    candidate_ticketno TEXT,
    jaccard REAL,
    cosine REAL,
    stage TEXT,
    window_days INTEGER,
    matched_text TEXT,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','unsure')),
    reviewer_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    decision TEXT,
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS bot_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ticket_id INTEGER REFERENCES tickets(id) ON DELETE CASCADE,
    features_json TEXT,
    score REAL NOT NULL,
    threshold_used REAL,
    review_status TEXT NOT NULL DEFAULT 'none' CHECK(review_status IN ('none','pending','reviewed')),
    created_at TEXT DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS bot_reviews (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_score_id INTEGER NOT NULL REFERENCES bot_scores(id) ON DELETE CASCADE,
    reviewer_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    decision TEXT CHECK(decision IN ('legit','bot','unsure')),
    note TEXT,
    created_at TEXT DEFAULT (datetime('now')),
    UNIQUE(bot_score_id)
);

CREATE TABLE IF NOT EXISTS review_budget (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    budget_date TEXT UNIQUE NOT NULL,
    limit_n INTEGER DEFAULT 20,
    used_n INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS routing_batches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT,
    objective REAL,
    fallback_used INTEGER DEFAULT 0,
    assigned_count INTEGER DEFAULT 0,
    unassigned_count INTEGER DEFAULT 0,
    notes TEXT
);

CREATE TABLE IF NOT EXISTS ticket_assignments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id INTEGER REFERENCES routing_batches(id) ON DELETE CASCADE,
    ticket_id INTEGER NOT NULL REFERENCES tickets(id) ON DELETE CASCADE,
    agent_id INTEGER REFERENCES agents(id) ON DELETE SET NULL,
    deptid INTEGER REFERENCES departments(id),
    created_at TEXT DEFAULT (datetime('now'))
);
"""


def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    return conn


def init_db():
    conn = get_db()
    conn.executescript(SCHEMA)
    seed(conn)
    conn.commit()
    conn.close()


def _pw(pw: str) -> str:
    return generate_password_hash(pw)


def seed(conn):
    if conn.execute('SELECT COUNT(*) c FROM departments').fetchone()['c'] == 0:
        conn.executemany(
            'INSERT INTO departments(id,name,short_name,sla_target_hours) VALUES(?,?,?,?)',
            [(1, 'Technical Support', 'Technical', 12),
             (2, 'Billing Support', 'Billing', 24),
             (3, 'Account Support', 'Account', 24),
             (4, 'General Inquiry', 'General Inquiry', 48),
             (5, 'Fraud & Security', 'Fraud', 6)],
        )

    if conn.execute('SELECT COUNT(*) c FROM agents').fetchone()['c'] == 0:
        pw = _pw('password123')
        conn.executemany(
            'INSERT INTO agents(name,email,password_hash,role,department,max_open,available,status) VALUES(?,?,?,?,?,?,?,?)',
            [('TicketGuard Supervisor', 'supervisor@ticketguard.local', pw, 'supervisor', None, 99, 1, 'APPROVED'),
             ('TicketGuard Admin', 'admin@ticketguard.local', pw, 'admin', None, 99, 1, 'APPROVED'),
             ('Tech Agent', 'tech.agent@ticketguard.local', pw, 'agent', 'Technical', 10, 1, 'APPROVED'),
             ('Billing Agent', 'billing.agent@ticketguard.local', pw, 'agent', 'Billing', 10, 1, 'APPROVED'),
             ('Account Agent', 'account.agent@ticketguard.local', pw, 'agent', 'Account', 10, 1, 'APPROVED'),
             ('General Agent', 'general.agent@ticketguard.local', pw, 'agent', 'General Inquiry', 10, 1, 'APPROVED'),
             ('Fraud Agent', 'fraud.agent@ticketguard.local', pw, 'agent', 'Fraud', 10, 1, 'APPROVED')],
        )

    if conn.execute('SELECT COUNT(*) c FROM customers').fetchone()['c'] == 0:
        pw = _pw('password123')
        now = datetime.now()
        conn.executemany(
            'INSERT INTO customers(name,email,password_hash,created_at,status) VALUES(?,?,?,?,?)',
            [('Demo Customer', 'customer@ticketguard.local', pw, (now - timedelta(days=300)).strftime('%Y-%m-%d %H:%M:%S'), 'APPROVED'),
             ('Second Customer', 'second.customer@ticketguard.local', pw, (now - timedelta(days=2)).strftime('%Y-%m-%d %H:%M:%S'), 'APPROVED'),
             ('Alex Morgan', 'alex.morgan@customer.com', pw, (now - timedelta(days=45)).strftime('%Y-%m-%d %H:%M:%S'), 'APPROVED')],
        )

    if conn.execute('SELECT COUNT(*) c FROM review_budget WHERE budget_date=date(\'now\')').fetchone()['c'] == 0:
        conn.execute("INSERT INTO review_budget(budget_date,limit_n,used_n) VALUES(date('now'),20,0)")

    if conn.execute('SELECT COUNT(*) c FROM tickets').fetchone()['c'] == 0:
        c1 = conn.execute("SELECT id FROM customers WHERE email='second.customer@ticketguard.local'").fetchone()['id']
        c2 = conn.execute("SELECT id FROM customers WHERE email='customer@ticketguard.local'").fetchone()['id']
        now = datetime.now()
        conn.execute(
            "INSERT INTO tickets(ticketno,custid,subject,description,status,priority,priority_reason,category_topic,department,deptid,needs_supervisor,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
            ('TG-1001', c1, 'Laptop will not turn on',
             'My laptop will not turn on after the windows update, blue screen every boot.',
             'Submitted', 'High', 'broken/fails keywords', 'Hardware', 'Technical', 1, 0,
             (now - timedelta(hours=1)).strftime('%Y-%m-%d %H:%M:%S')),
        )
        conn.execute(
            "INSERT INTO tickets(ticketno,custid,subject,description,status,priority,priority_reason,category_topic,department,deptid,needs_supervisor,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'))",
            ('TG-1002', c2, 'VPN keeps disconnecting',
             'The VPN keeps disconnecting every 5 minutes during meetings and drops calls.',
             'Submitted', 'Medium', 'how-to/intermittent pattern', 'Access', 'Account', 3, 0,
             (now - timedelta(hours=3)).strftime('%Y-%m-%d %H:%M:%S')),
        )
