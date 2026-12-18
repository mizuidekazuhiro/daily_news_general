import pytest
from src.intelligence_watch_tag_review import fields, intervals, review, reserve, settle, safe_source

def test_native_fields():
    assert fields({"Topics":dict(type="multi_select",multi_select=[dict(name="物流")]),
                   "Type":dict(type="select",select=dict(name="事故")),
                   "BodyPreview":dict(type="rich_text",rich_text=[])})=={"Topics":["物流"],"Type":["事故"]}
    with pytest.raises(ValueError):
        fields({"Tags":dict(type="multi_select",multi_select=[],has_more=True)})

def test_overlap():
    windows=intervals("2026-12-30","2027-01-01")
    assert windows[0][0]=="2026-12-30" and windows[-1][1]=="2027-01-02"
    assert all(a[1]==b[0] for a,b in zip(windows,windows[1:]))

def test_no_paywall():
    assert not safe_source("nikkei","https://example.org/news")
    assert not safe_source("general","https://example.org/news")
    assert not safe_source("worldsteel.org","https://worldsteel.org.example.com/news")
    assert not safe_source("worldsteel.org","http://worldsteel.org/news")

def test_limits():
    import sqlite3
    from contextlib import closing
    with closing(sqlite3.connect(":memory:",isolation_level=None)) as db:
        assert reserve(db,"a","2026-12",9_999_999_999)
        assert not reserve(db,"a","2026-12",1)
        with pytest.raises(RuntimeError):
            reserve(db,"b","2026-12",2)
        settle(db,"a",300,{"verdict":"hold"})
        assert not reserve(db,"a","2027-01",1)
        assert reserve(db,"b","2027-01",10_000_000_000)
        with pytest.raises(RuntimeError):
            reserve(db,"c","2027-01",1)

def test_clues():
    base=dict(uid='a',title='架空産業の新工場が完成',body='',tags={},local=[],terms=[],selected=False)
    a=review(**base)
    b=review(**{**base,'tags':{'Topics':['電池'],'Country':['India','Indonesia']}})
    assert b['rank']>a['rank'] and b['candidate'] and not b['confirmed']
    assert review(**{**base,'title':'市場の概況','tags':{'Country':['Japan']}})['candidate'] is False
    assert '要確認' in review(**{**base,'title':'工場の建設中止を否定','tags':{'Sector':['材料']}})['events']
    assert review(**{**base,'title':'決算発表','body':'別件。'*3000+'新工場が竣工。','tags':{'Topics':['液晶']}})['candidate']
    assert review(**{**base,'title':'新商品','selected':True})['candidate']
    assert review(**{**base,'title':'取引先の発表','tags':{'Topics':['合弁']}})['candidate']


def test_no_negative_tag_bonus():
    assert not review('n','新商品','',{'Tags':['決算だけで投資文脈なし','単なる株価記事']},[],[],False,3)['candidate']


def test_reader(monkeypatch,tmp_path):
    import hashlib,sqlite3,json
    from contextlib import closing
    from src import intelligence_watch_tag_review as t
    monkeypatch.setattr(t,"AREA",tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY","dummy")
    text="Production was halted last week."
    a=dict(uid="local-id",source="example.org",url="https://example.org/article",text=text,
           approved_hash=hashlib.sha256(text.encode()).hexdigest(),rights_url="https://example.org/rights",
           public=True,local=True,external=True,screened=True,no_personal=True,terms_checked=True,coverage="PARTIAL_TEXT")
    with pytest.raises(PermissionError):
        t.request_body(dict(a,text="Changed"))
    with pytest.raises(PermissionError):
        t.request_body(dict(a,external=False))
    assert b"local-id" not in t.request_body(a)[0]
    good=dict(stage="実施",finding="生産を停止",quote="Production was halted",uncertainty="期間",next_check="再開時期")
    requests=[]
    class Response:
        status_code=200
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def json(self):
            return dict(model=t.MODEL,status="completed",usage=dict(input_tokens=200,output_tokens=50),
                output=[dict(content=[dict(type="output_text",text=json.dumps(good))])])
    def send(*args,**kwargs):
        requests.append(kwargs["allow_redirects"])
        return Response()
    with closing(sqlite3.connect(":memory:",isolation_level=None)) as db:
        for i in range(2):
            assert t.read_public(db,a,send)==good
        assert requests==[False]
        assert t.account(db)["spent_nano"]==375000
        good["finding"]="金額は999円"
        with pytest.raises(ValueError):
            t.parse(Response().json(),t.request_body(a)[1],text)
    def timeout(*a,**kw):raise TimeoutError
    with closing(sqlite3.connect(":memory:",isolation_level=None)) as db:
        with pytest.raises(TimeoutError):
            t.read_public(db,a,timeout)
        with pytest.raises(RuntimeError):
            t.read_public(db,a,send)
        assert t.account(db)['pending_nano']>0 and requests==[False]
        (tmp_path/'stop-ai').touch()
        assert t.read_public(db,a,send) is None


def test_publish(tmp_path):
    from src.intelligence_watch_tag_review import publish
    from src.intelligence_watch_digest import block,rich
    from uuid import uuid4
    master,page,bid=[str(uuid4()) for _ in range(3)]
    pointer=tmp_path/'page.json'
    one=block(rich('最初'))
    two=block(rich('次の日'))
    class Client:
        title=None
        changes=0
        def children(self,uid):
            if uid==master:
                if self.title:yield dict(type="child_page",id=page,child_page=dict(title=self.title))
            else:yield self.first
        def send(self,path,body=None,method=None):
            if path=='pages':
                self.title=body['properties']['title']['title'][0]['text']['content']
                self.first=dict(body['children'][0],id=bid,parent=dict(page_id=page))
                raise TimeoutError
            if path=='pages/'+page:
                return dict(parent=dict(page_id=master),properties=dict(title=dict(title=[dict(plain_text=self.title)])))
            if method=='PATCH':
                self.changes+=1
                self.first.update(body)
            return self.first
    api=Client()
    with pytest.raises(TimeoutError):publish(api,master,one,pointer)
    assert publish(api,master,one,pointer)['page']==page
    assert publish(api,master,two,pointer)['patched']
    assert not publish(api,master,two,pointer)['patched']
    api.first.update(block(rich('人が編集')))
    with pytest.raises(RuntimeError):publish(api,master,one,pointer)
    assert api.changes==1

def test_coalesced_runs_and_style_protection():
    from src.intelligence_watch_digest import rich,block
    from src.intelligence_watch_tag_review import fingerprint,classify
    assert fingerprint(block(rich("A"),rich("B")))==fingerprint(block(rich("AB")))
    assert fingerprint(block(rich("AB",bold=True)))!=fingerprint(block(rich("AB")))
    assert "供給変化" not in classify("再開発で販売が増加")
    assert "供給変化" in classify("工場で操業再開")
    assert "設備・操業" not in classify("完成車のみ")
    assert "通商・政策" not in classify("制裁金")


def test_wrong_stage():
    from src.intelligence_watch_tag_review import parse
    import json
    v=dict(quote="taken full control",stage="決定",finding="支配権を取得",uncertainty="金額",next_check="契約")
    response=dict(status="completed",output=[dict(content=[dict(type="output_text",text=json.dumps(v))])])
    with pytest.raises(ValueError,match="stage"):
        parse(response,{},"The company has today taken full control of the facility.")

def test_no_regulatory_loss_and_quota():
    from src.intelligence_watch_tag_review import allowance
    r=review('abc','当局、競争法違反で制裁金を決定','',{'Country':['EU']},[],[],False)
    assert r['candidate'] and r["events"]==["規制・法務"]
    d="2026-12-30"
    cache={str(i):{"checked":d} for i in range(12)}
    assert allowance(cache,d)==0
    assert allowance(cache,"2026-12-31")==12
