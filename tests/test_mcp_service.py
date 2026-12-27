"""Actual MCP stdio client/server tests; browser acceptance is a separate strict gate."""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from datetime import timedelta
from dataclasses import asdict

from ajs.browser import PlaywrightHost
from ajs.models import now
from ajs.storage import Store
import test_browser as fixture_module
from test_browser import mk_window

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
except ImportError:
    ClientSession=None

SOURCE=Path(__file__).resolve().parents[1]/"skills/autonomous-job-search/scripts"

@asynccontextmanager
async def session(state, controlled=False, browser=None):
    args=["-m","ajs.mcp_service","--state",str(state)]
    env=dict(os.environ,PYTHONPATH=str(SOURCE))
    if controlled:args.append("--controlled-test");env["AJS_CONTROLLED_TEST"]="1"
    if browser:env["AJS_CHROMIUM_EXECUTABLE"]=browser
    async with stdio_client(StdioServerParameters(command=sys.executable,args=args,env=env)) as (r,w):
        async with ClientSession(r,w) as client:
            await client.initialize()
            yield client

async def call(client,name,**args):
    result=await client.call_tool(name,args)
    if result.isError:raise AssertionError(f"{name}: {result.content}")
    return result.structuredContent or json.loads(result.content[0].text)

def profile(cv,local):
    return {"name":"Fixture Florist" if local else "Fixture Engineer","email":"fixture@example.invalid",
            "country":"CA","timezone":"UTC","roles":["Florist" if local else "Software Engineer"],
            "skills":["flower arranging" if local else "Python"],"work_authorized":["CA"],
            "modes":["on-site" if local else "remote"],"employment_types":["full-time"],
            "target_locations":["Toronto"] if local else [],"resume_path":str(cv)}

async def onboard(client,cv,local):
    preview=await call(client,"propose_onboarding",profile=profile(cv,local),schedule=mk_window(),limits={"daily_applications":2},
                       policy={"enable":True,"verified_employers_only":True,"days":1,"share_fields":["name","email","resume"]})
    wrong=await client.call_tool("confirm_onboarding",{"token":preview["confirmation_token"],"consent":"yes"})
    assert wrong.isError
    result=await call(client,"confirm_onboarding",token=preview["confirmation_token"],consent="I approve this profile, schedule and policy")
    assert result["automatic"]
    return preview

@unittest.skipUnless(ClientSession,"MCP optional dependency unavailable")
class MCPProtocolTests(unittest.TestCase):
    def test_private_site_profile_isolation_and_revocation(self):
        with tempfile.TemporaryDirectory() as t:
            s=Store(Path(t)/"state.sqlite")
            try:
                s.put("profile",{"candidate_id":"one"})
                a=PlaywrightHost(s,site="https://first.example.invalid")
                b=PlaywrightHost(s,site="https://second.example.invalid")
                self.assertNotEqual(a.path,b.path)
                s.put("profile",{"candidate_id":"two"})
                c=PlaywrightHost(s,site="https://first.example.invalid")
                self.assertNotEqual(a.path,c.path)
                one=a.lock_site()
                try:
                    with self.assertRaises(BlockingIOError):a.lock_site()
                    other=b.lock_site();os.close(other)
                finally:os.close(one)
                from ajs.models import digest
                s.put("site_revoked:"+digest(c.site),True)
                self.assertTrue(c.revoked());self.assertFalse(b.revoked())
            finally:s.close()

    def test_real_stdio_two_onboarding_profiles_and_restart(self):
        async def run():
            with tempfile.TemporaryDirectory() as t:
                cv=Path(t)/"synthetic.txt";cv.write_text("Fictional CV")
                for local in (False,True):
                    db=Path(t)/f"candidate-{local}.sqlite"
                    async with session(db) as cl:
                        tools=await cl.list_tools()
                        self.assertIn("run_batch",{x.name for x in tools.tools})
                        await onboard(cl,cv,local)
                        plan=await call(cl,"source_plan")
                        self.assertIn("Florist" if local else "Software Engineer",plan["queries"][0])
                        self.assertEqual(plan["remote_general_source"],not local)
                        self.assertTrue((await call(cl,"host_search_permit"))["allowed"])
                    async with session(db) as cl:
                        status=await call(cl,"status");self.assertTrue(status["authorization_enabled"])
                        await call(cl,"set_paused",paused=True,confirmed=True)
                        self.assertTrue((await call(cl,"status"))["paused"])
                        await call(cl,"revoke_policy",confirmed=True)
                        self.assertFalse((await call(cl,"status"))["authorization_enabled"])
        asyncio.run(run())
    def test_actual_stdio_browser_unavailable_and_site_revocation(self):
        async def run():
            fixture=fixture_module.BrowserTests();fixture.setUp()
            try:
                db=Path(fixture.tmp.name)/"mcp.sqlite"
                async with session(db,True,"/missing/chromium") as cl:
                    await onboard(cl,fixture.cv,False)
                    caps=await call(cl,"capabilities")
                    self.assertFalse(caps["browser"]["browser"])
                    j,r=fixture.listing("/software")
                    await call(cl,"register_portal",job=asdict(j),portal=r)
                    result=await call(cl,"run_batch")
                    self.assertEqual(result["results"][0]["status"],"BLOCKED")
                    self.assertFalse(fixture.server.posts)
                    await call(cl,"site_connection",url=fixture.base,revoke=True,confirmed=True)
                    self.assertTrue((await call(cl,"site_connection",url=fixture.base,revoke=False,confirmed=True))["local_profile_removed"] is False)
            finally:fixture.tearDown()
        asyncio.run(run())

@unittest.skipUnless(ClientSession,"MCP optional dependency unavailable")
class RealBrowserAcceptance(unittest.TestCase):
    def test_controlled_browser_across_mcp_process_restarts(self):
        """Strict gate: AJS_REQUIRE_REAL_BROWSER=1 fails rather than skips on absent runtime."""
        fixture=fixture_module.BrowserTests();fixture.setUp()
        try:
            with tempfile.TemporaryDirectory() as t:
                store=Store(Path(t)/"probe.sqlite")
                try:caps=PlaywrightHost(store).capabilities()
                finally:store.close()
                if not caps["browser"]:
                    if os.environ.get("AJS_REQUIRE_REAL_BROWSER")=="1":self.fail(caps["reason"])
                    self.skipTest(caps["reason"])
            async def run():
                for local in (False,True):
                    db=Path(fixture.tmp.name)/f"real-{local}.sqlite"
                    j,r=fixture.listing("/florist" if local else "/software",local=local)
                    # Actual fixture discovery over HTTP: only controlled, synthetic metadata.
                    import urllib.request
                    fixture.server.listings=[{"job":asdict(j),"portal":r}]
                    with urllib.request.urlopen(fixture.base+"/jobs") as response:
                        listing=json.load(response)[0]
                    self.assertEqual(listing["job"]["title"],j.title)
                    start=len(fixture.server.posts)
                    async with session(db,True) as cl:
                        await onboard(cl,fixture.cv,local)
                        await call(cl,"source_plan")
                        await call(cl,"register_portal",**listing)
                        result=await call(cl,"run_batch")
                        if local:
                            self.assertEqual(result["simulated_submissions"],1,result)
                        else:
                            self.assertEqual(result["results"][0]["status"],"AWAITING_LOGIN",result)
                            self.assertEqual((await call(cl,"login_handoff",job_id=j.id))["url"],fixture.base+"/login")
                    if not local:
                        # Separate process personal action. No cookie export/injection or API login.
                        code="""import sys
from ajs.storage import Store
from ajs.browser import PlaywrightHost
s=Store(sys.argv[1])
with s.lock(),PlaywrightHost(s,simulated=True,site=sys.argv[2]) as h:
    p=h.context.new_page();p.goto(sys.argv[2]+'/login');p.get_by_role('button',name='Complete synthetic login').click()
    assert p.get_by_text('Signed in').is_visible()
s.close()
"""
                        proc=await asyncio.create_subprocess_exec(sys.executable,"-c",code,str(db),fixture.base,env=dict(os.environ,PYTHONPATH=str(SOURCE)))
                        self.assertEqual(await proc.wait(),0)
                        async with session(db,True) as cl:
                            await call(cl,"resume_application",job_id=j.id,personal_action_completed=True)
                            result=await call(cl,"run_batch")
                            self.assertEqual(result["simulated_submissions"],1,result)
                    async with session(db,True) as cl:
                        stats=await call(cl,"status")
                        self.assertEqual(stats["jobs"][0]["status"],"SIMULATED_SUBMITTED")
                        self.assertTrue(stats["jobs"][0]["receipt"]["confirmed"])
                        dup=await call(cl,"register_portal",job=asdict(j),portal=r)
                        self.assertTrue(dup["duplicate"])
                    self.assertEqual(len(fixture.server.posts),start+1)
            asyncio.run(run())
        finally:fixture.tearDown()
