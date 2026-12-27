import argparse,json,os,sys,time
from pathlib import Path
from datetime import timedelta
from zoneinfo import ZoneInfo
from .models import validate_profile,dt,now,Job
from .storage import Store
from .adapters import ATS,FixtureSource,MockSubmitter
from .engine import discover
from .mail import Gmail,Outlook,monitor,notify
from .resume import extract
from .discovery import Himalayas,DemoSource,board_from_host
from .candidate import save_candidate_job
from .onboarding import onboard,parse_schedule,parse_limits,validate_policy,edit_profile
from .schedule import validate_window,window_for,active_window,next_start,window_id,DAYS
from .budget import validate_limits,DEFAULTS,Budget
from .browser import PlaywrightHost,register,resume_job,validate_portal,auth_base,strong_duplicate


def read(path): return json.loads(Path(path).read_text())
def emit(value): print(json.dumps(value,ensure_ascii=False,indent=2))
def sources(store):
    config=store.get("config",{})
    result=[]
    if config.get("demo_fixture"): result.append(DemoSource())
    if config.get("himalayas",not config.get("fixtures") and not config.get("demo_fixture") and "window" in config and "remote" in store.get("profile",{}).get("modes",[])): result.append(Himalayas(store.get("profile"),validate_limits(config.get("limits",{}))["max_source_pages"]))
    for cfg in config.get("boards",[]):
        adapter=ATS(**cfg)
        adapter.employer_verified=bool(store.get("board_evidence:"+cfg["source"]+":"+cfg["board"]))
        result.append(adapter)
    # Fixture is explicit synthetic-only and never used by real submission adapter.
    for path in config.get("fixtures",[]): result.append(FixtureSource(path))
    return result

def run_discovery(store,execute=False,locked=False,scheduled=False,temporary=None):
    config=store.get("config",{})
    if not temporary and not window_for(config,store.get("profile",{})) and not (config.get("fixtures") or config.get("demo_fixture")): raise ValueError("Configure a discovery window first")
    if execute and (config.get("fixtures") or config.get("demo_fixture")): raise ValueError("Fixtures cannot execute production submissions")
    if locked: return discover(store,sources(store),execute,scheduled=scheduled,temporary=temporary)
    with store.lock(): return discover(store,sources(store),execute,scheduled=scheduled,temporary=temporary)

def run_monitor(store,locked=False):
    if not store.get("email_consent",False) or store.get("paused",False): return {"paused_or_not_authorized":True}
    provider=store.get("config",{}).get("email_provider")
    w=window_for(store.get("config",{}),store.get("profile",{}),"monitor")
    if w and not active_window(w,now()): return {"due":False,"reason":"outside_email_window"}
    if not locked:
        with store.lock(): return run_monitor(store,locked=True)
    if provider not in {"gmail","outlook"}: raise ValueError("Set email_provider to gmail or outlook")
    def allowed():
        w=window_for(store.get("config",{}),store.get("profile",{}),"monitor")
        return bool(store.get("email_consent",False) and not store.get("paused",False) and (not w or active_window(w,now())))
    if not allowed(): return {"due":False}
    reader=Gmail if provider=="gmail" else Outlook
    result=monitor(store,reader(trust_authserv=store.get("config",{}).get("trusted_authserv"),allowed=allowed),max_messages=int(store.get("config",{}).get("email_batch_size",100)),allowed=allowed)
    result["notification"]=notify(store,allowed=allowed)
    return result

def tick(store,workflow,force=False):
    with store.lock(): return _tick_locked(store,workflow,force)

def _tick_locked(store,workflow,force=False):
    config=store.get("config",{}); profile=store.get("profile")
    if not profile or store.get("paused",False): return {"paused_or_unconfigured":True}
    instant=now(); previous=store.db.execute("SELECT completed FROM runs WHERE name=?",(workflow,)).fetchone()
    window=window_for(config,profile,workflow)
    interval=active_window(window,instant) if window else None
    if window and not interval: return {"due":False,"reason":"outside_window","next_start":next_start(window,instant).isoformat()}
    if workflow=="discovery":
        if not window:
            return {"due":False,"reason":"configure_window"}
        wid=window_id(interval)
        mode="execute" if config.get("scheduled_execute",False) else "preview"
        runkey=(wid+":"+mode) if wid else None
        if runkey and store.get("completed_window")==runkey and not force: return {"due":False}
        if runkey and dt(store.get("deferred:"+runkey,"1970-01-01T00:00:00Z"))>instant: return {"due":False,"reason":"source_backoff"}
        result=run_discovery(store,config.get("scheduled_execute",False),locked=True,scheduled=True)
        if runkey and result.get("deferred_until"): store.put("deferred:"+runkey,result["deferred_until"])
        if runkey and (result.get("complete") or str(result.get("stopped","")).endswith("_limit")):
            store.put("completed_window",runkey)
        if result.get("stopped")=="outside_window": return result
    else:
        if not store.get("email_consent",False): return {"due":False,"reason":"email_not_authorized"}
        minutes=max(15,int(config.get("monitor_interval_minutes",60)))
        if not force and previous and instant-dt(previous[0])<timedelta(minutes=minutes): return {"due":False}
        result=run_monitor(store,locked=True)
    store.db.execute("INSERT OR REPLACE INTO runs VALUES (?,?)",(workflow,now().isoformat()))
    return result

def wait_seconds(store,workflows):
    config=store.get("config",{});p=store.get("profile")
    if not p or store.get("paused",False): return 300
    instant=now(); waits=[]
    for workflow in workflows:
        w=window_for(config,p,workflow)
        interval=active_window(w,instant) if w else None
        if w and not interval:
            start=next_start(w,instant); waits.append(max(1,(start-instant).total_seconds()) if start else 300);continue
        if workflow=="discovery":
            if not w: waits.append(300)
            elif store.get("completed_window")==window_id(interval)+(":execute" if config.get("scheduled_execute",False) else ":preview"):
                start=next_start(w,instant);waits.append(max(1,(start-instant).total_seconds()) if start else 300)
            else:
                key=window_id(interval)+(":execute" if config.get("scheduled_execute",False) else ":preview")
                retry=store.get("deferred:"+key)
                if retry and dt(retry)>instant: waits.append((dt(retry)-instant).total_seconds())
                else: waits.append(max(15,int(config.get("batch_interval_seconds",60))))
        else:
            if not store.get("email_consent",False): waits.append(300);continue
            prev=store.db.execute("SELECT completed FROM runs WHERE name='monitor'").fetchone()
            waits.append(max(1,((dt(prev[0])+timedelta(minutes=max(15,int(config.get("monitor_interval_minutes",60)))))-instant).total_seconds()) if prev else 1)
    # Cheap local settings refresh (max five minutes), no network/LLM outside windows.
    return min(300,max(1,min(waits or [300])))

def demo(store):
    if store.get("profile"): raise ValueError("Demo requires a fresh empty database")
    end=(now()+timedelta(days=7)).isoformat()
    profile={"candidate_id":"demo-001","name":"Synthetic Candidate","email":"demo@example.invalid","country":"CA","roles":["Registered Nurse"],"skills":["triage","care planning"],"work_authorized":["CA"],"licenses":["RN"],"timezone":"America/Toronto","confirmed":True,"allow_stretch":True}
    store.put("profile",profile)
    class Jobs:
        def discover(self):
            return [Job("Example Clinic","Registered Nurse","mock","https://clinic.example.invalid/nurse",countries=["CA"],required=["triage"],preferred=["critical care"],licenses=["RN"],work_authorization="CA",active=True,verified=True,eligibility_confirmed=True,form_confirmed=True,required_fields=["name","email"],deadline=end,employer_domain="clinic.example.invalid"),Job("Example Clinic","Registered Nurse","mock","https://clinic.example.invalid/nurse?utm_source=other",countries=["CA"],required=["triage"],preferred=["critical care"],licenses=["RN"],work_authorization="CA",active=True,verified=True,eligibility_confirmed=True,form_confirmed=True,required_fields=["name","email"],deadline=end,employer_domain="clinic.example.invalid"),Job("Other Clinic","Registered Nurse","mock","https://other.example.invalid/role",countries=["US"],active=True,verified=True,eligibility_confirmed=True,form_confirmed=True)]
    with store.lock(): return discover(store,[Jobs()])

def main(argv=None):
    parser=argparse.ArgumentParser(description="Private, provider-neutral job search runtime")
    parser.add_argument("--state",default=os.environ.get("AJS_STATE",str(Path.home()/".local/state/ajs/state.sqlite")))
    sub=parser.add_subparsers(dest="cmd",required=True)
    for cmd in ["profile","configure","authorize","import-history","confirm-job"]:
        p=sub.add_parser(cmd); p.add_argument("file")
        if cmd in {"authorize","import-history","confirm-job"}: p.add_argument("--confirm",action="store_true",required=True)
    sub.add_parser("edit-profile")
    sub.add_parser("capabilities")
    p=sub.add_parser("enable-auto");p.add_argument("--days",type=int,default=30);p.add_argument("--domains",default="");p.add_argument("--verified-employers",action="store_true");p.add_argument("--confirm",action="store_true")
    p=sub.add_parser("register-portal");p.add_argument("file");p.add_argument("--verified",action="store_true",required=True)
    p=sub.add_parser("record-host-job");p.add_argument("file");p.add_argument("--verified",action="store_true",required=True)
    sub.add_parser("host-search-permit")
    sub.add_parser("confirm-answer")
    p=sub.add_parser("resume-application");p.add_argument("id")
    p=sub.add_parser("browser-login");p.add_argument("id")
    p=sub.add_parser("run-once");p.add_argument("--minutes",type=int,required=True);p.add_argument("--confirm",action="store_true",required=True);p.add_argument("--native-host",action="store_true")
    p=sub.add_parser("host-open");p.add_argument("id")
    for action in ("host-form","host-intent","host-receipt"):
        p=sub.add_parser(action);p.add_argument("id");p.add_argument("file")

    p=sub.add_parser("onboard");p.add_argument("--demo",action="store_true");p.add_argument("--start");p.add_argument("--end");p.add_argument("--timezone")
    p=sub.add_parser("settings");p.add_argument("text",nargs="?");p.add_argument("--confirm",action="store_true");p.add_argument("--email",action="store_true")
    p=sub.add_parser("schedule");p.add_argument("--start",required=True);p.add_argument("--end",required=True);p.add_argument("--days",default="all");p.add_argument("--timezone",required=True);p.add_argument("--email",action="store_true");p.add_argument("--confirm",action="store_true",required=True)
    p=sub.add_parser("limits");p.add_argument("--daily-applications",type=int);p.add_argument("--batch-size",type=int);p.add_argument("--daily-jobs",type=int);p.add_argument("--daily-requests",type=int);p.add_argument("--daily-batches",type=int);p.add_argument("--model-tokens",type=int);p.add_argument("--model-cost-microusd",type=int);p.add_argument("--confirm",action="store_true",required=True)
    p=sub.add_parser("register-board");p.add_argument("--employer",required=True);p.add_argument("--careers-url",required=True);p.add_argument("--board-url",required=True);p.add_argument("--evidence",required=True);p.add_argument("--confirm",action="store_true",required=True)
    p=sub.add_parser("handoff");p.add_argument("id")
    p=sub.add_parser("candidate-track");p.add_argument("id");p.add_argument("--execute",action="store_true");p.add_argument("--confirm",action="store_true")
    p=sub.add_parser("record-submission");p.add_argument("id");p.add_argument("--receipt",required=True);p.add_argument("--evidence",required=True);p.add_argument("--confirm",action="store_true",required=True)
    p=sub.add_parser("resolve-action");p.add_argument("id");p.add_argument("--confirm",action="store_true",required=True)
    sub.add_parser("cost")
    sub.add_parser("window-status")
    p=sub.add_parser("extract-cv");p.add_argument("file")
    p=sub.add_parser("draft"); p.add_argument("id")
    p=sub.add_parser("discover");g=p.add_mutually_exclusive_group();g.add_argument("--execute",action="store_true");g.add_argument("--dry-run",action="store_true")
    for cmd in ["demo","monitor","export","pause","resume","revoke","status"]: sub.add_parser(cmd)
    p=sub.add_parser("consent");p.add_argument("kind",choices=["email","notification"]);p.add_argument("decision",choices=["grant","revoke"]);p.add_argument("--confirm",action="store_true",required=True)
    p=sub.add_parser("tick");p.add_argument("workflow",choices=["discovery","monitor"]);p.add_argument("--force",action="store_true")
    p=sub.add_parser("serve");p.add_argument("--once",action="store_true");p.add_argument("--force",action="store_true");p.add_argument("--workflow",choices=["discovery","monitor","both"],default="both")
    p=sub.add_parser("delete");p.add_argument("--confirm",action="store_true",required=True)
    args=parser.parse_args(argv)
    if args.cmd=="extract-cv":
        print(extract(args.file));return
    os.umask(0o077)
    state_path=Path(args.state).expanduser().resolve()
    if any((parent/".git").exists() for parent in state_path.parents):
        parser.error("Private state must be outside source repositories")
    store=Store(args.state)
    try:
        cmd=args.cmd
        if cmd=="onboard": emit(onboard(store,args.demo,args.start,args.end,args.timezone))
        elif cmd=="edit-profile": emit(edit_profile(store))
        elif cmd=="capabilities":
            provider=store.get("config",{}).get("email_provider")
            emit({"browser":PlaywrightHost(store).capabilities(),"scheduling":{"local_cli":True,"host_provisioned":False},"email":{"configured_provider":provider,"consent":store.get("email_consent",False),"live_access_verified":False},"note":"Native host browser/session capabilities are separate; check them directly. Browser availability is not site permission."})
        elif cmd=="enable-auto":
            p=store.get("profile")
            if not p:raise ValueError("Onboard first")
            cfg=store.get("config",{})
            if not args.domains and not args.verified_employers:raise ValueError("Select employer domains or --verified-employers")
            a=validate_policy({"enabled":True,"mode":"automatic","execution":"browser","scope_type":"search_policy","candidate_id":p["candidate_id"],"expires":(now()+timedelta(days=args.days)).isoformat(),"sources":["official","greenhouse","lever","ashby"],"employer_domains":[x.strip() for x in args.domains.split(",") if x.strip()],"verified_employers_only":args.verified_employers,"roles":p["roles"]+p.get("approved_adjacent_roles",[]),"countries":p.get("target_countries",[p["country"]]),"modes":p.get("modes",[]),"employment_types":p.get("employment_types",[]),"share_fields":[k for k in ("name","first_name","last_name","email","phone","resume","answers") if k=="email" or p.get({"resume":"resume_path","answers":"confirmed_answers"}.get(k,k))],"approved_answers":p.get("confirmed_answers",{}),"daily_limit":validate_limits(cfg.get("limits",{}))["daily_applications"]},p)
            if args.confirm:
                with store.transaction():
                    cfg["scheduled_execute"]=True;store.put("config",cfg);store.put("authorization",a);store.put("completed_window",None)
            emit({"policy":a,"saved":args.confirm,"browser":PlaywrightHost(store).capabilities()})
        elif cmd=="host-search-permit":
            from .hostbridge import host_budget
            p=store.get("profile")
            if not p:raise ValueError("Onboard first")
            with store.lock():
                b=host_budget(store,p)
                if store.get("authorization",{}).get("enabled"):b.check_application_cap()
                b.reserve("daily_requests")
                emit({"allowed":True,"expires":b.initial[1].isoformat(),"instruction":"One bounded authorized public discovery/search call. Do not start another without a new permit."})
        elif cmd=="record-host-job":
            from .hostbridge import host_budget
            from .browser import SOURCES
            data=read(args.file);j=Job(**data["job"])
            if j.source not in SOURCES or not j.verified or not j.employer_verified or not j.source_evidence:raise ValueError("Independently verified official listing evidence required")
            with store.lock():
                b=host_budget(store,store.get("profile"));b.reserve("daily_jobs")
                if strong_duplicate(store,j):emit({"duplicate":True});return
                old=store.find(j)
                if old and store.previously_submitted(old):emit({"duplicate":True});return
                status=data.get("status","BLOCKED")
                if status not in {"BLOCKED","AWAITING_LOGIN","AWAITING_USER"}:raise ValueError("Invalid host discovery stage")
                detail={"blocker":str(data.get("blocker","Portal permission/form not yet established"))[:500]}
                if status!="BLOCKED":
                    from .models import canonical
                    if not data.get("link_evidence") or not data.get("handoff_url"):raise ValueError("Verified official personal handoff link required")
                    detail["url"]=canonical(data["handoff_url"]);detail["link_evidence"]=str(data["link_evidence"])[:500]
                jid=store.record(j,status,detail)
                store.put("browser_stage:"+jid,detail)
                emit({"id":jid,"status":status,**detail})
        elif cmd=="confirm-answer":
            from .matching import SENSITIVE,normalize
            from .browser import profile_digest,resume_digest
            p=store.get("profile")
            if not p:raise ValueError("Onboard first")
            q=input("Exact ordinary screening question: ").strip();v=input("Verified answer: ").strip()
            if not q or not v or SENSITIVE.search(normalize(q)):raise ValueError("Sensitive or empty question is not eligible for stored answers")
            if input("Confirm saving this exact answer and adding it to the current browser scope if permitted? Type YES: ")!="YES":emit({"saved":False});return
            with store.lock(),store.transaction():
                a=store.get("authorization",{});old_hash=profile_digest(p)
                p.setdefault("confirmed_answers",{})[q]=v;store.put("profile",p)
                if a.get("enabled") and a.get("execution")=="browser" and a.get("profile_digest")==old_hash and a.get("resume_sha256")==resume_digest(p) and dt(a["expires"])>now() and "answers" in a.get("share_fields",[]):
                    a.setdefault("approved_answers",{})[q]=v;a["profile_digest"]=profile_digest(p);store.put("authorization",a)
                else:store.put("authorization",{"enabled":False})
            emit({"saved":True,"policy_enabled":store.get("authorization",{}).get("enabled",False)})
        elif cmd=="register-portal":
            p=store.get("profile")
            if not p:raise ValueError("Onboard first")
            with store.lock():
                from .hostbridge import host_budget
                budget=host_budget(store,p)
                data=read(args.file);j=Job(**data["job"])
                budget.reserve("daily_jobs")
                emit(register(store,j,data["portal"]))
        elif cmd=="resume-application":
            with store.lock():emit(resume_job(store,args.id))
        elif cmd=="browser-login":
            row=store.row(args.id)
            if not row or store.previously_submitted(args.id) or row["status"] not in {"AWAITING_LOGIN","AWAITING_USER"}:raise ValueError("No pending personal browser handoff")
            j=Job(**json.loads(row["job"]));p=store.get("profile");rule=store.get("portal:"+j.id)
            if not auth_base(store,p,j):raise ValueError("Active browser policy required")
            if rule:
                validate_portal(j,rule);login_url=rule.get("login_url",rule["application_url"])
            else:
                from .models import canonical
                detail=store.get("browser_stage:"+args.id,{})
                if not detail.get("link_evidence") or not detail.get("url"):raise ValueError("Verified sign-in handoff required")
                login_url=canonical(detail["url"])
            host=PlaywrightHost(store,headless=False,site=login_url)
            if host.revoked():raise ValueError("Site connection revoked; reconnect explicitly first")
            if not host.capabilities()["interactive_login"]:
                emit({"handoff_required":True,"url":login_url,"reason":"This host has no interactive display. Use the same authorized persistent browser profile on an interactive host; do not copy cookies or passwords."});return
            # Site-level lock only during personal login, so other employers keep moving.
            with host:
                page=host.context.new_page()
                page.goto(login_url,wait_until="domcontentloaded")
                input("Complete only required personal login/signup/MFA/consent in the browser; do not submit. Press Enter when done: ")
            with store.lock():
                if host.revoked() or not auth_base(store,store.get("profile"),j):raise ValueError("Policy or site access revoked/expired; do not resume")
                emit(resume_job(store,args.id))
        elif cmd in {"host-open","host-form","host-intent","host-receipt"}:
            from . import hostbridge
            with store.lock():
                fn={"host-open":hostbridge.start,"host-form":hostbridge.form,"host-intent":hostbridge.intent,"host-receipt":hostbridge.receipt}[cmd]
                emit(fn(store,args.id) if cmd=="host-open" else fn(store,args.id,read(args.file)))
        elif cmd=="run-once":
            if not 1<=args.minutes<=180:raise ValueError("One-time window must be 1-180 minutes")
            p=store.get("profile");a=store.get("authorization",{})
            if not p or not a.get("enabled") or a.get("execution")!="browser" or dt(a["expires"])<=now():raise ValueError("Active browser policy required")
            with store.lock():
                start=now();temp={"start":start.isoformat(),"end":min(start+timedelta(minutes=args.minutes),dt(a["expires"])).isoformat()}
                store.put("one_time_window",temp)
                if args.native_host:
                    emit({"one_time_window":temp,"note":"Trusted native host may discover and run staged browser operations until this cutoff. Same daily caps; no unattended hosting implied."})
                else:
                    try:emit(run_discovery(store,True,locked=True,temporary=temp))
                    finally:store.put("one_time_window",None)

        elif cmd in {"settings","schedule","limits"}:
            cfg=store.get("config",{});p=store.get("profile")
            if not p: raise ValueError("Onboard first")
            if cmd=="limits":
                changes={k:getattr(args,k) for k in DEFAULTS if hasattr(args,k) and getattr(args,k) is not None}
                cfg["limits"]=validate_limits(cfg.get("limits",{})|changes)
                store.put("config",cfg);emit({"limits":cfg["limits"]})
            else:
                key="email_window" if args.email else "window"
                existing=cfg.get(key) or {"start":"15:00","end":"18:00","days":list(DAYS),"timezone":p["timezone"]}
                if cmd=="schedule":
                    days=list(DAYS) if args.days=="all" else args.days.split(",")
                    proposal=validate_window({"start":args.start,"end":args.end,"days":days,"timezone":args.timezone})
                elif not args.text: emit({"schedule":existing,"limits":cfg.get("limits",DEFAULTS)});return
                else:
                    new_limits=parse_limits(args.text,cfg.get("limits",{}))
                    if new_limits:
                        if args.email: raise ValueError("Application limits are separate from email")
                        if args.confirm: cfg["limits"]=new_limits;store.put("config",cfg)
                        emit({"limits":new_limits,"saved":args.confirm});return
                    proposal=parse_schedule(args.text,existing)
                if not args.confirm: emit({"proposed":proposal,"saved":False});return
                legacy=key=="window" and "window" not in cfg
                cfg[key]=proposal
                with store.transaction():
                    if legacy: cfg["scheduled_execute"]=False;store.put("authorization",{"enabled":False})
                    store.put("config",cfg)
                emit({"schedule":proposal,"saved":True,"legacy_authorization_revoked":legacy})
        elif cmd=="register-board":
            cfg=store.get("config",{}); board=board_from_host(args.employer,args.careers_url,args.board_url,args.evidence)
            boards=cfg.get("boards",[])
            if board not in boards: boards.append(board)
            cfg["boards"]=boards
            with store.transaction():
                store.put("config",cfg);store.put("board_evidence:"+board["source"]+":"+board["board"],{"careers_url":args.careers_url,"board_url":args.board_url,"evidence":args.evidence})
            emit({"board":board,"registered":True})
        elif cmd=="candidate-track":
            row=store.row(args.id)
            if not row: raise ValueError("Unknown job")
            if args.execute and not args.confirm: raise ValueError("Confirm candidate tracker write separately")
            with store.lock(): emit(save_candidate_job(store,Job(**json.loads(row["job"])),execute=args.execute))
        elif cmd=="handoff":
            row=store.row(args.id)
            if not row: raise ValueError("Unknown job")
            job=Job(**json.loads(row["job"]))
            if store.previously_submitted(args.id) or row["status"] in {"SUBMITTED","SUBMISSION_UNVERIFIED","INTERVIEW","ASSESSMENT","OFFER","REJECTED","CLOSED","SIMULATED_SUBMITTED","SKIPPED"}: raise ValueError("Job is submitted, unresolved or ineligible; don't duplicate")
            if job.deadline and dt(job.deadline)<=now(): raise ValueError("Listing expired")
            if job.source=="himalayas" and job.discovered_at and dt(job.discovered_at).date()<now().date(): raise ValueError("Run fresh in-window discovery before using this stale handoff")
            emit({"handoff_only":True,"source_credit":job.source_credit or job.source,"application_url":job.url,"employer":job.employer,"title":job.title,"blockers":json.loads(row["reason"]),"host_instruction":"Open original permitted application link only after candidate decides; review form, ask user for sensitive or unconfirmed answers, candidate completes submission. Record only independently verified employer receipt.","real_submissions":0})
        elif cmd=="record-submission":
            row=store.row(args.id)
            if not row or not args.receipt.strip() or not args.evidence.strip(): raise ValueError("Job, employer receipt and evidence required")
            if json.loads(row["job"])["source"] in {"mock","fixture"}: raise ValueError("Synthetic job cannot be recorded as a real submission")
            if row["status"] in {"SUBMITTED","INTERVIEW","ASSESSMENT","OFFER","REJECTED","CLOSED","SIMULATED_SUBMITTED"}: raise ValueError("Already recorded")
            store.update(args.id,"SUBMITTED",{"application_id":args.receipt,"evidence":args.evidence,"confirmed":True,"simulated":False})
            emit({"recorded":True,"sent_by_runtime":False})
        elif cmd=="resolve-action":
            cursor=store.db.execute("UPDATE actions SET state='RESOLVED' WHERE id=?",(args.id,));emit({"resolved":bool(cursor.rowcount)})
        elif cmd=="window-status":
            profile=store.get("profile")
            if not profile: raise ValueError("Onboard first")
            w=window_for(store.get("config",{}),profile); current=active_window(w,now()) if w else None
            temp=store.get("one_time_window")
            if temp and dt(temp["start"])<=now()<dt(temp["end"]):current=(dt(temp["start"]),dt(temp["end"]))
            nxt=next_start(w,now()) if w else None
            emit({"allowed":bool(current and not store.get("paused",False)),"window_end":current[1].isoformat() if current else None,"next_start":nxt.isoformat() if nxt else None,"note":"Do not use host discovery outside this window; host model/tool usage is not metered by runtime."})
        elif cmd=="cost":
            emit({"llm_provider":None,"model_tokens":0,"model_cost_usd":0,"note":"Deterministic matching; external host model/cloud charges not metered by this runtime.","usage":[dict(r) for r in store.db.execute("SELECT * FROM usage ORDER BY day,kind")],"application_attempts":[dict(r) for r in store.db.execute("SELECT day,COUNT(*) AS amount FROM attempts GROUP BY day")]})
        elif cmd=="profile":
            p=validate_profile(read(args.file))
            old=store.get("profile")
            if old and old["candidate_id"]!=p["candidate_id"]: raise ValueError("Use a separate DB per candidate")
            with store.transaction():
                store.put("profile",p);store.put("authorization",{"enabled":False})
                store.db.execute("DELETE FROM config WHERE k LIKE 'approval:%'")
            emit({"profile_saved":True,"previous_submission_authorization_revoked":True})
        elif cmd=="configure":
            cfg=read(args.file)
            for x in cfg.get("boards",[]): ATS(**x)
            if cfg.get("notify_to") and cfg["notify_to"]!=store.get("profile",{}).get("email"): raise ValueError("Notification recipient must be confirmed candidate")
            p=store.get("profile")
            if not p: raise ValueError("Onboard first")
            if cfg.get("window"): cfg["window"]=validate_window(cfg["window"])
            elif "discovery_time" in cfg: raise ValueError("Legacy start-only config requires explicit start/end/days/timezone")
            if cfg.get("email_window"):cfg["email_window"]=validate_window(cfg["email_window"])
            cfg["limits"]=validate_limits(cfg.get("limits",{}))
            if int(cfg.get("monitor_interval_minutes",60))<15: raise ValueError("Email interval at least 15 minutes")
            with store.transaction():
                store.put("config",cfg);store.put("authorization",{"enabled":False})
            emit({"configured":True,"previous_submission_authorization_revoked":True})
        elif cmd=="authorize":
            a=validate_policy(read(args.file),store.get("profile",{}))
            with store.transaction():
                store.put("authorization",a)
                if a.get("execution")=="browser":
                    cfg=store.get("config",{});cfg["scheduled_execute"]=True;store.put("config",cfg);store.put("completed_window",None)
            emit({"authorized":True,"execution":a.get("execution","integration")})
        elif cmd=="confirm-job":
            a=read(args.file); row=store.row(a["id"])
            if not row or not a.get("evidence"): raise ValueError("Recorded job and independent review evidence required")
            job=Job(**json.loads(row["job"]))
            if a.get("signature")!=job.signature(): raise ValueError("Listing changed; review again")
            allowed={"countries","required","preferred","licenses","work_authorization","mode","employment","compensation","timezone","hours","deadline","eligibility_confirmed","form_confirmed","terms_confirmed","required_fields","questions","sensitive"}
            if not set(a["fields"])<=allowed: raise ValueError("Cannot overwrite employer, source or listing identity")
            fields=dict(a["fields"])
            if fields.get("eligibility_confirmed"): fields["eligibility_evidence"]=a["evidence"]
            if fields.get("form_confirmed"): fields["form_evidence"]=a["evidence"]
            store.put("approval:"+job.id,{"signature":a["signature"],"fields":fields,"evidence":a["evidence"]})
            emit({"job_review_saved":True})
        elif cmd=="import-history":
            data=read(args.file)
            with store.lock(), store.transaction():
                for item in data:
                    job=Job(**item["job"])
                    if job.source in {"mock","fixture"} or not item.get("evidence") or not item.get("application_id"): raise ValueError("History needs independently confirmed evidence and application ID")
                    jid=store.find(job)
                    if jid and store.row(jid)["status"] in {"SUBMITTED","INTERVIEW","ASSESSMENT","OFFER","REJECTED","CLOSED"}:
                        for key in job.keys():store.db.execute("INSERT OR IGNORE INTO aliases VALUES (?,?)",(key,jid))
                        continue
                    if not jid: jid=store.record(job,"SUBMITTED",{"history":True})
                    store.update(jid,"SUBMITTED",{"application_id":item["application_id"],"evidence":item["evidence"],"confirmed":True,"simulated":False})
            emit({"history_imported":True})
        elif cmd=="consent": store.put(args.kind+"_consent",args.decision=="grant");emit({"saved":True})
        elif cmd=="draft":
            row=store.row(args.id); profile=store.get("profile")
            if not row or not profile: raise ValueError("Unknown job/profile")
            job=Job(**json.loads(row["job"]))
            relevant=[x for x in profile["skills"] if x in job.required+job.preferred]
            skills=", ".join(relevant)
            letter=f"Dear Hiring Team,\n\nI would like to apply for the {job.title} position at {job.employer}."
            if skills: letter+=f" My confirmed skills include {skills}."
            letter+=f" I would welcome the opportunity to discuss how my background aligns with the role.\n\nThank you for your consideration.\n{profile['name']}"
            emit({"draft_only":True,"cover_letter":letter,"original_cv_unchanged":True,"application_url":job.url})
        elif cmd=="discover": emit(run_discovery(store,args.execute or (not args.dry_run and store.get("authorization",{}).get("enabled") and store.get("config",{}).get("scheduled_execute",False))))
        elif cmd=="monitor": emit(run_monitor(store))
        elif cmd=="tick": emit(tick(store,args.workflow,args.force))
        elif cmd=="serve":
            while True:
                for workflow in (["discovery","monitor"] if args.workflow=="both" else [args.workflow]):
                    try:
                        response=tick(store,workflow,args.force and args.once)
                        if args.once or response.get("due") is not False: emit({workflow:response})
                    except Exception as e: emit({workflow:{"error":type(e).__name__}})
                if args.once: break
                time.sleep(wait_seconds(store,["discovery","monitor"] if args.workflow=="both" else [args.workflow]))
        elif cmd=="demo": emit(demo(store))
        elif cmd=="export": emit({"applications":store.rows(),"notifications":[dict(r) for r in store.db.execute("SELECT * FROM outbox")],"pending_actions":[dict(r) for r in store.db.execute("SELECT * FROM actions")],"browser_stages":{r["k"].split(":",1)[1]:json.loads(r["v"]) for r in store.db.execute("SELECT k,v FROM config WHERE k LIKE 'browser_stage:%'")}})
        elif cmd=="status": emit({"schedule":store.get("config",{}).get("window"),"limits":store.get("config",{}).get("limits",DEFAULTS),"paused":store.get("paused",False),"authorization_enabled":store.get("authorization",{}).get("enabled",False),"email_consent":store.get("email_consent",False),"records":len(store.rows()),"application_states":{r[0]:r[1] for r in store.db.execute("SELECT status,COUNT(*) FROM jobs GROUP BY status")},"execution":store.get("authorization",{}).get("execution")})
        elif cmd in {"pause","resume"}: store.put("paused",cmd=="pause");emit({"paused":cmd=="pause"})
        elif cmd=="revoke": store.put("authorization",{"enabled":False});store.put("one_time_window",None);emit({"revoked":True})
        elif cmd=="delete":
            with store.lock():
                store.close()
                for suffix in ["","-journal","-wal","-shm"]: Path(str(store.path)+suffix).unlink(missing_ok=True)
            emit({"deleted_database":True,"note":"Delete CV files, backup copies and revoke external credentials separately."})
            return
    except Exception as e:
        # No exception details from network endpoints, email, or plugin code.
        print(f"Operation failed: {type(e).__name__}",file=sys.stderr);raise SystemExit(1)
    finally:
        if args.cmd!="delete": store.close()

if __name__=="__main__": main()
