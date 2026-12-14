import unittest, tempfile, copy
from pathlib import Path
from types import SimpleNamespace
from cycle import *

class Fake:
    base='https://test.example/api/latest'
    def __init__(self):
        self.card={'id':1,'title':'Таймаут','description':'**Тезисы:**\nРазбор семантики таймаута.\n**Формат выступления:** Доклад\n**Аудитория:** Backend\n**Профиль:**\n**Компания:** PrivateCompany\n**Email:** test@example.org','board_id':BOARDS[0],'condition':1,'properties':{},'text_format_type_id':1}
        self.props=[dict(id=j,name=name,type='select',multi_select=multi) for j,(name,multi) in enumerate(FIELDS.values(),1)]
        self.opts={1:[],2:[],3:[]}; self.writes=[]
    def pages(self,path,**kw):
        if path=='/cards': return iter([{'id':1}])
        return iter(copy.deepcopy(self.opts[int(path.split('/')[-2])]))
    def call(self,method,path,**kw):
        if method=='GET':
            if path=='/company/custom-properties': return copy.deepcopy(self.props)
            if path=='/cards/1': return copy.deepcopy(self.card)
        self.writes.append(method)
        if method=='POST':
            p=int(path.split('/')[-2]); x={'id':100+sum(map(len,self.opts.values())), 'value':kw['json']['value']}; self.opts[p].append(x); return copy.deepcopy(x)
        if method=='PATCH': self.card['properties'].update(kw['json']['properties']); return copy.deepcopy(self.card)
        raise AssertionError(path)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup); self.root=Path(self.tmp.name); self.d=self.root/'batch'; self.api=Fake()
        export(self.api,SimpleNamespace(card=1,limit=30,directory=self.d)); self.input=load(self.d/'applications.json'); self.aid=self.input[0]['application_id']; self.r={'application_id':self.aid,'primary':'P2','secondary':['P1'],'topic':'ARCH','ai_role':'none','problem':'Таймаут','evidence':{'P2':'Система','P1':'Семантика'},'confidence':'high','status':'classified','needs_review':False}; self.result=self.root/'results.json'
    def run_import(self,apply=False,approve=None):
        self.result.write_text(json.dumps([self.r])); path=self.root/f'report{len(list(self.root.glob("report*")))}.json'; import_results(self.api,SimpleNamespace(directory=self.d,results=self.result,report=path,apply=apply,create_options=apply,approve=approve)); return load(path)[0]['status']
    def test_privacy(self):
        self.assertNotIn('PrivateCompany',str(self.input)); self.assertNotIn('example.org',str(self.input)); self.assertNotIn('card_id',str(self.input)); self.assertEqual(self.input[0]['abstract'],'Разбор семантики таймаута.'); self.assertEqual(self.api.writes,[])
    def test_cycle(self):
        self.assertEqual(self.run_import(),'missing_options'); self.assertEqual(self.api.writes,[]); self.assertEqual(self.run_import(True),'updated'); self.assertEqual(self.api.writes.count('PATCH'),1); self.assertEqual(self.run_import(True),'already_filled'); self.assertEqual(self.api.writes.count('PATCH'),1)
    def test_stale(self):
        self.api.card['description']+=' changed'; self.assertEqual(self.run_import(True),'stale'); self.assertEqual(self.api.writes,[])
    def test_manual(self):
        self.api.card['properties']['id_1']=[7]; self.assertEqual(self.run_import(True),'already_filled'); self.assertEqual(self.api.writes,[])
    def test_review(self):
        self.r.update(confidence='medium',needs_review=True); self.assertEqual(self.run_import(True),'needs_review'); self.assertEqual(self.api.writes,[]); self.assertEqual(self.run_import(True,[self.aid]),'updated')
    def test_invalid(self):
        self.r['secondary']=['P9']; self.assertRaises(ValueError,self.run_import,True); self.assertEqual(self.api.writes,[])
    def test_missing_section(self):
        self.assertRaises(ValueError,content,{'description':'Профиль: private'},'x')
    def test_duplicate(self):
        self.assertRaises(ValueError,validate,[self.r,self.r],{self.aid})
    def test_missing_id(self):
        self.assertRaises(ValueError,validate,[],{self.aid})
    def test_pilot(self):
        # Original classifier outputs can be validated against the same JSON contract.
        path=Path(__file__).parent/'pilot_results.json'; rows=load(path); validate(rows,{r['application_id'] for r in rows})
if __name__=='__main__': unittest.main()
