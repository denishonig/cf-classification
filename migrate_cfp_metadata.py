#!/usr/bin/env python3
"""CodeFest CFP metadata migration. Dry-run by default; topics use a multiselect field; no contact data exported."""
import argparse
import getpass
import json
import os
import re
import sys
import time
import unicodedata
from collections import Counter
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse

import requests

BOARDS = [1976042, 1976041, 1976043, 1984076, 1984078, 1976046]
SD_BOARD = 1984210
# Source label -> target field name, multiple choices, optional aliases.
FIELDS = {
    'Формат выступления': ('Формат выступления', False, ['Формат']),
    'Аудитория': ('Аудитория', True, []),
    'Ключевые темы и технологии': ('Ключевые темы и технологии', True, ['Темы и технологии']),
    'Уровень сложности': ('Сложность', False, ['Уровень сложности']),
    'Компания': ('Компания', False, []),
}
STOP = ['БИО', 'Биография', 'Профиль', 'Должность', 'Email', 'E-mail', 'Телефон', 'Тезисы', 'Название доклада', 'Ссылки', 'Telegram']


def norm(s):
    return ' '.join(unicodedata.normalize('NFKC', str(s)).split()).casefold()


class HTMLText(HTMLParser):
    blocks = {'p', 'div', 'br', 'li', 'tr', 'td', 'section', 'h1', 'h2', 'h3', 'h4', 'hr'}
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
    def handle_starttag(self, tag, attrs):
        if tag in self.blocks:
            self.parts.append('\n')
    def handle_endtag(self, tag):
        if tag in self.blocks - {'br', 'hr'}:
            self.parts.append('\n')
    def handle_data(self, data):
        self.parts.append(data)


def extract(description, format_id=1):
    if not isinstance(description, str):
        return {}, ['Нет текстового описания']
    if format_id == 2 or re.search(r'<(?:p|div|br|strong|b)\b', description, re.I):
        parser = HTMLText()
        parser.feed(description)
        description = ''.join(parser.parts)
    description = description.replace('\r\n', '\n').replace('\r', '\n').replace('\xa0', ' ')
    description = re.sub(r'\*\*|__', '', description)
    names = list(FIELDS) + STOP
    pattern = re.compile(r'^\s*(?:#{1,6}\s+)?(' + '|'.join(map(re.escape, names)) + r')\s*(?::\s*|(?=\n|$))', re.M | re.I)
    matches = list(pattern.finditer(description))
    found, warnings = {}, []
    labels = {norm(k): k for k in FIELDS}
    # Company must be from profile, if a profile heading exists.
    profile = [m.start() for m in matches if norm(m.group(1)) == norm('Профиль')]
    for i, m in enumerate(matches):
        key = labels.get(norm(m.group(1)))
        if key is None or (key == 'Компания' and profile and m.start() < profile[-1]):
            continue
        end = matches[i+1].start() if i+1 < len(matches) else len(description)
        raw = description[m.end():end].strip()
        raw = re.split(r'\n\s*(?:---+|___+|\*\*\*+)\s*\n', raw, maxsplit=1)[0]
        # Metadata can wrap on lines; a blank paragraph ends the value.
        raw = re.split(r'\n\s*\n', raw, maxsplit=1)[0]
        raw = ' '.join(raw.split()).strip()
        if not raw:
            warnings.append(f'{key}: пустое значение')
            continue
        if key in found:
            warnings.append(f'{key}: неоднозначное повторение')
            found[key] = None
            continue
        multi = FIELDS[key][1]
        vals = [v.strip() for v in raw.split(',')] if multi else [raw]
        vals = list(dict.fromkeys(v for v in vals if v))
        # Reject malformed extraction rather than importing arbitrary description/contact text.
        if any(len(v)>128 or '@' in v or re.search(r'https?://|\+?\d[\d ()-]{8,}\d', v) for v in vals):
            warnings.append(f'{key}: подозрительное значение, пропущено')
            continue
        found[key] = vals
    return {k:v for k,v in found.items() if v}, warnings


class API:
    def __init__(self, url, token):
        self.base = url.rstrip('/')
        if not self.base.endswith('/api/latest'):
            self.base += '/api/latest'
        u = urlparse(self.base)
        if u.scheme != 'https' or not u.hostname or u.username or u.password or u.query or u.fragment:
            raise ValueError('Укажите HTTPS-адрес своего Kaiten без логина, параметров и фрагмента')
        self.session = requests.Session()
        self.session.headers.update({'Authorization': f'Bearer {token}', 'Accept':'application/json'})
    def call(self, method, path, **kwargs):
        # Retry reads only. Never repeat a potentially successful POST/PATCH automatically.
        for attempt in range(4 if method == 'GET' else 1):
            try:
                r = self.session.request(method, self.base+path, timeout=30, allow_redirects=False, **kwargs)
            except requests.RequestException:
                if method == 'GET' and attempt < 3:
                    time.sleep(2**attempt)
                    continue
                raise RuntimeError(f'{method} {path}: ошибка соединения; проверьте результат перед повтором') from None
            if method == 'GET' and r.status_code in (429,500,502,503,504) and attempt < 3:
                time.sleep(min(30, int(r.headers.get('Retry-After','0'))) if r.headers.get('Retry-After','').isdigit() else 2**attempt)
                continue
            if not 200 <= r.status_code < 300:
                raise RuntimeError(f'{method} {path}: HTTP {r.status_code}')
            return r.json() if r.content else None
    def pages(self, path, **params):
        offset, seen = 0, set()
        while True:
            page = self.call('GET', path, params={**params,'limit':100,'offset':offset})
            if not isinstance(page,list):
                raise RuntimeError(f'{path}: ожидался список')
            if not page:
                break
            ids = [x['id'] for x in page]
            if seen.intersection(ids) or len(set(ids))!=len(ids):
                raise RuntimeError(f'{path}: повтор ID при пагинации')
            seen.update(ids)
            yield from page
            offset += len(page)
            if len(page)<100:
                break


def resolve_fields(api):
    props = api.call('GET','/company/custom-properties')
    if not isinstance(props,list):
        raise RuntimeError('Неожиданный формат списка пользовательских полей')
    result = {}
    for source,(name,multi,aliases) in FIELDS.items():
        candidates = [p for p in props if p.get('condition','active')=='active' and norm(p.get('name','')) in {norm(n) for n in [name]+aliases}]
        if len(candidates)!=1:
            raise RuntimeError(f'{name}: найдено полей {len(candidates)}; создайте одно поле или уточните FIELDS в скрипте')
        p = candidates[0]
        if p.get('type')!='select' or bool(p.get('multi_select'))!=multi:
            raise RuntimeError(f'{name}: неверный тип поля (ожидается {"мультиселект" if multi else "селект"})')
        result[source] = p
    return result


def options(api, pid):
    path = f'/company/custom-properties/{pid}/select-values'
    result = {}
    for item in api.pages(path,v2_select_search='true'):
        key = norm(item['value'])
        # Include inactive variants to avoid recreating them.
        result.setdefault(key,[]).append(item)
    return result


def choice(api, pid, catalog, value, create):
    matches = catalog.get(norm(value),[])
    if matches:
        if len(matches)!=1 or matches[0].get('condition','active')!='active':
            return None,'неоднозначный или неактивный вариант'
        return matches[0]['id'],None
    if not create:
        return None,'нет варианта в справочнике'
    # Re-read before creating to reduce duplicate risk; run only one migration at a time.
    catalog.update(options(api,pid))
    if norm(value) in catalog:
        return choice(api,pid,catalog,value,False)
    item = api.call('POST',f'/company/custom-properties/{pid}/select-values',json={'value':value})
    catalog[norm(value)] = [item]
    return item['id'],None


def main():
    p = argparse.ArgumentParser(description=__doc__)
    scope=p.add_mutually_exclusive_group()
    scope.add_argument('--card',type=int,help='одна карточка для теста')
    scope.add_argument('--board',type=int,nargs='+',help='только указанные CFP-доски')
    p.add_argument('--apply',action='store_true',help='разрешить запись')
    p.add_argument('--create-options',action='store_true',help='разрешить создание недостающих вариантов (только с --apply)')
    p.add_argument('--report',default='cfp_migration_report.jsonl')
    p.add_argument('--url',default=os.getenv('KAITEN_URL'))
    args=p.parse_args()
    if args.create_options and not args.apply:
        p.error('--create-options требует --apply')
    boards=args.board or BOARDS
    if any(b not in BOARDS for b in boards):
        p.error('Разрешены только шесть CFP-досок из BOARDS')
    if not args.url:
        p.error('Укажите KAITEN_URL или --url')
    token=os.getenv('KAITEN_TOKEN') or getpass.getpass('Kaiten API token: ')
    if not token:
        p.error('Пустой токен')
    api=API(args.url,token)
    props=resolve_fields(api)
    catalogs={k:options(api,v['id']) for k,v in props.items()}
    # Freeze the set of IDs before changes; do not paginate while writing.
    ids=[args.card] if args.card else list(dict.fromkeys(c['id'] for b in boards for c in api.pages('/cards',board_id=b,condition=1)))
    print(f'Режим: {"APPLY" if args.apply else "DRY-RUN"}; карточек: {len(ids)}')
    stats=Counter()
    # Exclusive creation avoids silently overwriting a previous report.
    with Path(args.report).open('x',encoding='utf-8') as report:
        def log(row):
            report.write(json.dumps(row,ensure_ascii=False)+'\n'); report.flush()
        for cid in ids:
            row={'card_id':cid,'mode':'apply' if args.apply else 'dry-run','fields':{}}
            try:
                card=api.call('GET',f'/cards/{cid}')
                if card.get('board_id') not in boards or card.get('condition')!=1 or card.get('archived'):
                    row['status']='outside_scope'; stats['outside_scope']+=1; log(row); continue
                old=card.get('properties')
                if not isinstance(old,dict):
                    raise RuntimeError('Нет объекта properties: безопасная запись невозможна')
                values,warnings=extract(card.get('description'),card.get('text_format_type_id',1))
                row['warnings']=warnings
                patch={}
                for source,prop in props.items():
                    key=f'id_{prop["id"]}'
                    entry=row['fields'][prop['name']]={}
                    if old.get(key) not in (None,[], ''):
                        entry['status']='already_filled'; continue
                    vals=values.get(source)
                    if not vals:
                        entry['status']='missing_source'; continue
                    entry['values']=vals
                    result=[]; issues=[]
                    for val in vals:
                        ident,issue=choice(api,prop['id'],catalogs[source],val,args.apply and args.create_options)
                        if issue: issues.append({'value':val,'reason':issue})
                        else: result.append(ident)
                    if issues:
                        entry.update(status='unresolved',issues=issues); continue
                    patch[key]=list(dict.fromkeys(result)); entry['status']='planned'
                if args.apply and patch:
                    latest=api.call('GET',f'/cards/{cid}')
                    if latest.get('board_id') not in boards or latest.get('condition')!=1 or latest.get('archived') or latest.get('description')!=card.get('description') or not isinstance(latest.get('properties'),dict):
                        raise RuntimeError('Карточка изменилась перед записью; повторите миграцию')
                    patch={k:v for k,v in patch.items() if latest['properties'].get(k) in (None,[], '')}
                    if patch:
                        api.call('PATCH',f'/cards/{cid}',json={'properties':patch})
                        verified=api.call('GET',f'/cards/{cid}').get('properties',{})
                        if any(sorted(verified.get(k) or [])!=sorted(v) for k,v in patch.items()):
                            raise RuntimeError('Проверка после записи не совпала; проверьте карточку')
                row['status']=('updated' if args.apply else 'planned') if patch else 'no_changes'
                row['property_ids']=list(patch)
                stats[row['status']]+=1
                if row['warnings'] or any(e['status'] in ('unresolved','missing_source') for e in row['fields'].values()): stats['needs_review']+=1
                log(row)
            except (RuntimeError,ValueError,KeyError,TypeError) as e:
                row.update(status='error',error=str(e)); log(row); stats['error']+=1
                # Stop on any API/write error rather than risk repeated mutations.
                print(f'Остановлено на карточке {cid}: {e}',file=sys.stderr); break
    print(json.dumps(dict(stats),ensure_ascii=False)); print(f'Отчёт: {args.report}')
    return 1 if stats['error'] else 0


if __name__=='__main__':
    try:
        sys.exit(main())
    except (RuntimeError,ValueError,OSError) as e:
        print(f'Ошибка: {e}',file=sys.stderr); sys.exit(1)
