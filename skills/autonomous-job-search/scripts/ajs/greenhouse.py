"""Restricted employer-authorized Greenhouse submission adapter; never use candidate account credentials."""
import base64,json,os,re,urllib.request
from dataclasses import replace
from pathlib import Path
from .adapters import request_json,NoRedirect,Receipt,plain
from .models import canonical
from .budget import CURRENT

class EmployerGreenhouse:
    simulated=False
    def __init__(self):
        self.board=os.environ.get("AJS_GH_BOARD","")
        self.employer=os.environ.get("AJS_GH_EMPLOYER","")
        self.key=os.environ.get("AJS_GH_EMPLOYER_API_KEY","")
        if not self.key or not re.fullmatch(r"[A-Za-z0-9_-]+",self.board) or not self.employer or self.board=="internal":
            raise ValueError("Employer-authorized job board credentials required")
    def endpoint(self,job):
        if job.source!="greenhouse" or job.employer!=self.employer or not job.requisition.isdigit():
            raise ValueError("Employer credential scope mismatch")
        expected=f"https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs?content=true"
        if job.source_evidence!=expected: raise ValueError("Job board mismatch")
        return f"https://boards-api.greenhouse.io/v1/boards/{self.board}/jobs/{job.requisition}"
    def inspect(self,job):
        """Read the authorized board's current standard form; never infer eligibility."""
        data=request_json(self.endpoint(job)+"?questions=true")
        if str(data.get("id"))!=job.requisition or data.get("title")!=job.title or canonical(data["absolute_url"])!=canonical(job.url) or plain(data.get("content",""))!=job.description: return job
        if any(data.get(k) for k in ("location_questions","compliance","demographic_questions","data_compliance")): return replace(job,sensitive=True)
        qs=data.get("questions")
        if not isinstance(qs,list): return job
        supported={"first_name","last_name","email","phone","resume"};required={"first_name","last_name","email"};observed=set()
        for q in qs:
            for form in q.get("fields",[]):
                name=form.get("name")
                if name not in supported: return job
                observed.add(name)
                if q.get("required"): required.add(name)
        if not required<=observed: return job
        return replace(job,form_confirmed=True,required_fields=sorted(required),form_evidence=self.endpoint(job)+"?questions=true (standard fields only)")
    def revalidate(self,job,fields):
        data=request_json(self.endpoint(job)+"?questions=true")
        if str(data.get("id"))!=job.requisition or data.get("title")!=job.title or canonical(data["absolute_url"])!=canonical(job.url):
            return False
        if plain(data.get("content",""))!=job.description: return False
        if any(data.get(k) for k in ("location_questions","compliance","demographic_questions","data_compliance")): return False
        if not isinstance(data.get("questions"),list): return False
        # Only simple standard fields; all custom or compliance fields require manual handoff.
        supported={"first_name","last_name","email","phone","resume"}
        required={"first_name","last_name","email"}
        observed=set()
        for q in data["questions"]:
            for f in q.get("fields",[]):
                field=f.get("name")
                if field not in supported: return False
                observed.add(field)
                if q.get("required"): required.add(field)
        if not required<=set(fields) or not set(fields)<=supported or not required<=observed: return False
        if "resume" in fields:
            p=Path(fields["resume"])
            if not p.is_file() or p.stat().st_size>10_000_000 or p.suffix.lower() not in {".pdf",".docx",".txt"}: return False
        return True
    def submit(self,job,fields,intent_id):
        payload=dict(fields)
        if "resume" in payload:
            p=Path(payload.pop("resume"))
            raw=p.read_bytes()
            if len(raw)>10_000_000: raise ValueError("Resume too large")
            payload["resume_content"]=base64.b64encode(raw).decode()
            payload["resume_content_filename"]=p.name
        token=base64.b64encode((self.key+":").encode()).decode()
        req=urllib.request.Request(self.endpoint(job),data=json.dumps(payload).encode(),headers={"Authorization":"Basic "+token,"Content-Type":"application/json","Accept":"application/json"},method="POST")
        budget=CURRENT.get()
        if budget: budget.reserve("daily_requests")
        with urllib.request.build_opener(NoRedirect()).open(req,timeout=30) as response:
            raw=response.read(100000)
            try: result=json.loads(raw)
            except ValueError: result={}
            aid=result.get("application_id") or result.get("applicationId")
            if 200<=response.status<300 and aid:
                return Receipt(str(aid),"Employer API response with application ID",True)
            return Receipt("","Greenhouse response did not identify an application",False)
