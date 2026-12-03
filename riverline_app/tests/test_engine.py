"""Engine regression tests, adapted from the team's tests/test_engine.py.
The three Excel-controller tests were removed with the Excel front end."""
import copy,json,shutil,sys,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT))
from app.engine import *

class EngineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory();cls.root=Path(cls.temp.name)
        from app import workspace,engine
        workspace.prepare(cls.root);cls.root=cls.root.resolve()
        repo=Repository(cls.root);cls.seed_count=len(repo.names());cls.summary=summaries(repo)
        cls.line=Line(cls.root/'data/line.json');cls.cfg=yaml.safe_load((cls.root/'config.yaml').read_text())
        cls.cfg['service']={'window_start':'06:00','window_end':'09:00','first_departure_by':'06:20','last_departure_after':'07:40'}
        cls.cfg['solver'].update(backend='highs',coarse_phases=[0],coarse_time_limit_sec=3,refine_time_limit_sec=3,refine_window=0,window_passes=0)
        dep,met,b=solve(cls.cfg,line=cls.line,log=lambda s:None)
        cls.fixture={'name':'fixture','config':cls.cfg,'departures':dep,'metrics':met,'issues':[],'parent':'','reason':'Test fixture','annulled':[],'frozen_before':0,'provenance':'Test only','created':utc()}
        repo.save(cls.fixture);repo.close()
    @classmethod
    def tearDownClass(cls):cls.temp.cleanup()
    def setUp(self):self.repo=Repository(self.root)
    def tearDown(self):self.repo.close()
    def selected(self):return f"fixture|N|{self.fixture['departures']['N'][1]}"
    def options(self):return {'effective_time':'06:25','reason':'Test cancellation','maximum_gap':60,'effort':'standard','blackout_minutes':1,'remaining_vehicles':0,'restore_time':''}
    def test_01_source_scenarios_and_metrics(self):
        self.assertEqual(self.seed_count,8);d={r[0]:r for r in self.summary}
        self.assertEqual(d['optimized_8_LRV'][3],98);self.assertEqual(d['optimized_8_LRV'][5],9.94)
        self.assertEqual(d['optimized_6_LRV'][3],72);self.assertEqual(d['NJT Gaps'][3],77)
        self.assertEqual(sum(r[3] for r in self.summary),725)
        for name in [n for n in d if not n.startswith('NJT')]:self.assertEqual(d[name][11],0)
    def test_02_view_keys_and_unmodeled_station(self):
        v=make_views(self.repo,'optimized_8_LRV');self.assertEqual(len(v['trips']),98)
        self.assertEqual(len(v['stops']),1960);self.assertEqual(len({r[5] for r in v['trips']}),98)
        station_index=3+v['stations'].index('Pennsauken TC')
        self.assertTrue(all(r[station_index] is None for r in v['timetable']))
        self.assertTrue(all(len(r)==25 for r in v['timetable']))
    def test_03_time_and_integer_boundaries(self):
        self.assertEqual(time_text(330/1440),'05:30');self.assertEqual(time_text('5:30'),'05:30')
        self.assertEqual(whole(0,'optional'),0)
        for value in [None,'','25:00','05:99',1.0]:
            with self.assertRaises(ValueError):time_text(value)
        for value in [None,'',1.5,-1,float('nan')]:
            with self.assertRaises(ValueError):whole(value,'count')
    def test_04_required_input_and_zero(self):
        inputs={'name':'new','fleet':8,'min_gap':10,'max_gap':30,'buffer':0,'turn_wec':6,'turn_trenton':5,'trip_cap':0,'effort':'quick','start':'06:00','end':'09:00','first_by':'06:20','last_after':'07:40'}
        demand=[['NB','06:00',0],['SB','06:00',120]]
        c=build_generation(inputs,demand,[],line=self.line);self.assertEqual(c['demand']['N'][0][1],0)
        with self.assertRaises(ValueError):build_generation(inputs,[['NB','06:00',None],['SB','06:00',120]],[],line=self.line)
        with self.assertRaises(ValueError):build_generation({**inputs,'max_gap':5},demand,[],line=self.line)
        with self.assertRaises(ValueError):build_generation({**inputs,'fleet':None},demand,[],line=self.line)
    def test_05_rules_compile(self):
        inputs={'fleet':8,'min_gap':10,'max_gap':60,'buffer':0,'turn_wec':6,'turn_trenton':5,'trip_cap':20,'effort':'quick','start':'06:00','end':'09:00','first_by':'06:20','last_after':'07:40'}
        rows=[['Required departure','NB','06:01','',None],['Fleet availability','Both','07:00','',7],['Departure blackout','SB','07:00','07:10',None],['Minimum trips','Both','06:00','07:00',2]]
        c=build_generation(inputs,[['NB','06:00',120],['SB','06:00',120]],rows,line=self.line)
        self.assertEqual(c['constraints']['required_departures']['N'],['06:01'])
        self.assertEqual(c['constraints']['fleet']['availability'][0]['vehicles'],7)
        self.assertEqual(c['constraints']['min_trips_in_period']['periods'][0]['trips'],2)
    def test_06_annulment_validation_and_frozen_prefix(self):
        original=canonical(self.fixture);cfg,seed,cutoff,selected=prepare_annulment(self.fixture,[self.selected()],self.options())
        self.assertEqual(canonical(self.fixture),original);self.assertEqual(cutoff,385)
        self.assertEqual(cfg['constraints']['directional_trip_cap']['N'],len(seed['N'])-1)
        self.assertTrue(cfg['constraints']['frozen_prefix']['N'])
        quick=copy.deepcopy(self.fixture)
        quick['config'],*_=prepare_annulment(self.fixture,[self.selected()],{**self.options(),'effort':'quick'})
        standard,*_=prepare_annulment(quick,[self.selected()],self.options())
        self.assertEqual(standard['solver']['window_passes'],3)
        self.assertEqual(standard['solver']['refine_time_limit_sec'],60)
        for opts,keys in [({**self.options(),'reason':''},[self.selected()]),(self.options(),[]),({**self.options(),'effective_time':'08:00'},[self.selected()]),(self.options(),['other|N|395'])]:
            with self.assertRaises(ValueError):prepare_annulment(self.fixture,keys,opts)
    def test_07_real_annulment_job_and_exports(self):
        p={'name':'test_replan','base':'fixture','selected':[self.selected()],'options':self.options()};jid=self.repo.queue('Annul selected trips',p)
        result=execute_job(self.root,jid,log=lambda s:None)
        self.assertEqual(self.repo.jobs()[0]['status'],'Succeeded');self.assertNotIn(int(self.selected().rsplit('|',1)[1]),result['departures']['N'])
        self.assertLessEqual(len(result['departures']['N']),len(self.fixture['departures']['N'])-1)
        for d in 'NS':self.assertEqual([t for t in result['departures'][d] if t<385],[t for t in self.fixture['departures'][d] if t<385])
        self.assertFalse(validate_departures(self.line,result['config'],result['departures']))
        for name in ['timetable.csv','vehicle_blocks.csv','config.yaml','departures.json','audit.json']:self.assertTrue((self.root/'exports/test_replan'/name).exists())
        views=make_views(self.repo,'test_replan');self.assertEqual(sum(r[4]=='Annulled' for r in views['changes']),1)
        with self.assertRaises(ValueError):self.repo.queue('Annul selected trips',p)
    def test_08_multiple_annulments_and_no_rewind(self):
        keys=[f"fixture|N|{self.fixture['departures']['N'][i]}" for i in [1,2]]
        c,seed,cutoff,selected=prepare_annulment(self.fixture,keys,self.options())
        self.assertEqual(c['constraints']['directional_trip_cap']['N'],len(seed['N'])-2)
        child={**self.fixture,'frozen_before':420}
        with self.assertRaises(ValueError):prepare_annulment(child,[self.selected()],self.options())
    def test_09_fleet_restore_and_failed_atomic_job(self):
        c,*_=prepare_annulment(self.fixture,[self.selected()],{**self.options(),'remaining_vehicles':7,'restore_time':'08:00'})
        self.assertEqual(c['constraints']['fleet']['availability'],[{'from':'06:25','vehicles':7},{'from':'08:00','vehicles':8}])
        jid=self.repo.queue('Annul selected trips',{'name':'bad_replan','base':'fixture','selected':[self.selected()],'options':{**self.options(),'effective_time':'23:59'}})
        with self.assertRaises(ValueError):execute_job(self.root,jid)
        self.assertNotIn('bad_replan',self.repo.names());self.assertEqual(next(j for j in self.repo.jobs() if j['id']==jid)['status'],'Failed')
    def test_12_real_generation_job(self):
        inputs={'name':'new_generated','fleet':8,'min_gap':10,'max_gap':30,'buffer':0,'turn_wec':6,'turn_trenton':5,'trip_cap':0,'effort':'quick','start':'06:00','end':'09:00','first_by':'06:20','last_after':'07:40'}
        p={'name':'new_generated','inputs':inputs,'demand':[['NB','06:00',120],['SB','06:00',120]],'rules':[]}
        jid=self.repo.queue('Generate schedule',p);s=execute_job(self.root,jid,log=lambda s:None)
        self.assertFalse(s['issues']);self.assertFalse(validate_departures(self.line,s['config'],s['departures']))
        self.assertEqual(next(j for j in self.repo.jobs() if j['id']==jid)['result'],'new_generated')
    def test_14_full_day_multiple_annulments(self):
        s=copy.deepcopy(self.repo.get('optimized_8_LRV'));s['name']='full_day_fixture'
        s['config']['solver'].update(coarse_phases=[0],coarse_time_limit_sec=3,refine_time_limit_sec=5,refine_window=1,window_passes=0)
        self.repo.save(s)
        chosen=[f"full_day_fixture|{d}|{next(t for t in s['departures'][d] if t>=1200)}" for d in 'NS']
        p={'name':'full_day_result','base':'full_day_fixture','selected':chosen,'options':{**self.options(),'effective_time':'20:00','maximum_gap':90}}
        jid=self.repo.queue('Annul selected trips',p);r=execute_job(self.root,jid,log=lambda s:None)
        self.assertEqual(r['metrics']['trips'],{'N':48,'S':48})
        for d in 'NS':self.assertEqual([t for t in r['departures'][d] if t<1200],[t for t in s['departures'][d] if t<1200])
        self.assertEqual(r['metrics']['single_track_conflicts'],0)
        self.assertEqual(sum(row[4]=='Annulled' for row in make_views(self.repo,'full_day_result')['changes']),2)

if __name__=='__main__':unittest.main(verbosity=2)
