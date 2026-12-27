"""Optional Playwright checks for desktop controls. Only a synthetic bridge is used."""
import argparse
from pathlib import Path
from playwright.sync_api import sync_playwright, expect

UI = Path(__file__).resolve().parent
MOCK = r"""
let listener, waiting;
window.actions=[];
const data={
 online:true,endpoint:"127.0.0.1:8787",latency_ms:6,workspace:"C:\\Projects\\Example",
 accounts:{chatgpt:true,grants:true},policy_ok:true,worker_isolation:true,
 no_downgrade:true,stateless:true,middleware:{enabled:true,response_retry:false},
 lanes:{astra:[{model:"gpt-6.3-astra",status:"ready"}],
 alt:[{model:"fixture-small",status:"ready"},{model:"fixture-large",status:"cooldown"}]},
 build_id:"example",proxy_available:true
};
window.demoState=data;
window.chrome=window.chrome||{};
window.chrome.webview={
 addEventListener(type,fn){listener=fn;},
 postMessage(req){
  actions.push(req.action);
  const done=(result,id=req.id)=>listener({data:{id,ok:true,result}});
  if(req.action==="chat"){
    waiting=req.id;
    listener({data:{id:req.id,event:"delta",text:"Streaming…"}});
    if(req.text!=="hold")setTimeout(()=>done({text:"**Verified** <img src=x>.",lane:req.lane,model:"fixture-small",turns:1}),80);
  }else if(req.action==="stop"){
    listener({data:{id:waiting,ok:false,error:"Response stopped."}});done({stopped:true});
  }else if(req.action==="doctor"){
    done({python:"3.14",version:"1.0",codex:true,powershell:true,wsl:true,dag:true,proxy:true,packages:{rich:true}});
  }else if(req.action==="workspace"){
    data.workspace="C:\\Projects\\Sample";done(data);
  }else if(req.action==="routes"){
    data.lanes.alt[1].cooldown_until="2027-01-01T19:00:00Z";done(data);
  }else if(req.action==="start"){
    data.online=true;data.started=true;done(data);
  }else if(req.action==="forge_demo"){done({stages:3,verified:true,rolled_back:true,elapsed_ms:128});}
  else done(data);
 }
};
"""


def run(screenshot):
    with sync_playwright() as automation:
        edge = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
        browser = automation.chromium.launch(headless=True, **({"executable_path": edge} if edge.exists() else {}))
        page = browser.new_page(viewport={"width": 1280, "height": 840}, locale="en-US", timezone_id="UTC")
        page.set_default_timeout(4000)
        errors = []
        page.on("pageerror", lambda error: errors.append(error.message))
        page.add_init_script(MOCK)

        def local(route):
            path = route.request.url.split("/")[-1]
            if path in ("index.html", "icons.js", "app.js", "ui.css"):
                route.fulfill(path=UI / path)
            elif path in ("ghost.png", "devil.png", "jinja.ico"):
                route.fulfill(path=UI / "media" / path)
            else:
                route.abort()

        page.route("**/*", local)
        page.goto("https://jinja.local/index.html")
        q = page.locator
        expect(q(".hero")).to_contain_text("SSE proxy online")
        assert page.evaluate("actions") == ["status"]
        if screenshot:
            page.screenshot(path=screenshot)
        for width, height in ((940, 650), (1280, 840)):
            page.set_viewport_size({"width": width, "height": height})
            for view in ("chat", "routes", "tools", "diagnostics", "settings", "overview"):
                q(f'nav [data-page="{view}"]').click()
                expect(q("nav .active")).to_have_attribute("data-page", view)
                assert page.evaluate("document.querySelector('main').scrollWidth<=document.querySelector('main').clientWidth+1"), (width, view)
        q("nav [data-page=tools]").click()
        q('[data-act="forge-demo"]').click()
        expect(q("#demo-status")).to_contain_text("3 stages verified and rolled back")
        q("nav [data-page=overview]").click()
        q('[data-connection="alt"]').click()
        q(".inspect [data-page=chat]").click()
        q("#prompt").fill("draft alpha")
        q('[data-chat="chatgpt"]').click()
        expect(q("#prompt")).to_have_value("")
        q("#prompt").fill("draft beta")
        q('[data-chat="alt"]').click()
        expect(q("#prompt")).to_have_value("draft alpha")
        q("#effort").select_option("high")
        q("#submit").click()
        expect(q(".bubble strong")).to_contain_text("Verified")
        assert q(".bubble img").count() == 0
        q("#prompt").fill("hold")
        q("#prompt").press("Enter")
        expect(q("#submit")).to_contain_text("Stop")
        q("#submit").click()
        expect(q(".bubble.error")).to_contain_text("Response stopped")
        q('[data-act="confirm"]').click()
        q('[data-act="clear"]').click()
        expect(q(".messages .empty")).to_be_visible()
        q('[data-chat="chatgpt"]').click()
        expect(q("#prompt")).to_have_value("draft beta")
        page.keyboard.press("Control+k")
        q("#search").fill("cooldown")
        q("#search").press("Enter")
        expect(q(".timing")).to_be_visible()
        q('[data-act="workspace"]').first.click()
        expect(q("#directory")).to_have_text("Sample")
        q('[data-act="terminal"]').click()
        q('nav [data-page="settings"]').click()
        q('[data-value="dark"]').click()
        q('[data-value="devil"]').click()
        expect(q("html")).to_have_attribute("data-theme","dark")
        page.keyboard.press("Control+1")
        expect(q(".hero img")).to_have_attribute("src","media/devil.png")
        page.evaluate("window.demoState.online=false")
        q("#refresh").click()
        expect(q(".hero")).to_contain_text("offline")
        q('[data-act="start"]').click()
        expect(q(".hero")).to_contain_text("SSE proxy online")
        page.goto("https://jinja.local/index.html#chat")
        page.reload()
        expect(q("#prompt")).to_be_visible()
        expect(q("#prompt")).to_have_value("")
        expect(q("html")).to_have_attribute("data-theme","dark")
        assert not errors, errors
        print("PASS: 6 pages at 2 viewport sizes, drafts, streaming, stop, clear, cooldowns, commands, folder, terminal, appearance, offline recovery and direct chat entry")
        browser.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--screenshot", type=Path)
    run(parser.parse_args().screenshot)
