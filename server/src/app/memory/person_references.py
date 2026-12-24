"""Stable inline person references, rendered from the current directory."""
import hashlib
import json
import re
from unicodedata import category

from app.core.security import normalized
TOKEN=re.compile(r'\{\{person:(person-[0-9a-f]{12})\}\}')


def is_name_call(text, names):
    def decoration(char):
        return char.isspace() or category(char)[0] in 'PS' or char in '\ufe0e\ufe0f'

    def core(value):
        value = normalized(value).casefold()
        start, end = 0, len(value)
        while start < end and decoration(value[start]):
            start += 1
        while end > start and decoration(value[end - 1]):
            end -= 1
        return value[start:end]

    message = core(text)
    aliases = {alias for name in names if (alias := core(name))}
    if not message or not aliases:
        return False
    # An alias can be a prefix of another, so keep every valid split point.
    reachable = {0}
    for index, char in enumerate(message):
        if index not in reachable:
            continue
        if decoration(char):
            reachable.add(index + 1)
        for alias in aliases:
            if message.startswith(alias, index):
                reachable.add(index + len(alias))
    return len(message) in reachable


def person_reference(uid):
    return 'person-'+hashlib.sha256(uid.encode()).hexdigest()[:12]


def token_for(uid):
    return '{{person:'+person_reference(uid)+'}}'


def directory(db):
    alias_row=db.execute("SELECT value FROM settings WHERE key='person_id_aliases'").fetchone()
    aliases=json.loads(alias_row[0]) if alias_row else {}
    return [{'id':p['id'],'names':json.loads(p['names_json']),
        'legacy_ids':[uid for uid,target in aliases.items() if target==p['id']],
        'identities':[dict(i) for i in db.execute('SELECT platform,external_id FROM identities WHERE person_id=?',(p['id'],))]}
        for p in db.execute('SELECT id,names_json FROM people')]


def normalize_person_references(text,people):
    aliases={person_reference(uid):p['id'] for p in people for uid in p.get('legacy_ids',[])}
    text=TOKEN.sub(lambda m:token_for(aliases[m[1]]) if m[1] in aliases else m[0],text)
    known={person_reference(p['id']) for p in people}
    if any(ref not in known for ref in TOKEN.findall(text)):
        raise ValueError('事件正文引用了不存在的人物')
    without_tokens=TOKEN.sub('',text)
    if '{{person:' in without_tokens:
        raise ValueError('人物引用格式无效')
    names={}
    for p in people:
        if p['names'] and len(p['names'][0])>=2:
            names.setdefault(p['names'][0],set()).add(p['id'])
    replacements={name:token_for(next(iter(ids))) for name,ids in names.items() if len(ids)==1}
    for p in people:
        for identity in p.get('identities',[]):
            if identity['platform']=='qq':
                replacements['QQ'+identity['external_id']]=token_for(p['id'])
    # Protect existing tokens and replace only unambiguous canonical names/accounts.
    def replace(part):
        if not replacements:return part
        pattern='|'.join(re.escape(k) for k in sorted(replacements,key=len,reverse=True))
        return re.sub(r'(?<![A-Za-z0-9_])(?:'+pattern+r')(?![A-Za-z0-9_])',lambda m:replacements[m[0]],part)
    protected=r'(\{\{person:person-[0-9a-f]{12}\}\}|“[^”]*”|‘[^’]*’|"[^"\n]*")'
    parts=re.split(protected,text)
    return ''.join(part if TOKEN.fullmatch(part) or part.startswith(('“','‘','"')) else replace(part) for part in parts)


def render_person_references(text,people):
    names={person_reference(p['id']):(p['names'][0] if p['names'] else '未命名人物') for p in people}
    names.update({person_reference(uid):(p['names'][0] if p['names'] else '未命名人物') for p in people for uid in p.get('legacy_ids',[])})
    return TOKEN.sub(lambda m:names.get(m[1],'未命名人物'),text)


def validate_event_participant_mentions(text, participants, people):
    references = set(TOKEN.findall(text))
    prose = TOKEN.sub('', text).casefold()
    by_id = {person['id']: person for person in people}
    name_owners = {}
    for person in people:
        for name in person['names']:
            if name.strip():
                name_owners.setdefault(name.casefold(), set()).add(person['id'])

    missing = []
    for uid in dict.fromkeys(participants):
        person = by_id[uid]
        ids = [uid, *person.get('legacy_ids', [])]
        if any(person_reference(person_id) in references for person_id in ids):
            continue
        if any(name_owners.get(name.casefold()) == {uid}
               and re.search(r'(?<![a-z0-9_])' + re.escape(name.casefold()) + r'(?![a-z0-9_])', prose)
               for name in person['names']):
            continue
        missing.append(person['names'][0] if person['names'] else '未命名人物')
    if missing:
        raise ValueError('事件正文未提及关联人物：' + '、'.join(missing))
