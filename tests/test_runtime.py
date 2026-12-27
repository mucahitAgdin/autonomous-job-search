import unittest,tempfile,json,os,io,zipfile
from pathlib import Path
from datetime import timedelta
from dataclasses import replace
from unittest.mock import patch
from ajs.models import Job,now,validate_profile
from ajs.storage import Store
from ajs.matching import evaluate,prepare
from ajs.engine import discover
from ajs.adapters import MockSubmitter,ATS,Receipt
from ajs.mail import monitor,Message,notify
from ajs.resume import extract
from ajs.cli import tick

def candidate(**changes):
    return {"candidate_id":"synth","name":"Test Candidate","email":"test@example.invalid","country":"CA","roles":["Nurse"],"skills":["triage"],"licenses":["RN"],"work_authorized":["CA"],"timezone":"UTC","confirmed":True,"allow_stretch":True,**changes}

def job(**changes):
    values=dict(employer="Test Hospital",title="Nurse",source="mock",url="https://test.example.invalid/job",countries=["CA"],required=["triage"],licenses=["RN"],work_authorization="CA",active=True,verified=True,eligibility_confirmed=True,form_confirmed=True,required_fields=["name","email"],employer_domain="test.example.invalid")
    return Job(**(values|changes))

class Feed:
    def __init__(self,*jobs): self.jobs=jobs
    def discover(self): return list(self.jobs)
class Mail:
    name="synthetic"
    def __init__(self,*messages): self.data=messages
    def messages(self,since): return iter(self.data)

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.tmp.name)/"state.sqlite")
        self.store.put("profile",candidate())
    def tearDown(self): self.store.close();self.tmp.cleanup()
    def auth(self,*jobs,**changes):
        self.store.put("authorization",dict(enabled=True,mode="automatic",simulation=True,candidate_id="synth",expires=(now()+timedelta(days=1)).isoformat(),employers=["Test Hospital"],sources=["mock"],share_fields=["name","email"],job_ids=[j.id for j in jobs],daily_limit=3)|changes)
    def test_candidate_missing(self):
        with self.assertRaises(ValueError): validate_profile({"name":"A"})
    def test_empty_work_auth_valid(self): self.assertEqual(validate_profile(candidate(work_authorized=[]))["work_authorized"],[])
    def test_wrong_roles_type(self):
        with self.assertRaises(ValueError): validate_profile(candidate(roles="Nurse"))
    def test_professions(self):
        self.assertTrue(evaluate(candidate(),job())["eligible"])
        p=candidate(roles=["Teacher"],skills=["lesson planning"],licenses=["QTS"],country="GB",work_authorized=["GB"])
        j=job(title="Teacher",required=["lesson planning"],countries=["GB"],licenses=["QTS"],work_authorization="GB")
        self.assertTrue(evaluate(p,j)["eligible"])
    def test_geo(self): self.assertFalse(evaluate(candidate(),job(countries=["US"]))["eligible"])
    def test_authorization(self): self.assertFalse(evaluate(candidate(),job(work_authorization="US"))["eligible"])
    def test_license(self): self.assertFalse(evaluate(candidate(licenses=[]),job())["eligible"])
    def test_stretch(self): self.assertTrue(evaluate(candidate(),job(preferred=["ICU"]))["eligible"])
    def test_expired(self): self.assertFalse(evaluate(candidate(),job(deadline=(now()-timedelta(days=1)).isoformat()))["eligible"])
    def test_scam(self): self.assertFalse(evaluate(candidate(),job(description="Please pay an application fee"))["eligible"])
    def test_existing_network(self): self.assertFalse(evaluate(candidate(existing_talent_networks=["Test Hospital"]),job())["eligible"])
    def test_missing_answer(self): self.assertIn("Question",prepare(candidate(),job(questions=["Question"]))[1])
    def test_legal(self): self.assertTrue(prepare(candidate(confirmed_answers={"I agree":"yes"}),job(questions=["I agree"]))[1])
    def test_dry_run(self):
        j=job();a=MockSubmitter();self.auth(j)
        r=discover(self.store,[Feed(j)],False,a)
        self.assertEqual(a.calls,0);self.assertEqual(r["real_submissions"],0);self.assertEqual(r["ready"],1)
    def test_unauthorized(self):
        a=MockSubmitter();r=discover(self.store,[Feed(job())],True,a)
        self.assertEqual(a.calls,0);self.assertEqual(r["manual_handoff"],1)
    def test_job_scope(self):
        j=job();other=job(url="https://test.example.invalid/other",title="Nurse II")
        self.auth(other);a=MockSubmitter()
        self.assertEqual(discover(self.store,[Feed(j)],True,a)["manual_handoff"],1);self.assertEqual(a.calls,0)
    def test_expired_consent(self):
        j=job();self.auth(j,expires=(now()-timedelta(seconds=1)).isoformat())
        a=MockSubmitter();discover(self.store,[Feed(j)],True,a);self.assertEqual(a.calls,0)
    def test_daily_limit(self):
        j=job();k=job(url="https://test.example.invalid/2",location="Different clinic")
        self.auth(j,k,daily_limit=1);a=MockSubmitter();r=discover(self.store,[Feed(j,k)],True,a)
        self.assertEqual(a.calls,1);self.assertEqual(r["limit_or_reserved"],1)
    def test_dedup(self):
        j=job();k=replace(j,url=j.url+"?utm_source=foo")
        r=discover(self.store,[Feed(j,k)]);self.assertEqual(r["duplicates_prevented"],1)
    def test_success(self):
        j=job();self.auth(j);a=MockSubmitter()
        r=discover(self.store,[Feed(j)],True,a);self.assertEqual(r["simulated_submissions"],1);self.assertEqual(r["real_submissions"],0)
        self.assertEqual(discover(self.store,[Feed(j)],True,a)["duplicates_prevented"],1);self.assertEqual(a.calls,1)
    def test_uncertain_restart(self):
        j=job();self.auth(j);a=MockSubmitter(True);r=discover(self.store,[Feed(j)],True,a)
        self.assertEqual(r["unverified"],1)
        path=self.store.path;self.store.close();self.store=Store(path)
        self.assertEqual(discover(self.store,[Feed(j)],True,a)["duplicates_prevented"],1)
        self.assertEqual(a.calls,1)
    def test_interrupted_intent(self):
        j=job();self.auth(j);jid=self.store.record(j,"READY",{})
        self.assertTrue(self.store.reserve(jid,now().date().isoformat(),3))
        a=MockSubmitter();discover(self.store,[Feed(j)],True,a);self.assertEqual(a.calls,0)
    def test_pause(self):
        self.store.put("paused",True);self.assertTrue(discover(self.store,[Feed(job())])["paused"])
    def test_overlap(self):
        with self.store.lock():
            with self.assertRaises(BlockingIOError):
                with self.store.lock(): pass
    def test_mail_matching_dedup(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{})
        self.store.update(jid,"SUBMITTED",{"application_id":"APP1","confirmed":True})
        self.store.put("email_consent",True)
        m=Message("m1","Recruiter <hr@test.example.invalid>","Nurse interview","Please schedule an interview",now().isoformat(),"https://mail.example.invalid/m1",authenticated=True)
        r=monitor(self.store,Mail(m));self.assertEqual(r["updates"],1);self.assertEqual(self.store.row(jid)["status"],"INTERVIEW")
        self.assertEqual(monitor(self.store,Mail(m))["processed"],0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0],1)
    def test_mail_unverified_sender(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"APP1"})
        self.store.put("email_consent",True)
        m=Message("m2","hr@test.example.invalid","Nurse offer letter","offer letter",now().isoformat(),"https://mail.example.invalid/m2")
        self.assertEqual(monitor(self.store,Mail(m))["updates"],0);self.assertEqual(self.store.row(jid)["status"],"SUBMITTED")
    def test_mail_receipt_no_alert(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"APP1"})
        self.store.put("email_consent",True)
        monitor(self.store,Mail(Message("m3","hr@test.example.invalid","Nurse application received","thank you for applying",now().isoformat(),"https://mail.example.invalid/m3",authenticated=True)))
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0],0)
    def test_ats_discovery_only(self):
        with patch("ajs.adapters.request_json",return_value={"jobs":[{"title":"Nurse","absolute_url":"https://boards.greenhouse.io/test/jobs/1","id":1,"location":{"name":"Toronto"},"content":"Care"}]}):
            jobs=ATS("greenhouse","test","Test Hospital","test.example.invalid").discover()
        self.assertTrue(jobs[0].verified);self.assertFalse(jobs[0].eligibility_confirmed);self.assertFalse(jobs[0].form_confirmed)
    def test_cv(self):
        p=Path(self.tmp.name)/"test.txt";p.write_text("triage");self.assertEqual(extract(p),"triage")
        d=Path(self.tmp.name)/"cv.docx"
        with zipfile.ZipFile(d,"w") as z:z.writestr("word/document.xml",'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:p><w:r><w:t>nurse</w:t></w:r></w:p></w:document>')
        self.assertEqual(extract(d),"nurse")
    def test_tick(self):
        self.store.put("config",{"himalayas":False,"window":{"start":"00:00","end":"01:00","days":["mon","tue","wed","thu","fri","sat","sun"],"timezone":"UTC"}})
        t=now().replace(hour=0,minute=30)
        with patch("ajs.cli.now",return_value=t),patch("ajs.budget.now",return_value=t):
            self.assertEqual(tick(self.store,"discovery",True)["real_submissions"],0)
            self.assertEqual(tick(self.store,"discovery"),{"due":False})
    def test_notification_consent(self): self.assertEqual(notify(self.store)["sent"],0)
