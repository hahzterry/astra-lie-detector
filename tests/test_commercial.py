import os, sys, tempfile, time, json, hashlib, hmac, unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/"commercial-api"))
tmp=tempfile.TemporaryDirectory()
os.environ.update(DATA_DIR=tmp.name,STRIPE_SECRET_KEY="sk_test_example",STRIPE_PRICE_ID="price_example",STRIPE_WEBHOOK_SECRET="whsec_example",FRONTEND_URL="https://example.com")
from fastapi.testclient import TestClient
import app
from engine import analyze
class Commercial(unittest.TestCase):
    def test_engine_and_payment(self):
        video=ROOT/"web/assets/demo.mp4"
        measured=analyze(video);self.assertEqual(measured["sample_count"],60);self.assertEqual(len(measured["quiet_intervals_s"]),2)
        values={}
        def stripe(method,path,params=None,key=None):
            if path.startswith("/prices/"):return {"active":True,"type":"one_time","currency":"usd","unit_amount":299}
            if method=="POST":
                self.assertEqual(params["line_items[0][price]"],"price_example");self.assertTrue(key.startswith("astra-report-"));values.update(id="cs_test_abc",mode="payment",status="open",payment_status="unpaid",client_reference_id=params["client_reference_id"],metadata={"report_id":params["client_reference_id"]},amount_total=299,currency="usd",url="https://checkout.stripe.com/test")
            return values.copy()
        with patch.object(app,"stripe",side_effect=stripe), TestClient(app.app) as c:
            self.assertTrue(c.get("/config").json()["available"])
            r=c.post("/reports",content=video.read_bytes(),headers={"X-Extension":"mp4","X-Consent":"yes"});self.assertEqual(r.status_code,200,r.text)
            j=r.json()["id"];a={"Authorization":"Bearer "+r.json()["access_token"]}
            self.assertEqual(c.get("/reports/"+j).status_code,401)
            self.assertEqual(c.get("/reports/"+j,headers={"Authorization":"Bearer wrong"}).status_code,404)
            self.assertNotIn("report",c.get("/reports/"+j,headers=a).json())
            self.assertEqual(c.post("/reports/"+j+"/checkout",headers=a).status_code,200)
            self.assertNotIn("report",c.get("/reports/"+j,headers=a).json())
            values.update(status="complete",payment_status="paid",amount_total=1)
            self.assertNotIn("report",c.get("/reports/"+j,headers=a).json())
            values["amount_total"]=299
            event=json.dumps({"type":"checkout.session.completed","data":{"object":{"id":"cs_test_abc"}}}).encode()
            self.assertEqual(c.post("/stripe/webhook",content=event,headers={"Stripe-Signature":"bad"}).status_code,400)
            ts=str(int(time.time())); sig=hmac.new(app.WEBHOOK.encode(),ts.encode()+b"."+event,hashlib.sha256).hexdigest()
            self.assertEqual(c.post("/stripe/webhook",content=event,headers={"Stripe-Signature":"t="+ts+",v1="+sig}).status_code,200)
            unlocked=c.get("/reports/"+j,headers=a).json();self.assertEqual(unlocked["status"],"paid");self.assertEqual(unlocked["report"]["sample_count"],60)
            self.assertTrue(c.post("/reports/"+j+"/checkout",headers=a).json()["paid"])
            self.assertEqual(c.post("/reports",content=b"garbage",headers={"X-Extension":"mp4","X-Consent":"yes"}).status_code,422)
    def test_video_permission(self):
        with TestClient(app.app) as c:self.assertEqual(c.post("/reports",content=b"x").status_code,400)
if __name__=="__main__":unittest.main()
