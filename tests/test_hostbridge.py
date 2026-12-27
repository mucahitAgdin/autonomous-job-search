"""Trusted native host protocol: synthetic observations, no external browser or application."""
import unittest,tempfile
from pathlib import Path
from datetime import timedelta
from dataclasses import replace
from ajs.models import Job,now
from ajs.storage import Store
from ajs.onboarding import validate_policy
from ajs.browser import register,resume_job
from ajs.hostbridge import start,form,intent,receipt
from ajs.schedule import DAYS

class NativeHostTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/"state.sqlite")
        p={"candidate_id":"synthetic-host","name":"Fictional Florist","email":"fixture@example.invalid","country":"CA","roles":["Florist"],"skills":["floral design"],"work_authorized":["CA"],"timezone":"UTC","modes":["on-site"],"employment_types":["full-time"],"confirmed":True}
        self.store.put("profile",p)
        self.store.put("config",{"window":{"start":(now()-timedelta(hours=1)).strftime("%H:%M"),"end":(now()+timedelta(hours=1)).strftime("%H:%M"),"days":list(DAYS),"timezone":"UTC"},"himalayas":False})
        a=validate_policy({"candidate_id":p["candidate_id"],"enabled":True,"mode":"automatic","execution":"browser","scope_type":"search_policy","expires":(now()+timedelta(days=1)).isoformat(),"sources":["official"],"roles":p["roles"],"countries":["CA"],"modes":p["modes"],"employment_types":p["employment_types"],"verified_employers_only":True,"share_fields":["name","email"],"daily_limit":3},p)
        self.store.put("authorization",a)
        self.j=Job("Synthetic Florist","Florist","official","https://fixture.example.invalid/listing",countries=["CA"],location="Toronto",mode="on-site",employment="full-time",work_authorization="CA",active=True,verified=True,employer_verified=True,eligibility_confirmed=True,eligibility_evidence="Synthetic eligibility",employer_domain="fixture.example.invalid",source_evidence="https://fixture.example.invalid/careers")
        self.r={"listing_signature":self.j.signature(),"automation_permitted":True,"restriction_evidence":"Controlled synthetic permission","link_evidence":"Synthetic official link","official_careers_url":"https://fixture.example.invalid/careers","application_url":"https://fixture.example.invalid/apply","expires":(now()+timedelta(days=1)).isoformat(),"form_id":"application","submit_label":"Apply","job_marker":"Florist","receipt_id":"receipt","receipt_pattern":r"Application received (?P<id>FIXTURE-\d+)","fields":{"name":"name","email":"email"},"field_labels":{"name":"Name","email":"Email"},"required":["name","email"]}
        self.jid=register(self.store,self.j,self.r)["id"]
    def tearDown(self):self.store.close();self.tmp.cleanup()
    def observation(self,lease):
        return {"lease":lease,"status":"ready","url":self.r["application_url"],"form_action":self.r["application_url"],"form_id":"application","submit_label":"Apply","job_marker":"Florist","method":"post","visible":True,"receipt_present":False,"submit_override":False,"controls":[{"name":"name","type":"text","label":"Name","required":True},{"name":"email","type":"email","label":"Email","required":True}]}
    def test_full_native_protocol(self):
        phase=start(self.store,self.jid)
        ob=self.observation(phase["lease"])
        filled=form(self.store,self.jid,ob);self.assertEqual(filled["fields"]["name"]["value"],"Fictional Florist")
        ready=intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]))
        self.assertEqual(self.store.row(self.jid)["status"],"SUBMISSION_UNVERIFIED")
        with self.assertRaises(ValueError):intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]))
        # Synthetic native-host receipt observation, NOT a live employer submission.
        result=receipt(self.store,self.jid,{"token":ready["token"],"url":self.r["application_url"],"receipt_id":"receipt","visible":True,"receipt_text":"Application received FIXTURE-1"})
        self.assertEqual(result["status"],"SUBMITTED")
        with self.assertRaises(ValueError):start(self.store,self.jid)
    def test_login_handoff_and_resume(self):
        phase=start(self.store,self.jid)
        outcome=form(self.store,self.jid,{"lease":phase["lease"],"status":"login","url":self.r["application_url"],"reason":"Synthetic sign in"})
        self.assertEqual(outcome["status"],"AWAITING_LOGIN")
        self.assertEqual(self.store.attempt_count(now().date().isoformat()),0)
        with self.assertRaises(ValueError):start(self.store,self.jid)
        resume_job(self.store,self.jid)
        phase=start(self.store,self.jid);self.assertEqual(form(self.store,self.jid,self.observation(phase["lease"]))["stage"],"FORM")
    def test_unknown_mandatory_and_changed_form(self):
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"])
        ob["controls"].append({"name":"unknown","type":"text","label":"Unknown mandatory question","required":True})
        self.assertEqual(form(self.store,self.jid,ob)["status"],"NEEDS_INPUT")
        resume_job(self.store,self.jid)
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"])
        form(self.store,self.jid,ob);ob["form_action"]="https://fixture.example.invalid/changed"
        with self.assertRaises(ValueError):intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]))
        self.assertFalse(self.store.previously_submitted(self.jid))
    def test_personal_consent_never_released(self):
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"])
        ob["controls"].append({"name":"consent","type":"checkbox","label":"I agree to terms","required":True})
        self.assertEqual(form(self.store,self.jid,ob)["status"],"AWAITING_USER")
        resume_job(self.store,self.jid)
        phase=start(self.store,self.jid);ob["lease"]=phase["lease"];ob["personally_completed"]=["consent"]
        out=form(self.store,self.jid,ob)
        self.assertEqual(set(out["fields"]),{"name","email"})
    def test_window_ends_before_native_intent(self):
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"]);form(self.store,self.jid,ob)
        cfg=self.store.get("config");cfg["window"]={"start":"00:00","end":"00:01","days":list(DAYS),"timezone":"UTC"};self.store.put("config",cfg)
        from ajs.budget import StopBudget
        with self.assertRaises(StopBudget):intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]),clock=lambda:now().replace(hour=12))
        self.assertFalse(self.store.previously_submitted(self.jid))
    def test_missing_receipt_is_uncertain(self):
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"]);form(self.store,self.jid,ob)
        ready=intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]))
        with self.assertRaises(ValueError):receipt(self.store,self.jid,{"token":ready["token"],"url":self.r["application_url"],"receipt_id":"receipt","visible":True,"receipt_text":"Thanks"})
        self.assertEqual(self.store.row(self.jid)["status"],"SUBMISSION_UNVERIFIED")
        with self.assertRaises(ValueError):start(self.store,self.jid)
    def test_unavailable_no_url_persisted(self):
        phase=start(self.store,self.jid)
        outcome=form(self.store,self.jid,{"lease":phase["lease"],"status":"unavailable","reason":"No native browser"})
        self.assertEqual(outcome["status"],"BLOCKED")
        self.assertEqual(self.store.row(self.jid)["status"],"BLOCKED")
    def test_changed_policy_values_require_reopen(self):
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"]);form(self.store,self.jid,ob)
        p=self.store.get("profile");p["name"]="Changed Fictional Name";self.store.put("profile",p)
        self.store.put("authorization",validate_policy(self.store.get("authorization"),p))
        with self.assertRaises(ValueError):intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]))
        self.assertFalse(self.store.previously_submitted(self.jid))
    def test_native_observed_confirmation_without_preknown_id(self):
        r=dict(self.r,native_only=True,receipt_mode="host_observed")
        del r["receipt_id"];del r["receipt_pattern"]
        register(self.store,self.j,r)
        phase=start(self.store,self.jid);ob=self.observation(phase["lease"])
        ob.update(method="native",action_evidence="Actual verified native application form permits candidate submit")
        form(self.store,self.jid,ob)
        ready=intent(self.store,self.jid,dict(ob,filled_verified=True,filled_fields=["name","email"]))
        with self.assertRaises(ValueError):receipt(self.store,self.jid,{"token":ready["token"],"url":r["application_url"],"visible":True,"new_confirmation":True,"employer_confirmed":True,"receipt_text":"Thanks"})
        result=receipt(self.store,self.jid,{"token":ready["token"],"url":r["application_url"],"visible":True,"new_confirmation":True,"employer_confirmed":True,"receipt_text":"Application successfully submitted."})
        self.assertEqual(result["receipt"]["application_id"],"")
        self.assertTrue(result["receipt"]["local_reference"].startswith("confirmation-"))
