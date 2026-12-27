"""Candidate-authorized Himalayas tracker integration. Saving is not applying."""
import asyncio,os
from .models import canonical
from .budget import Budget

def tracker_plan(job):
    if job.source!="himalayas" or not job.source_credit=="Himalayas": raise ValueError("Only Himalayas jobs")
    if not canonical(job.url).startswith("https://himalayas.app/"): raise ValueError("Use original Himalayas apply link")
    return {"tool":"save_job","arguments":{"title":job.title,"company_name":job.employer,"status":"saved","app_link":job.url},"source_credit":"Himalayas","application_url":job.url,"submission":False}

def verified_arguments(plan,schema):
    props=schema.get("properties",{});required=set(schema.get("required",[]))
    args={k:v for k,v in plan["arguments"].items() if k in props}
    if not required<=set(args) or not {"title","company_name","status"}<=set(args): raise ValueError("Provider tool schema changed; hand off to user")
    status=props["status"].get("enum")
    if status and "saved" not in status: raise ValueError("No saved status")
    return args

async def remote_save(plan,token,budget):
    # Official Streamable HTTP MCP endpoint; OAuth token supplied by authorized host.
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client("https://mcp.himalayas.app/mcp",headers={"Authorization":"Bearer "+token}) as streams:
        async with ClientSession(streams[0],streams[1]) as session:
            budget.reserve("daily_requests")
            await session.initialize()
            budget.reserve("daily_requests")
            tools=(await session.list_tools()).tools
            tool=next((t for t in tools if t.name=="save_job"),None)
            if not tool: raise ValueError("Candidate save tool unavailable")
            args=verified_arguments(plan,tool.inputSchema)
            budget.reserve("daily_requests")
            result=await session.call_tool("save_job",args)
            if result.isError: raise RuntimeError("Candidate tracker returned error")
            return True

def save_candidate_job(store,job,execute=False,runner=None):
    plan=tracker_plan(job)
    if not execute: return {"dry_run":True,**plan,"real_submissions":0}
    budget=Budget(store,store.get("profile"));budget.check()
    # Separate confirmation is enforced by CLI; the tracker saves only job data, no CV/answers.
    token=os.getenv("AJS_HIMALAYAS_OAUTH_TOKEN")
    if not token and runner is None: raise ValueError("Connect candidate OAuth via host or provide authorized token")
    key="candidate_save:"+job.id
    if store.get(key): return {"already_recorded":True,"submission":False}
    store.put(key,"SAVE_UNVERIFIED")
    try:
        outcome=runner(plan) if runner else asyncio.run(remote_save(plan,token,budget))
        if outcome is True: store.put(key,"SAVED")
    except Exception: pass
    return {"tracker_state":store.get(key),"submission":False,"real_submissions":0}
