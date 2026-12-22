"""Optional owner settings browser test, no external accounts or network required."""
import contextlib
import json
import ssl
import subprocess
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_storage import PASS, PNG, server, ticket, put


@contextlib.contextmanager
def test_edges(data, origin):
    """Two real HTTPS proxies: follow browser redirects, never pass through a session cookie."""
    key, cert = data / "edge.key", data / "edge.crt"
    conf = data / "edge.cnf"
    conf.write_text("[req]\ndistinguished_name=dn\n[dn]\n")
    subprocess.run(["openssl", "req", "-config", str(conf), "-x509", "-nodes", "-newkey", "rsa:2048", "-days", "1",
                    "-subj", "/CN=localhost", "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    hits = []

    class Proxy(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            assert self.path.startswith("/api/images/file/") and "?t=" in self.path
            with urllib.request.urlopen(origin + self.path, timeout=4) as response:
                body = response.read()
                assert body == PNG
            hits.append(self.server.server_port)
            self.send_response(200)
            self.send_header("Content-Type","image/png")
            self.send_header("Cache-Control","no-store")
            self.end_headers()
            self.wfile.write(body)

    with contextlib.ExitStack() as stack:
        ports = []
        for _ in range(2):
            srv = stack.enter_context(ThreadingHTTPServer(("127.0.0.1",0), Proxy))
            srv.socket = tls.wrap_socket(srv.socket,server_side=True)
            threading.Thread(target=srv.serve_forever,daemon=True).start()
            stack.callback(srv.shutdown)
            ports.append(srv.server_port)
        yield ports,hits


def main():
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        data = Path(temp)
        qiniu = {"bucket":"demo-photos", "access_key":"test-access-only", "secret_key":"test-secret-only"}
        (data / "qiniu.json").write_text(json.dumps(qiniu))
        with server(data, NOTEBOOK_SOURCE_LABELS='{"voice":"语音","agent":"Agent"}') as (me, _), test_edges(data, me.base) as (ports,hits):
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(color_scheme="dark", ignore_https_errors=True)
                page.set_default_timeout(5500)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(me.base)
                page.locator("input[autocomplete=username]").fill("tester")
                page.locator("input[type=password]").fill(PASS)
                page.get_by_role("button", name="登录").click()
                dialog = page.get_by_role("dialog", name="系统设置")
                def open_settings():
                    page.locator(".topbar [title=更多]").click()
                    page.get_by_role("button", name="系统设置", exact=True).click()
                    expect(dialog).to_be_visible()
                def click(text):
                    dialog.get_by_role("button", name=text, exact=True).click()
                def snap(name):
                    if os.environ.get("NB_BROWSER_SCREENSHOTS"):
                        dialog.screenshot(path="output/playwright/" + name + ".png")
                open_settings()
                expect(dialog).to_contain_text("demo-photos")
                expect(dialog.get_by_role("button", name="保存设置")).to_be_disabled()
                assert qiniu["access_key"] not in dialog.inner_html() and qiniu["secret_key"] not in dialog.inner_html()
                display = dialog.get_by_placeholder("自定义名称，支持中文")
                expect(display).to_have_value("demo-photos")
                display.fill("我的主图库")
                click("保存设置")
                expect(dialog).not_to_be_visible()
                page.reload()
                open_settings()
                expect(display).to_have_value("我的主图库")
                expect(dialog.locator("select option:checked").first).to_have_text("我的主图库")
                snap("settings-dark")
                for size in (1280, 390, 320):
                    page.set_viewport_size({"width":size, "height":780})
                    for section in ("图片存储", "CDN 与图源", "提醒时间", "站点与来源", "使用规则"):
                        click(section)
                        for sel in ("nav",".pref-content",".pref-actions"):
                            assert dialog.locator(sel).evaluate("el=>el.scrollWidth<=el.clientWidth+1"), (size,section,sel)
                        if size == 390 and section == "提醒时间":
                            snap("settings-mobile")
                print("PASS owner menu, no secrets, all tabs at desktop and 390/320px")
                click("提醒时间")
                dialog.locator("input[type=time]").fill("08:15")
                dialog.get_by_label("定时事项提前提醒").fill("8, 31")
                dialog.get_by_label("全天事项提前提醒").fill("2, 9")
                click("保存设置")
                expect(dialog).not_to_be_visible()
                page.reload()
                open_settings()
                click("提醒时间")
                expect(dialog.locator("input[type=time]")).to_have_value("08:15")
                assert me.call("GET","/api/me")[1]["allday_time"] == "08:15"
                click("CDN 与图源")
                dialog.locator(".pref-origin summary").click()
                domain = dialog.get_by_label("原协议私有下载域名", exact=False)
                domain.fill("https://images.example.org")
                click("保存设置")
                expect(dialog.get_by_role("alert")).to_contain_text("密码")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                open_settings()
                expect(dialog).to_contain_text("私有 CDN 签名")
                page.emulate_media(color_scheme="light")
                page.set_viewport_size({"width":1280,"height":850})
                snap("settings-light")
                dialog.get_by_label("新图片保存到").select_option("local")
                with page.expect_navigation():
                    click("保存设置")
                open_settings()
                expect(dialog.get_by_label("新图片保存到")).to_have_value("local")
                upload = ticket(me)
                assert put(upload) == 200
                assert me.call("PUT", "/api/docs/pad", {"content":upload["markdown"]})[0] == 200
                click("CDN 与图源")
                for name, port in zip(["主线路","副线路"], ports):
                    click("＋ 添加 CDN")
                    dialog.get_by_label("CDN 名称").fill(name)
                    dialog.get_by_label("CDN 地址").fill("https://127.0.0.1:%d" % port)
                    dialog.get_by_label("当前登录密码").fill(PASS)
                    with page.expect_navigation():
                        click("保存设置")
                    expect(page.locator(".rich img")).to_have_js_property("naturalWidth",1)
                    assert hits[-1] == port
                    open_settings()
                    click("CDN 与图源")
                dialog.get_by_label("当前分发线路").select_option(label="主线路")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                expect(page.locator(".rich img")).to_have_js_property("naturalWidth",1)
                assert hits[-1] == ports[0]
                print("PASS browser fetched the same signed image via A, B and back to A")
                open_settings()
                click("＋ 添加存储")
                dialog.get_by_placeholder("例如 工作室相册").fill("工作室相册")
                dialog.get_by_label("接入协议").select_option("qiniu")
                dialog.get_by_placeholder("Bucket").fill("demo-new")
                dialog.get_by_placeholder("Access Key").fill("fixture-ak")
                dialog.get_by_placeholder("Secret Key").fill("fixture-sk")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                open_settings()
                expect(dialog).to_contain_text("demo-new")
                assert "fixture-sk" not in dialog.inner_html()
                dialog.get_by_text("更新访问凭据",exact=True).click()
                dialog.get_by_placeholder("Access Key").fill("second-ak")
                dialog.get_by_placeholder("Secret Key").fill("second-sk")
                dialog.get_by_label("当前登录密码").fill(PASS)
                click("保存设置")
                expect(dialog).not_to_be_visible()
                assert ticket(me)["token"].startswith("second-ak:")
                open_settings()
                assert "second-sk" not in dialog.inner_html()
                expect(display).to_have_value("工作室相册")
                click("CDN 与图源")
                for name, host in [("国内加速","https://east.example.org"), ("备用线路","https://west.example.org")]:
                    click("＋ 添加 CDN")
                    dialog.get_by_label("CDN 名称").fill(name)
                    dialog.get_by_label("CDN 地址").fill(host)
                snap("settings-route")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                open_settings()
                click("CDN 与图源")
                expect(dialog.get_by_label("CDN 名称")).to_have_value("备用线路")
                dialog.get_by_label("当前分发线路").select_option(label="国内加速")
                expect(dialog.get_by_label("CDN 地址")).to_have_value("https://east.example.org")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                open_settings()
                expect(dialog).to_contain_text("国内加速")
                print("PASS editable display name, Unicode storage, two named CDNs, restore and switch")
                click("站点与来源")
                dialog.get_by_placeholder("编辑者显示名").fill("站点主人")
                dialog.get_by_placeholder("新建回复文件夹的默认名称").fill("新往来")
                dialog.get_by_label("显示名称").first.fill("测试来源")
                click("保存设置")
                expect(dialog).not_to_be_visible()
                assert "测试来源" in me.call("GET","/api/me")[1]["source_labels"].values()
                open_settings()
                click("站点与来源")
                expect(dialog.get_by_placeholder("编辑者显示名")).to_have_value("站点主人")
                expect(dialog.get_by_placeholder("新建回复文件夹的默认名称")).to_have_value("新往来")
                click("使用规则")
                dialog.get_by_label("单张上传上限").fill("13")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                assert me.call("GET", "/api/me")[1]["rules"]["image_mib"] == 13
                page.locator(".tabs button").filter(has_text="提醒").click()
                page.locator(".todo-opt-btn").click()
                page.get_by_role("button", name="明天", exact=True).click()
                expect(page.locator(".sched select[aria-label=提醒]")).to_contain_text("9 天")
                page.locator(".sched input[type=time]").fill("13:00")
                expect(page.locator(".sched select[aria-label=提醒]")).to_contain_text("31 分钟")
                print("PASS rules, custom reminder presets and real controls after reload")
                assert not errors, errors
                print("PASS time save + reload, protected CDN edit, storage switch, new Qiniu profile, labels")
            finally:
                browser.close()


if __name__ == "__main__":
    main()
