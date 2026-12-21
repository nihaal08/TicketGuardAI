"""
TicketGuard — hybrid duplicate detection service (Flask backend layer).

Two-stage advisory check, run at ticket submission:

  Stage 1 (RULE, fast):  same customer + high text similarity vs that
                         customer's OPEN tickets -> 'self_duplicate' hit.
                         Catches the common case: one customer re-submitting
                         the same unresolved issue.

  Stage 2 (ML, recall): MinHash/LSH candidate retrieval verified by exact
                         Jaccard + TF-IDF cosine against indexed tickets from
                         ANY account, restricted to a configurable day window
                         (default 14). Catches cross-customer duplicates such
                         as outage waves and template re-use.

ADVISORY ONLY: this module never merges, deletes or closes tickets. It
returns proposals for an agent/supervisor to review.

Typical Flask usage:

    from services.duplicate_service import DuplicateChecker

    checker = DuplicateChecker(k=3, num_perm=128, lsh_threshold=0.4,
                               jaccard_min=0.30, cosine_min=0.55,
                               window_days=14, self_dup_jaccard=0.80)
    checker.build(ticket_rows)          # once at startup / after bulk import

    result = checker.check(
        text=new_ticket['description'],
        custid=new_ticket['custid'],
        submitdate=new_ticket['submitdate'],
    )
"""

from __future__ import annotations

import re
from datetime import date, datetime
from pathlib import Path

from datasketch import MinHash, MinHashLSH
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import cosine_similarity

# Statuses treated as still-open for the same-account rule stage.
OPEN_STATUSES = {
    'submitted', 'under review', 'in progress', 'open', 'new',
    'pending', 'assigned',
}


def normalise_text(s) -> str:
    s = str(s or '').replace('\\n', ' ').replace('\r', ' ')
    s = re.sub(r'\s+', ' ', s)
    return s.strip().lower()


def shingles(text: str, k: int = 3) -> set:
    words = re.findall(r'[a-z0-9]+', normalise_text(text))
    if len(words) < k:
        return {' '.join(words)} if words else set()
    return {' '.join(words[i:i + k]) for i in range(len(words) - k + 1)}


def jaccard(a: set, b: set) -> float:
    return len(a & b) / len(a | b) if a and b else 0.0


def _naive(dt: datetime) -> datetime:
    return dt.replace(tzinfo=None) if dt.tzinfo is not None else dt


def _parse_ts(value):
    if value in (None, ''):
        return None
    if isinstance(value, datetime):
        return _naive(value)
    if isinstance(value, date):
        return datetime.combine(value, datetime.min.time())
    try:
        return _naive(datetime.fromisoformat(str(value).strip().replace('Z', '+00:00')))
    except ValueError:
        for fmt in ('%Y-%m-%d %H:%M:%S', '%Y/%m/%d', '%d-%m-%Y'):
            try:
                return datetime.strptime(str(value).strip(), fmt)
            except ValueError:
                continue
    return None


def _first_key(row: dict, *names):
    for name in names:
        value = row.get(name)
        if value not in (None, ''):
            return value
    return None


def _ticket_id(row: dict):
    return _first_key(row, 'ticket_id', 'ticketno', 'ticket_no', 'id')


def _ticket_text(row: dict) -> str:
    return str(_first_key(row, 'text', 'description', 'Document', 'ticket_text') or '')


def _ticket_custid(row: dict):
    return _first_key(row, 'custid', 'customer_id', 'customerid', 'cust_id', 'Customer_ID')


def _ticket_submit_ts(row: dict):
    return _parse_ts(_first_key(row, 'submitdate', 'submission_date', 'created_at', 'createdat', 'Submission_Date'))


def _ticket_status(row: dict):
    status = _first_key(row, 'status', 'ticket_status', 'state')
    return str(status).strip().lower() if status not in (None, '') else ''


def _is_open(row: dict) -> bool:
    status = _ticket_status(row)
    return not status or status in OPEN_STATUSES


def _within_window(a: datetime, b: datetime, window_days: float) -> bool:
    return abs((a - b).total_seconds()) <= window_days * 86400


class DuplicateChecker:
    """In-memory hybrid duplicate index for live ticket rows.

    Build once from DB rows (or a batch), then call check() per submission.
    For very large live systems, rebuild/refresh this index on a schedule or
    shard it by time window; the Flask service owns that lifecycle.
    """

    def __init__(self, k: int = 3, num_perm: int = 128,
                 lsh_threshold: float = 0.4,
                 jaccard_min: float = 0.30, cosine_min: float = 0.55,
                 window_days: float = 14, self_dup_jaccard: float = 0.80,
                 top_n: int = 5):
        self.k = k
        self.num_perm = num_perm
        self.lsh_threshold = lsh_threshold
        self.jaccard_min = jaccard_min
        self.cosine_min = cosine_min
        self.window_days = window_days
        self.self_dup_jaccard = self_dup_jaccard
        self.top_n = top_n
        self._reset()

    def _reset(self):
        self.tickets = []          # normalised row dicts, aligned with pool_ids
        self.pool_ids = []         # internal LSH ids P00000...
        self.shingle_sets = {}     # internal id -> set[str]
        self.sigs = {}             # internal id -> MinHash (diagnostics)
        self.tfidf = None
        self.tfidf_matrix = None
        self.tid_to_idx = {}
        self.lsh = None
        self.by_custid = {}

    # ------------------------------------------------------------------
    # indexing
    # ------------------------------------------------------------------
    def build(self, ticket_rows) -> int:
        """Index ticket dicts. Accepted keys are flexible:
        id/ticket_id/ticketno, custid/customer_id, text/description,
        submitdate/submission_date/created_at, status."""
        self._reset()
        for row in ticket_rows or []:
            text_norm = normalise_text(_ticket_text(row))
            if not text_norm:
                continue
            submit_ts = _ticket_submit_ts(row)
            self.tickets.append({
                'ticket_id'  : _ticket_id(row),
                'custid'     : _ticket_custid(row),
                'text_norm'  : text_norm,
                'submit_ts'  : submit_ts,
                'status'     : _ticket_status(row),
            })
            custid = _ticket_custid(row)
            if custid not in (None, ''):
                self.by_custid.setdefault(str(custid), []).append(len(self.tickets) - 1)

        if not self.tickets:
            return 0

        self.lsh = MinHashLSH(threshold=self.lsh_threshold, num_perm=self.num_perm)
        texts = [t['text_norm'] for t in self.tickets]
        for i, text_norm in enumerate(texts):
            pid = f'P{i:05d}'
            m = MinHash(num_perm=self.num_perm)
            sh = shingles(text_norm, k=self.k)
            for s in sh:
                m.update(s.encode('utf8'))
            self.pool_ids.append(pid)
            self.shingle_sets[pid] = sh
            self.sigs[pid] = m
            self.lsh.insert(pid, m)

        self.tfidf = TfidfVectorizer(max_features=5000,
                                     ngram_range=(1, 2),
                                     sublinear_tf=True)
        self.tfidf_matrix = self.tfidf.fit_transform(texts)
        self.tid_to_idx = {pid: i for i, pid in enumerate(self.pool_ids)}
        return len(self.tickets)

    # ------------------------------------------------------------------
    # stage helpers
    # ------------------------------------------------------------------
    def _query_signature(self, text_norm: str) -> tuple[MinHash, set]:
        m = MinHash(num_perm=self.num_perm)
        sh = shingles(text_norm, k=self.k)
        for s in sh:
            m.update(s.encode('utf8'))
        return m, sh

    def _same_account_rows(self, custid, customer_open_tickets):
        if customer_open_tickets is not None:
            return list(customer_open_tickets)
        if custid in (None, '') or self.by_custid is None:
            return []
        return [self._row_from_index(i) for i in self.by_custid.get(str(custid), [])
                if _is_open(self.tickets[i])]

    def _row_from_index(self, idx: int) -> dict:
        t = self.tickets[idx]
        return {
            'ticket_id'  : t['ticket_id'],
            'custid'     : t['custid'],
            'text'       : t['text_norm'],
            'submitdate' : t['submit_ts'],
            'status'     : t['status'],
        }

    @staticmethod
    def _hit_id(row: dict):
        return row.get('ticket_id')

    # ------------------------------------------------------------------
    # public check
    # ------------------------------------------------------------------
    def check(self, text, custid=None, submitdate=None,
              customer_open_tickets=None, top_n: int | None = None) -> dict:
        text_norm = normalise_text(text)
        top_n = self.top_n if top_n is None else top_n
        query_ts = _parse_ts(submitdate)

        rule_hits = []
        if text_norm:
            q_sh = shingles(text_norm, k=self.k)
            for row in self._same_account_rows(custid, customer_open_tickets):
                body = _ticket_text(row)
                jac = jaccard(q_sh, shingles(body, k=self.k))
                if jac >= self.self_dup_jaccard:
                    hit = {
                        'ticket_id' : _ticket_id(row),
                        'jaccard'   : round(jac, 4),
                        'stage'     : 'rule:self_account',
                        'custid'    : _ticket_custid(row),
                    }
                    row_ts = _ticket_submit_ts(row)
                    if query_ts and row_ts:
                        hit['date_gap_days'] = round(abs((query_ts - row_ts).total_seconds()) / 86400, 2)
                    rule_hits.append(hit)
            rule_hits.sort(key=lambda h: -(h['jaccard'] or 0))

        ml_proposals, ml_skipped_window = [], 0
        if text_norm and self.lsh is not None and self.tfidf_matrix is not None:
            q_sig, q_sh = self._query_signature(text_norm)
            q_vec = self.tfidf.transform([text_norm])
            for pid in self.lsh.query(q_sig):
                idx = self.tid_to_idx.get(pid)
                if idx is None:
                    continue
                cand = self.tickets[idx]
                if not _is_open(cand):
                    continue
                jac = jaccard(q_sh, self.shingle_sets[pid])
                if jac < self.jaccard_min:
                    continue
                cos = float(cosine_similarity(q_vec, self.tfidf_matrix[idx])[0, 0])
                if cos < self.cosine_min:
                    continue
                if query_ts is None or cand['submit_ts'] is None:
                    ml_skipped_window += 1
                    continue
                if not _within_window(query_ts, cand['submit_ts'], self.window_days):
                    ml_skipped_window += 1
                    continue
                ml_proposals.append({
                    'ticket_id' : cand['ticket_id'],
                    'pool_id'   : pid,
                    'custid'    : cand['custid'],
                    'jaccard'   : round(jac, 4),
                    'cosine'    : round(cos, 4),
                    'matched_text': cand['text_norm'][:160],
                    'stage'     : 'ml:lsh',
                })
            ml_proposals.sort(key=lambda r: (-r['jaccard'], -r['cosine']))

            rule_ids = {h.get('ticket_id') for h in rule_hits if h.get('ticket_id') is not None}
            ml_proposals = [p for p in ml_proposals if p.get('ticket_id') not in rule_ids]
            ml_proposals = ml_proposals[:top_n]

        return {
            'self_duplicate'          : bool(rule_hits),
            'rule_hits'               : rule_hits,
            'ml_proposals'            : ml_proposals,
            'ml_candidates_window_skipped': ml_skipped_window,
            'flag_for_review'         : bool(rule_hits or ml_proposals),
            'window_days'             : self.window_days,
            'thresholds'              : {
                'self_dup_jaccard': self.self_dup_jaccard,
                'jaccard_min'     : self.jaccard_min,
                'cosine_min'      : self.cosine_min,
                'lsh_threshold'   : self.lsh_threshold,
            },
            'note'                    : 'advisory only — agent/supervisor decides; '
                                        'never auto-merge or close',
        }
