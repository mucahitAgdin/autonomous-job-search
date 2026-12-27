import os,unittest,json,tempfile,zipfile,io
from pathlib import Path
from unittest.mock import patch,MagicMock
from datetime import timedelta
from ajs.models import Job,now
from ajs.adapters import ATS
from ajs.greenhouse import EmployerGreenhouse
from ajs.mail import Gmail,Outlook
from ajs.resume import extract

class AdapterTests(unittest.TestCase):
    def test_lever_normalize(self):
        with patch("ajs.adapters.request_json",return_value=[{"id":"abc","text":"Teacher","applyUrl":"https://jobs.lever.co/school/abc/apply","categories":{"location":"UK","commitment":"Full-time"},"descriptionPlain":"Teaching","workplaceType":"remote"}]):
            result=ATS("lever","school","Example school","school.example").discover()
        self.assertEqual(result[0].employment,"full-time");self.assertFalse(result[0].eligibility_confirmed)
    def test_ashby_unlisted(self):
        with patch("ajs.adapters.request_json",return_value={"jobs":[{"isListed":False},{"title":"Designer","applyUrl":"https://jobs.ashbyhq.com/studio/1/application","location":"DE","employmentType":"FullTime","isRemote":True}]}):
            result=ATS("ashby","studio","Example studio","studio.example").discover()
        self.assertEqual(len(result),1);self.assertEqual(result[0].mode,"remote")
    def test_ats_unexpected_host(self):
        with patch("ajs.adapters.request_json",return_value={"jobs":[{"title":"Role","absolute_url":"https://evil.example/steal","id":1}]}):
            self.assertEqual(ATS("greenhouse","board","Employer","employer.example").discover(),[])
    def test_gmail_listing_pagination(self):
        sample={"messages":[{"id":"a"}],"nextPageToken":"next"}
        message={"internalDate":"1760000000000","payload":{"headers":[{"name":"From","value":"hr@example.invalid"},{"name":"Subject","value":"Interview"}]},"snippet":"Invite"}
        with patch("ajs.mail.request_json",side_effect=[sample,message,{"messages":[]}]) as request:
            rows=list(Gmail("synthetic-token").messages((now()-timedelta(days=1)).isoformat()))
        self.assertEqual(len(rows),1);self.assertFalse(rows[0].authenticated);self.assertIn("pageToken=next",request.call_args.args[0])
    def test_graph_pagination_rejects_other_host(self):
        with patch("ajs.mail.request_json",return_value={"value":[],"@odata.nextLink":"https://evil.example/path"}):
            with self.assertRaises(ValueError): list(Outlook("synthetic-token").messages(now().isoformat()))
    def test_greenhouse_mock_post(self):
        with patch.dict(os.environ,{"AJS_GH_BOARD":"board","AJS_GH_EMPLOYER":"Employer","AJS_GH_EMPLOYER_API_KEY":"synthetic"}):
            adapter=EmployerGreenhouse()
        job=Job("Employer","Nurse","greenhouse","https://boards.greenhouse.io/board/jobs/1","Care","1",source_evidence="https://boards-api.greenhouse.io/v1/boards/board/jobs?content=true")
        data={"id":1,"title":"Nurse","absolute_url":job.url,"content":"Care","questions":[{"required":True,"fields":[{"name":x}]} for x in ["first_name","last_name","email"]]}
        fields={"first_name":"Test","last_name":"User","email":"user@example.invalid"}
        with patch("ajs.greenhouse.request_json",return_value=data): self.assertTrue(adapter.revalidate(job,fields))
        with patch("ajs.greenhouse.request_json",return_value=data|{"compliance":[{"required":True}]}): self.assertFalse(adapter.revalidate(job,fields))
        with patch("ajs.greenhouse.urllib.request.build_opener") as opener:
            result=opener.return_value.open.return_value.__enter__.return_value
            result.status=200;result.read.return_value=b'{"application_id":"synthetic-app"}'
            self.assertTrue(adapter.submit(job,fields,"synthetic-intent").confirmed)
            req=opener.return_value.open.call_args.args[0]
            self.assertEqual(json.loads(req.data),fields);self.assertEqual(req.get_method(),"POST")
            result.read.return_value=b'{"ok":true}'
            self.assertFalse(adapter.submit(job,fields,"synthetic-intent").confirmed)
    def test_pdf_optional(self):
        try: from pypdf import PdfWriter
        except ImportError: self.skipTest("optional pypdf not installed")
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"synthetic.pdf";w=PdfWriter();w.add_blank_page(200,200);w.write(p)
            self.assertIsInstance(extract(p),str)
