"""Local report: do not copy source text to the Notion publication channel."""
from html import escape as esc
from contextlib import closing
import collections
import datetime as dt
import json
import sqlite3
from src.intelligence_watch_inquiry import stages, norm
from src.intelligence_watch_discovery import sha

JST=dt.timezone(dt.timedelta(hours=9))


def report_html(db,path,result,summary):
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as reader:
        questions,plans=json.loads(reader.execute("SELECT config FROM rq_log ORDER BY at DESC LIMIT 1").fetchone()[0])[:2]
    if sha(json.dumps([result["version"],plans],ensure_ascii=False,sort_keys=True))!=result["config"]:
        raise RuntimeError("changed questions")
    refs=collections.defaultdict(list)
    for url,issuer,meta,hits in db.execute("""SELECT s.url,s.issuer,v.meta,a.matches
        FROM version v JOIN source s USING(id) JOIN answer a USING(id,at)
        WHERE a.config=? AND s.state='ACTIVE' AND v.at=(SELECT max(t.at) FROM version t WHERE t.id=v.id)
        ORDER BY v.at DESC""",(result["config"],)):
        for item in json.loads(hits):
            refs[item["topic"]].append((issuer,url,json.loads(meta),item))
    blocks=['<!doctype html><html lang="ja"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>公開資料の照合</title><style>body{max-width:940px;margin:auto;padding:4%;font:16px/1.7 system-ui;overflow-wrap:anywhere}h1{font-size:26px}summary{font-weight:bold;cursor:pointer;padding:14px 0}details{border-top:1px solid #999}a{color:#111}small{color:#555}</style>',
        '<h1>公開資料の照合</h1><p>'+dt.datetime.fromtimestamp(summary["start"],JST).strftime("%Y/%m/%d %H:%M JST")+
        '　資料 '+str(summary["documents"])+'件　本文改訂候補　当日 '+str(summary["today"])+'件 ／ 7日 '+str(summary["week"])+'件 ／ 月初来 '+str(summary["month"])+'件</p>',
        '<p>記載箇所の候補。発行元は投資主体と異なる場合があります。過去資料の収録は新着に含めません。</p>']
    for key,q in questions.items():
        plan=plans[key]
        blocks.append('<details><summary>'+esc(q[0])+'　'+str(len(refs[key]))+'箇所</summary><p>検索条件　'+
            esc(q[1] or ' ＋ '.join('／'.join(g) for g in plan['groups']) or '設定確認待ち')+'</p><p>次の確認　'+esc(plan['next'])+'</p>')
        if not refs[key]:
            blocks.append('<p>今回の資料では該当記載を検出できません。</p>')
        for issuer,url,meta,item in sorted(refs[key],key=lambda v:(v[3]['weak'],v[3]['method']=='partial')):
            page=item['page']
            route='参考・要照合' if item['weak'] else '直接記載候補'
            labels='、'.join(item['stage']) or '段階不明'
            blocks.append(f'<p><a href="{esc(url)}#page={page}">{esc(issuer)}　p.{page}</a>　{route}　{esc(labels)}　'+
                esc(meta.get('published') or '公表日不明')+'<br><small>'+esc(meta['quality'])+' ／ '+
                esc(item['method'])+' ／ 段落 '+esc(', '.join(str(n+1) for n in item['indices']) or '確認待ち')+'</small></p>')
        blocks.append('</details>')
    blocks.append('<h2>資料改訂の履歴</h2>')
    changed=False
    for url,stamp,items,prior in db.execute("""WITH v AS (SELECT id,at,content,lag(content) OVER
         (PARTITION BY id ORDER BY at) AS prior FROM version) SELECT url,at,x.units,y.units FROM v
         JOIN source USING(id) JOIN passage x ON v.content=x.content JOIN passage y ON v.prior=y.content
         WHERE v.content<>v.prior ORDER BY at DESC"""):
        def facts(raw):
            return {(u['page'],s) for u in json.loads(raw) for s in stages(norm(u["text"]))}
        before,after=facts(prior),facts(items)
        changed=True
        blocks.append('<p>'+dt.datetime.fromtimestamp(stamp,JST).strftime('%Y/%m/%d')+'　<a href="'+esc(url)+'">改訂元</a>　段階表現の増減（要照合）　'+esc(str(sorted(before-after)))+' → '+esc(str(sorted(after-before)))+'</p>')
    if not changed:
        blocks.append('<p>同一URLの本文改訂は未検出です。</p>')
    return ''.join(blocks)+'</html>'
