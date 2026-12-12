#!/usr/bin/env python3
"""Sharp Picks site tool.

  sp.py load <file>            parse a sport chat's === WEBSITE OUTPUT === block and make it that sport's current slate
  sp.py grade <SPORT> [YYYYMMDD[,YYYYMMDD]] [YYYY-MM-DD]   grade from ESPN box scores: the current slate, or the history entry with that date
  sp.py roll <SPORT> <hist-date> [slate label]   move the graded current slate to history, leave current Pending
  sp.py pending <SPORT> <slate> <when> <next> [note]   set an empty Pending current slate
  sp.py void <SPORT> <text> <reason>   grade matching current picks as Push/void (a chat's cancel rule hit)
  sp.py drop <SPORT> <text>    remove a pulled pick from the current slate before its game
  sp.py day <YYYY-MM-DD> <POSTED>   set DATA.today / DATA.posted
  sp.py show [SPORT]           print the current slates (and grades)
  sp.py live                   grade every finished game on the current slates (GitHub robot + every deploy)
  sp.py late [YYYY-MM-DDTHH:MM] list sport chats that missed their usual post time (each alert prints once)
  sp.py test                   render every tab/day in jsdom; exit 1 on any error
State lives in the site's picks-data JSON (index.html). A backup is written before every change.
"""
import json, re, sys, os, shutil, subprocess, unicodedata, datetime, copy

SITE = os.environ.get('SP_SITE', '/home/claude/sharp/site/index.html')
PAT = re.compile(r'(<script id="picks-data" type="application/json">)(.*?)(</script>)', re.S)
GAME_CATS = {'Top Moneylines', 'Primetime Games', 'Top Games', 'Main Card Picks', 'Prelim Picks', 'Early Prelim Picks', 'Every Game Sides', 'Top Parlay Favorites'}
SLUG = {'Top Moneylines': 'ml', 'Primetime Games': 'prime', 'Top Games': 'games', 'Top 5 Over/Unders': 'ou', 'Top 3 Team Overs': 'tto',
        'Top 3 Team Unders': 'ttu', 'Top 3 Anytime Goal': 'goal', 'Top 3 Shots On Goal': 'sog', 'Top 3 Points O/U': 'pts',
        'Top 3 Point Unders': 'ptsu', 'Top 3 Goalie Saves': 'saves', 'Top 5 Points': 'pts', 'Top 3 Rebounds': 'reb',
        'Top 3 Assists': 'ast', 'Top 5 Anytime TD': 'td', 'Top 3 QB 2+ Pass TD': 'ptd', 'Top 3 QB INT': 'int',
        'Main Card Picks': 'main', 'Every Game Sides': 'sides', 'Every Game Totals': 'ou', 'Prelim Picks': 'prelim', 'Early Prelim Picks': 'eprelim', 'Top 3 Method Of Win': 'method', 'Top 3 Round Totals': 'rounds', 'Top Parlay Favorites': 'parlay'}
ESPN = {'NHL': 'hockey/nhl', 'NBA': 'basketball/nba', 'NFL': 'football/nfl', 'CFB': 'football/college-football', 'CBB': 'basketball/mens-college-basketball'}
ALIAS = {'NJD': 'NJ', 'SJS': 'SJ', 'TBL': 'TB', 'LAK': 'LA', 'UTA': 'UTAH', 'WAS': 'WSH', 'GS': 'GSW', 'NO': 'NOP', 'NY': 'NYK', 'SA': 'SAS', 'PHO': 'PHX', 'UTAH': 'UTA'}

def now_et():
    from zoneinfo import ZoneInfo
    return datetime.datetime.now(ZoneInfo('America/New_York')).replace(tzinfo=None)

# ---------------- data io ----------------
def load():
    h = open(SITE).read(); m = PAT.search(h)
    return h, m, json.loads(m.group(2).replace('<\\/', '</'))

def save(h, m, d):
    if not os.environ.get('SP_NOBACKUP'):
        bdir = os.path.join(os.path.dirname(os.path.abspath(SITE)), 'backups'); os.makedirs(bdir, exist_ok=True)
        shutil.copy(SITE, bdir + '/index_' + datetime.datetime.now().strftime('%m%d_%H%M%S') + '.html')
    d['updated'] = now_et().strftime('%Y-%m-%dT%H:%M')
    js = json.dumps(d, ensure_ascii=False).replace('</', '<\\/')
    open(SITE, 'w').write(h[:m.start(2)] + js + h[m.end(2):])

# ---------------- parsing a WEBSITE OUTPUT block ----------------
def clean_odds(o):
    o = o.strip().replace('−', '-').replace('–', '-')
    m = re.search(r'[+-]?\d+', o)
    if not m: return o
    v = ('+' if not o.startswith('-') and not o.startswith('+') else '') + m.group(0)
    bk = re.search(r'\b(DK|FD|HR)\b|(draftkings)|(fanduel)|(hard ?rock)', o, re.I)   # keep the book so the card can name it
    if bk: v += ' ' + (bk.group(1).upper() if bk.group(1) else 'DK' if bk.group(2) else 'FD' if bk.group(3) else 'HR')
    return v

def parse(text):
    s = text.find('=== WEBSITE OUTPUT ==='); e = text.find('=== END ===')
    if s < 0: raise SystemExit('no WEBSITE OUTPUT block found')
    lines = [l.strip() for l in text[s + 22:e if e > 0 else None].splitlines()]
    meta, cats, cur, last = {'_time': ''}, [], None, None
    for l in lines:
        if not l or l.startswith('```'): continue
        km = re.match(r'^(Sport|Slate|Status|Posted|Next Update|Changes)\s*:\s*(.*)$', l)
        if km and '|' not in l.split(':', 1)[0]:
            meta[km.group(1)] = km.group(2).strip(); continue
        if l.startswith('#') and '|' in l: continue                      # header row
        if l.lower().startswith('top td scorer') and last is not None:
            p = [x.strip() for x in l.split(':', 1)[1].split('|')]
            last['td'] = [p[0], clean_odds(p[1]) if len(p) > 1 else '']; last['tdLabel'] = 'Top TD Scorer'; continue
        pm = re.match(r'^(suggested top touchdown|proposed 2\s*[-–]\s*3 leg bet|proposed moonshot)\s*:\s*(.*)$', l, re.I)
        if pm and last is not None:
            p = [x.strip() for x in pm.group(2).rsplit('|', 1)]
            val = [p[0], clean_odds(p[1]) if len(p) > 1 and re.search(r'\d', p[1]) else (p[1] if len(p) > 1 else '')]
            if re.match(r'^\s*(n/?a|none)\s*$', p[0], re.I): continue
            key = pm.group(1).lower()
            if key.startswith('suggested'): last['td'] = val; last['tdLabel'] = 'Suggested Top Touchdown'
            elif 'moonshot' in key: last['moon'] = val
            else: last['parlay'] = val
            continue
        if re.match(r'^top \d+ props\s*:', l, re.I) and last is not None:
            body = l.split(':', 1)[1]
            props = []
            for chunk in re.split(r'\s*·\s*(?=\d+\.)', body):
                chunk = re.sub(r'^\s*\d+\.\s*', '', chunk).strip()
                if not chunk: continue
                p = [x.strip() for x in chunk.split('|')]
                props.append([p[0], clean_odds(p[1]) if len(p) > 1 else ''])
            last['props'] = props; continue
        if '|' in l and re.match(r'^\d+\s*\|', l):
            f = [x.strip() for x in l.split('|')]
            if cur is None: continue
            if cur['k'] == 'g':
                # # | Matchup | Time | Projected | Pick | Odds | Conf | Why [| Injury]
                it = {'tag': tag_for(cur['label'], meta.get('Sport', '')), 'time': f[2], 'match': f[1], 'proj': f[3], 'pick': f[4],
                      'odds': clean_odds(f[5]), 'conf': int(re.sub(r'\D', '', f[6]) or 0), 'why': f[7] if len(f) > 7 else ''}
                if len(f) > 8 and f[8] and f[8].lower() != 'none': it['inj'] = f[8]
                if not re.search(r'\d:\d\d|TBD|TBA', f[2], re.I):
                    it['tag'] = re.sub(r'·\s*(\d)\b(?!\s*Rds)', r'· \1 Rds', f[2]).strip()
                    it['time'] = ('Sat ' if meta.get('Sport', '').upper() == 'UFC' else '') + meta.get('_time', '')
            else:
                # # | Player or Team | Team/Matchup | Pick | Odds | Conf | Why | Injury
                it = {'name': f[1], 'team': f[2], 'mk': f[3], 'odds': clean_odds(f[4]), 'conf': int(re.sub(r'\D', '', f[5]) or 0),
                      'why': f[6] if len(f) > 6 else ''}
                if len(f) > 7 and f[7] and f[7].lower() != 'none': it['inj'] = f[7]
            cur['items'].append(it); last = it; continue
        hm = re.match(r'^(.{3,40}?)\s+[—–-]\s+(.*)$', l) if '|' not in l else None
        if hm and (hm.group(1) in SLUG or hm.group(1) in GAME_CATS):
            t = re.search(r'(\d{1,2}:\d{2}\s*[AP]M)', hm.group(2)); meta['_time'] = t.group(1) if t else ''
            l = hm.group(1)
        fm = re.match(r'^(best method bet|top \d+ props)\s*·\s*fights?\s*(\d+)\s*:\s*(.*)$', l, re.I)
        if fm:
            n = int(fm.group(2)); body = fm.group(3); tgt = None
            for c in cats:
                if c['k'] == 'g' and len(c['items']) >= n: tgt = c['items'][n - 1]; break
            if tgt is not None and not re.match(r'^\s*n/?a', body, re.I):
                if fm.group(1).lower().startswith('best'):
                    p2 = [x.strip() for x in body.split('|')]; tgt['td'] = [p2[0], clean_odds(p2[1]) if len(p2) > 1 else '']; tgt['tdLabel'] = 'Best Method Bet'
                else:
                    props = []
                    for chunk in re.split(r'\s*·\s*(?=\d+\.)', body):
                        chunk = re.sub(r'^\s*\d+\.\s*', '', chunk).strip()
                        if chunk: p2 = [x.strip() for x in chunk.split('|')]; props.append([p2[0], clean_odds(p2[1]) if len(p2) > 1 else ''])
                    tgt['props'] = props
            continue
        if re.match(r'^(best method bet|top \d+ props|top parlay favorites)\b.*:\s*(n/?a|none)\b', l, re.I): continue
        if '|' not in l and len(l) < 60 and not l.lower().startswith(('categories', 'player/team rows', 'rows:')):
            label = re.sub(r'\s*\(.*?\)\s*$', '', l.rstrip(':'))
            cur = {'v': SLUG.get(label, re.sub(r'\W+', '', label.lower())[:10]), 'label': label, 'k': 'g' if label in GAME_CATS else 'p', 'items': []}
            cats.append(cur); last = None
    cats = [c for c in cats if c['items']]
    for c in cats:   # early leans: shown on the site with what to watch, never graded or counted
        if 'lean' in c['label'].lower():
            c['v'] = 'lean'
            for it in c['items']:
                it['lean'] = True
                if it.get('inj'): it['watch'] = it.pop('inj')
    return meta, cats

def tag_for(label, sport):
    return {'Top Moneylines': 'Moneyline', 'Primetime Games': 'Primetime', 'Top Games': 'Game Pick', 'Main Card Picks': 'Main Card'}.get(label, label)

def key_of(it):
    mk = re.sub(r'\s*\([a-z]{1,3}-?\d+\)', '', (it.get('mk') or it.get('pick') or '').lower())   # drop pick ids like (P-069)
    side = 'o' if 'over' in mk else 'u' if 'under' in mk else ''
    nums = ' '.join(re.findall(r'[+-]?\d+(?:\.\d+)?', mk))
    words = ' '.join(w for w in norm(mk) if w not in ('over', 'under', 'team', 'total', 'points', 'point', 'goals') and not re.match(r'^\d', w))
    who = ' '.join(norm(it.get('name') or it.get('match') or ''))
    return f"{who}|{side}|{nums}|{'' if side else words}" 

def cmd_load(path):
    text = open(path).read()
    meta, cats = parse(text)
    sport = meta.get('Sport', '').upper().replace('NCAAF', 'CFB').replace('COLLEGE FOOTBALL', 'CFB')
    sport = {'NCAAB': 'CBB', 'NCAAM': 'CBB', 'COLLEGE BASKETBALL': 'CBB', "MEN'S COLLEGE BASKETBALL": 'CBB', 'MENS COLLEGE BASKETBALL': 'CBB'}.get(sport, sport)
    h, m, d = load()
    if sport not in d['sports']: raise SystemExit('unknown sport ' + sport)
    S = d['sports'][sport]
    changes = meta.get('Changes', '') or ''
    pulled_txt = changes.lower() if re.search(r'pull|cancel|scratch|off the board', changes, re.I) else ''
    same = meta.get('Slate') and meta.get('Slate').strip().lower() == (S.get('slate') or '').strip().lower() and S['cats']
    if same:
        newkeys = {key_of(it) for c in cats for it in c['items']}
        for old in S['cats']:
            keep = []
            for it in old['items']:
                if key_of(it) in newkeys or it.get('lean'): continue   # leans are replaced by each new post
                if not it.get('res'):   # Tyler Dec 12: a new post fully replaces the open picks; only graded picks carry over
                    continue
                keep.append(it)
            if keep:
                tgt = next((c for c in cats if c['label'] == old['label']), None)
                if tgt: tgt['items'] = keep + tgt['items']
                else: cats.append({**{k: v for k, v in old.items() if k != 'items'}, 'items': keep})
    elif S['cats'] and any(not it.get('res') for c in S['cats'] for it in c['items']):
        print('WARNING: replacing a different slate that still has ungraded picks:', S.get('slate'))
    # the same game pick listed in two game sections (e.g. Top Moneylines and Every Game Sides) counts once
    seen = set()
    for c in cats:
        if c['k'] != 'g': continue
        out = []
        for it in c['items']:
            k2 = ' '.join(norm(it.get('match', ''))) + '|' + ' '.join(norm(re.sub(r'\(spread\)', '', it.get('pick', ''), flags=re.I)))
            if k2 in seen and not it.get('res'): continue
            seen.add(k2); out.append(it)
        c['items'] = out
    cats = [c for c in cats if c['items']]
    for c in cats: c['label'] = re.sub(r'\s*\(.*?\)\s*$', '', c['label'])   # "Top Moneylines (also for spreads)" -> "Top Moneylines"
    # the same bet listed as a game card and as a player/total row counts once (keep the game card)
    gkeys = {' '.join(norm(it.get('match', ''))) + '|' + ' '.join(norm(it.get('pick', ''))) for c in cats if c['k'] == 'g' for it in c['items']}
    for c in cats:
        if c['k'] == 'p':
            c['items'] = [it for it in c['items'] if ' '.join(norm(it.get('team', ''))) + '|' + ' '.join(norm(it.get('mk', ''))) not in gkeys]
    order = {lab: i for i, lab in enumerate(['Top Moneylines', 'Primetime Games', 'Top Games', 'Main Card Picks', 'Prelim Picks', 'Early Prelim Picks'])}
    cats = sorted([c for c in cats if c['items']], key=lambda c: 10 if 'lean' in c['label'].lower() else order.get(c['label'], 9))
    status = meta.get('Status', 'Final')
    note = ('Posted ' + meta['Posted'] + '. ' if meta.get('Posted') else '') + ('' if changes.lower().startswith('none') or not changes else 'Changes: ' + changes)
    S.update(slate=meta.get('Slate', S.get('slate', '')), status=[status, note.strip()], next=meta.get('Next Update', S.get('next', '')), cats=cats)
    if meta.get('Slate'): S['when'] = meta['Slate']
    if sport == 'NFL': print('  kickoffs tagged:', tag_kicks(S))
    if sport in ('NBA', 'NHL', 'CBB'): print('  start times tagged:', tag_day_kicks(sport, S))
    if sport == 'UFC': print('  fight times tagged:', tag_ufc_times(S))
    save(h, m, d)
    print(sport, status, meta.get('Slate'), [(c['label'], len(c['items'])) for c in cats])
    try: cmd_odds()   # Tyler Dec 12: look up real prices the moment picks load, not just at 4:50 PM
    except Exception as e: print('  odds lookup failed:', e)

# ---------------- ESPN grading ----------------
def curl(url):
    r = subprocess.run(['curl', '-s', '--max-time', '25', url], capture_output=True, text=True)
    return json.loads(r.stdout)

def norm(s):
    s = unicodedata.normalize('NFKD', str(s)).encode('ascii', 'ignore').decode().lower()
    return re.sub(r'[^a-z0-9 ]', ' ', s).split()

def events(sport, date):
    sb = curl(f'https://site.api.espn.com/apis/site/v2/sports/{ESPN[sport]}/scoreboard?dates={date}' + ('&groups=80&limit=300' if sport == 'CFB' else '&groups=50&limit=400' if sport == 'CBB' else ''))
    out = []
    for e in sb.get('events', []):
        c = e['competitions'][0]
        teams = []
        for t in c['competitors']:
            T = t['team']
            keys = {T.get('abbreviation', '').upper()}
            keys |= {ALIAS.get(T.get('abbreviation', '').upper(), '')}
            keys |= {k for k, v in ALIAS.items() if v == T.get('abbreviation', '').upper()}   # chat writes LAK, ESPN says LA
            words = set(norm(T.get('displayName', '')) + norm(T.get('shortDisplayName', '')) + norm(T.get('name', '')) + norm(T.get('location', '')))
            teams.append({'abbr': T.get('abbreviation', ''), 'keys': {k for k in keys if k}, 'words': words, 'nick': ' '.join(norm(T.get('name', '') or T.get('shortDisplayName', ''))), 'loc': ' '.join(norm(T.get('location', ''))),
                          'name': T.get('shortDisplayName') or T.get('name'), 'score': int(t.get('score') or 0), 'home': t['homeAway'] == 'home'})
        A = [t['abbr'] for t in teams if not t['home']]; H = [t['abbr'] for t in teams if t['home']]
        out.append({'date': e.get('date', ''), 'gm': (A[0] if A else '') + ' @ ' + (H[0] if H else ''), 'id': e['id'], 'final': e['status']['type'].get('completed', False), 'teams': teams, 'ot': e['status'].get('period', 0) > (3 if sport == 'NHL' else 4)})
    return out

def team_hits(text, t):
    toks = re.findall(r"[A-Za-z0-9.']+", text)
    up = {x.upper() for x in toks}
    if up & t['keys']: return True
    low = set(norm(text))
    nick = t['nick'].split()
    if nick and all(w in low for w in nick): return True
    loc = t.get('loc', '').split()
    return bool(loc) and ' '.join(loc) in ' '.join(norm(text))

def find_event(evs, text):
    best = None
    for ev in evs:
        n = sum(team_hits(text, t) for t in ev['teams'])
        if n == 2: return ev
        if n == 1 and best is None: best = ev
    return best

def which_team(ev, text):
    hits = [t for t in ev['teams'] if team_hits(text, t)]
    if len(hits) == 2:   # e.g. both teams share a city; prefer a nickname match
        hits = [t for t in hits if t['nick'] and all(w in norm(text) for w in t['nick'].split())] or hits
    return hits[0] if len(hits) == 1 else None

_box = {}
_gstart = {}   # event id -> names of the goalie each team started (ESPN lists the starter first)
def box(sport, eid):
    if eid not in _box:
        s = curl(f'https://site.api.espn.com/apis/site/v2/sports/{ESPN[sport]}/summary?event={eid}')
        players = {}
        _gstart[eid] = []
        for tm in s.get('boxscore', {}).get('players', []):
            for g in tm.get('statistics', []):
                keys = g.get('keys') or []
                if g.get('name') == 'goalies':
                    played = [a for a in g.get('athletes', []) if not a.get('didNotPlay') and a.get('stats')]
                    if played: _gstart[eid].append(' '.join(norm(played[0]['athlete']['displayName'])))
                for a in g.get('athletes', []):
                    nm = ' '.join(norm(a['athlete']['displayName']))
                    rec = players.setdefault(nm, {'_team': tm['team']['abbreviation'], '_dnp': bool(a.get('didNotPlay'))})
                    for k, v in zip(keys, a.get('stats', [])):
                        rec[(g.get('name') or '') + ':' + k] = v
                        rec.setdefault(k, v)
        _box[eid] = players
    return _box[eid]

def num(v):
    try: return float(str(v).split('-')[0].split('/')[0])
    except: return None

def find_player(pl, name):
    want = norm(name)
    for nm, rec in pl.items():
        if nm.split() == want: return nm, rec
    for nm, rec in pl.items():   # last name + first initial
        p = nm.split()
        if p and want and p[-1] == want[-1] and p[0][0] == want[0][0]: return nm, rec
    return None, None

def line_of(s):
    m = re.search(r'(over|under)\s+(\d+(?:\.\d+)?)', s, re.I)
    return (m.group(1).lower(), float(m.group(2))) if m else (None, None)

def ou_res(side, line, val):
    if val is None: return None
    if val == line: return 'P'
    return 'W' if (val > line) == (side == 'over') else 'L'

def grade_item(sport, evs, it, cat):
    """returns (res, actual) or (None, reason)"""
    text = (it.get('match') or '') + ' ' + (it.get('team') or '') + ' ' + (it.get('name') or '')
    ev = find_event(evs, text)
    if not ev: return None, 'game not found'
    if not ev['final']: return None, 'game not final'
    cx = cancel_hit(sport, ev, it)
    if cx: return 'P', cx
    A, H = [t for t in ev['teams'] if not t['home']][0], [t for t in ev['teams'] if t['home']][0]
    tot = A['score'] + H['score']
    sc = f"{max(A, H, key=lambda t: t['score'])['name']} {max(A['score'], H['score'])}, {min(A, H, key=lambda t: t['score'])['name']} {min(A['score'], H['score'])}" + (' (OT)' if ev['ot'] and sport == 'NHL' else '')
    mk = it.get('mk') or it.get('pick') or ''
    low = mk.lower()
    # ---- team / game markets ----
    if cat['k'] == 'g' or it.get('name') in (None, '') or re.search(r'@| at | vs ', it.get('name', '')) or 'team total' in low or re.match(r'^[a-z .]+ (over|under) \d', low) and not find_player(box(sport, ev['id']), it.get('name', ''))[0]:
        if 'team total' in low or ('points' in low and ('over' in low or 'under' in low) and cat['label'].startswith('Top 3 Team')) or cat['label'].startswith('Top 3 Team'):
            t = which_team(ev, it.get('name', '') + ' ' + mk) or which_team(ev, it.get('name', ''))
            side, ln = line_of(mk)
            if not t or side is None: return None, 'team total unclear'
            unit = {'NHL': 'Goal', 'NBA': 'Point', 'NFL': 'Point', 'CFB': 'Point', 'CBB': 'Point'}[sport]
            return ou_res(side, ln, t['score']), f"{t['score']} {unit}{'' if t['score'] == 1 else 's'}"
        side, ln = line_of(mk)
        if side:
            return ou_res(side, ln, tot), f'{sc} ({tot})'
        m = re.search(r'([+-]\d+(?:\.\d+)?)\s*(?:\(|$)', mk)
        pickteam = which_team(ev, re.sub(r'(ml|moneyline|[+-]\d.*)$', '', mk, flags=re.I))
        if not pickteam: return None, 'pick team unclear'
        opp = [t for t in ev['teams'] if t is not pickteam][0]
        diff = pickteam['score'] - opp['score']
        if re.search(r'\b(ml|moneyline)\b', low) or not m:
            return ('W' if diff > 0 else 'L'), sc
        sp = float(m.group(1)); v = diff + sp
        return ('P' if v == 0 else 'W' if v > 0 else 'L'), sc
    # ---- player markets ----
    pl = box(sport, ev['id'])
    nm, rec = find_player(pl, it['name'])
    if not rec or rec.get('_dnp'):
        return 'P', 'Did Not Play · Void'
    def g(*keys):
        for k in keys:
            if k in rec: return num(rec[k])
        return None
    side, ln = line_of(mk)
    if sport == 'NHL':
        goals, ast, shots, saves = g('goals'), g('assists'), g('shotsTotal'), g('goalies:saves', 'saves')
        if 'save' in low:
            if 'goalies:saves' not in rec: return 'P', 'Did Not Start · Void'
            return ou_res(side, ln, saves), f'{int(saves)} Saves'
        if 'anytime goal' in low: return ('W' if goals and goals >= 1 else 'L'), f"{int(goals or 0)} Goal{'' if goals == 1 else 's'}"
        if 'sog' in low or 'shot' in low: return ou_res(side, ln, shots), f"{int(shots or 0)} Shot{'' if shots == 1 else 's'}"
        if 'point' in low:
            p = (goals or 0) + (ast or 0); return ou_res(side, ln, p), f"{int(p)} Point{'' if p == 1 else 's'}"
    if sport in ('NBA', 'CBB'):
        for word, key, lab in (('rebound', 'rebounds', 'Reb'), ('assist', 'assists', 'Ast'), ('point', 'points', 'Pts'), ('three', 'threePointFieldGoalsMade-threePointFieldGoalsAttempted', '3PM')):
            if word in low:
                v = g(key); return ou_res(side, ln, v), f'{int(v or 0)} {lab}'
    if sport in ('NFL', 'CFB'):
        if 'anytime td' in low:
            tds = sum(num(rec.get(k)) or 0 for k in ('rushing:rushingTouchdowns', 'receiving:receivingTouchdowns', 'kickReturns:kickReturnTouchdowns', 'puntReturns:puntReturnTouchdowns'))
            return ('W' if tds >= 1 else 'L'), f"{int(tds)} TD"
        if 'interception' in low:
            v = num(rec.get('passing:interceptions')); return ('W' if (v or 0) >= 1 else 'L'), f'{int(v or 0)} INT'
        if 'pass td' in low or 'passing td' in low:
            v = num(rec.get('passing:passingTouchdowns')) or 0
            need = int(re.search(r'(\d+)\+', mk).group(1)) if re.search(r'(\d+)\+', mk) else ln
            return (('W' if v >= need else 'L') if side is None else ou_res(side, ln, v)), f'{int(v)} Pass TD'
        for word, key, lab in (('receiving yard', 'receiving:receivingYards', 'Rec Yds'), ('rushing yard', 'rushing:rushingYards', 'Rush Yds'),
                               ('passing yard', 'passing:passingYards', 'Pass Yds'), ('reception', 'receiving:receptions', 'Rec')):
            if word in low:
                v = num(rec.get(key)); return ou_res(side, ln, v), f'{int(v or 0)} {lab}'
    return None, 'market not recognised: ' + mk

CANCEL = re.compile(r"cancel if ([A-Z][\w.'-]*(?:\s+[A-Z][\w.'-]*){0,3})(?:\s*\([A-Z]{2,4}\))?\s+(does not|doesn't|do not|don't|is not|isn't)\s+(start|play|starting|playing)", re.I)

def cancel_hit(sport, ev, it):
    """A chat's cancel rule ('Cancel if Sorokin does not start') checked against the box score. Returns a void note or None."""
    txt = ' '.join(str(it.get(k) or '') for k in ('why', 'inj', 'proj'))
    for m in CANCEL.finditer(txt):
        who = norm(m.group(1)); verb = m.group(3).lower()
        if not who: continue
        pl = box(sport, ev['id'])
        last = who[-1]
        if sport == 'NHL' and verb.startswith('start'):
            starters = _gstart.get(ev['id']) or []
            if not starters: return None            # no goalie data yet: leave it to a normal grade
            if not any(s.split()[-1] == last for s in starters):
                return f"Void: {m.group(1).strip()} did not start"
        else:
            nm, rec = find_player(pl, m.group(1))
            if pl and (not rec or rec.get('_dnp')):
                return f"Void: {m.group(1).strip()} did not play"
    return None

def grade_list(sport, evs, cats):
    todo = []
    for c in cats:
        for it in c['items']:
            if it.get('lean'): continue   # early leans are never graded
            if it.get('res') in ('W', 'L', 'P') and it.get('_auto') is None and it.get('actual'): continue
            r, a = grade_item(sport, evs, it, c)
            if r:
                it['res'], it['actual'] = r, a
                # game-card props: grade TD scorer / props into a short note only (not counted)
            else:
                todo.append((c['label'], it.get('name') or it.get('pick'), a))
    return todo

def cmd_grade(sport, date=None, hist_date=None):
    h, m, d = load()
    if hist_date:
        S = next(x for x in d['history'] if x['sport'] == sport and x['date'] == hist_date)
    else:
        S = d['sports'][sport]
    if not date:
        date = (hist_date or d['today']).replace('-', '')
    evs = [ev for dt in date.split(',') for ev in events(sport, dt)]
    # include next day too (late games listed under next UTC day for some feeds)
    todo = grade_list(sport, evs, S['cats'])
    save(h, m, d)
    rec = summary(S['cats'])
    print(sport, date, rec)
    for t in todo: print('  NEEDS MANUAL:', t)

def slate_dates(S):
    """YYYYMMDD dates to check: the slate's own date, else yesterday + today (ET) for week-long slates like NFL."""
    for t in (S.get('slate'), S.get('when')):
        m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', str(t or ''))
        if m:
            yr = int(m.group(3)); yr += 2000 if yr < 100 else 0
            return [f'{yr:04d}{int(m.group(1)):02d}{int(m.group(2)):02d}']
    n = now_et()
    return [f'{n - datetime.timedelta(days=1):%Y%m%d}', f'{n:%Y%m%d}']

def cmd_live():
    h, m, d = load()
    before = json.dumps(d['sports'], sort_keys=True)
    for sport in ESPN:
        S = d['sports'].get(sport)
        if not S or not any(not it.get('res') for c in S.get('cats', []) for it in c['items']): continue
        try:
            evs = [ev for dt in slate_dates(S) for ev in events(sport, dt)]
            grade_list(sport, evs, S['cats'])
        except Exception as e:
            print(sport, 'skipped:', e); continue
        left = sum(1 for c in S['cats'] for it in c['items'] if not it.get('res'))
        print(sport, summary(S['cats']), f'{left} still open')
    if json.dumps(d['sports'], sort_keys=True) != before:
        save(h, m, d); print('saved')
    else:
        print('no new grades')

def profit(o):
    o = str(o).replace('−', '-')
    try: n = int(re.search(r'[+-]?\d+', o).group(0))
    except: n = -110
    return n / 100 if n > 0 else 100 / -n

def summary(cats):
    w = l = p = 0; u = 0.0
    for c in cats:
        for it in c['items']:
            r = it.get('res')
            if r == 'W': w += 1; u += profit(it['odds'])
            elif r == 'L': l += 1; u -= 1
            elif r == 'P': p += 1
    return f'{w}-{l}-{p} {u:+.2f}u'

def cmd_roll(sport, hist_date, label=None):
    h, m, d = load()
    S = d['sports'][sport]
    graded = []
    for c in S['cats']:
        items = [i for i in c['items'] if i.get('res')]
        if items: graded.append({**{k: v for k, v in c.items() if k != 'items'}, 'items': items})
    left = sum(1 for c in S['cats'] for i in c['items'] if not i.get('res'))
    if not graded and left:
        print(f'nothing to roll for {sport}: {left} open picks on {S.get("slate")} (newer slate already loaded), left as is'); return
    if left: print(f'WARNING: {left} ungraded items left out of history')
    if graded:
        d['history'] = [x for x in d['history'] if not (x['sport'] == sport and x['date'] == hist_date and x['slate'] == (label or S['slate']))]
        d['history'].append({'sport': sport, 'slate': label or S['slate'], 'date': hist_date, 'cats': graded})
    S['cats'] = []
    S['status'] = ['Pending', 'Yesterday is graded. Today\'s picks post as soon as the chat posts them.']
    save(h, m, d)
    print('rolled', sport, label or S['slate'], summary(graded))

def cmd_pending(sport, slate, when, nxt, note=''):
    h, m, d = load()
    d['sports'][sport].update(slate=slate, when=when, next=nxt, status=['Pending', note or 'Picks post as soon as the chat posts them.'], cats=[])
    save(h, m, d)

def cmd_void(sport, text, reason):
    h, m, d = load(); n = 0
    for c in d['sports'][sport]['cats']:
        for it in c['items']:
            if text.lower() in ((it.get('name') or '') + ' ' + (it.get('mk') or '') + ' ' + (it.get('pick') or '') + ' ' + (it.get('match') or '')).lower():
                it['res'] = 'P'; it['actual'] = 'Void: ' + reason + ((' · ' + it['actual']) if it.get('actual') and not it['actual'].startswith('Void') else ''); n += 1
    save(h, m, d); print('voided', n)

def slate_ymd(S):
    m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', S.get('slate') or '') or re.search(r'([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})', S.get('slate') or '')
    if not m: return None
    if m.group(1).isdigit(): mo, da, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else: mo, da, yr = MON.get(m.group(1).lower()), int(m.group(2)), int(m.group(3))
    if not mo: return None
    yr += 2000 if yr < 100 else 0
    return f'{yr}{mo:02d}{da:02d}'

def cmd_check(fix=True):
    """Schedule check (Tyler Dec 10): every open NBA/NHL pick's game must be on that slate date's real ESPN schedule,
    and every NFL pick must match a game of that week. Picks that fail are dropped (and printed). Run before every publish."""
    h, m, d = load(); bad = []
    for sport in ('NBA', 'NHL', 'NFL', 'CBB'):
        S = d['sports'].get(sport)
        if not S or not S.get('cats'): continue
        if sport == 'NFL':
            evs = nfl_week_events(S.get('slate') or '', now_et().year if now_et().month >= 3 else now_et().year - 1)
        else:
            ymd = slate_ymd(S)
            if not ymd: print(sport, 'slate has no date:', S.get('slate')); continue
            try: evs = events(sport, ymd)
            except Exception as e: print(sport, 'schedule lookup failed, nothing dropped:', e); continue
        if not evs: print(sport, 'no games found on the schedule for', S.get('slate'), '- nothing dropped, check by hand'); continue
        for c in S['cats']:
            keep = []
            for it in c['items']:
                if it.get('res'): keep.append(it); continue
                text = ' '.join(str(it.get(f) or '') for f in ('gm', 'match', 'team', 'name', 'pick'))
                pair = re.split(r'\s+(?:@|at|vs\.?|v)\s+', it.get('match') or '', flags=re.I) if it.get('match') else []
                if len(pair) == 2:   # head-to-head pick: BOTH teams must be in the same real game
                    ok = any(any(team_hits(pair[0], t) for t in ev['teams']) and any(team_hits(pair[1], t) for t in ev['teams']) for ev in evs)
                else: ok = bool(find_event(evs, text))
                if ok: keep.append(it)
                else: bad.append(f"{sport}: {it.get('pick') or it.get('name')} ({it.get('match') or it.get('team')}) is not on the {S.get('slate')} schedule")
            if fix: c['items'] = keep
        if fix: S['cats'] = [c for c in S['cats'] if c['items']]
    if fix and bad: save(h, m, d)
    for b in bad: print('DROPPED ' + b if fix else 'NOT ON SCHEDULE ' + b)
    if not bad: print('schedule check OK: every open pick is on its day\'s real schedule')

def cmd_drop(sport, text):
    h, m, d = load(); n = 0
    for c in d['sports'][sport]['cats']:
        k = len(c['items']); c['items'] = [it for it in c['items'] if text.lower() not in ((it.get('name') or '') + ' ' + (it.get('mk') or '') + ' ' + (it.get('pick') or '')).lower()]; n += k - len(c['items'])
    d['sports'][sport]['cats'] = [c for c in d['sports'][sport]['cats'] if c['items']]
    save(h, m, d); print('dropped', n)

def cmd_day(today, posted):
    h, m, d = load(); d['today'] = today; d['posted'] = posted; save(h, m, d)

def cmd_show(sport=None):
    _, _, d = load()
    for k, S in d['sports'].items():
        if sport and k != sport: continue
        print(f"== {k} {S.get('slate')} [{S['status'][0]}] next: {S.get('next')}")
        for c in S['cats']:
            for it in c['items']:
                print(f"   {c['label'][:18]:18} {(it.get('name') or it.get('match'))[:24]:24} {(it.get('mk') or it.get('pick'))[:26]:26} {it['odds']:>5} {it.get('res', '')} {it.get('actual', '')}")

# ---------------- NFL kickoff tags (front-end groups by TNF / Sun 1 PM / Sun 4 PM / SNF / MNF and by game) ----------------
def nfl_week_events(slate, year):
    m = re.search(r'week\s*(\d+)', slate or '', re.I)
    if not m: return []
    try: sb = curl(f'https://site.api.espn.com/apis/site/v2/sports/football/nfl/scoreboard?seasontype=2&week={m.group(1)}&dates={year}')
    except Exception: return []
    out = []
    for e in sb.get('events', []):
        c = e['competitions'][0]; teams = []
        for t in c['competitors']:
            T = t['team']; ab = T.get('abbreviation', '').upper()
            keys = {ab, ALIAS.get(ab, '')} | {k for k, v in ALIAS.items() if v == ab}
            teams.append({'abbr': ab, 'keys': {k for k in keys if k}, 'nick': ' '.join(norm(T.get('name', ''))), 'loc': ' '.join(norm(T.get('location', ''))), 'home': t['homeAway'] == 'home'})
        A = [t for t in teams if not t['home']][0]['abbr']; H = [t for t in teams if t['home']][0]['abbr']
        out.append({'id': e['id'], 'date': e['date'], 'gm': f'{A} @ {H}', 'teams': teams})
    return out

ROSTERS = {}
def nfl_roster(abbr):
    if abbr not in ROSTERS:
        names = {}
        try:
            r = curl(f'https://site.api.espn.com/apis/site/v2/sports/football/nfl/teams/{abbr.lower()}/roster')
            for g in r.get('athletes', []):
                for a in g.get('items', []): names[' '.join(norm(a.get('displayName', '')))] = abbr
        except Exception: pass
        ROSTERS[abbr] = names
    return ROSTERS[abbr]

ESPN_PATH = {'NBA': 'basketball/nba', 'NHL': 'hockey/nhl', 'NFL': 'football/nfl'}
ESPN_AB = {'NBA': {'GS': 'GSW', 'NY': 'NYK', 'UTAH': 'UTA', 'WSH': 'WAS', 'SA': 'SAS', 'NO': 'NOP', 'PHO': 'PHX', 'BRK': 'BKN'},
           'NHL': {'NJ': 'NJD', 'TB': 'TBL', 'LA': 'LAK', 'SJ': 'SJS', 'UTAH': 'UTA', 'WSH': 'WSH', 'MON': 'MTL'}}

def roster(sport, abbr):
    """Normalized player names on a team's current ESPN roster (cached)."""
    key = sport + ':' + abbr
    if key not in ROSTERS:
        names = set()
        try:
            r = curl(f'https://site.api.espn.com/apis/site/v2/sports/{ESPN_PATH[sport]}/teams/{abbr.lower()}/roster')
            for g in r.get('athletes', []):
                for a in (g.get('items') or [g]): names.add(' '.join(norm(a.get('displayName', ''))))
        except Exception: pass
        ROSTERS[key] = names
    return ROSTERS[key]

def player_team(sport, gm, name):
    """The team (site abbreviation) in game 'AAA @ BBB' whose roster has this player, or None."""
    who = ' '.join(norm(name or ''))
    if not who: return None
    for ab in gm.split(' @ '):
        if who in roster(sport, ab): return ESPN_AB.get(sport, {}).get(ab, ab)
    return None

def tag_kicks(S, year=None):
    """Attach kick (ISO UTC), gm ('BUF @ GB') and gid to every NFL item it can match. Returns count tagged."""
    year = year or now_et().year if now_et().month >= 3 else (year or now_et().year - 1)
    evs = nfl_week_events(S.get('slate') or S.get('label') or '', year)
    if not evs: return 0
    n = 0
    for c in S.get('cats', []):
        for it in c['items']:
            text = ' '.join(str(it.get(f) or '') for f in ('match', 'team', 'name', 'mk', 'pick'))
            ev = find_event(evs, (it.get('match') or it.get('team') or '') + ' ') or find_event(evs, text)
            if ev:
                it['kick'], it['gm'], it['gid'] = ev['date'], ev['gm'], ev['id']; n += 1
                if c['k'] == 'p' and it.get('name') and not re.search(r'\s(@|at|vs)\s|-', it['name']) and not re.search(r'\b(over|under)\b', it.get('mk') or '', re.I) or (c['k'] == 'p' and it.get('lean')):
                    who = ' '.join(norm(it.get('name') or ''))
                    for ab in ev['gm'].split(' @ '):
                        if who in nfl_roster(ab): it['team'] = ab; break
    return n

def tag_ufc_times(S):
    """Estimated walkout time per fight from ESPN's bout order: each segment starts at its listed time,
    then 25 min per 3-round fight and 35 min per 5-round fight before it. Returns count tagged."""
    m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', S.get('slate') or '')
    if not m: return 0
    yr = int(m.group(3)); yr += 2000 if yr < 100 else 0
    try: sb = curl(f'https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard?dates={yr}{int(m.group(1)):02d}{int(m.group(2)):02d}')
    except Exception: return 0
    from zoneinfo import ZoneInfo
    bouts = []
    for e in sb.get('events', []):
        seg_t = {}
        for c in e['competitions']:
            start = datetime.datetime.strptime(c['date'], '%Y-%m-%dT%H:%MZ').replace(tzinfo=datetime.timezone.utc)
            off = seg_t.get(c['date'], 0)
            est = (start + datetime.timedelta(minutes=off)).astimezone(ZoneInfo('America/New_York'))
            rounds = (c.get('format') or {}).get('regulation', {}).get('periods') or 3
            seg_t[c['date']] = off + (35 if rounds >= 5 else 25)
            mins = 5 * round(est.minute / 5); est = est.replace(minute=0) + datetime.timedelta(minutes=mins)
            last = [norm(x['athlete']['displayName'])[-1] for x in c['competitors'] if norm(x['athlete']['displayName'])]
            bouts.append((last, est.strftime('%a ') + est.strftime('%I:%M %p').lstrip('0') + ' (est.)'))
    n = 0
    for c in S.get('cats', []):
        for it in c['items']:
            words = set(norm((it.get('match') or '') + ' ' + (it.get('name') or '')))
            for last, t in bouts:
                if len(last) == 2 and all(w in words for w in last):
                    it['time'] = t; n += 1; break
    return n

def tag_day_kicks(sport, S):
    """NBA/NHL: attach kick (start time), gm ('NYI @ CAR') and gid to every pick whose game is on the slate date."""
    ymd = slate_ymd(S)
    if not ymd: return 0
    try: evs = events(sport, ymd)
    except Exception: return 0
    n = 0
    for c in S.get('cats', []):
        for it in c['items']:
            pair = re.split(r'\s+(?:@|at|vs\.?|v)\s+', it.get('match') or '', flags=re.I) if it.get('match') else []
            ev = None
            if len(pair) == 2:
                ev = next((e for e in evs if any(team_hits(pair[0], t) for t in e['teams']) and any(team_hits(pair[1], t) for t in e['teams'])), None)
            if not ev: ev = find_event(evs, ' '.join(str(it.get(f) or '') for f in ('match', 'team', 'name')))
            if ev and ev.get('date'):
                it['kick'], it['gm'], it['gid'] = ev['date'], ev['gm'], ev['id']; n += 1
                # Tyler Dec 12: a player's team comes from the real roster, never from the matchup order
                if c['k'] == 'p' and it.get('name') and not re.search(r'\s(@|at|vs)\s|-', it['name']) and not re.search(r'\bteam\b', (it.get('mk') or '') + ' ' + c.get('label', ''), re.I):
                    tm = player_team(sport, ev['gm'], it['name'])
                    if tm: it['team'] = tm
                    else: print('  team not confirmed on either roster:', it['name'], ev['gm'])
    return n

def cmd_kick():
    h, m, d = load(); n = tag_kicks(d['sports']['NFL']); print('NBA/NHL start times:', tag_day_kicks('NBA', d['sports']['NBA']), tag_day_kicks('NHL', d['sports']['NHL'])); print('UFC fight times:', tag_ufc_times(d['sports']['UFC']))
    for e in d.get('history', []):
        if e['sport'] == 'NFL': n += tag_kicks(e)
    save(h, m, d); print('tagged', n, 'NFL picks with their game')

# ---------------- real sportsbook prices for N/A props (The Odds API; key lives only in the private Tools bundle) ----------------
ODDS_SPORT = {'NBA': 'basketball_nba', 'NHL': 'icehockey_nhl', 'NFL': 'americanfootball_nfl', 'CBB': 'basketball_ncaab'}
BOOKS = [('draftkings', 'DK'), ('fanduel', 'FD'), ('hardrockbet', 'HR')]

def prop_market(sport, cat, it):
    t = ((it.get('mk') or '') + ' ' + (cat.get('label') or '')).lower()
    if 'team' in t and re.search(r'\b(over|under)\b', t): return 'team_totals'
    if sport == 'NFL':
        alt = bool(re.search(r'\d\+', t))
        two = lambda b: [b + '_alternate', b] if alt else [b]
        if 'anytime' in t and 'td' in t: return 'player_anytime_td'
        if 'pass td' in t or 'passing td' in t: return 'player_pass_tds'
        if 'int' in t and 'qb' in t: return 'player_pass_interceptions'
        if 'rush' in t and ('rec' in t) and 'yard' in t: return two('player_rush_reception_yds')
        if 'rec' in t and 'yard' in t: return two('player_reception_yds')
        if 'rush' in t and 'yard' in t: return two('player_rush_yds')
        if 'pass' in t and 'yard' in t: return two('player_pass_yds')
        if 'reception' in t or 'catches' in t: return two('player_receptions')
        return None
    both = lambda b: [b, b + '_alternate']   # main line + the books' alternate lines (e.g. NHL 1+ point lives only there)
    if sport == 'NHL':
        if 'anytime' in t or 'goal scorer' in t: return 'player_goal_scorer_anytime'
        if 'shot' in t: return both('player_shots_on_goal')
        if 'assist' in t: return both('player_assists')
        if 'point' in t: return both('player_points')
        return None
    if 'rebound' in t and 'assist' in t and 'point' in t: return both('player_points_rebounds_assists')
    for w, mk in (('three', 'player_threes'), ('3-pointer', 'player_threes'), ('rebound', 'player_rebounds'), ('assist', 'player_assists'), ('point', 'player_points')):
        if w in t: return both(mk)
    return None

def match_price(books, mk, it):
    """Return (price, book tag) for the pick's exact player, side and line, DK first, then FD, then Hard Rock."""
    who = norm(it.get('name') or ''); side, ln = line_of(it.get('mk') or '')
    ms = re.search(r'(\d+(?:\.\d+)?)\+', it.get('mk') or '')
    if side is None and ms and 'anytime' not in (it.get('mk') or '').lower(): side, ln = 'over', float(ms.group(1)) - 0.5   # "40+ yards" = Over 39.5
    mks = mk if isinstance(mk, list) else [mk]
    for bk, tag in BOOKS:
        for mkt in (books.get(bk) or {}).get('markets', []):
            if mkt['key'] not in mks: continue
            for o in mkt.get('outcomes', []):
                if norm(o.get('description') or '') != who and norm(o.get('name') or '') != who: continue
                nm = (o.get('name') or '').lower()
                if side is None:   # anytime goal / TD
                    if nm in ('yes', 'over') or norm(o.get('name') or '') == who:
                        if o.get('point') in (None, 0.5): return int(o['price']), tag
                elif nm == side and o.get('point') == ln: return int(o['price']), tag
    # no book has the exact line: take the closest line on the same side (within 1.5), DK first
    if side is None or ln is None: return None, None
    best = None
    for bk, tag in BOOKS:
        for mkt in (books.get(bk) or {}).get('markets', []):
            if mkt['key'] not in mks: continue
            for o in mkt.get('outcomes', []):
                if norm(o.get('description') or '') != who or (o.get('name') or '').lower() != side or o.get('point') is None: continue
                gap = abs(float(o['point']) - ln)
                if ln >= 10 and gap <= 1.5 and (best is None or gap < best[0]): best = (gap, int(o['price']), tag, float(o['point']))
    return (best[1], best[2], best[3]) if best else (None, None)

def cmd_odds(dry=False):
    keyf = os.path.join(os.path.dirname(STATE), 'secrets', 'odds_key.txt')
    if not os.path.exists(keyf): print('no odds key; skipped'); return
    key = open(keyf).read().strip()
    h, m, d = load(); filled = 0; left = None
    st = json.load(open(STATE))
    if int(st.get('odds_left', 500)) < 60: print('odds API nearly out of free credits this month (' + str(st.get('odds_left')) + ' left); skipped'); return
    for sport, osk in ODDS_SPORT.items():
        S = d['sports'].get(sport)
        if not S: continue
        need = [(c, it) for c in S.get('cats', []) if c['k'] == 'p' for it in c['items']
                if not it.get('res') and not re.search(r'\d', str(it.get('odds') or '')) and prop_market(sport, c, it) and it.get('oddsTry', 0) < 3]
        if not need: continue
        try: evs = curl(f'https://api.the-odds-api.com/v4/sports/{osk}/events?apiKey={key}')   # this call is free
        except Exception as e: print(sport, 'events lookup failed:', e); continue
        if not isinstance(evs, list): print(sport, 'odds api said:', str(evs)[:200]); continue
        espn_teams = [t for ev in nfl_week_events(S.get('slate') or '', now_et().year if now_et().month >= 3 else now_et().year - 1) for t in ev['teams']] if sport == 'NFL' else []
        for day in ({now_et().strftime('%Y%m%d'), (now_et() + datetime.timedelta(days=1)).strftime('%Y%m%d')} if sport != 'NFL' else set()):
            try: espn_teams += [t for ev in events(sport, day) for t in ev['teams']]
            except Exception: pass
        def oteam(nm):
            keys = set()
            for t in espn_teams:
                if team_hits(nm, t): keys |= t['keys']; break
            return {'keys': keys, 'nick': ' '.join(norm(nm)[-1:]), 'loc': ' '.join(norm(nm)[:-1])}
        oevs = [{'id': e['id'], 'teams': [oteam(e.get('away_team', '')), oteam(e.get('home_team', ''))]} for e in evs]
        by_ev = {}
        for c, it in need:
            ev = find_event(oevs, ' '.join(x for x in ((it.get('gm') or '').replace(' @ ', ' '), it.get('team') or '', it.get('match') or '') if x))
            if ev: by_ev.setdefault(ev['id'], []).append((c, it, prop_market(sport, c, it)))
        for eid, rows in by_ev.items():
            mkts = sorted({x for r in rows for x in (r[2] if isinstance(r[2], list) else [r[2]])})
            url = (f'https://api.the-odds-api.com/v4/sports/{osk}/events/{eid}/odds?apiKey={key}'
                   f'&markets={",".join(mkts)}&oddsFormat=american&bookmakers={",".join(b for b, _ in BOOKS)}')
            if dry: print('would fetch', sport, eid, mkts, [r[1].get('name') for r in rows]); continue
            hf = '/tmp/odds_hdr.txt'
            body = subprocess.run(['curl', '-s', '-D', hf, '--max-time', '25', url], capture_output=True, text=True).stdout
            hdr = open(hf).read() if os.path.exists(hf) else ''
            mm = re.search(r'x-requests-remaining:\s*(\S+)', hdr, re.I); left = mm.group(1) if mm else left
            try: data = json.loads(body)
            except Exception: print('bad odds reply for', eid); continue
            books = {b['key']: b for b in data.get('bookmakers', [])} if isinstance(data, dict) else {}
            for c, it, mk in rows:
                if books: it['oddsTry'] = it.get('oddsTry', 0) + 1   # only count a try when the books had this game's markets up
                got = match_price(books, mk, it); pr, tag = got[0], got[1]
                if pr is None: continue
                if len(got) == 3:   # the book's line moved: show today's real line and price, note what was posted
                    newpt = got[2]; newtxt = ('%g' % newpt)
                    it['moved'] = 'Line moved: posted at ' + (it.get('mk') or '') + ', books now have ' + newtxt + '.'
                    it['mk'] = re.sub(r'\d+(?:\.\d+)?', newtxt, it.get('mk') or '', count=1)
                it['odds'] = (f'+{pr}' if pr > 0 else str(pr)) + ' ' + tag; filled += 1
    if not dry:
        save(h, m, d)
        if left: st['odds_left'] = left; json.dump(st, open(STATE, 'w'), indent=1)
    print('filled', filled, 'N/A prices', ('| odds API credits left: ' + left) if left else '')

# ---------------- missed-post alarm ----------------
STATE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'state.json')
MON = {m: i + 1 for i, m in enumerate(['jan', 'feb', 'mar', 'apr', 'may', 'jun', 'jul', 'aug', 'sep', 'oct', 'nov', 'dec'])}

def stamp_dt(txt):
    """Parse a Posted stamp ('Wed 12/9/26 12:45 PM ET', 'Dec 9, 2026 4:30 PM ET') into a datetime (ET); None if unreadable."""
    t = str(txt or '')
    m = re.search(r'(\d{1,2})/(\d{1,2})/(\d{2,4})', t)
    if m: mo, da, yr = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        m = re.search(r'([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})', t)
        if not m or m.group(1).lower() not in MON: return None
        mo, da, yr = MON[m.group(1).lower()], int(m.group(2)), int(m.group(3))
    if yr < 100: yr += 2000
    h = mi = 0
    tm = re.search(r'(\d{1,2}):(\d{2})\s*([AP])M', t, re.I)
    if tm: h = int(tm.group(1)) % 12 + (12 if tm.group(3).upper() == 'P' else 0); mi = int(tm.group(2))
    try: return datetime.datetime(yr, mo, da, h, mi)
    except ValueError: return None

def has_games(sport, day):
    try: return len(curl(f'https://site.api.espn.com/apis/site/v2/sports/{sport}/scoreboard?dates={day}').get('events', [])) > 0
    except Exception: return None          # unknown: do not alarm on a failed lookup

def late_list(now, st, ignore_done=False):
    loaded = st.get('loaded', {}); done = [] if ignore_done else st.get('alerted', [])
    day = now.replace(hour=0, minute=0); ymd = now.strftime('%Y%m%d'); wd = now.weekday()      # Mon=0
    at = lambda h, m=0: day.replace(hour=h, minute=m)
    last = {k: stamp_dt(v) or datetime.datetime(2000, 1, 1) for k, v in loaded.items()}
    out = []
    def chk(sport, key, due, need, what):
        aid = f'{sport}-{key}'
        if now >= due and last.get(sport, datetime.datetime(2000, 1, 1)) < need and aid not in done: out.append((aid, f'{sport}: {what}'))
    if now >= at(13, 30) and has_games('hockey/nhl', ymd): chk('NHL', 'final-' + ymd, at(13, 30), at(0), "today's picks usually post by 12:45 PM and nothing is up yet")
    if now >= at(17, 15) and has_games('basketball/nba', ymd): chk('NBA', 'final-' + ymd, at(17, 15), at(16), "the 4:30 PM final hasn't posted")
    for d, due, need, what in [(2, at(13, 30), at(0), "the Wednesday early look hasn't posted"), (3, at(16, 45), at(15), "the Thursday night final hasn't posted"),
                               (6, at(12, 10), at(11), "the Sunday 11:45 AM final hasn't posted"), (6, at(15, 15), at(14, 30), "the Sunday late-games final hasn't posted"),
                               (0, at(16, 45), at(15), "the Monday night final hasn't posted")]:
        if wd == d and now >= due: chk('NFL', f'{due:%H%M}-' + ymd, due, need, what)
    if wd in (2, 3, 4, 5) and now >= at(18, 45) if wd == 2 else wd in (3, 4, 5):
        sat = day + datetime.timedelta(days=5 - wd); wed = day - datetime.timedelta(days=wd - 2)
        if has_games('mma/ufc', f'{sat:%Y%m%d}'):
            chk('UFC', f'early-{wed:%Y%m%d}', wed.replace(hour=18, minute=45), wed, "there's a card Saturday and no picks have posted this week")
            if (wd == 4 and now >= at(18, 45)) or wd == 5: chk('UFC', f'final-{sat:%Y%m%d}', now, sat - datetime.timedelta(days=1), "the Friday final after weigh-ins hasn't posted")
    return out

def cmd_late(now=None):
    now = datetime.datetime.strptime(now, '%Y-%m-%dT%H:%M') if now else now_et()
    st = json.load(open(STATE)); done = st.get('alerted', [])
    out = late_list(now, st)
    for aid, msg in out: print('LATE ' + msg)
    if not out: print('nothing late')
    if out:
        st['alerted'] = (done + [a for a, _ in out])[-60:]; json.dump(st, open(STATE, 'w'), indent=1)

def rec_of(cats):
    w = l = p = 0; u = 0.0
    for c in cats:
        for it in c['items']:
            r = it.get('res')
            if r == 'W': w += 1; u += profit(it['odds'])
            elif r == 'L': l += 1; u -= 1
            elif r == 'P': p += 1
    return {'w': w, 'l': l, 'p': p, 'u': round(u, 2)}

def cmd_status(out_path=None):
    """Write status.json for the hub page: a light per sport, yesterday's and season records, alerts."""
    now = now_et(); h, m, d = load(); st = json.load(open(STATE))
    late = {msg.split(':', 1)[0]: msg.split(': ', 1)[1] for _, msg in late_list(now, st, ignore_done=True)}
    hist = d.get('history', []); y = (now - datetime.timedelta(days=1)).strftime('%Y-%m-%d')
    sports = []
    for k in ['NFL', 'CFB', 'NBA', 'CBB', 'NHL', 'UFC', 'MLB']:
        S = d['sports'].get(k)
        if not S: continue
        stt = (S.get('status') or [''])[0]
        launch = d.get('launch', '2026-12-07')
        cats = [c for e in hist if e['sport'] == k and (e.get('date') or '') >= launch for c in e['cats']] + S.get('cats', [])
        n_open = sum(1 for c in S.get('cats', []) for i in c['items'] if not i.get('res'))
        yc = [c for e in hist if e['sport'] == k and e.get('date') == y for c in e['cats']]
        if k in late: light, note = 'red', late[k]
        elif stt in ('Locked',) or (stt == 'Pending' and not n_open and not S.get('cats')): light, note = 'gray', 'Off until ' + (S.get('next') or 'next slate')
        else: light, note = 'green', 'On schedule'
        sports.append({'k': k, 'light': light, 'note': note, 'slate': S.get('slate', ''), 'status': stt,
                       'posted': st.get('loaded', {}).get(k, ''), 'next': S.get('next', ''), 'open': n_open,
                       'season': rec_of(cats), 'yest': rec_of(yc) if yc else None})
    tot = {'w': 0, 'l': 0, 'p': 0, 'u': 0.0}; yt = {'w': 0, 'l': 0, 'p': 0, 'u': 0.0}
    for s_ in sports:
        for a in 'wlpu': tot[a] += s_['season'][a]
        if s_['yest']:
            for a in 'wlpu': yt[a] += s_['yest'][a]
    tot['u'] = round(tot['u'], 2); yt['u'] = round(yt['u'], 2)
    res = {'launch': d.get('launch', '2026-12-07'), 'checked': now.strftime('%Y-%m-%dT%H:%M'), 'siteUpdated': d.get('updated', ''), 'yesterday': y,
           'site': 'https://sharppicksbets.github.io', 'sports': sports, 'season': tot,
           'yest': yt if any(s_['yest'] for s_ in sports) else None, 'openTotal': sum(s_['open'] for s_ in sports)}
    path = out_path or os.path.join(os.path.dirname(STATE), 'status.json')
    json.dump(res, open(path, 'w'), indent=1); print('wrote', path, '|', ', '.join(f"{s_['k']} {s_['light']}" for s_ in sports))

def cmd_test():
    js = r"""
const {JSDOM}=require('jsdom');const fs=require('fs');const errs=[];
const dom=new JSDOM(fs.readFileSync(process.argv[1],'utf8'),{url:'https://sharp.test/',runScripts:'dangerously',pretendToBeVisual:true,beforeParse(w){w.scrollTo=()=>{};w.addEventListener('error',e=>errs.push(e.message));}});
const w=dom.window,doc=w.document;const D=JSON.parse(doc.getElementById('picks-data').textContent);let n=0;
for(const k of Object.keys(D.sports)){const ps=w.periods(k);for(let i=0;i<Math.max(1,ps.length);i++){try{w.go(k,null,i);n+=doc.querySelectorAll('.pk').length;}catch(e){errs.push(k+i+': '+e.message)}}
 for(const c of D.sports[k].cats){try{w.go(k,c.label)}catch(e){errs.push(k+c.v+': '+e.message)}}}
try{w.go('RECORD');if(!doc.querySelector('.hero h1'))errs.push('record: empty')}catch(e){errs.push('record: '+e.message)}
w.go('HOME');if(D.updated&&!doc.querySelector('.upd'))errs.push('no updated stamp');console.log(JSON.stringify({cards:n,home:doc.querySelectorAll('.pk').length,errs}));process.exit(errs.length?1:0);
"""
    r = subprocess.run(['node', '-e', js, SITE], capture_output=True, text=True, env={**os.environ, 'NODE_PATH': subprocess.run(['npm', 'root', '-g'], capture_output=True, text=True).stdout.strip()})
    print(r.stdout.strip() or r.stderr[-800:]); sys.exit(r.returncode)

if __name__ == '__main__':
    a = sys.argv[1:]
    if not a: print(__doc__); sys.exit()
    c = a[0]
    if c == 'load': cmd_load(a[1])
    elif c == 'grade':
        rest = a[2:]; dates = next((x for x in rest if '-' not in x), None); hist = next((x for x in rest if '-' in x), None)
        cmd_grade(a[1], dates, hist)
    elif c == 'roll': cmd_roll(a[1], a[2], a[3] if len(a) > 3 else None)
    elif c == 'pending': cmd_pending(*a[1:])
    elif c == 'day': cmd_day(a[1], a[2])
    elif c == 'void': cmd_void(a[1], a[2], a[3])
    elif c == 'drop': cmd_drop(a[1], a[2])
    elif c == 'show': cmd_show(a[1] if len(a) > 1 else None)
    elif c == 'test': cmd_test()
    elif c == 'live': cmd_live()
    elif c == 'late': cmd_late(a[1] if len(a) > 1 else None)
    elif c == 'kick': cmd_kick()
    elif c == 'check': cmd_check(not (len(a) > 1 and a[1] == 'dry'))
    elif c == 'odds': cmd_odds(len(a) > 1 and a[1] == 'dry')
    elif c == 'status': cmd_status(a[1] if len(a) > 1 else None)
    else: print(__doc__)
