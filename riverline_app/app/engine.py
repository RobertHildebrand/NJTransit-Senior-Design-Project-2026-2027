"""River LINE Excel application core. No Excel or cloud dependencies."""
from __future__ import annotations
import copy, csv, hashlib, json, math, re, sqlite3, sys, time, uuid
from datetime import datetime, timezone
from pathlib import Path
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from riverline.line import Line, hhmm, to_min, check_timetable
from riverline.model import TimetableModel, constraint, step_value
from riverline.report import evaluate, stop_trips, write_outputs
from riverline.solve import optimize

def utc(): return datetime.now(timezone.utc).isoformat(timespec='seconds')
def canonical(obj): return json.dumps(obj, sort_keys=True, separators=(',', ':'), allow_nan=False)
def whole(v, label, lo=0, hi=100000):
    if isinstance(v, bool): raise ValueError(f'{label}: enter a whole number.')
    try: n=float(v)
    except (TypeError, ValueError): raise ValueError(f'{label}: enter a whole number.')
    if not math.isfinite(n) or n != int(n) or not lo <= n <= hi: raise ValueError(f'{label}: enter an integer from {lo} to {hi}.')
    return int(n)
def time_text(v, label='Time', optional=False):
    if v is None or str(v).strip()=='':
        if optional: return ''
        raise ValueError(f'{label}: enter HH:MM.')
    if isinstance(v, (float, int)):
        if not 0 <= v < 1: raise ValueError(f'{label}: enter a time, not a date or minute count.')
        minute=round(v*1440)
        if minute>=1440:raise ValueError(f'{label}: time rounds beyond the modeled day.')
        return hhmm(minute)
    s=str(v).strip()
    if not re.fullmatch(r'\d{1,2}:\d{2}(?::00)?',s): raise ValueError(f'{label}: use HH:MM.')
    h,m=map(int,s.split(':')[:2])
    if not 0<=h<24 or not 0<=m<60: raise ValueError(f'{label}: invalid time.')
    return f'{h:02d}:{m:02d}'
def scenario_name(s):
    if not isinstance(s,str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,59}',s):
        raise ValueError('New scenario name: use 1–60 letters, digits, underscores or dashes; begin with a letter or digit.')
    return s

def search_effort(c, effort):
    if effort not in ('quick','standard'):
        raise ValueError('Search effort must be quick or standard.')
    if effort=='standard' and c.get('excel_search_effort')=='quick':
        defaults=yaml.safe_load((ROOT/'config.yaml').read_text())['solver']
        for key in ('coarse_time_limit_sec','refine_time_limit_sec','window_passes'):
            c['solver'][key]=defaults[key]
    c['solver']['backend']='highs'
    c['solver']['strategy']='coarse_to_fine'
    if effort=='quick':
        c['solver'].update(coarse_time_limit_sec=8,refine_time_limit_sec=20,window_passes=0)
    c['excel_search_effort']=effort

@constraint('frozen_prefix')
def frozen_prefix(m, before, N, S):
    chosen={'N':set(N),'S':set(S)}
    for d in 'NS':
        for t,v in m.x[d].items():
            if t<before: m.lp.fix(v, int(t in chosen[d]))

@constraint('directional_trip_cap')
def directional_trip_cap(m, N, S):
    for d,n in [('N',N),('S',S)]: m.lp.add({v:1 for v in m.x[d].values()}, ub=n, name='trip_budget_'+d)

def validate_config(c, line):
    sv=c['service']; lo=to_min(sv['window_start']); hi=to_min(sv['window_end'])
    first=to_min(sv['first_departure_by']); last=to_min(sv['last_departure_after'])
    if not 0<=lo<=first<=last<hi<=1439: raise ValueError('Service times must follow start ≤ first-by ≤ last-after < end.')
    if any(last+line.run_time[d]>hi for d in 'NS'): raise ValueError('Last departure cannot finish before the service window ends. Adjust end/last-after.')
    hmin=whole(c['headways']['min'],'Minimum headway',1,180)
    for row in c['headways']['max']:
        if whole(row['minutes'],'Maximum headway',1,180)<hmin: raise ValueError('Maximum headway is below minimum headway.')
    f=c['constraints']['fleet']; whole(f['vehicles'],'Fleet',1,100)
    for term in ('WEC','Trenton'): whole(f['turn_min'][term],term+' turnaround',0,180)
    buf=float(c['constraints']['single_track']['buffer_min'])
    if not math.isfinite(buf) or not 0<=buf<=15: raise ValueError('Track clearance buffer must be from 0 to 15 minutes.')
    for d in 'NS':
        if not c['demand'][d]: raise ValueError(f'Missing {d} demand profile.')
        starts=[to_min(x[0]) for x in c['demand'][d]]
        if len(starts)!=len(set(starts)): raise ValueError(f'Duplicate {d} demand time.')
        if min(starts)>lo: raise ValueError(f'{d} demand needs a value at or before service start.')
        for _,rate in c['demand'][d]:
            if not math.isfinite(float(rate)) or rate<0: raise ValueError('Demand cannot be negative or missing.')
    if not any(rate>0 for d in 'NS' for _,rate in c['demand'][d]): raise ValueError('At least one demand rate must be positive.')
    return c

def build_generation(inputs, demand_rows, rules, base_config=None, line=None):
    c=copy.deepcopy(base_config or yaml.safe_load((ROOT/'config.yaml').read_text()))
    c['constraints']={k:copy.deepcopy(v) for k,v in c['constraints'].items() if k in ('fleet','single_track')}
    f=c['constraints']['fleet']; f['vehicles']=whole(inputs['fleet'],'Fleet',1,100)
    f['turn_min']={'WEC':whole(inputs['turn_wec'],'WEC turn',0,180),'Trenton':whole(inputs['turn_trenton'],'Trenton turn',0,180)}
    f.pop('availability',None); f.pop('start_at',None)
    c['headways']={'min':whole(inputs['min_gap'],'Minimum gap',1,180),'max':[{'from':time_text(inputs['start']),'minutes':whole(inputs['max_gap'],'Maximum gap',1,180)}]}
    c['service']={k:time_text(inputs[key],key) for k,key in [('window_start','start'),('window_end','end'),('first_departure_by','first_by'),('last_departure_after','last_after')]}
    c['constraints']['single_track']={'buffer_min':float(inputs['buffer'])}
    cap=whole(inputs['trip_cap'],'Trip cap',0,500)
    if cap:c['constraints']['max_trips']={'per_direction':cap}
    c['demand']={'N':[],'S':[]}
    for row in demand_rows:
        if not row or all(v in (None,'') for v in row):continue
        d,t,rate=row[:3];d={'NB':'N','SB':'S'}.get(str(d).strip(),str(d).strip())
        if d not in 'NS' or len(d)!=1:raise ValueError('Demand direction must be NB or SB.')
        if rate in (None,''):raise ValueError('Every demand row needs a numeric rate; zero is allowed.')
        c['demand'][d].append([time_text(t,'Demand start'),float(rate)])
    con=c['constraints']
    for raw in rules:
        if not raw or not raw[0] or str(raw[0]).strip() in ('None','Off'):continue
        kind,d,start,end,value=raw[:5];kind=str(kind).strip();d={'NB':'N','SB':'S','Both':'both'}.get(d,d)
        st=time_text(start,'Rule start');en=time_text(end,'Rule end',True)
        if d not in ('N','S','both'):raise ValueError('Rule direction must be NB, SB or Both.')
        if kind=='Required departure':
            req=con.setdefault('required_departures',{'N':[],'S':[]})
            for dr in ('NS' if d=='both' else d):req[dr].append(st)
        elif kind=='Departure blackout':
            if not en or to_min(en)<=to_min(st):raise ValueError('Blackout end must follow start.')
            con.setdefault('no_departures',{'windows':[]})['windows'].append({'dir':d,'from':st,'to':en})
        elif kind=='Minimum trips':
            if d!='both':raise ValueError('The original minimum-trips rule applies to both directions. Choose Both.')
            if not en or to_min(en)<=to_min(st):raise ValueError('Minimum-trips end must follow start.')
            con.setdefault('min_trips_in_period',{'periods':[]})['periods'].append({'from':st,'to':en,'trips':whole(value,'Required trips',0,100)})
        elif kind=='Fleet availability':
            f.setdefault('availability',[]).append({'from':st,'vehicles':whole(value,'Available fleet',0,f['vehicles'])})
        else:raise ValueError('Unknown rule type: '+str(kind))
    effort=str(inputs['effort']).lower()
    search_effort(c,effort)
    return validate_config(c,line or Line(ROOT/'data/line.json'))

def prepare_annulment(snapshot, selected, options):
    c=copy.deepcopy(snapshot['config']);dep=copy.deepcopy(snapshot['departures'])
    name=snapshot['name'];cutoff=to_min(time_text(options['effective_time'],'Effective time'))
    if not selected and not int(float(options.get('remaining_vehicles') or 0)):raise ValueError('Select at least one trip to annul, or reduce the vehicles available.')
    selected=list(dict.fromkeys(selected));cancel={'N':set(),'S':set()}
    for key in selected:
        pieces=str(key).rsplit('|',2)
        if len(pieces)!=3 or pieces[0]!=name or pieces[1] not in ('N','S') or not pieces[2].isdigit():raise ValueError('Selected trip key does not belong to the selected scenario.')
        d=pieces[1];t=int(pieces[2])
        if t not in dep[d]:raise ValueError('Selected departure does not exist.')
        if t<cutoff:raise ValueError(f'{hhmm(t)} has already departed before the effective time. Choose a future trip.')
        cancel[d].add(t)
    if cutoff<snapshot.get('frozen_before',0):raise ValueError('Cannot rewind before the preceding replan. Select its parent scenario instead.')
    sv=c['service'];lo=to_min(sv['window_start']);hi=to_min(sv['window_end'])
    if not lo<=cutoff<hi:raise ValueError('Effective time must be within service hours.')
    reason=str(options.get('reason') or '').strip()
    if not reason:raise ValueError('Enter an annulment reason.')
    duration=whole(options.get('blackout_minutes',1),'Departure blackout',1,240)
    con=c['constraints'];frozen={d:[t for t in dep[d] if t<cutoff] for d in 'NS'}
    req=con.get('required_departures') or {'N':[],'S':[]}
    for d in 'NS':req[d]=[hhmm(t) for t in sorted(set(frozen[d]+[to_min(t) for t in req.get(d,[]) if to_min(t)>=cutoff and to_min(t) not in cancel[d]]))]
    con['required_departures']=req;con['frozen_prefix']={'before':cutoff,**frozen}
    windows=(con.get('no_departures') or {}).get('windows',[])
    for d in 'NS':
        for t in cancel[d]:windows.append({'dir':d,'from':hhmm(t),'to':hhmm(min(t+duration,hi))})
    con['no_departures']={'windows':windows}
    old=con.get('directional_trip_cap') or {}
    con['directional_trip_cap']={d:min(len(dep[d])-len(cancel[d]),old.get(d,len(dep[d]))) for d in 'NS'}
    if any(n<2 for n in con['directional_trip_cap'].values()):raise ValueError('Annulment leaves fewer than two allowed departures in a direction.')
    remaining=whole(options.get('remaining_vehicles',0),'Remaining fleet',0,con['fleet']['vehicles'])
    if remaining:
        restore=time_text(options.get('restore_time'),'Restore time',True);end=to_min(restore) if restore else hi
        if not cutoff<end<=hi:raise ValueError('Restore time must follow effective time and not exceed service end.')
        # Standalone app addition: a vehicle can only be withdrawn while it stands at a
        # terminal, so the reduction may start later than the effective time ('fleet_from').
        start=to_min(time_text(options.get('fleet_from'),'Fleet change time')) if options.get('fleet_from') else cutoff
        if not cutoff<=start<end:raise ValueError('The fleet reduction must start at or after the effective time and before the restore time.')
        oldrows=con['fleet'].get('availability') or [];points=sorted({start,end,*[to_min(r['from']) for r in oldrows]});rows=[]
        for t in points:
            a=con['fleet']['vehicles']
            for row in sorted(oldrows,key=lambda r:to_min(r['from'])):
                if to_min(row['from'])<=t:a=row['vehicles']
            rows.append({'from':hhmm(t),'vehicles':min(a,remaining) if start<=t<end else a})
        con['fleet']['availability']=rows
    gap=whole(options.get('maximum_gap',0),'Gap override',0,180)
    if gap:
        if gap<c['headways']['min']:raise ValueError('Gap override is below minimum headway.')
        conmax=c['headways'];conmax['max']=[{'from':sv['window_start'],'minutes':gap}]
    c['solver']['backend']='highs';c['solver']['strategy']='coarse_to_fine'
    effort=str(options.get('effort','quick')).lower()
    search_effort(c,effort)
    return c,dep,cutoff,selected

def validate_departures(line,cfg,dep):
    issues=[];sv=cfg['service'];hw=cfg['headways'];con=cfg['constraints']
    for d in 'NS':
        ts=sorted(dep[d])
        if len(ts)<2:issues.append(('Service',d,'At least two departures required'));continue
        if len(set(ts))!=len(ts):issues.append(('Duplicate',d,'Repeated departure minute'))
        if ts[0]<to_min(sv['window_start']) or ts[-1]+line.run_time[d]>to_min(sv['window_end']):issues.append(('Service',d,'Outside service window'))
        if ts[0]>to_min(sv['first_departure_by']) or ts[-1]<to_min(sv['last_departure_after']):issues.append(('Service',d,'First/last departure policy'))
        for a,b in zip(ts,ts[1:]):
            if not hw['min']<=b-a<=step_value(hw['max'],a,{'minutes':60})['minutes']:issues.append(('Headway',d,f'{hhmm(a)} to {hhmm(b)}: {b-a} minutes'))
    for x in check_timetable(line,stop_trips(line,dep),(con.get('single_track') or {}).get('buffer_min',0)):
        issues.append(('Single track','Both',f"NB {x['nb']} / SB {x['sb']} at {x['time']}: {x['block']}"))
    fixed=copy.deepcopy(cfg);fixed['solver']={'backend':'highs','time_limit_sec':15}
    m=TimetableModel(line,fixed,candidates=dep).build()
    for d in 'NS':
        for t,v in m.x[d].items():
            # A rule may already have ruled this minute out (blackout, frozen history). Fixing it
            # to 1 would silently overwrite that rule, so report it instead. (Fix made for the standalone app.)
            if m.lp.ub[v]<0.5:issues.append(('Rule',d,f'{hhmm(t)} departs in a blocked or fixed period'))
            else:m.lp.fix(v,1)
    m.solve()
    if m.solution.values is None:issues.append(('Model constraints','Both',m.solution.status))
    return issues

def solve(cfg,seed=None,log=print,line=None):
    line=line or Line(ROOT/'data/line.json');started=time.monotonic();m=optimize(line,cfg,seed=seed,log=log)
    if m.solution.values is None:raise RuntimeError('No feasible schedule found within the search limits.')
    return accept(line,cfg,m.departures(),m.solution.status,started)

def accept(line,cfg,dep,status,started):
    # Independent check and scoring of any result before it may be saved.
    issues=validate_departures(line,cfg,dep)
    if issues:raise RuntimeError('Independent validation rejected the result: '+str(issues[:4]))
    met,blocks=evaluate(line,cfg,dep,TimetableModel(line,cfg,candidates={'N':[],'S':[]}).demand)
    met.update(solver_status=status,solve_seconds=round(time.monotonic()-started,2))
    return dep,met,blocks

class Repository:
    def __init__(self,root=ROOT):
        self.root=Path(root);(self.root/'state').mkdir(exist_ok=True)
        self.path=self.root/'state/workspace.sqlite'
        self.db=sqlite3.connect(self.path,timeout=15)
        self.db.executescript('''PRAGMA journal_mode=WAL;
          CREATE TABLE IF NOT EXISTS scenarios(name TEXT PRIMARY KEY,snapshot TEXT NOT NULL,created TEXT NOT NULL);
          CREATE TABLE IF NOT EXISTS jobs(id TEXT PRIMARY KEY,action TEXT NOT NULL,payload TEXT NOT NULL,status TEXT NOT NULL,created TEXT NOT NULL,finished TEXT,message TEXT,result TEXT);
        ''');self.db.commit()
    def close(self):self.db.close()
    def names(self):return [r[0] for r in self.db.execute('SELECT name FROM scenarios ORDER BY name')]
    def get(self,name):
        row=self.db.execute('SELECT snapshot FROM scenarios WHERE name=?',(name,)).fetchone()
        if not row:raise ValueError('Scenario not found: '+str(name))
        return json.loads(row[0])
    def save(self,snapshot,job_id=None):
        with self.db:
            self.db.execute('INSERT INTO scenarios VALUES (?,?,?)',(snapshot['name'],canonical(snapshot),utc()))
            if job_id:self.db.execute("UPDATE jobs SET status='Succeeded',finished=?,message=?,result=? WHERE id=?",(utc(),'Validated schedule saved.',snapshot['name'],job_id))
    def seed(self):
        defaults=yaml.safe_load((self.root/'config.yaml').read_text());line=Line(self.root/'data/line.json')
        for folder in sorted((self.root/'source_scenarios').iterdir()):
            if not folder.is_dir() or not (folder/'departures.json').exists() or folder.name in self.names():continue
            cfg=yaml.safe_load((folder/'config.yaml').read_text()) if (folder/'config.yaml').exists() else copy.deepcopy(defaults)
            saved=json.loads((folder/'summary.json').read_text())
            provenance='Saved input configuration' if (folder/'config.yaml').exists() else 'Original defaults with fleet inferred from supplied result'
            if not (folder/'config.yaml').exists():cfg['constraints']['fleet']['vehicles']=saved['cars_needed']
            if folder.name=='8_LRV_same_trips_as_gaps':cfg['constraints']['max_trips']={'per_direction':38}
            raw=json.loads((folder/'departures.json').read_text());dep={d:sorted(to_min(t) for t in raw[d]) for d in 'NS'}
            met,blocks=evaluate(line,cfg,dep,TimetableModel(line,cfg,candidates={'N':[],'S':[]}).demand)
            issues=validate_departures(line,cfg,dep)
            self.save({'name':folder.name,'config':cfg,'departures':dep,'metrics':{**met,'solver_status':saved.get('solver_status','Historical baseline'),'solve_seconds':saved.get('solve_seconds',0)},'issues':issues,'parent':'','reason':'Imported original scenario','annulled':[],'frozen_before':0,'provenance':provenance,'created':utc()})
    def queue(self,action,payload):
        if action not in ('Generate schedule','Annul selected trips'):raise ValueError('Unknown action.')
        name=scenario_name(payload['name'])
        if name in self.names():raise ValueError('That scenario name already exists. Enter a new name.')
        if self.db.execute("SELECT 1 FROM jobs WHERE status IN ('Queued','Running')").fetchone():raise ValueError('Another search is queued or running. Wait or cancel it first.')
        jid=uuid.uuid4().hex
        with self.db:self.db.execute('INSERT INTO jobs(id,action,payload,status,created,message) VALUES (?,?,?,?,?,?)',(jid,action,canonical(payload),'Queued',utc(),'Waiting for local optimizer'))
        return jid
    def jobs(self):
        return [dict(zip(['id','action','status','created','finished','message','result'],r)) for r in self.db.execute('SELECT id,action,status,created,finished,message,result FROM jobs ORDER BY created DESC,id DESC')]
    def fail_interrupted(self):
        with self.db:self.db.execute("UPDATE jobs SET status='Interrupted',finished=?,message='Application closed before completion; submit a new request.' WHERE status IN ('Queued','Running')",(utc(),))

def execute_job(root,job_id,log=print):
    repo=Repository(root);line=Line(Path(root)/'data/line.json')
    row=repo.db.execute('SELECT action,payload,status FROM jobs WHERE id=?',(job_id,)).fetchone()
    if not row or row[2]!='Queued':raise ValueError('Job is not queued.')
    with repo.db:repo.db.execute("UPDATE jobs SET status='Running',message='Optimizer running' WHERE id=?",(job_id,))
    try:
        action,raw,_=row;p=json.loads(raw);name=scenario_name(p['name'])
        if action=='Generate schedule':
            cfg=build_generation(p['inputs'],p['demand'],p['rules'],line=line)
            from app.replan import starting_point          # standalone app: start from the best saved schedule that fits
            dep,met,blocks=solve(cfg,seed=starting_point(repo,cfg,line,log),line=line,log=log);parent='';annulled=[];cutoff=0;reason='New schedule'
        else:
            # Standalone app: repair search around the disruption (app/replan.py), original search as fallback.
            from app.replan import solve_replan
            src=repo.get(p['base']);started=time.monotonic()
            cfg,seed,cutoff,annulled,dep,status=solve_replan(src,p['selected'],p['options'],line,log)
            dep,met,blocks=accept(line,cfg,dep,status,started);parent=src['name'];reason=p['options']['reason']
            for d in 'NS':
                if [t for t in dep[d] if t<cutoff]!=[t for t in seed[d] if t<cutoff]:raise RuntimeError('Frozen departure history changed.')
        snap={'name':name,'config':cfg,'departures':dep,'metrics':met,'issues':[],'parent':parent,'reason':reason,'annulled':annulled,'frozen_before':cutoff,'provenance':'Saved input configuration','created':utc(),
              'request':(p.get('options') or {}) if parent else {}}   # what was asked for, so a replan can be revised later
        repo.save(snap,job_id)
        try:export_snapshot(repo,snap)
        except Exception as e:log('Schedule saved; CSV export failed: '+str(e))
        return snap
    except Exception as e:
        with repo.db:repo.db.execute("UPDATE jobs SET status='Failed',finished=?,message=? WHERE id=?",(utc(),str(e)[:4000],job_id))
        raise
    finally:repo.close()

def export_snapshot(repo,snapshot):
    folder=repo.root/'exports'/snapshot['name'];line=Line(repo.root/'data/line.json');cfg=snapshot['config'];dep=snapshot['departures']
    met,blocks=evaluate(line,cfg,dep,TimetableModel(line,cfg,candidates={'N':[],'S':[]}).demand)
    write_outputs(folder,line,dep,snapshot['metrics'],blocks)
    (folder/'config.yaml').write_text(yaml.safe_dump(cfg,sort_keys=False),encoding='utf-8')
    (folder/'departures.json').write_text(json.dumps({d:[hhmm(t) for t in dep[d]] for d in 'NS'},indent=2))
    (folder/'audit.json').write_text(json.dumps({k:snapshot[k] for k in ['name','parent','reason','annulled','frozen_before','created']},indent=2))
    return folder

def make_views(repo,name):
    s=repo.get(name);line=Line(repo.root/'data/line.json');dep=s['departures'];cfg=s['config']
    met,blocks=evaluate(line,cfg,dep,TimetableModel(line,cfg,candidates={'N':[],'S':[]}).demand)
    rows=[];timetable=[];stops=[];gaps=[]
    for car,b in enumerate(blocks,1):
        for order,leg in enumerate(b,1):
            d=leg['dir'];t=leg['dep'];key=f'{name}|{d}|{t}';dr='NB' if d=='N' else 'SB';num=str((200 if d=='N' else 201)+2*sorted(dep[d]).index(t))
            rows.append([car,order,dr,t/1440,leg['arr']/1440,leg['arr']-t,t,leg['arr'],key])
            times=dict(line.stop_times(d,t));timetable.append([num,dr,car]+[times[station]/1440 if station in times else None for station in line.stations]+[key])
            for station,minute in line.stop_times(d,t):stops.append([station,dr,minute/1440,num,car,key])
    rows.sort(key=lambda r:(r[0],r[1]));timetable.sort(key=lambda r:(r[1],r[3] if r[1]=='NB' else r[-2]))
    trips=[]
    for r in sorted(rows,key=lambda r:(r[6],r[2])):trips.append(['No',r[2],r[3],r[4],r[0],r[8]])
    for d in 'NS':
        for a,b in zip(dep[d],dep[d][1:]):gaps.append(['NB' if d=='N' else 'SB',a/1440,b/1440,b-a])
    changes=[]
    if s['parent']:
        from scipy.optimize import linear_sum_assignment
        base=repo.get(s['parent']);ann=set(s['annulled'])
        for d in 'NS':
            old=sorted(base['departures'][d]);new=sorted(dep[d]);remaining=[t for t in old if f"{base['name']}|{d}|{t}" not in ann]
            for t in old:
                if f"{base['name']}|{d}|{t}" in ann:changes.append(['NB' if d=='N' else 'SB',t/1440,None,None,'Annulled'])
            if remaining and new:
                import numpy as np
                cost=np.abs(np.array(remaining)[:,None]-np.array(new)[None,:]);a,b=linear_sum_assignment(cost)
                paired_old=set();paired_new=set()
                for i,j in zip(a,b):
                    x,y=remaining[i],new[j];paired_old.add(x);paired_new.add(y);changes.append(['NB' if d=='N' else 'SB',x/1440,y/1440,y-x,'Unchanged' if x==y else 'Retimed match'])
                for t in set(remaining)-paired_old:changes.append(['NB' if d=='N' else 'SB',t/1440,None,None,'Removed by optimizer'])
                for t in set(new)-paired_new:changes.append(['NB' if d=='N' else 'SB',None,t/1440,None,'Added'])
    return {'snapshot':s,'trips':trips,'vehicles':rows,'timetable':timetable,'stops':sorted(stops,key=lambda r:(r[0],r[2])),'gaps':gaps,'changes':changes,'stations':line.stations}

SCENARIO_HEADERS=['Scenario','Trips NB','Trips SB','Total trips','Fleet required','Mean wait min','Max gap min','Track conflicts','AM gap min','Midday gap min','PM gap min','Validation issues','Method','Parent','Reason','Created UTC']
def summaries(repo):
    rows=[]
    for name in repo.names():
        s=repo.get(name);m=s['metrics'];method='Historical baseline' if name.startswith('NJT') else 'Heuristic; subproblem '+m.get('solver_status','unknown')
        rows.append([name,m['trips']['N'],m['trips']['S'],sum(m['trips'].values()),m['cars_needed'],m['avg_wait_per_rider_min'],m['max_gap_min'],m['single_track_conflicts'],m['avg_headway_AM_peak_6_9'],m['avg_headway_midday_9_15'],m['avg_headway_PM_peak_15_1830'],len(s['issues']),method,s['parent'],s['reason'],s['created']])
    return rows
