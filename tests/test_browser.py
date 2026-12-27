"""Real Chromium over a controlled loopback form. No real employer or credential involved."""
import os,re,shutil,tempfile,threading,unittest,json,urllib.request,urllib.parse,http.cookiejar
from types import SimpleNamespace
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from datetime import timedelta
from dataclasses import replace,asdict
from unittest.mock import patch
from ajs.browser import PlaywrightHost,profile_digest,resume_digest,register,resume_job,strong_duplicate,validate_portal,validate_controls,Blocked
from ajs.adapters import Receipt
from ajs.engine import discover
from ajs.storage import Store
from ajs.models import Job,now
from ajs.onboarding import validate_policy,onboard
from ajs.schedule import DAYS

CHROMIUM=os.environ.get("AJS_CHROMIUM_EXECUTABLE")
class FormServer(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def html(self,body,code=200,headers=None):
        self.send_response(code);self.send_header("Content-Type","text/html; charset=utf-8")
        for k,v in (headers or {}).items():self.send_header(k,v)
        self.end_headers();self.wfile.write(body.encode())
    def do_GET(self):
        if self.path=="/jobs":
            return self.html(json.dumps(getattr(self.server,"listings",[])))
        if self.path=="/logout":
            return self.html("<h1>Signed out</h1>",headers={"Set-Cookie":"fixture_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"})
        if self.path=="/login":
            return self.html('<h1>Synthetic sign-in</h1><form action="/login" method="post"><input aria-label="Synthetic challenge" type="password"><button>Complete synthetic login</button></form>')
        title="Software Engineer" if self.path.startswith(("/software","/public-software")) else "Florist"
        if self.path.startswith("/software") and "fixture_session=ok" not in (self.headers.get("Cookie") or ""):
            self.send_response(302);self.send_header("Location","/login");self.end_headers();return
        if self.path=="/unsupported":return self.html("<h1>Florist</h1><p>Unsupported portal</p>")
        extra='<label>Unexpected mandatory answer<input name="unexpected" required></label>' if self.path=="/unknown" else ''
        return self.html(f'<h1>{title}</h1><form id="application" action="{self.path}" method="post" enctype="multipart/form-data"><label>Full name<input name="full_name" required></label><label>Email<input type="email" name="email" required></label><label>CV<input type="file" name="cv" required></label>{extra}<button type="submit">Apply now</button></form>')
    def do_POST(self):
        data=self.rfile.read(int(self.headers.get("Content-Length",0)))
        if self.path=="/login":
            return self.html("<h1>Signed in</h1>",headers={"Set-Cookie":"fixture_session=ok; Path=/; Max-Age=3600; HttpOnly; SameSite=Lax"})
        if self.path.startswith("/software") and "fixture_session=ok" not in (self.headers.get("Cookie") or ""):
            return self.html("Expired login",401)
        self.server.posts.append((self.path,data))
        return self.html(f'<div id="receipt">Application submitted. ID: FIXTURE-{len(self.server.posts)}</div>')

class ControlledHTTPHost:
    """Test-only transport. Real local HTTP and cookie jar, simulated browser/UI.
    Shares the production form control validation and engine submission logic.
    """
    simulated=True
    def __init__(self,jar):
        self.jar=jar;self.opener=urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar));self.values={}
    def capabilities(self):return {"browser":True,"simulated":True}
    def __enter__(self):return self
    def __exit__(self,*args):pass
    def login(self,base):
        with self.opener.open(urllib.request.Request(base+"/login",data=b"fixture=1")) as response:
            assert "Signed in" in response.read().decode()
    def open(self,rule,budget):
        budget.reserve("daily_requests")
        with self.opener.open(rule["application_url"]) as response:
            return SimpleNamespace(url=response.url,html=response.read().decode())
    def inspect(self,page,j,rule):
        if page.url.endswith("/login"):raise Blocked("AWAITING_LOGIN","Complete synthetic sign-in",page.url)
        if f'id="{rule["form_id"]}"' not in page.html:raise Blocked("BLOCKED","Verified form not found",page.url)
        if f'<h1>{rule["job_marker"]}</h1>' not in page.html:raise Blocked("BLOCKED","Wrong role",page.url)
        meta=[]
        for label,attrs in re.findall(r"<label>(.*?)<input([^>]+)></label>",page.html):
            name=re.search(r'name="([^"]+)"',attrs).group(1);kind=re.search(r'type="([^"]+)"',attrs)
            meta.append({"name":name,"label":label,"type":kind.group(1) if kind else "text","required":"required" in attrs})
        mapped,required,questions=validate_controls(meta,rule,page.url)
        return replace(j,form_confirmed=True,form_evidence=rule["link_evidence"],required_fields=list({k for n,(k,t) in mapped.items() if n in required}),questions=questions),mapped,page,rule,required
    def fill(self,page,form,mapped,fields,required,budget,check):
        self.values={}
        for name,(key,kind) in mapped.items():
            budget.check();check()
            value=fields.get(key)
            if value:self.values[name]=Path(value).read_text() if kind=="file" else value
    def submit(self,page,button,rule):
        # Actual controlled HTTP POST; no network outside loopback.
        data=urllib.parse.urlencode(self.values).encode()
        with self.opener.open(urllib.request.Request(page.url,data=data)) as response:
            body=response.read().decode()
        match=re.search(rule["receipt_pattern"],body)
        return Receipt(match["id"],match.group(0),True,True) if match else Receipt("","No receipt",False,True)

def mk_window():
    return {"start":(now()-timedelta(hours=1)).strftime("%H:%M"),"end":(now()+timedelta(hours=1)).strftime("%H:%M"),"days":list(DAYS),"timezone":"UTC"}

class BrowserTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.tmp.name)/"candidate.sqlite")
        self.cv=Path(self.tmp.name)/"synthetic.txt";self.cv.write_text("Fictional CV for controlled local form.")
        self.server=ThreadingHTTPServer(("127.0.0.1",0),FormServer);self.server.posts=[]
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True);self.thread.start()
        self.base="http://127.0.0.1:"+str(self.server.server_port)
        self.jar=http.cookiejar.CookieJar()
    def tearDown(self):
        self.store.close();self.server.shutdown();self.server.server_close();self.thread.join();self.tmp.cleanup()
    def setup_candidate(self,local=False):
        title="Florist" if local else "Software Engineer"
        # Exercise the actual guided onboarding, including one-time policy approval.
        answers={"Full name":"Synthetic Candidate","Email":"test@example.invalid","Country of residence (ISO code)":"CA","Target roles (comma-separated)":title,"Confirmed skills (comma-separated)":"flower arranging" if local else "Python","Countries with confirmed work authorization":"CA","Work modes (remote,hybrid,on-site)":"on-site" if local else "remote","Employment types (full-time,part-time,contract,temporary,internship)":"full-time","Private CV path (optional)":str(self.cv),"Target cities/regions (optional; blank for any)":"Toronto" if local else "", "Daily job search start HH:MM":mk_window()["start"],"Daily job search stop HH:MM":mk_window()["end"],"Enable autonomous ordinary applications within an approved policy? yes/no":"yes","Allow independently verified employers meeting all criteria and permitting automation? yes/no":"yes","Confirm the displayed profile, schedule and scope? Type YES":"YES"}
        with patch("ajs.onboarding.question",side_effect=lambda label,default="":answers.get(label,default)),patch("builtins.print"):
            result=onboard(self.store)
        self.assertTrue(result["authorization_enabled"]);self.assertTrue(result["automatic_execution_scheduled"])
        p=self.store.get("profile")
        a=self.store.get("authorization")
        # Only the test explicitly binds the generated policy to a synthetic adapter/source.
        self.store.put("authorization",dict(a,simulation=True,sources=["mock"]))
        cfg=self.store.get("config");cfg["himalayas"]=False;self.store.put("config",cfg)
        return p
    def listing(self,path,local=False,employer="Synthetic Employer"):
        title="Florist" if local else "Software Engineer"
        domain=employer.lower().replace(" ","-")+".example.invalid"
        j=Job(employer,title,"mock","https://"+domain+path,countries=["CA"],mode="on-site" if local else "remote",employment="full-time",location="Toronto" if local else "Remote",required=["flower arranging" if local else "Python"],work_authorization="CA" if local else "",active=True,verified=True,employer_verified=True,eligibility_confirmed=True,eligibility_evidence="Controlled employer listing meets requirements",employer_domain=domain)
        r={"listing_signature":j.signature(),"automation_permitted":True,"restriction_evidence":"Synthetic test operator authorizes controlled browser form","link_evidence":"Controlled official listing links exact application form","official_careers_url":"https://"+domain+"/careers","application_url":self.base+path,"expires":(now()+timedelta(days=1)).isoformat(),"form_id":"application","submit_label":"Apply now","job_marker":title,"receipt_id":"receipt","receipt_pattern":r"Application submitted\. ID: (?P<id>FIXTURE-\d+)","fields":{"full_name":"name","email":"email","cv":"resume"},"field_labels":{"full_name":"Full name","email":"Email","cv":"CV"},"required":["full_name","email","cv"]}
        if not local:r["login_url"]=self.base+"/login"
        return j,r
    def host(self):
        if os.environ.get("AJS_TEST_REAL_BROWSER")=="1":
            h=PlaywrightHost(self.store,simulated=True,executable=CHROMIUM,site=self.base)
            if not h.capabilities()["browser"]:self.skipTest("Runnable Chromium unavailable")
            return h
        return ControlledHTTPHost(self.jar)
    def run_jobs(self,host=None,clock=None,temporary=None):
        return discover(self.store,[],execute=True,browser_host=host or self.host(),clock=clock,temporary=temporary)
    def test_remote_login_resume_and_dedup_real_browser(self):
        self.setup_candidate();j,r=self.listing("/software")
        register(self.store,j,r,synthetic=True)
        result=self.run_jobs();self.assertEqual(result["results"][0]["status"],"AWAITING_LOGIN",result)
        self.assertEqual(len(self.server.posts),0)
        # User completes synthetic login personally in a separately opened persistent context.
        # Test clicks the controlled challenge; no credentials, cookies exported or bypassed.
        with self.host() as h:
            if isinstance(h,ControlledHTTPHost):h.login(self.base)
            else:
                page=h.context.new_page();page.goto(self.base+"/login");page.get_by_role("button",name="Complete synthetic login").click()
                self.assertTrue(page.get_by_text("Signed in").is_visible())
        resume_job(self.store,j.id)
        result=self.run_jobs();self.assertEqual(result["simulated_submissions"],1,result)
        self.assertEqual(len(self.server.posts),1);self.assertIn("Synthetic Candidate",urllib.parse.unquote_plus(self.server.posts[0][1].decode()));self.assertIn("Fictional CV",urllib.parse.unquote_plus(self.server.posts[0][1].decode()))
        self.assertEqual(self.store.row(j.id)["status"],"SIMULATED_SUBMITTED")
        self.assertTrue(register(self.store,j,r,synthetic=True)["duplicate"])
        other=replace(j,url=j.url+"-copy",requisition="another-board-id")
        register(self.store,other,dict(r,listing_signature=other.signature()),synthetic=True)
        self.run_jobs();self.assertEqual(len(self.server.posts),1)
    def test_local_nontech_unknown_and_unsupported_continue(self):
        self.setup_candidate(local=True)
        for path,employer in [("/unknown","One Florist"),("/unsupported","Two Florist"),("/florist","Three Florist")]:
            j,r=self.listing(path,True,employer);register(self.store,j,r,synthetic=True)
        result=self.run_jobs();states={x["status"] for x in result["results"]}
        self.assertEqual(states,{"NEEDS_INPUT","BLOCKED","SIMULATED_SUBMITTED"},result)
        self.assertEqual(len(self.server.posts),1);self.assertEqual(self.server.posts[0][0],"/florist")
    def test_browser_unavailable(self):
        self.setup_candidate(True);j,r=self.listing("/florist",True);register(self.store,j,r,synthetic=True)
        host=PlaywrightHost(self.store,simulated=True,executable="/missing/invalid/chromium")
        result=self.run_jobs(host);self.assertEqual(result["results"][0]["status"],"BLOCKED",result)
        self.assertIn("unavailable",result["results"][0]["rationale"]["blocker"].lower());self.assertFalse(self.server.posts)
    def test_stop_boundary_and_one_time(self):
        self.setup_candidate(True);j,r=self.listing("/florist",True);register(self.store,j,r,synthetic=True)
        cfg=self.store.get("config");cfg["window"]={"start":"00:00","end":"00:01","days":list(DAYS),"timezone":"UTC"};self.store.put("config",cfg)
        t=now().replace(hour=12,minute=0)
        result=self.run_jobs(clock=lambda:t);self.assertEqual(result["stopped"],"outside_window");self.assertFalse(self.server.posts)
        temp={"start":(t-timedelta(seconds=1)).isoformat(),"end":(t+timedelta(minutes=1)).isoformat()}
        self.store.put("one_time_window",temp)
        result=self.run_jobs(clock=lambda:t,temporary=temp);self.assertEqual(result["simulated_submissions"],1,result)
    def test_expired_login_and_others_continue(self):
        self.setup_candidate()
        j,r=self.listing("/software",False, "First Employer");k,s=self.listing("/public-software",False,"Second Employer")
        register(self.store,j,r,synthetic=True)
        # Authenticate then clear cookie via fixture origin logout simulated by a fresh profile.
        with self.host() as h:
            if isinstance(h,ControlledHTTPHost):h.login(self.base);self.jar.clear()
            else:
                page=h.context.new_page();page.goto(self.base+"/login");page.get_by_role("button",name="Complete synthetic login").click()
                page.goto(self.base+"/logout")
                self.assertTrue(page.get_by_text("Signed out").is_visible())
        register(self.store,k,s,synthetic=True)
        self.assertEqual({x["status"] for x in self.run_jobs()["results"]},{"AWAITING_LOGIN","SIMULATED_SUBMITTED"})
        self.assertEqual(len(self.server.posts),1)
    def test_stop_during_fill_keeps_checkpoint_no_post(self):
        self.setup_candidate(True);j,r=self.listing("/florist",True);register(self.store,j,r,synthetic=True)
        t=now().replace(hour=12,minute=0,second=0,microsecond=0)
        cfg=self.store.get("config");cfg["window"]={"start":"12:00","end":"12:01","days":list(DAYS),"timezone":"UTC"};self.store.put("config",cfg)
        clock=[t]
        class SlowHost(ControlledHTTPHost):
            def fill(inner,*args):
                super().fill(*args);clock[0]=t+timedelta(minutes=1)
        result=self.run_jobs(SlowHost(self.jar),clock=lambda:clock[0])
        self.assertEqual(result["stopped"],"outside_window");self.assertEqual(result["remaining"],1);self.assertFalse(self.server.posts)
    def test_changed_cv_revokes(self):
        self.setup_candidate(True);j,r=self.listing("/florist",True);register(self.store,j,r,synthetic=True)
        self.cv.write_text("Changed file")
        result=self.run_jobs(PlaywrightHost(self.store,simulated=True,executable="/missing"))
        self.assertIn("CV",result["results"][0]["rationale"]["blocker"]);self.assertFalse(self.server.posts)
    def test_disallowed_portal_rejected(self):
        self.setup_candidate(True);j,r=self.listing("/florist",True)
        with self.assertRaises(ValueError):register(self.store,j,dict(r,automation_permitted=False),synthetic=True)
        with self.assertRaises(ValueError):validate_portal(j,r) # loopback and mock cannot be production
    def test_imported_receipt_company_role_duplicate(self):
        self.setup_candidate(True);j,r=self.listing("/florist",True)
        previous=replace(j,source="official",url="https://"+j.employer_domain+"/former-board",location="Toronto Downtown")
        jid=self.store.record(previous,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"confirmed-receipt","confirmed":True,"simulated":False,"evidence":"Synthetic imported receipt"})
        self.assertEqual(strong_duplicate(self.store,j),jid)
        register(self.store,j,r,synthetic=True)
        self.assertEqual(self.run_jobs()["duplicates_prevented"],1);self.assertFalse(self.server.posts)

if __name__=="__main__":unittest.main()
