#!/usr/bin/env python3
"""Offline-mediated CFP classification. No LLM API required."""
import argparse, hashlib, json, os, re, secrets, sys, getpass
from pathlib import Path
from kaiten_helpers import API, BOARDS, HTMLText, extract, norm, options, choice

P = dict(zip(['P1','P2','P3','P4','P5'],['Фундаментальные принципы инженерии','Создание и развитие сложных систем','Технологии будущего','Создание продуктовой ценности','Трансформация профессий и команд']))
T = dict(zip('AI_ML ARCH BACKEND CLIENT QUALITY INFRA DATA PRODUCT MANAGEMENT FUNDAMENTALS SECURITY CAREER OTHER UNKNOWN'.split(),['AI/ML','Архитектура и системная инженерия','Серверная разработка','Клиентская разработка','Качество и тестирование','Инфраструктура и эксплуатация','Инженерия и анализ данных','Продукт и дизайн','Команды и управление','Фундаментальные вычислительные принципы','Безопасность','Карьера и рынок труда','Другое','Недостаточно данных']))
A = {'central':'Центральная тема','tool':'Инструмент','none':'Не заявлен','unknown':'Недостаточно данных'}
FIELDS = {'orientations':('Программные ориентиры',True),'topic':('Основная тематика',False),'ai_role':('Роль AI',False)}
ROOT=Path(__file__).resolve().parent
EMPTY=(None,[], '')

def save(path,obj):
    with Path(path).open('x',encoding='utf-8') as f: json.dump(obj,f,ensure_ascii=False,indent=2); f.write('\n')
def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))
def digest(obj):
    return hashlib.sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
def active(c):
    return c.get('board_id') in BOARDS and c.get('condition')==1 and not c.get('archived')
def signature(c):
    return digest([c.get(k) for k in ('title','description','text_format_type_id','board_id')])
def scrub(text):
    text=re.sub(r'https?://\S+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}|(?<!\w)@[\w_]+', '[удалено]',text)
    return re.sub(r'(?<!\w)\+?\d[\d ()-]{8,}\d(?!\w)','[удалено]',text)
def content(c, aid):
    raw=c.get('description') or ''
    if c.get('text_format_type_id')==2 or re.search(r'<(?:p|div|br|strong|b)\b',raw,re.I):
        parser=HTMLText(); parser.feed(raw); raw=''.join(parser.parts)
    raw=raw.replace('\r','').replace('**','').replace('__','')
    # Only explicit abstract section; never fall back to entire description.
    start=re.search(r'^\s*(?:#{1,6}\s+)?(?:Тезисы(?: доклада| выступления)?|Описание доклада)\s*:\s*|^\s*(?:#{1,6}\s+)?(?:Тезисы(?: доклада| выступления)?|Описание доклада)[ \t]*$',raw,re.M|re.I)
    if not start: raise ValueError('Не найдена секция тезисов')
    abstract=raw[start.end():]
    abstract=re.split(r'^\s*(?:#{1,6}\s+)?(?:Профиль(?: спикера)?|Информация о спикере|БИО|Биография|Компания|Должность|Имя|ФИО|Контакты|Email|E-mail|Телефон|Telegram|Ссылки|Формат выступления|Ключевые темы и технологии|Аудитория|Уровень сложности)(?:\s*:|[ \t]*$)',abstract,maxsplit=1,flags=re.M|re.I)[0].strip()
    if not abstract: raise ValueError('Пустые тезисы')
    vals,_=extract(c.get('description'),c.get('text_format_type_id',1))
    return dict(application_id=aid,title=scrub(c.get('title') or ''),abstract=scrub(abstract),topics=[scrub(v) for v in vals.get('Ключевые темы и технологии',[])],audience=[scrub(v) for v in vals.get('Аудитория',[])])

def resolve(api):
    allfields=api.call('GET','/company/custom-properties'); out={}
    for k,(name,multi) in FIELDS.items():
        matches=[x for x in allfields if norm(x.get('name',''))==norm(name) and x.get('condition','active')=='active']
        if len(matches)!=1 or matches[0].get('type')!='select' or bool(matches[0].get('multi_select'))!=multi: raise ValueError('Проверьте единственное активное поле и тип: '+name)
        out[k]=matches[0]['id']
    return out

def export(api,args):
    props=resolve(api); ids=[args.card] if args.card else list(dict.fromkeys(c['id'] for b in BOARDS for c in api.pages('/cards',board_id=b,condition=1)))
    batch=[]; mapping={}; skipped=[]
    for cid in ids:
        c=api.call('GET',f'/cards/{cid}')
        if not active(c): continue
        old=c.get('properties') or {}
        if any(old.get(f'id_{p}') not in EMPTY for p in props.values()): continue
        aid='CFP-'+secrets.token_hex(8)
        try: row=content(c,aid)
        except ValueError as e: skipped.append({'card_id':cid,'reason':str(e)}); continue
        batch.append(row); mapping[aid]={'card_id':cid,'signature':signature(c)}
        if len(batch)>=args.limit: break
    d=Path(args.directory); d.mkdir(parents=True,exist_ok=False)
    save(d/'applications.json',batch); save(d/'manifest.private.json',{'version':1,'base':api.base,'fields':props,'taxonomy_hash':digest((ROOT/'program_taxonomy.md').read_text()),'mapping':mapping,'skipped':skipped})
    print(f'Выгружено {len(batch)}, пропущено из-за тезисов {len(skipped)}. Проверьте applications.json на персональные данные перед отправкой. manifest.private.json не загружать в чат.')

def validate(rows,ids):
    if not isinstance(rows,list): raise ValueError('Ожидается JSON-массив')
    seen=set()
    for r in rows:
        if not isinstance(r,dict) or set(r)!={'application_id','primary','secondary','topic','ai_role','problem','evidence','confidence','status','needs_review'}: raise ValueError('Неверная структура результата')
        i=r['application_id']; p=r['primary']; s=r['secondary']; st=r['status']; conf=r['confidence']
        if not isinstance(i,str) or i not in ids or i in seen: raise ValueError('Неизвестный или повторный ID')
        seen.add(i)
        if not isinstance(s,list) or any(not isinstance(x,str) or x not in P for x in s) or len(s)>2 or len(set(s))!=len(s) or p in s: raise ValueError(i+': secondary')
        if st not in ('classified','out_of_scope','insufficient_data') or conf not in ('high','medium','low') or type(r['needs_review']) is not bool or r['topic'] not in T or r['ai_role'] not in A: raise ValueError(i+': enum')
        if st=='classified':
            if p not in P: raise ValueError(i+': primary')
        elif p is not None or s: raise ValueError(i+': unexpected orientations')
        if (conf!='high' or st!='classified') and not r['needs_review']: raise ValueError(i+': review required')
        if st=='insufficient_data' and (r['topic'],r['ai_role'],conf)!=('UNKNOWN','unknown','low'): raise ValueError(i+': insufficient_data')
        if not isinstance(r['problem'],str) or not isinstance(r['evidence'],dict) or set(r['evidence'])!=set(([p]+s) if p else []) or any(not isinstance(v,str) or not v.strip() for v in r['evidence'].values()): raise ValueError(i+': evidence/problem')
    if seen!=set(ids): raise ValueError('Неполный набор ID')

def import_results(api,args):
    d=Path(args.directory); manifest=load(d/'manifest.private.json'); rows=load(args.results); mapping=manifest['mapping']; validate(rows,mapping)
    if manifest['base']!=api.base or manifest['taxonomy_hash']!=digest((ROOT/'program_taxonomy.md').read_text()) or resolve(api)!=manifest['fields']: raise ValueError('Изменился Kaiten, справочник или поля')
    props=manifest['fields']; catalogs={k:options(api,p) for k,p in props.items()}
    reviewed=set(args.approve or [])
    if not reviewed<=set(mapping): raise ValueError('Неизвестный ID в --approve')
    report=[]
    try:
        for r in rows:
            aid=r['application_id']; entry={'application_id':aid,'card_id':mapping[aid]['card_id']}; report.append(entry)
            if r['needs_review'] and aid not in reviewed: entry['status']='needs_review'; continue
            if r['status']=='insufficient_data': entry['status']='insufficient_data'; continue
            cid=entry['card_id']; c=api.call('GET',f'/cards/{cid}')
            if not active(c) or signature(c)!=mapping[aid]['signature']: entry['status']='stale'; continue
            old=c.get('properties') or {}
            if any(old.get(f'id_{p}') not in EMPTY for p in props.values()): entry['status']='already_filled'; continue
            desired={'orientations':[P[x] for x in ([r['primary']]+r['secondary'] if r['primary'] else [])],'topic':[T[r['topic']]],'ai_role':[A[r['ai_role']]]}
            entry['values']=desired; patch={}; missing=[]
            for k,vals in desired.items():
                if not vals: continue
                ids=[]
                for v in vals:
                    ident,issue=choice(api,props[k],catalogs[k],v,args.apply and args.create_options)
                    if issue: missing.append({'field':k,'value':v,'reason':issue})
                    else: ids.append(ident)
                patch[f'id_{props[k]}']=ids
            if missing: entry.update(status='missing_options',issues=missing); continue
            if not args.apply: entry['status']='planned'; continue
            latest=api.call('GET',f'/cards/{cid}')
            if not active(latest) or signature(latest)!=mapping[aid]['signature'] or any((latest.get('properties') or {}).get(f'id_{p}') not in EMPTY for p in props.values()): entry['status']='stale'; continue
            api.call('PATCH',f'/cards/{cid}',json={'properties':patch})
            verified=api.call('GET',f'/cards/{cid}').get('properties') or {}
            if any(sorted(verified.get(k) or [])!=sorted(v) for k,v in patch.items()): raise RuntimeError('Проверка записи не совпала')
            entry['status']='updated'
    except Exception:
        if report: report[-1]['status']='error_check_card'
        raise
    finally: save(args.report,report)
    print(f'Отчёт: {args.report}; обновлено {sum(e.get("status")=="updated" for e in report)}')

def main():
    parser=argparse.ArgumentParser(description=__doc__); parser.add_argument('--url',default=os.getenv('KAITEN_URL')); sub=parser.add_subparsers(dest='cmd',required=True)
    e=sub.add_parser('export'); e.add_argument('directory'); e.add_argument('--card',type=int); e.add_argument('--limit',type=int,default=30)
    i=sub.add_parser('import'); i.add_argument('directory'); i.add_argument('results'); i.add_argument('--report',required=True); i.add_argument('--apply',action='store_true'); i.add_argument('--create-options',action='store_true'); i.add_argument('--approve',nargs='+')
    a=parser.parse_args()
    if not a.url: parser.error('Укажите KAITEN_URL')
    if a.cmd=='import' and (Path(a.report).exists() or (a.create_options and not a.apply)): parser.error('Новый путь отчёта обязателен; --create-options требует --apply')
    if a.cmd=='export' and a.limit<1: parser.error('limit >= 1')
    token=os.getenv('KAITEN_TOKEN') or getpass.getpass('Kaiten API token: ')
    if not token: parser.error('Пустой токен')
    api=API(a.url,token)
    (export if a.cmd=='export' else import_results)(api,a)
if __name__=='__main__':
    try: main()
    except (ValueError,RuntimeError,OSError,KeyError,TypeError) as e: sys.exit('Ошибка: '+str(e))
