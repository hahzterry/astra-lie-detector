from playwright.sync_api import sync_playwright
from pathlib import Path
import os,json,tempfile
root=Path(__file__).resolve().parents[1]
with sync_playwright() as p:
    browser=p.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH") or None,args=["--no-sandbox","--disable-dev-shm-usage"])
    page=browser.new_page(viewport={"width":390,"height":844},accept_downloads=True)
    errors=[];page.on("pageerror",lambda e:errors.append(str(e)))
    url=os.getenv("ASTRA_TEST_URL","http://127.0.0.1:8769")
    page.goto(url);assert page.evaluate("document.documentElement.scrollWidth <= innerWidth+1")
    page.click("#sample");page.wait_for_selector("#chartBadge:has-text('SAMPLE DATA')");assert page.locator("#duration").inner_text()=="6 sec"
    with page.expect_download() as d:page.click("#json")
    assert json.loads(Path(d.value.path()).read_text())["kind"]=="synthetic_sample"
    page.locator("#seek").fill("3");assert page.locator("#time").inner_text().startswith("00:03")
    page.screenshot(path="/tmp/astra-mobile.png",full_page=True)
    page.set_viewport_size({"width":1440,"height":1000});page.goto(url)
    page.screenshot(path="/tmp/astra-desktop.png",full_page=True)
    # Browser quote/prepare/return behavior using network mocks; never contacts Stripe.
    page.route("**/config.js",lambda r:r.fulfill(content_type="application/javascript",body='window.ASTRA_API_URL="https://api.example.test";'))
    sample=json.loads((root/"web/assets/demo.json").read_text());sample["kind"]="measured"
    def route(r):
        headers={"Access-Control-Allow-Origin":"*","Access-Control-Allow-Headers":"*","Access-Control-Allow-Methods":"GET, POST, OPTIONS"}
        if r.request.method=="OPTIONS":return r.fulfill(status=204,headers=headers)
        if r.request.url.endswith("/config"):data={"available":True,"amount":299,"currency":"usd","test_mode":True}
        elif r.request.url.endswith("/reports"):data={"id":"x","access_token":"y","status":"ready","amount":299,"currency":"usd"}
        elif r.request.url.endswith("/checkout"):data={"paid":True}
        else:data={"status":"paid","report":sample,"amount":299,"currency":"usd"}
        r.fulfill(content_type="application/json",headers=headers,body=json.dumps(data))
    page.route("https://api.example.test/**",route);page.reload();page.wait_for_selector("#apiStatus:has-text('Stripe test mode')")
    page.locator("#file").set_input_files(str(root/"web/assets/demo.mp4"));page.check("#consent");page.click("#prepare")
    page.wait_for_selector("#checkout:not([disabled])");assert page.locator("#chartBadge").inner_text()=="NO DATA"
    page.click("#checkout");page.wait_for_selector("#chartBadge:has-text('MEASURED DATA')");assert "Payment verified" in page.locator("#status").inner_text()
    with page.expect_download() as d:page.click("#csv")
    assert Path(d.value.path()).read_text().startswith("time_s,")
    page.screenshot(path="/tmp/astra-paid.png",full_page=True)
    assert not errors,errors
    browser.close()
    print("PASS mobile layout, sample timeline, JSON/CSV downloads, mock checkout & verified unlock; no JS errors")
