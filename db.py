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
             ('Alex Morgan', 'alex.morgan@customer.com', pw, (now - timedelta(days=45)).strftime('%Y-%m-%d %H:%M:%S'), 'APPROVED'),
             ('Priya Sharma', 'priya.sharma@customer.com', pw, (now - timedelta(days=120)).strftime('%Y-%m-%d %H:%M:%S'), 'APPROVED'),
             ('John Doe', 'john.doe@customer.com', pw, (now - timedelta(days=200)).strftime('%Y-%m-%d %H:%M:%S'), 'APPROVED')],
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

        # ---- richer demo history: ~30 tickets across depts/statuses/agents ----
        # (ticketno, cust_email, subject, description, status, priority, topic,
        #  dept_key, deptid, hours_ago, dup_flag, fraud_flag, fraud_rule, needs_sup)
        CUST = {
            'demo': 'customer@ticketguard.local',
            'second': 'second.customer@ticketguard.local',
            'alex': 'alex.morgan@customer.com',
            'priya': 'priya.sharma@customer.com',
            'john': 'john.doe@customer.com',
        }
        DEPT = {'Technical': (1, 'tech.agent@ticketguard.local'),
                'Billing': (2, 'billing.agent@ticketguard.local'),
                'Account': (3, 'account.agent@ticketguard.local'),
                'General': (4, 'general.agent@ticketguard.local'),
                'Fraud': (5, 'fraud.agent@ticketguard.local')}
        DEPT_NAME = {'Technical': 'Technical', 'Billing': 'Billing', 'Account': 'Account',
                     'General': 'General Inquiry', 'Fraud': 'Fraud'}
        EXTRA = [
            ('TG-1003', 'priya', 'Monitor shows no signal',
             'External monitor connected via HDMI shows no signal since this morning, laptop screen works fine.',
             'In Progress', 'High', 'Hardware', 'Technical', 30, 0, 0, None, 0),
            ('TG-1004', 'john', 'Office printer offline',
             'Office printer shows offline on all computers since yesterday, already restarted it.',
             'Resolved', 'Medium', 'Hardware', 'Technical', 50, 0, 0, None, 0),
            ('TG-1005', 'demo', 'Keyboard keys sticking',
             'Some keys on my keyboard stick and repeat characters while typing.',
             'Submitted', 'Low', 'Hardware', 'Technical', 8, 0, 0, None, 0),
            ('TG-1006', 'alex', 'Request new laptop',
             'Need a new laptop, current one is 5 years old and too slow for work.',
             'Under Review', 'Medium', 'Hardware', 'Technical', 20, 0, 0, None, 0),
            ('TG-1007', 'john', 'Touchpad not working',
             'Touchpad stopped responding completely after the windows update.',
             'Closed', 'Medium', 'Hardware', 'Technical', 120, 0, 0, None, 0),
            ('TG-1008', 'priya', 'Headset mic not detected',
             'My headset microphone is not detected in teams calls, works in other apps.',
             'In Progress', 'High', 'Hardware', 'Technical', 12, 0, 0, None, 0),
            ('TG-1009', 'demo', 'Double charged on invoice',
             'I see two identical charges on invoice INV-2041 for the same subscription.',
             'Submitted', 'Critical', 'Purchase', 'Billing', 5, 0, 0, None, 0),
            ('TG-1010', 'alex', 'Refund request for wrong item',
             'Please refund order #88213, a different item arrived than what I ordered.',
             'Resolved', 'Medium', 'Purchase', 'Billing', 70, 0, 0, None, 0),
            ('TG-1011', 'john', 'Need GST invoice copy',
             'Need a copy of the GST invoice for expense reimbursement this month.',
             'Under Review', 'Low', 'Purchase', 'Billing', 26, 0, 0, None, 0),
            ('TG-1012', 'priya', 'Subscription renewal question',
             'Does my annual plan auto-renew next month or do I need to pay manually?',
             'Closed', 'Low', 'Purchase', 'Billing', 200, 0, 0, None, 0),
            ('TG-1013', 'second', 'Locked out of email account',
             'Locked out of my email account after the password expired yesterday.',
             'In Progress', 'High', 'Access', 'Account', 15, 0, 0, None, 0),
            ('TG-1014', 'demo', 'Update phone number on profile',
             'Please update the phone number on my profile, it changed last week.',
             'Resolved', 'Low', 'Access', 'Account', 90, 0, 0, None, 0),
            ('TG-1015', 'alex', 'SSO login keeps looping',
             'SSO login redirects back to the login page in a loop since this morning.',
             'Submitted', 'High', 'Access', 'Account', 6, 0, 0, None, 0),
            ('TG-1016', 'john', 'Deactivate old account',
             'Please deactivate my old account, I no longer need access to it.',
             'Closed', 'Low', 'Access', 'Account', 300, 0, 0, None, 0),
            ('TG-1017', 'priya', 'How to book a meeting room',
             'What is the process to book a conference room for a team meeting?',
             'Resolved', 'Low', 'Miscellaneous', 'General', 40, 0, 0, None, 0),
            ('TG-1018', 'demo', 'Work from home policy question',
             'Need clarification on the WFH policy for the next quarter.',
             'Submitted', 'Medium', 'Miscellaneous', 'General', 18, 0, 0, None, 0),
            ('TG-1019', 'alex', 'Equipment for new joiner',
             'How do I request laptop and accessories for a new joiner starting Monday?',
             'Under Review', 'Medium', 'Internal Project', 'General', 22, 0, 0, None, 0),
            ('TG-1020', 'john', 'Thanks for quick help',
             'Just wanted to say thanks for the quick resolution last week, great support!',
             'Closed', 'Low', 'Miscellaneous', 'General', 250, 0, 0, None, 0),
            ('TG-1021', 'priya', 'Suspicious email asking for OTP',
             'Received an email asking me to share my OTP urgently, is this legitimate?',
             'Submitted', 'High', 'Miscellaneous', 'Fraud', 4, 0, 1, 'otp/verify-account keywords', 0),
            ('TG-1022', 'demo', 'Unrecognized card transaction',
             'Alert: there is an unrecognized transaction on my card, please block it immediately.',
             'In Progress', 'Critical', 'Purchase', 'Fraud', 9, 0, 1, 'unauthorized-charge keywords', 0),
            ('TG-1023', 'alex', 'Verify account urgent request',
             'My account will be suspended, please verify now at the link in this message.',
             'Submitted', 'High', 'Miscellaneous', 'Fraud', 2, 0, 1, 'urgency+suspicious-link keywords', 0),
            ('TG-1024', 'second', 'VPN keeps dropping',
             'VPN disconnects every few minutes during calls and video meetings.',
             'Submitted', 'Medium', 'Access', 'Account', 35, 1, 0, None, 0),
            ('TG-1025', 'demo', 'VPN disconnects constantly',
             'My VPN disconnects every few minutes during calls and video meetings.',
             'Submitted', 'Medium', 'Access', 'Account', 33, 1, 0, None, 0),
            ('TG-1026', 'john', 'Question about holiday calendar',
             'When will the holiday calendar for next year be published?',
             'Submitted', 'Low', 'Miscellaneous', 'General', 60, 0, 0, None, 1),
            ('TG-1027', 'alex', 'Laptop fan very loud',
             'The laptop fan runs at full speed constantly and the laptop gets very hot.',
             'Submitted', 'Medium', 'Hardware', 'Technical', 10, 0, 0, None, 0),
            ('TG-1028', 'priya', 'Cannot install licensed software',
             'Installation of the licensed design tool fails with a permission error.',
             'In Progress', 'High', 'Software', 'Technical', 16, 0, 0, None, 0),
            ('TG-1029', 'demo', 'Invoice shows wrong company name',
             'Invoice INV-2055 shows the wrong company name, please reissue it.',
             'Submitted', 'Medium', 'Purchase', 'Billing', 7, 0, 0, None, 0),
            ('TG-1030', 'john', 'Payment failed but charged',
             'My card was charged but the payment shows as failed in the portal.',
             'Under Review', 'High', 'Purchase', 'Billing', 14, 0, 0, None, 0),
            ('TG-1031', 'priya', 'Reset my domain password',
             'Please reset my domain password, I am travelling and locked out.',
             'Resolved', 'High', 'Access', 'Account', 80, 0, 0, None, 0),
            ('TG-1032', 'alex', 'Add me to distribution list',
             'Please add me to the weekly project updates distribution list.',
             'Closed', 'Low', 'Miscellaneous', 'General', 160, 0, 0, None, 0),
            ('TG-1033', 'demo', 'Report a phishing website',
             'I found a fake login page pretending to be our portal, can you take it down?',
             'In Progress', 'High', 'Miscellaneous', 'Fraud', 11, 0, 1, 'phishing-report keywords', 0),
        ]
        cust_ids = {k: conn.execute('SELECT id FROM customers WHERE email=?', (v,)).fetchone()['id']
                    for k, v in CUST.items()}
        agent_ids = {r['department']: r['id'] for r in
                     conn.execute("SELECT id,department FROM agents WHERE role='agent'").fetchall()}
        for (tno, ck, subj, desc, status, prio, topic, dept, hrs, dup, fraud, frule, nsup) in EXTRA:
            deptid, agent_email = DEPT[dept]
            deptname = DEPT_NAME[dept]
            agent_id = next((aid for d, aid in agent_ids.items()
                             if (d == deptname or (dept == 'General' and d == 'General Inquiry'))), None)
            created = (now - timedelta(hours=hrs)).strftime('%Y-%m-%d %H:%M:%S')
            resolved = (now - timedelta(hours=max(hrs - 8, 1))).strftime('%Y-%m-%d %H:%M:%S') \
                if status in ('Resolved', 'Closed') else None
            assigned = agent_id if status in ('Under Review', 'In Progress', 'Resolved', 'Closed') else None
            conn.execute(
                "INSERT INTO tickets(ticketno,custid,subject,description,status,priority,priority_reason,"
                "category_topic,department,deptid,assigned_agent_id,needs_supervisor,duplicate_flag,fraud_flag,"
                "fraud_rule,bot_score,bot_review_status,created_at,updated_at,resolved_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,datetime('now'),?)",
                (tno, cust_ids[ck], subj, desc, status, prio, 'seeded demo ticket',
                 topic, deptname, deptid, assigned, nsup, dup, fraud, frule,
                 0.15 + (hash(tno) % 60) / 100.0, 'none', created, resolved))

        # ---- pending review-queue rows so supervisor pages aren't empty ----
        tid = lambda tno: conn.execute('SELECT id FROM tickets WHERE ticketno=?', (tno,)).fetchone()['id']
        for new_t, cand_t, jac in [('TG-1024', 'TG-1002', 0.62), ('TG-1025', 'TG-1024', 0.88)]:
            conn.execute(
                "INSERT INTO duplicate_candidates(new_ticket_id,candidate_ticket_id,candidate_ticketno,"
                "jaccard,cosine,stage,window_days,matched_text,status,created_at) "
                "VALUES(?,?,?,?,?,?,?,?, 'pending', datetime('now'))",
                (tid(new_t), tid(cand_t), cand_t, jac, round(jac + 0.1, 2),
                 'ml_lsh', 14, 'VPN keeps disconnecting every few minutes during calls'))
        for tno, score in [('TG-1021', 0.91), ('TG-1023', 0.87), ('TG-1015', 0.72)]:
            bs = conn.execute(
                "INSERT INTO bot_scores(ticket_id,features_json,score,threshold_used,review_status,created_at) "
                "VALUES(?, '{}', ?, 0.60, 'pending', datetime('now'))", (tid(tno), score)).lastrowid
            conn.execute(
                "INSERT INTO bot_reviews(bot_score_id,reviewer_id,decision,note,created_at) "
                "VALUES(?, NULL, NULL, 'seeded demo', datetime('now'))", (bs,))
            conn.execute("UPDATE tickets SET bot_score=?, bot_review_status='pending' WHERE ticketno=?",
                         (score, tno))
        conn.execute("UPDATE review_budget SET used_n=3 WHERE budget_date=date('now')")
