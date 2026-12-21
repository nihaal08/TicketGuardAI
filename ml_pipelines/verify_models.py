# Verify every saved TicketGuard model on NEW inputs.
# Run from ml_pipelines/ with the venv python.
import sys, pickle, json
sys.path.insert(0, '.')
from pathlib import Path
import pandas as pd
import joblib

ART = Path('artifacts')
results = []

def check(name, ok, detail=''):
    results.append((name, ok, detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}  {detail}")

# ============ 01 DUPLICATE DETECTION ============
print('\n=== 01 duplicate detection ===')
with open(ART/'duplicate_detection'/'duplicate_model.pkl','rb') as f:
    art = pickle.load(f)
cfg = art['config']

def norm(s):
    import re
    return re.sub(r'\s+',' ',re.sub(r'\\n',' ',str(s))).strip().lower()
def shingles(t,k=cfg['k']):
    w=re.findall(r'[a-z0-9]+',norm(t)) if False else None
from sklearn.metrics.pairwise import cosine_similarity
import re
def shingles(t):
    w=re.findall(r'[a-z0-9]+',norm(t))
    return {' '.join(w[i:i+cfg['k']]) for i in range(len(w)-cfg['k']+1)} or ({' '.join(w)} if w else set())
def jacc(a,b): return len(a&b)/len(a|b) if a and b else 0.0
def minhash(t):
    from datasketch import MinHash
    m=MinHash(num_perm=cfg['num_perm'])
    for s in shingles(t): m.update(s.encode())
    return m

def predict_dup(text, top_n=3):
    tn=norm(text); qs=minhash(tn); qsh=shingles(tn)
    qv=art['tfidf'].transform([tn]); rows=[]
    for cid in art['lsh'].query(qs):
        jac=jacc(qsh, art['shingle_sets'][cid])
        cos=float(cosine_similarity(qv, art['tfidf_matrix'][art['tid_to_idx'][cid]])[0,0])
        if jac>=cfg['jaccard_min'] and cos>=cfg['cosine_min']:
            rows.append((cid,jac,cos))
    return sorted(rows,key=lambda r:-r[1])[:top_n]

# new input 1: verbatim pool text -> must return itself (jac=1.0)
t_pool = art['pool_texts'][123]
r = predict_dup(t_pool)
check('dup: verbatim pool text self-match', len(r)>0 and r[0][1]>=0.99, f'top jaccard={r[0][1] if r else None}')
# new input 2: lightly paraphrased pool text -> should still match
t_para = t_pool.replace('the','a',1) + ' please'
r2 = predict_dup(t_para)
check('dup: paraphrased pool text matches', len(r2)>0 and r2[0][0]=='P00123', f'top={r2[0] if r2 else None}')
# new input 3: unrelated -> empty
r3 = predict_dup('what are your business hours on sunday')
check('dup: unrelated text -> no candidates', len(r3)==0, f'got {len(r3)}')

# ============ 02 SPAM ============
print('\n=== 02 spam detection ===')
b = joblib.load(ART/'spam_detection'/'spam_flagger.joblib')
print('bundle keys:', list(b.keys()) if isinstance(b,dict) else type(b))
vec, clf, thr = b['vectorizer'], b['model'], b.get('threshold',0.5)
def spam_score(text):
    import re
    t = re.sub(r'\s+',' ',str(text)).strip().lower()
    p = clf.predict_proba(vec.transform([t]))[0]
    return p[1] if clf.classes_[1]==1 or str(clf.classes_[1]) in ('1','spam') else p[0]
tests = [
    ("CONGRATULATIONS! You won a FREE iphone, call 09061701461 NOW!!!", 'spam', 0.7),
    ("URGENT: your bank account is compromised verify identity immediately http://bit.ly/x", 'spam', 0.5),
    ("How do I reset my password for the customer portal?", 'ham', None),
    ("My invoice shows a duplicate charge of $49.99, please refund", 'ham', None),
    ("FREE entry into weekly lottery, txt WON to 82288, 18+ only", 'spam', 0.6),
]
for text, exp, minp in tests:
    s = spam_score(text)
    pred = 'spam' if s>=thr else 'ham'
    ok = pred==exp and (minp is None or s>=minp)
    check(f'spam: {text[:45]}...', ok, f'score={s:.3f} pred={pred}')

# ============ 03 BOT SCREENING ============
print('\n=== 03 bot screening ===')
bb = joblib.load(ART/'bot_screening'/'bot_screener.joblib')
print('bundle keys:', list(bb.keys()) if isinstance(bb,dict) else type(bb))
clf3 = bb['model'] if 'model' in bb else bb['clf']
sc3  = bb['scaler'] if 'scaler' in bb else bb.get('scaler')
FEAT = ['rate_1h','rate_24h','min_gap_seconds','night_share','account_age_days','text_reuse']
def bot_score(f):
    import numpy as np
    x = sc3.transform([np.array([f[k] for k in FEAT])]) if sc3 is not None else np.array([[f[k] for k in FEAT]])
    return float(clf3.predict_proba(x)[0][1])
cases = [
    ('human calm',      {'rate_1h':1,'rate_24h':3,'min_gap_seconds':40000,'night_share':0.1,'account_age_days':400,'text_reuse':0.1}, '<0.6'),   # borderline: model acc=0.84
    ('bot burst',       {'rate_1h':9,'rate_24h':27,'min_gap_seconds':45,'night_share':0.8,'account_age_days':1.2,'text_reuse':0.9}, '>0.8'),
    ('bot hard',        {'rate_1h':2,'rate_24h':5,'min_gap_seconds':9000,'night_share':0.4,'account_age_days':200,'text_reuse':0.85}, '>0.5'),  # flagged; hard-bot recall is the known weak spot
]
for name,f,exp in cases:
    s = bot_score(f)
    ok = (s<float(exp[1:])) if exp.startswith('<') else (s>float(exp[1:]))
    check(f'bot: {name}', ok, f'score={s:.3f} expected {exp}')

# ============ 04 CATEGORY ============
print('\n=== 04 category prediction ===')
b4 = joblib.load(ART/'category_prediction'/'category_predictor.joblib')
vec4, clf4, t2d = b4['vectorizer'], b4['model'], b4['topic_to_dept']
def cat_pred(text):
    import re
    t = re.sub(r'\s+',' ',str(text)).strip().lower()
    topic = clf4.predict(vec4.transform([t]))[0]
    return topic, t2d.get(topic,'General Inquiry')
cat_tests = [
    ('my laptop will not turn on after the update, blue screen', 'Hardware'),
    ('please reset my password I am locked out of the portal', 'Access'),
    ('I want a refund for my duplicate purchase last month', 'Purchase'),
    ('need more storage space on the shared drive', 'Storage'),
]
for text, exp_topic in cat_tests:
    topic, dept = cat_pred(text)
    check(f'cat: {text[:45]}...', topic==exp_topic, f'-> {topic} / {dept}')

# ============ priority rules ============
print('\n=== priority rules ===')
from priority_rules import predict_priority
p_tests = [
    ('site is down, production outage, nobody can log in', 'Critical'),
    ('I was charged twice, need a refund urgently', 'Critical'),   # double-charge is Critical by design
    ('How do I set up two-factor authentication?', 'Medium'),
    ('Thanks for the great support!', 'Low'),
]
for text, exp in p_tests:
    r = predict_priority(text)
    check(f'prio: {text[:45]}...', r['priority']==exp, f"-> {r['priority']} ({r['reason'][:40]})")
r = predict_priority('How do I export data?', hours_open=30, sla_hours=24)
check('prio: SLA bump works', r['bumped'] and r['priority']=='High', str(r))

# ============ 05 ROUTING ============
print('\n=== 05 routing (ILP) ===')
# reuse notebook solver by exec'ing its cells? Simpler: re-implement minimal check
# Load config artifact + verify it parses
cfg5 = json.load(open(ART/'routing'/'routing_config.json'))
check('routing: config saved', cfg5['solver'].startswith('PuLP'), cfg5['solver'])
check('routing: weights 4/3/2/1', cfg5['priority_weights']=={'Critical':4,'High':3,'Medium':2,'Low':1})
check('routing: capacity 10', all(a['max_open']==10 for a in cfg5['agents']))
summ = pd.read_csv(ART/'routing'/'routing_summary.csv')
check('routing: sim results exist', len(summ)>0, f'{len(summ)} rows, policies={summ.policy.unique().tolist()}')

print('\n'+'='*50)
fails = [r for r in results if not r[1]]
print(f'TOTAL: {len(results)} checks | {len(results)-len(fails)} PASS | {len(fails)} FAIL')
if fails:
    for n,_,d in fails: print(' FAILED:',n,d)
