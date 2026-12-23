"""Workload-aware routing service — PuLP ILP batch assignment + greedy fallback."""
from pathlib import Path
import json
from datetime import datetime

import pulp

ROOT = Path(__file__).resolve().parents[1]
CONFIG_PATH = ROOT / 'ml_pipelines' / 'artifacts' / 'routing' / 'routing_config.json'
_CONFIG = None


def load_config():
    global _CONFIG
    if _CONFIG is None:
        _CONFIG = json.load(open(CONFIG_PATH))
    return _CONFIG


def open_statuses() -> tuple:
    return tuple(load_config().get('open_statuses', ['Submitted', 'Under Review', 'In Progress']))


def priority_weights() -> dict:
    return load_config().get('priority_weights', {'Critical': 4, 'High': 3, 'Medium': 2, 'Low': 1})


def category_hours() -> dict:
    return load_config().get('category_hours', {})


def get_agents(conn):
    rows = conn.execute(
        "SELECT id, name, email, department, max_open, available, status, role "
        "FROM agents WHERE role='agent' AND status='APPROVED' ORDER BY id"
    ).fetchall()
    agents = []
    for r in rows:
        dept = r['department']
        agents.append({
            'agent_id': r['id'],
            'name': r['name'],
            'email': r['email'],
            'department': dept,
            'skills': {dept} if dept else set(),
            'max_open': int(r['max_open'] or 10),
            'available': bool(r['available']),
        })
    return agents


def open_map(conn):
    statuses = open_statuses()
    q = f"SELECT assigned_agent_id, COUNT(*) c FROM tickets " \
        f"WHERE assigned_agent_id IS NOT NULL AND status IN ({','.join('?'*len(statuses))}) " \
        f"GROUP BY assigned_agent_id"
    return {r['assigned_agent_id']: r['c'] for r in conn.execute(q, statuses).fetchall()}


def _open_count(agent_id, open_counts):
    return int(open_counts.get(agent_id, 0))


def eligible_agents(ticket, agents, open_counts):
    out = []
    dept = ticket.get('department')
    for a in agents:
        if not a['available']:
            continue
        if dept not in a['skills']:
            continue
        if _open_count(a['agent_id'], open_counts) >= a['max_open']:
            continue
        out.append(a['agent_id'])
    return sorted(out)


def build_cost(ticket, agent_id, agents_by_id, open_counts):
    a = agents_by_id[agent_id]
    base = category_hours().get(ticket.get('department'), 24.0)
    return base * (1 + _open_count(agent_id, open_counts) / max(1, a['max_open']))


def solve_batch(tickets, agents, open_counts, time_limit=10):
    cfg = load_config()
    weights = priority_weights()
    penalty = float(cfg.get('unassigned_penalty', 1000.0))
    agents_by_id = {a['agent_id']: a for a in agents}
    elig = {t['id']: eligible_agents(t, agents, open_counts) for t in tickets}
    allowed = [(t['id'], a) for t in tickets for a in elig[t['id']]]

    prob = pulp.LpProblem('ticketguard_batch', pulp.LpMinimize)
    x = {(tid, a): pulp.LpVariable(f"x_{tid}_{a}", cat=pulp.LpBinary) for (tid, a) in allowed}
    u = {t['id']: pulp.LpVariable(f"u_{t['id']}", cat=pulp.LpBinary) for t in tickets}

    prob += (
        pulp.lpSum(weights.get(t.get('priority'), 2) * build_cost(t, a, agents_by_id, open_counts) * x[(t['id'], a)]
                   for t in tickets for a in elig[t['id']])
        + pulp.lpSum(penalty * weights.get(t.get('priority'), 2) * u[t['id']] for t in tickets)
    )
    for t in tickets:
        tid = t['id']
        prob += pulp.lpSum(x[(tid, a)] for a in elig[tid]) + u[tid] == 1
    for a in agents_by_id:
        pairs = [x[(tid, a)] for (tid, aa) in allowed if aa == a]
        if not pairs:
            continue
        prob += pulp.lpSum(pairs) <= agents_by_id[a]['max_open'] - _open_count(a, open_counts)

    try:
        status_code = prob.solve(pulp.PULP_CBC_CMD(msg=0, timeLimit=time_limit))
        status_name = pulp.LpStatus[status_code]
    except Exception:
        status_name = 'SolverError'
    if status_name != 'Optimal':
        return greedy_least_loaded(tickets, agents, open_counts, solver_status=status_name)

    assignments, unassigned = {}, []
    for t in tickets:
        tid = t['id']
        if pulp.value(u[tid]) > 0.5:
            unassigned.append(tid)
        else:
            for a in elig[tid]:
                if pulp.value(x[(tid, a)]) > 0.5:
                    assignments[tid] = a
                    break
    return {
        'assignments': assignments,
        'unassigned': unassigned,
        'status': status_name,
        'objective': round(float(pulp.value(prob.objective) or 0), 3),
        'fallback_used': 0,
    }


def greedy_least_loaded(tickets, agents, open_counts, solver_status='Fallback'):
    weights = priority_weights()
    agents_by_id = {a['agent_id']: a for a in agents}
    local_open = dict(open_counts)
    assignments, unassigned = {}, []
    for t in sorted(tickets, key=lambda r: (-weights.get(r.get('priority'), 2), r['id'])):
        cands = eligible_agents(t, agents, local_open)
        if not cands:
            unassigned.append(t['id'])
            continue
        best = min(cands, key=lambda a: (_open_count(a, local_open), a))
        assignments[t['id']] = best
        local_open[best] = local_open.get(best, 0) + 1
    return {'assignments': assignments, 'unassigned': unassigned,
            'status': solver_status, 'objective': None, 'fallback_used': 1}


def run_batch(conn, limit=100):
    cfg = load_config()
    statuses = open_statuses()
    waiting = conn.execute(
        "SELECT id, ticketno, priority, department, created_at FROM tickets "
        "WHERE status='Submitted' AND assigned_agent_id IS NULL AND COALESCE(needs_supervisor,0)=0 "
        "ORDER BY created_at LIMIT ?", (limit,)
    ).fetchall()
    if not waiting:
        return {'ran': False, 'reason': 'no waiting tickets', 'assigned': 0, 'unassigned': 0}

    agents = get_agents(conn)
    if not agents:
        return {'ran': False, 'reason': 'no approved agents', 'assigned': 0, 'unassigned': 0}

    tickets = [dict(r) for r in waiting]
    open_counts = open_map(conn)
    result = solve_batch(tickets, agents, open_counts, time_limit=int(cfg.get('time_limit_s', 10)))

    started = datetime.now().isoformat(timespec='seconds')
    cur = conn.execute(
        "INSERT INTO routing_batches(started_at, finished_at, status, objective, fallback_used, assigned_count, unassigned_count, notes) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (started, datetime.now().isoformat(timespec='seconds'), result['status'], result.get('objective'),
         result['fallback_used'], len(result['assignments']), len(result['unassigned']),
         f"solver={cfg.get('solver')}; batch_minutes={cfg.get('batch_minutes')}"),
    )
    batch_id = cur.lastrowid

    name_by_id = {a['agent_id']: a['name'] for a in agents}
    assigned_rows, unassigned_rows = [], []
    for tid, aid in result['assignments'].items():
        conn.execute(
            "UPDATE tickets SET assigned_agent_id=?, needs_supervisor=0, updated_at=datetime('now') "
            "WHERE id=? AND status='Submitted' AND assigned_agent_id IS NULL", (aid, tid))
        conn.execute(
            "INSERT INTO ticket_assignments(batch_id, ticket_id, agent_id, deptid, created_at) "
            "SELECT ?, id, ?, deptid, datetime('now') FROM tickets WHERE id=?", (batch_id, aid, tid))
        assigned_rows.append({'ticket_id': tid, 'agent_id': aid, 'agent': name_by_id.get(aid)})
    for tid in result['unassigned']:
        conn.execute("UPDATE tickets SET needs_supervisor=1, updated_at=datetime('now') WHERE id=?", (tid,))
        unassigned_rows.append({'ticket_id': tid})

    conn.commit()
    return {
        'ran': True,
        'batch_id': batch_id,
        'status': result['status'],
        'objective': result.get('objective'),
        'fallback_used': result['fallback_used'],
        'assigned': assigned_rows,
        'unassigned': unassigned_rows,
        'waiting_seen': len(tickets),
    }


def dry_run(conn, limit=20):
    waiting = conn.execute(
        "SELECT id, ticketno, priority, department, created_at FROM tickets "
        "WHERE status='Submitted' AND assigned_agent_id IS NULL AND COALESCE(needs_supervisor,0)=0 "
        "ORDER BY created_at LIMIT ?", (limit,)
    ).fetchall()
    agents = get_agents(conn)
    tickets = [dict(r) for r in waiting]
    result = solve_batch(tickets, agents, open_map(conn), time_limit=10) if tickets and agents else {
        'assignments': {}, 'unassigned': [t['id'] for t in tickets], 'status': 'NoData', 'objective': None, 'fallback_used': 0}
    by_id = {t['id']: t for t in tickets}
    agents_by_id = {a['agent_id']: a for a in agents}
    return {
        'waiting': len(tickets),
        'status': result['status'],
        'objective': result.get('objective'),
        'fallback_used': result['fallback_used'],
        'assignments': [{'ticket_id': tid, 'ticketno': by_id[tid]['ticketno'],
                         'agent_id': aid, 'agent': agents_by_id[aid]['name'],
                         'department': by_id[tid]['department'], 'priority': by_id[tid]['priority']}
                        for tid, aid in result['assignments'].items()],
        'unassigned': [{'ticket_id': tid, 'ticketno': by_id[tid]['ticketno'],
                        'department': by_id[tid]['department'], 'priority': by_id[tid]['priority']}
                       for tid in result['unassigned']],
    }
