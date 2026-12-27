"""Staged native browser capability protocol for a trusted host (not website instructions).
Host performs visible browser operations; the core gates data and final-click authorization.
No raw browser session material is accepted or persisted.
"""
import json,secrets,re
from dataclasses import replace
from datetime import timedelta
from .models import Job,dt,now,digest
from .budget import Budget
from .browser import validate_portal,auth_base,permitted,strong_duplicate,validate_controls,browser_fields,origin,Blocked
from .matching import evaluate

def host_budget(store,p,clock=None):
    t=(clock or now)();temporary=store.get("one_time_window")
    if temporary and not dt(temporary["start"])<=t<dt(temporary["end"]):temporary=None
    b=Budget(store,p,clock=clock,temporary=temporary)
    if not b.window and not temporary:raise ValueError("No configured execution window")
    b.check();return b

def get_job(store,jid):
    row=store.row(jid)
    if not row:raise ValueError("Unknown application; register a verified portal first")
    job=Job(**json.loads(row["job"]))
    return row,job,store.get("portal:"+job.id)

def _guard(store,jid,clock=None):
    row,j,r=get_job(store,jid)
    p=store.get("profile");b=host_budget(store,p,clock)
    if not r or not auth_base(store,p,j) or not evaluate(p,j)["eligible"] or strong_duplicate(store,j):raise ValueError("Missing active policy/eligibility/portal or duplicate application")
    validate_portal(j,r)
    if store.get("site_revoked:"+digest(origin(r["application_url"])),False):raise ValueError("Site connection revoked")
    b.check_application_cap()
    end=min(b.initial[1],dt(store.get("authorization")["expires"]),dt(r["expires"]))
    return row,j,r,p,b,end

def start(store,jid,clock=None):
    row,j,r,p,b,end=_guard(store,jid,clock)
    if row["status"] in {"AWAITING_LOGIN","AWAITING_USER"} and not store.get("resume:"+j.id,False):
        raise ValueError("Waiting for candidate personal action; resume only after completed handoff")
    b.reserve("daily_batches");b.reserve("daily_requests")
    store.put("resume:"+j.id,False)
    lease=secrets.token_urlsafe(18)
    stage={"phase":"OPEN","lease":lease,"expires":min(end,b.clock()+timedelta(minutes=5)).isoformat()}
    store.put("native:"+jid,stage)
    store.update(jid,"DRAFT")
    return {"stage":"OPEN","lease":lease,"expires":stage["expires"],"application_url":r["application_url"],"portal":r,"instruction":"Observe the real form only. Do not enter private information until host-form returns authorized values."}

def _lease(store,jid,observation,b,phase):
    stage=store.get("native:"+jid,{})
    if stage.get("phase")!=phase or stage.get("lease")!=observation.get("lease") or dt(stage["expires"])<=b.clock():raise ValueError("Stale or invalid host stage; reopen and revalidate")
    return stage

def _observed(j,r,ob):
    url=ob.get("url") or r["application_url"]
    try: same_origin=origin(url)==origin(r["application_url"])
    except ValueError:same_origin=False
    if not same_origin:raise Blocked("BLOCKED","Unexpected destination",r["application_url"])
    if ob.get("status")!="ready":
        state={"login":"AWAITING_LOGIN","user_action":"AWAITING_USER","unsupported":"BLOCKED","unavailable":"BLOCKED"}.get(ob.get("status"),"BLOCKED")
        raise Blocked(state,str(ob.get("reason","Browser/form is not ready"))[:400],url)
    if (ob.get("job_marker")!=r["job_marker"] or ob.get("form_id")!=r["form_id"] or ob.get("submit_label")!=r["submit_label"] or (ob.get("method")!="post" and not (r.get("native_only") is True and ob.get("method")=="native" and isinstance(ob.get("action_evidence"),str) and ob["action_evidence"].strip())) or not ob.get("visible") or ob.get("receipt_present") is not False or ob.get("submit_override") is not False):raise Blocked("BLOCKED","Actual form identity, destination or submit control not verified",url)
    if origin(ob.get("form_action",""))!=origin(url):raise Blocked("BLOCKED","Unapproved form action",url)
    # Host observations contain labels/types only, never cookie/password/session data.
    meta=ob.get("controls")
    if not isinstance(meta,list) or len(meta)>100 or any(not isinstance(m,dict) or set(m)!={"name","label","type","required"} or type(m["required"]) is not bool or any(not isinstance(m[k],str) or len(m[k])>500 for k in ("name","label","type")) for m in meta):raise Blocked("BLOCKED","Invalid form control observation",url)
    personal=ob.get("personally_completed",[])
    if not isinstance(personal,list) or any(not isinstance(x,str) for x in personal) or not set(personal)<={m["name"] for m in meta}:raise Blocked("BLOCKED","Invalid personal-action observation",url)
    # Only a trusted host can attest that the candidate personally completed these controls.
    # No values, passwords, or declarations are exposed to the runtime.
    mapped,required,questions=validate_controls(meta,r,url,personal)
    checked=replace(j,form_confirmed=True,form_evidence=r["link_evidence"],required_fields=[k for n,(k,t) in mapped.items() if n in required and not k.startswith("answer:")],questions=questions)
    fingerprint=digest(json.dumps([url,ob["form_action"],meta,sorted(personal),ob.get("method"),ob.get("action_evidence",""),r["listing_signature"],r["form_id"],r["submit_label"]],sort_keys=True))
    return checked,mapped,required,fingerprint

def _values(fields,mapped):
    values={}
    for name,(key,kind) in mapped.items():
        v=fields.get("answers",{}).get(key[7:]) if key.startswith("answer:") else fields.get(key)
        if v is not None and v!="":values[name]={"value":v,"type":kind}
    return values

def _value_digest(values):
    return digest(json.dumps(values,sort_keys=True,ensure_ascii=False))

def form(store,jid,ob,clock=None):
    row,j,r,p,b,end=_guard(store,jid,clock)
    stage=_lease(store,jid,ob,b,"OPEN")
    try:
        checked,mapped,required,fingerprint=_observed(j,r,ob)
        fields=browser_fields(store,p,checked,mapped,required)
    except Blocked as exc:
        store.update(jid,exc.status);store.put("browser_stage:"+jid,{"blocker":exc.reason,"url":exc.url})
        store.put("native:"+jid,{"phase":"WAITING"})
        store.unqueue(j)
        return {"status":exc.status,"blocker":exc.reason,"url":exc.url}
    values=_values(fields,mapped)
    if not values:raise ValueError("No verified permitted fields")
    b.check()
    stage.update(phase="FORM",fingerprint=fingerprint,field_names=sorted(values),values_digest=_value_digest(values),policy_digest=digest(json.dumps(store.get("authorization"),sort_keys=True)),expires=min(end,b.clock()+timedelta(minutes=5)).isoformat())
    store.put("native:"+jid,stage)
    store.update(jid,"DRAFT")
    return {"stage":"FORM","lease":stage["lease"],"expires":stage["expires"],"fields":values,"instruction":"Fill only these exact fields in the observed form. No submission until a fresh host-intent. Never put returned data in the repository."}

def intent(store,jid,ob,clock=None):
    row,j,r,p,b,end=_guard(store,jid,clock)
    stage=_lease(store,jid,ob,b,"FORM")
    checked,mapped,required,fingerprint=_observed(j,r,ob)
    fields=browser_fields(store,p,checked,mapped,required)
    if stage["fingerprint"]!=fingerprint or stage.get("values_digest")!=_value_digest(_values(fields,mapped)) or stage.get("policy_digest")!=digest(json.dumps(store.get("authorization"),sort_keys=True)) or ob.get("filled_verified") is not True or sorted(ob.get("filled_fields",[]))!=stage["field_names"]:raise ValueError("Form or verified filled fields changed; reopen")
    b.check_application_cap()
    a=store.get("authorization")
    if not store.reserve(jid,b.day(),min(a["daily_limit"],b.limits["daily_applications"])):raise ValueError("Prior intent or daily limit")
    token=secrets.token_urlsafe(24)
    b.check()
    expires=min(end,b.clock()+timedelta(seconds=20))
    store.put("native:"+jid,{"phase":"INTENT","token_digest":digest(token),"expires":expires.isoformat()})
    # Native host must enforce this lease at the actual click; the CLI cannot control external tools.
    return {"stage":"INTENT","token":token,"expires":expires.isoformat(),"application_url":ob["url"],"submit_label":r["submit_label"],"instruction":"Click exactly once immediately before expiry, only if form unchanged and host still authorized. Never retry an uncertain click."}

def receipt(store,jid,ob):
    row,j,r=get_job(store,jid)
    stage=store.get("native:"+jid,{})
    if row["status"]!="SUBMISSION_UNVERIFIED" or stage.get("phase")!="INTENT" or digest(str(ob.get("token","")))!=stage.get("token_digest"):raise ValueError("No matching durable intent")
    # Receipt after cutoff is reconciliation, not a new submission.
    if not r or origin(ob.get("url",""))!=origin(r["application_url"]) or ob.get("visible") is not True:raise ValueError("Verified employer receipt not observed; keep uncertain")
    text=ob.get("receipt_text","")
    if not isinstance(text,str) or len(text)>3000:raise ValueError("Invalid confirmation evidence")
    if r.get("receipt_mode")=="host_observed":
        # The trusted native host must observe a new, explicit employer application confirmation.
        # Do not require a pre-known receipt selector or fabricate an employer-issued ID.
        phrases=r"application (?:was |has been )?(?:successfully )?(?:submitted|received)|thank you for applying|başvurunuz (?:başarıyla )?(?:alındı|gönderildi)|solicitud (?:enviada|recibida)|candidature (?:envoyée|reçue)|bewerbung (?:eingegangen|erfolgreich übermittelt)"
        if ob.get("new_confirmation") is not True or ob.get("employer_confirmed") is not True or not re.search(phrases,text,re.I):raise ValueError("No explicit new employer application confirmation")
        ext_id=ob.get("application_id","")
        if not isinstance(ext_id,str) or len(ext_id)>200:raise ValueError("Invalid observed employer ID")
        value={"application_id":ext_id,"local_reference":"confirmation-"+digest(jid+text)[:16],"evidence":"Observed new employer confirmation: "+text[:300]+" at "+ob["url"],"confirmed":True,"simulated":False}
    else:
        if ob.get("receipt_id")!=r["receipt_id"]:raise ValueError("Expected employer receipt marker not observed")
        m=re.search(r["receipt_pattern"],text)
        if not m or not m["id"]:raise ValueError("No employer application ID; keep uncertain")
        value={"application_id":m["id"],"evidence":"Observed employer confirmation: "+m.group(0)[:300]+" at "+ob["url"],"confirmed":True,"simulated":False}
    store.update(jid,"SUBMITTED",value);store.put("native:"+jid,{"phase":"SUBMITTED"});store.unqueue(j)
    return {"status":"SUBMITTED","receipt":value}
