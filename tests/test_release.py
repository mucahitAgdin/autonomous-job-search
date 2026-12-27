import unittest,tempfile,json,base64,os
from pathlib import Path
from datetime import datetime,timezone,timedelta
from dataclasses import replace
from unittest.mock import patch,MagicMock
from ajs.schedule import active_window,next_start,window_id,DAYS
from ajs.budget import Budget
from ajs.storage import Store
from ajs.engine import discover,permit
from ajs.cli import tick,wait_seconds
from ajs.discovery import Himalayas,board_from_host
from ajs.candidate import save_candidate_job,verified_arguments
from ajs.mail import Gmail,Outlook,Message,monitor,extract_deadline
from ajs.onboarding import onboard,parse_schedule
from ajs.matching import evaluate
from ajs.models import Job,now
from ajs.adapters import MockSubmitter
from test_runtime import candidate,job,Feed,Mail

def stamp(s): return datetime.fromisoformat(s.replace("Z","+00:00"))
def window(start="15:00",end="18:00",tz="Europe/Istanbul",days=None):
    return {"start":start,"end":end,"timezone":tz,"days":list(DAYS) if days is None else days}

class WindowTests(unittest.TestCase):
    def test_exact_boundaries(self):
        w=window()
        self.assertIsNone(active_window(w,stamp("2026-12-27T11:59:59Z")))
        self.assertTrue(active_window(w,stamp("2026-12-27T12:00:00Z")))
        self.assertTrue(active_window(w,stamp("2026-12-27T14:59:59Z")))
        self.assertIsNone(active_window(w,stamp("2026-12-27T15:00:00Z")))
    def test_overnight_selected_start_day(self):
        w=window("22:00","02:00","UTC",["mon"])
        a=active_window(w,stamp("2026-12-28T22:00:00Z"))
        b=active_window(w,stamp("2026-12-29T01:59:59Z"))
        self.assertEqual(a,b)
        self.assertIsNone(active_window(w,stamp("2026-12-29T02:00:00Z")))
        self.assertIsNone(active_window(w,stamp("2026-12-29T22:00:00Z")))
    def test_dst_spring_nonexistent_start(self):
        w=window("02:30","04:00","America/New_York")
        self.assertIsNone(active_window(w,stamp("2026-03-08T06:59:59Z")))
        self.assertEqual(active_window(w,stamp("2026-03-08T07:00:00Z"))[0],stamp("2026-03-08T07:00:00Z"))
        self.assertIsNone(active_window(w,stamp("2026-03-08T08:00:00Z")))
    def test_dst_fall_repeated_hour_one_window(self):
        w=window("01:15","01:45","America/New_York")
        a=active_window(w,stamp("2026-11-01T05:30:00Z"))
        b=active_window(w,stamp("2026-11-01T06:30:00Z"))
        self.assertEqual(a,b);self.assertEqual(a[1],stamp("2026-11-01T06:45:00Z"))
    def test_invalid_equal_times(self):
        with self.assertRaises(ValueError): active_window(window("15:00","15:00"),now())
    def test_natural_settings(self):
        result=parse_schedule("Every day from 15:00 to 18:00, Europe/Istanbul",window("09:00","12:00","UTC",["mon"]))
        self.assertEqual(result,window())
        self.assertEqual(parse_schedule("hafta içi 14.00 17.00",result)["days"],list(DAYS[:5]))

class ReleaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.store=Store(Path(self.tmp.name)/"db.sqlite");self.store.put("profile",candidate())
    def tearDown(self): self.store.close();self.tmp.cleanup()
    def config(self,**changes):
        self.store.put("config",{"window":window("12:00","15:00","UTC"),"limits":{"batch_size":2,"daily_jobs":10},"himalayas":False}|changes)
    def policy(self,j,**changes):
        self.store.put("authorization",{"enabled":True,"mode":"automatic","scope_type":"search_policy","simulation":True,"candidate_id":"synth","expires":(now()+timedelta(days=1)).isoformat(),"sources":["mock"],"employer_domains":["test.example.invalid"],"roles":["Nurse"],"countries":["CA"],"modes":["remote"],"employment_types":["full-time"],"share_fields":["name","email"],"approved_answers":{},"daily_limit":3}|changes)
    def verified_job(self,**changes):
        return job(**({"mode":"remote","employment":"full-time","employer_verified":True,"eligibility_evidence":"controlled verified fields","form_evidence":"controlled standard form"}|changes))
    def test_idle_zero_work_even_force(self):
        self.config()
        feed=MagicMock();sub=MockSubmitter()
        result=discover(self.store,[feed],True,sub,clock=lambda:stamp("2026-12-27T15:00:00Z"))
        self.assertEqual(result["stopped"],"outside_window")
        feed.discover.assert_not_called();self.assertEqual(sub.calls,0)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM usage").fetchone()[0],0)
    def test_stop_during_revalidation(self):
        self.config();j=self.verified_job();self.policy(j)
        current=[stamp("2026-12-27T12:00:00Z")]
        class Adapter(MockSubmitter):
            def revalidate(self,job,fields):
                current[0]=stamp("2026-12-27T15:00:00Z");return True
        a=Adapter()
        result=discover(self.store,[Feed(j)],True,a,clock=lambda:current[0])
        self.assertEqual(a.calls,0);self.assertEqual(result["stopped"],"outside_window")
        self.assertEqual(result["remaining"],1)
    def test_inflight_completed_after_end_no_second_submit(self):
        self.config();j=self.verified_job();k=replace(j,url="https://test.example.invalid/2",location="other");self.policy(j)
        current=[stamp("2026-12-27T12:00:00Z")]
        class Adapter(MockSubmitter):
            def submit(self,*args):
                out=super().submit(*args);current[0]=stamp("2026-12-27T15:01:00Z");return out
        a=Adapter()
        result=discover(self.store,[Feed(j,k)],True,a,clock=lambda:current[0])
        self.assertEqual(a.calls,1);self.assertEqual(result["simulated_submissions"],1);self.assertEqual(result["remaining"],1)
    def test_policy_new_job_evidence_and_exception(self):
        j=self.verified_job();self.policy(j);a=MockSubmitter()
        self.assertTrue(permit(self.store,candidate(),j,{"name":"Test Candidate","email":"test@example.invalid"},a))
        self.assertFalse(permit(self.store,candidate(),replace(j,form_evidence=""),{"email":"x"},a))
        self.assertFalse(permit(self.store,candidate(),replace(j,questions=["I consent"],sensitive=True),{"email":"x"},a))
        r=discover(self.store,[Feed(j)],True,a)
        self.assertEqual(r["simulated_submissions"],1)
    def test_budget_and_interruption_resume(self):
        self.config(limits={"batch_size":1,"daily_jobs":1});j=job();k=replace(j,url="https://test.example.invalid/2",location="other")
        t=lambda:stamp("2026-12-27T12:10:00Z")
        r=discover(self.store,[Feed(j,k)],clock=t,scheduled=True)
        self.assertEqual(r["processed"],1);self.assertEqual(r["remaining"],1)
        path=self.store.path;self.store.close();self.store=Store(path)
        r=discover(self.store,[Feed(j,k)],clock=t,scheduled=True)
        self.assertEqual(r["stopped"],"daily_jobs_limit");self.assertEqual(r["remaining"],1)
        r=discover(self.store,[],clock=lambda:stamp("2026-12-28T12:10:00Z"),scheduled=True)
        self.assertEqual(r["processed"],1);self.assertEqual(r["remaining"],0)
    def test_duplicate_scheduled_window(self):
        self.config(demo_fixture=True)
        t=stamp("2026-12-27T12:10:00Z")
        with patch("ajs.cli.now",return_value=t),patch("ajs.budget.now",return_value=t):
            first=tick(self.store,"discovery")
            second=tick(self.store,"discovery")
            third=tick(self.store,"discovery")
        self.assertGreater(first["processed"],0)
        self.assertEqual(third,{"due":False})
        self.assertEqual(first["discovered"],3);self.assertEqual(second.get("discovered",0),0)
    def test_no_status_regression_after_request(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"APP1","confirmed":True})
        self.store.put("email_consent",True)
        m=Message("m1","hr@test.example.invalid","Nurse ek bilgi","Son tarih 2027-01-05 17:00 +03:00",now().isoformat(),"https://mail.example.invalid/m1",authenticated=True)
        r=monitor(self.store,Mail(m));self.assertEqual(r["actions"],1);self.assertEqual(self.store.row(jid)["status"],"SUBMITTED")
        self.assertEqual(discover(self.store,[Feed(j)])["duplicates_prevented"],1)
        self.assertEqual(self.store.row(jid)["status"],"SUBMITTED")
        r=monitor(self.store,Mail(replace(m,id="m2",text="Son tarih 2027-01-06 17:00 +03:00")))
        self.assertEqual(r["actions"],1)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM actions").fetchone()[0],2)
    def test_migrate_legacy_needs_input(self):
        j=job();jid=self.store.record(j,"NEEDS_INPUT",{});self.store.update(jid,"NEEDS_INPUT",{"application_id":"APP1","confirmed":True})
        path=self.store.path;self.store.close();self.store=Store(path)
        self.assertEqual(self.store.row(jid)["status"],"SUBMITTED")
    def test_multilingual_synonyms_uncertain_skill(self):
        p=candidate(roles=["Yazılım Mühendisi"],skills=["JS"],licenses=[])
        j=job(title="Senior Software Developer",required=["JavaScript","Rust"],licenses=[])
        r=evaluate(p,j);self.assertFalse(r["hard"]);self.assertTrue(r["potential"]);self.assertIn("Required skill unconfirmed: Rust",r["unknown"]);self.assertTrue(r["evidence"])
    def test_himalayas_normalization_handoff_and_tracker(self):
        source=Himalayas(candidate(),1)
        x={"title":"Nurse","companyName":"Example Clinic","companySlug":"example","applicationLink":"https://himalayas.app/companies/example/jobs/nurse/apply?source=api","guid":"https://himalayas.app/companies/example/jobs/nurse","expiryDate":(now()+timedelta(days=5)).timestamp(),"pubDate":now().timestamp(),"locationRestrictions":["Canada"],"timezoneRestrictions":[],"employmentType":"Full Time"}
        with patch("ajs.discovery.request_json",return_value={"jobs":[x]}) as get:
            jobs,state=source.page({})
        self.assertEqual(jobs[0].url,x["applicationLink"]);self.assertIn("country=CA",get.call_args.args[0])
        r=discover(self.store,[Feed(*jobs)]);self.assertEqual(r["manual_handoff"],1)
        plan=save_candidate_job(self.store,jobs[0])
        self.assertFalse(plan["submission"]);self.assertEqual(plan["arguments"]["app_link"],x["applicationLink"])
        self.assertEqual(verified_arguments(plan,{"properties":{k:{} for k in plan["arguments"]},"required":["title","company_name"]})["status"],"saved")
        runner=MagicMock(return_value=True);self.assertEqual(save_candidate_job(self.store,jobs[0],True,runner)["tracker_state"],"SAVED");runner.assert_called_once()
        self.assertTrue(save_candidate_job(self.store,jobs[0],True,runner)["already_recorded"])
    def test_dynamic_board_derivation(self):
        b=board_from_host("Example","https://company.example/careers","https://jobs.lever.co/example/job-abc","Employer careers link")
        self.assertEqual(b["board"],"example")
        with self.assertRaises(ValueError): board_from_host("Example","https://himalayas.app/jobs/x","https://jobs.lever.co/example","unverified")
    def test_fresh_onboard(self):
        self.store.close();self.store=Store(Path(self.tmp.name)/"fresh.sqlite")
        r=onboard(self.store,True);self.assertTrue(r["onboarded"]);self.assertEqual(tick(self.store,"discovery")["real_submissions"],0)
    def test_full_gmail_controlled_fixture(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"APP1","confirmed":True})
        self.store.put("email_consent",True)
        headers=[{"name":"From","value":"hr@test.example.invalid"},{"name":"Subject","value":"Nurse additional information APP1"},{"name":"Authentication-Results","value":"mx.google.com; dkim=pass; dmarc=pass header.from=test.example.invalid"}]
        body=base64.urlsafe_b64encode(b"Please provide additional information. Deadline 2027-01-05 17:00 +03:00").decode()
        fixture={"internalDate":str(int(now().timestamp()*1000)),"payload":{"mimeType":"text/plain","headers":headers,"body":{"data":body}}}
        with patch("ajs.mail.request_json",side_effect=[{"messages":[{"id":"abc"}]},fixture]) as get:
            r=monitor(self.store,Gmail("synthetic-token",trust_authserv="mx.google.com"))
        self.assertEqual(r["actions"],1);self.assertEqual(r["updates"],0)
        self.assertTrue(all(call.kwargs.get("data") is None for call in get.call_args_list))
        action=dict(self.store.db.execute("SELECT * FROM actions").fetchone());self.assertEqual(action["deadline"],"2027-01-05T14:00:00+00:00")
        self.assertTrue(json.loads(action["evidence"])["authenticated"])
    def test_graph_controlled_body_fixture(self):
        payload={"value":[{"id":"x","from":{"emailAddress":{"address":"hr@test.example.invalid"}},"subject":"Entrevista Nurse","body":{"content":"<p>Fecha límite 2027-01-05 17:00 UTC</p>"},"receivedDateTime":now().isoformat(),"webLink":"https://outlook.office.com/mail/x"}]}
        with patch("ajs.mail.request_json",return_value=payload) as get:
            m=list(Outlook("synthetic-token").messages(now().isoformat()))[0]
        self.assertFalse(m.authenticated);self.assertEqual(extract_deadline(m),"2027-01-05T17:00:00+00:00")
        self.assertIsNone(get.call_args.kwargs.get("data"))
    def test_ambiguous_deadline(self):
        m=Message("m","sender","Deadline","2026-12-30 17:00",now().isoformat(),"")
        self.assertIsNone(extract_deadline(m))

    def test_retry_backoff_does_not_consume_empty_batches(self):
        from ajs.adapters import APIError
        self.config(limits={"daily_batches":3})
        class Paged:
            calls=0
            def key(self): return "retry-source"
            def page(self,state):
                self.calls+=1
                if self.calls==1: raise APIError(429,"3600")
                return [job()],{"done":True}
        source=Paged()
        start=stamp("2026-12-27T12:00:00Z")
        r=discover(self.store,[source],clock=lambda:start,scheduled=True)
        self.assertEqual(r["deferred_until"],"2026-12-27T13:00:00+00:00")
        for mins in (1,2,3,4):
            discover(self.store,[source],clock=lambda:start+timedelta(minutes=mins),scheduled=True)
        self.assertEqual(source.calls,1)
        self.assertEqual(self.store.db.execute("SELECT amount FROM usage WHERE kind='daily_batches'").fetchone()[0],1)
        r=discover(self.store,[source],clock=lambda:start+timedelta(hours=1),scheduled=True)
        self.assertEqual(source.calls,2);self.assertEqual(r["processed"],1)

    def test_preview_and_execution_cursors_isolated(self):
        self.config();j=self.verified_job();self.policy(j)
        class Paged:
            states=[]
            def key(self): return "two-page"
            def page(self,state):
                self.states.append(dict(state))
                return [j],{"page":2,"done":False}
        src=Paged();t=lambda:stamp("2026-12-27T12:00:00Z")
        discover(self.store,[src],clock=t,scheduled=True)
        a=MockSubmitter();r=discover(self.store,[src],True,a,clock=t,scheduled=True)
        self.assertEqual(src.states,[{},{}]);self.assertEqual(r["simulated_submissions"],1)

    def test_unfortunately_not_explicit_rejection(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"APP1","confirmed":True});self.store.put("email_consent",True)
        m=Message("r","hr@test.example.invalid","Nurse interview APP1","Unfortunately, our interviewer is unavailable at the original time. Please send alternate availability.",now().isoformat(),"https://mail.example.invalid/r",authenticated=True)
        monitor(self.store,Mail(m))
        self.assertNotEqual(self.store.row(jid)["status"],"REJECTED")

    def test_email_cutoff_before_followup_read(self):
        self.store.put("email_consent",True)
        allowed=[True]
        def request(*args,**kwargs):
            allowed[0]=False
            return {"messages":[{"id":"abc"}]}
        with patch("ajs.mail.request_json",side_effect=request) as get:
            r=monitor(self.store,Gmail("fixture",allowed=lambda:allowed[0]),allowed=lambda:allowed[0])
        self.assertEqual(get.call_count,1);self.assertFalse(r["complete"]);self.assertIsNone(self.store.get("mail_checkpoint:gmail"))

    def test_localized_deadline(self):
        m=Message("m","x","Son tarih","5 Ocak 2027 17:00 Europe/Istanbul",now().isoformat(),"")
        self.assertEqual(extract_deadline(m),"2027-01-05T14:00:00+00:00")

    def test_legacy_start_only_force_disabled(self):
        self.store.put("config",{"discovery_time":"09:00"})
        self.assertEqual(tick(self.store,"discovery",True)["reason"],"configure_window")

    def test_force_outside_disabled(self):
        self.config()
        t=stamp("2026-12-27T15:00:00Z")
        with patch("ajs.cli.now",return_value=t),patch("ajs.cli.sources") as source:
            r=tick(self.store,"discovery",True)
        self.assertEqual(r["reason"],"outside_window");source.assert_not_called()

    def test_distinct_requests_without_deadline(self):
        j=job();jid=self.store.record(j,"SUBMITTED",{});self.store.update(jid,"SUBMITTED",{"application_id":"APP1","confirmed":True});self.store.put("email_consent",True)
        m=Message("a","hr@test.example.invalid","Nurse APP1 additional information","Please provide reference details",now().isoformat(),"https://mail.example.invalid/a",authenticated=True)
        self.assertEqual(monitor(self.store,Mail(m))["actions"],1)
        self.assertEqual(monitor(self.store,Mail(replace(m,id="b")))["actions"],0)
        self.assertEqual(monitor(self.store,Mail(replace(m,id="c",text="Please provide updated availability")))["actions"],1)

    def test_request_budget_guard(self):
        from ajs.adapters import request_json
        from ajs.budget import bound,StopBudget
        self.config(limits={"daily_requests":1})
        budget=Budget(self.store,candidate(),clock=lambda:stamp("2026-12-27T12:00:00Z"))
        with bound(budget),patch("ajs.adapters.urllib.request.build_opener") as opener:
            response=opener.return_value.open.return_value.__enter__.return_value;response.read.return_value=b'{}'
            request_json("https://himalayas.app/jobs/api/search")
            with self.assertRaises(StopBudget): request_json("https://himalayas.app/jobs/api/search")
        self.assertEqual(opener.call_count,1)

    def test_mcp_transport_mocked(self):
        import asyncio
        from types import SimpleNamespace
        from unittest.mock import AsyncMock
        from ajs.candidate import remote_save
        j=Job("Example","Nurse","himalayas","https://himalayas.app/companies/example/jobs/nurse/apply",source_credit="Himalayas")
        from ajs.candidate import tracker_plan
        plan=tracker_plan(j)
        budget=Budget(self.store,candidate())
        schema={"properties":{k:{} for k in plan["arguments"]},"required":["title","company_name"]}
        session=MagicMock();session.initialize=AsyncMock();session.list_tools=AsyncMock(return_value=SimpleNamespace(tools=[SimpleNamespace(name="save_job",inputSchema=schema)]));session.call_tool=AsyncMock(return_value=SimpleNamespace(isError=False))
        client=MagicMock();client.__aenter__=AsyncMock(return_value=session);client.__aexit__=AsyncMock(return_value=False)
        transport=MagicMock();transport.__aenter__=AsyncMock(return_value=(object(),object(),None));transport.__aexit__=AsyncMock(return_value=False)
        try: import mcp
        except ImportError: self.skipTest("optional mcp SDK absent")
        with patch("mcp.client.streamable_http.streamablehttp_client",return_value=transport),patch("mcp.ClientSession",return_value=client):
            self.assertTrue(asyncio.run(remote_save(plan,"synthetic-token",budget)))
        session.call_tool.assert_awaited_once_with("save_job",plan["arguments"])
