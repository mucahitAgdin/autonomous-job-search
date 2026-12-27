"""Bounded, resumable discovery and authorized submission."""
from collections import Counter
from dataclasses import asdict,replace
from datetime import timedelta
from zoneinfo import ZoneInfo
from .models import now,dt,digest
from .matching import evaluate,prepare,title_key,SENSITIVE,normalize,country
from .adapters import load_submitter,APIError
from .budget import Budget,StopBudget,bound

FINAL={"SUBMITTED","CONFIRMED","SUBMISSION_UNVERIFIED","INTERVIEW","ASSESSMENT","OFFER","REJECTED","CLOSED","SIMULATED_SUBMITTED"}

def scope_base(store,profile,job,adapter):
    auth=store.get("authorization",{})
    if store.get("paused",False) or not auth.get("enabled") or auth.get("mode")!="automatic": return False
    if not auth.get("expires") or dt(auth["expires"])<=now(): return False
    if auth.get("candidate_id")!=profile["candidate_id"] or job.source not in auth.get("sources",[]): return False
    if job.source=="himalayas": return False # provider requires its hosted Apply link
    if auth.get("daily_limit",0)<1 or not adapter or adapter.simulated!=bool(auth.get("simulation",False)): return False
    if job.source in {"mock","fixture"} and not adapter.simulated: return False
    return True

def permit(store,profile,job,fields,adapter):
    if not scope_base(store,profile,job,adapter): return False
    auth=store.get("authorization",{})
    if job.sensitive or any(SENSITIVE.search(normalize(q)) for q in job.questions): return False
    if not set(fields)<=set(auth.get("share_fields",[])): return False
    if job.questions and (fields.get("answers")!={q:auth.get("approved_answers",{}).get(q) for q in job.questions} or any(q not in auth.get("approved_answers",{}) for q in job.questions)): return False
    if not job.form_confirmed or not evaluate(profile,job)["eligible"]: return False
    if auth.get("scope_type","job_ids")=="job_ids":
        return job.employer in auth.get("employers",[]) and job.id in auth.get("job_ids",[])
    if auth.get("scope_type")!="search_policy": return False
    # Policy grants bounded new-job authority, not trust in an arbitrary feed.
    if not job.employer_verified or not job.eligibility_evidence or not job.form_evidence or not job.employer_domain: return False
    if job.employer not in auth.get("employers",[]) and job.employer_domain not in auth.get("employer_domains",[]) and auth.get("verified_employers_only") is not True: return False
    if title_key(job.title) not in {title_key(x) for x in auth.get("roles",[])}: return False
    if country(profile["country"]) not in {country(x) for x in auth.get("countries",[])}: return False
    if job.mode not in auth.get("modes",[]) or job.employment not in auth.get("employment_types",[]): return False
    return True

def source_key(source):
    return source.key() if hasattr(source,"key") else digest(repr((type(source).__name__,getattr(source,"source",None),getattr(source,"board",None),getattr(source,"path",None),getattr(source,"employer",None),getattr(source,"domain",None))))

def discover(store,sources,execute=False,adapter=None,scheduled=False,clock=None,browser_host=None,temporary=None):
    if store.get("paused",False): return {"paused":True,"real_submissions":0,"simulated_submissions":0,"results":[],"stopped":"paused"}
    profile=store.get("profile")
    if not profile: raise ValueError("Onboard a confirmed candidate first")
    report=Counter(); results=[]; stopped=None; all_done=True
    budget=Budget(store,profile,clock,temporary=temporary)
    window=budget.id
    use_checkpoint=scheduled and bool(window)
    mode_suffix=":execute" if execute else ":preview"
    feed_window=(window+mode_suffix) if use_checkpoint else None
    def carry_key(key): return "source_cursor:"+key+mode_suffix
    def state_for(key):
        if not use_checkpoint: return {}
        state=store.feed(feed_window,key)
        if not state:
            carry=store.get(carry_key(key),{})
            if not carry.get("done"): state=carry
        return state
    deferred=None
    try:
        with bound(budget):
            budget.check()
            if execute: budget.check_application_cap()
            browser_mode=execute and store.get("authorization",{}).get("execution")=="browser"
            if browser_mode and browser_host is None:
                from .browser import PlaywrightHost
                browser_host=PlaywrightHost(store)
            if execute and adapter is None and not browser_mode:
                ref=store.get("config",{}).get("submitter")
                if ref: adapter=load_submitter(ref)
            if use_checkpoint and not store.pending_count():
                states=[state_for(source_key(source)) for source in sources]
                blocked=[s.get("retry_at") for s in states if not s.get("done")]
                if all(s.get("done") for s in states):
                    return {"mode":"execute" if execute else "dry-run","real_submissions":0,"simulated_submissions":0,"results":[],"window":window,"remaining":0,"complete":True,"stopped":None}
                if blocked and all(x and dt(x)>budget.clock() for x in blocked):
                    return {"mode":"execute" if execute else "dry-run","real_submissions":0,"simulated_submissions":0,"results":[],"window":window,"remaining":0,"complete":False,"deferred_until":min(blocked),"stopped":None}
            budget.reserve("daily_batches")
            for source in sources:
                budget.check()
                if execute: budget.check_application_cap()
                key=source_key(source)
                state=state_for(key)
                if state.get("done"): continue
                retry=state.get("retry_at")
                if retry and dt(retry)>budget.clock(): all_done=False;continue
                try:
                    # A single source page per scheduled batch. Persist next cursor with page before advancing.
                    if hasattr(source,"page"):
                        jobs,next_state=source.page(state)
                    else:
                        jobs=source.discover();next_state={"done":True}
                    jobs=list(jobs)
                    with store.transaction():
                        for job in jobs:
                            try:
                                if store.get("portal:"+job.id) and store.db.execute("SELECT 1 FROM pending_jobs WHERE id=?",(job.id,)).fetchone():
                                    report["duplicates_prevented"]+=1;continue
                                if store.db.execute("SELECT 1 FROM pending_jobs WHERE id=?",(job.id,)).fetchone(): report["duplicates_prevented"]+=1
                                store.queue(job)
                            except (ValueError,TypeError,KeyError): report["invalid_listings"]+=1
                        if use_checkpoint:
                            store.save_feed(feed_window,key,next_state)
                            store.put(carry_key(key),next_state)
                    report["discovered"]+=len(jobs)
                    if not next_state.get("done"): all_done=False
                except StopBudget as exc:
                    if str(exc)=="daily_requests_limit": all_done=False;stopped=str(exc);break
                    raise
                except APIError as exc:
                    report["source_failures"]+=1;all_done=False
                    if use_checkpoint:
                        delay=3600 if exc.status==429 else 900
                        try: delay=max(delay,int(exc.retry_after or 0))
                        except ValueError: pass
                        state["retry_at"]=(budget.clock()+timedelta(seconds=delay)).isoformat()
                        store.save_feed(feed_window,key,state);store.put(carry_key(key),state)
                except Exception:
                    report["source_failures"]+=1;all_done=False
            # Process already checkpointed jobs even after previous interrupted run.
            ranked=[]
            for original in store.pending(budget.limits["batch_size"]*4):
                budget.check()
                try:
                    approval=store.get("approval:"+original.id,{})
                    job=replace(original,**approval["fields"]) if approval.get("signature")==original.signature() else original
                    ranked.append((evaluate(profile,job),job,original))
                except (ValueError,TypeError,KeyError):
                    report["invalid_listings"]+=1;store.unqueue(original)
            ranked.sort(key=lambda p:(p[0]["eligible"],p[0]["potential"],p[0]["score"]),reverse=True)
            seen=set()
            for match,job,original in ranked:
                budget.check()
                if execute: budget.check_application_cap()
                if report["processed"]>=budget.limits["batch_size"]: all_done=False;break
                budget.reserve("daily_jobs")
                report["processed"]+=1
                if job.source=="himalayas" and job.discovered_at and dt(job.discovered_at).date()<budget.clock().date():
                    from .discovery import Himalayas
                    try:
                        fresh=Himalayas.recheck(job)
                        if not fresh: store.unqueue(original);report["expired_or_closed"]+=1;continue
                        job=fresh;match=evaluate(profile,job)
                    except StopBudget: raise
                    except Exception: report["source_failures"]+=1;all_done=False;continue
                keys=job.keys(); existing=store.find(job)
                if seen.intersection(keys) or (existing and (store.row(existing)["status"] in FINAL or store.previously_submitted(existing))):
                    report["duplicates_prevented"]+=1;store.unqueue(original);continue
                if existing:
                    previous=store.row(existing)
                    import json
                    if json.loads(previous["job"]).get("source")=="himalayas" and job.source!="himalayas" and not (browser_mode and store.get("portal:"+job.id)):
                        report["duplicates_prevented"]+=1;store.unqueue(original);continue
                seen.update(keys)
                if not execute and existing and (store.row(existing)["status"] in {"AWAITING_LOGIN","AWAITING_USER","BLOCKED","DRAFT"} or store.get("native:"+existing,{}).get("phase") in {"OPEN","FORM"}):
                    report["existing_stage_preserved"]+=1;store.unqueue(original);continue
                if browser_mode:
                    from .browser import execute_browser,strong_duplicate
                    if strong_duplicate(store,job):
                        report["duplicates_prevented"]+=1;store.unqueue(original);continue
                    # The host can enrich a public ATS job with verified listing evidence.
                    # An ingested exact portal Job is queued, not inferred from a feed.
                    if existing and store.row(existing)["status"] in {"AWAITING_LOGIN","AWAITING_USER"} and not store.get("resume:"+job.id,False):
                        store.unqueue(original);report["waiting"]+=1;continue
                    store.put("resume:"+job.id,False)
                    if match["hard"]:
                        status="SKIPPED";detail={"match":match}
                    else:
                        with store.transaction(): jid=store.record(job,"DRAFT",match)
                        status,detail=execute_browser(store,profile,job,budget,browser_host)
                        if status=="DUPLICATE":
                            report["duplicates_prevented"]+=1;store.unqueue(original);continue
                    jid=store.find(job) or store.record(job,status,match)
                    if status not in {"SUBMITTED","SIMULATED_SUBMITTED"}:
                        store.update(jid,status)
                    store.put("browser_stage:"+jid,detail)
                    report[{"SUBMITTED":"real_submissions","SIMULATED_SUBMITTED":"simulated_submissions","SKIPPED":"skipped","SUBMISSION_UNVERIFIED":"unverified"}.get(status,status.lower())]+=1
                    results.append({"id":jid,"employer":job.employer,"title":job.title,"url":job.url,"source":job.source_credit or job.source,"status":status,"rationale":detail})
                    store.unqueue(original)
                    continue
                if execute and adapter and hasattr(adapter,"inspect") and scope_base(store,profile,job,adapter):
                    # Contract: trusted, authorized read-only inspection, never a submit or sensitive answer.
                    try:
                        budget.check()
                        checked=adapter.inspect(job)
                        if checked.signature()==job.signature(): job=checked;match=evaluate(profile,job)
                    except StopBudget: raise
                    except Exception: pass
                fields,missing=prepare(profile,job)
                if match["hard"]: status="SKIPPED";report["skipped"]+=1
                elif job.source=="himalayas" or job.source in {"greenhouse","lever","ashby"} and not (execute and scope_base(store,profile,job,adapter)): status="MANUAL_HANDOFF";report["manual_handoff"]+=1
                elif not match["eligible"] or missing: status="NEEDS_INPUT";report["needs_input"]+=1
                else: status="READY";report["matched"]+=1;report["ready"]+=1
                reason={**match,"missing":missing,"listing_signature":job.signature(),"source_credit":job.source_credit}
                with store.transaction(): jid=store.record(job,status,reason,fields if status=="READY" else {})
                if status=="READY" and execute:
                    if not permit(store,profile,job,fields,adapter):
                        status="MANUAL_HANDOFF";store.update(jid,status);report["manual_handoff"]+=1
                    else:
                        try:
                            budget.check()
                            current=adapter.revalidate(job,fields)
                        except StopBudget: raise
                        except Exception: current=False
                        budget.check()
                        if not current or not permit(store,profile,job,fields,adapter):
                            status="NEEDS_INPUT";store.update(jid,status);report["needs_input"]+=1
                        else:
                            auth=store.get("authorization")
                            day=budget.day()
                            limit=min(auth["daily_limit"],budget.limits["daily_applications"])
                            # Check time immediately before durable intent and again before external call.
                            budget.check()
                            if store.reserve(jid,day,limit):
                                try:
                                    budget.check()
                                    receipt=adapter.submit(job,fields,jid)
                                    if receipt.confirmed and receipt.application_id and receipt.evidence and receipt.simulated==adapter.simulated:
                                        status="SIMULATED_SUBMITTED" if receipt.simulated else "SUBMITTED"
                                        store.update(jid,status,asdict(receipt));report["simulated_submissions" if receipt.simulated else "real_submissions"]+=1
                                    else: status="SUBMISSION_UNVERIFIED"
                                except StopBudget:
                                    # Intent reserved but no call would have started; conservative reconciliation.
                                    status="SUBMISSION_UNVERIFIED";report["unverified"]+=1
                                    store.unqueue(original);raise
                                except Exception: status="SUBMISSION_UNVERIFIED"
                                if status=="SUBMISSION_UNVERIFIED": report["unverified"]+=1
                            else: report["limit_or_reserved"]+=1
                results.append({"id":jid,"employer":job.employer,"title":job.title,"url":job.url,"source":job.source_credit or job.source,"status":status,"rationale":reason})
                store.unqueue(original)
    except StopBudget as exc:
        stopped=str(exc);all_done=False
        if stopped=="daily_applications_limit": report["limit_or_reserved"]+=1
    remaining=store.pending_count()
    if use_checkpoint and not remaining and not stopped:
        states=[state_for(source_key(source)) for source in sources]
        blocked=[s.get("retry_at") for s in states if not s.get("done")]
        if blocked and all(x and dt(x)>budget.clock() for x in blocked): deferred=min(blocked)
    return {"mode":"execute" if execute else "dry-run","real_submissions":0,"simulated_submissions":0,**report,"results":results,"window":window,"remaining":remaining,"complete":all_done and not remaining,"stopped":stopped,"deferred_until":deferred}
