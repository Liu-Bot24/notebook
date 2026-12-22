"""Optional owner settings browser test, no external accounts or network required."""
import json
import os
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_storage import PASS, server


def main():
    with tempfile.TemporaryDirectory() as temp, sync_playwright() as pw:
        data = Path(temp)
        qiniu = {"bucket":"demo-photos", "access_key":"test-access-only", "secret_key":"test-secret-only"}
        (data / "qiniu.json").write_text(json.dumps(qiniu))
        with server(data, NOTEBOOK_SOURCE_LABELS='{"voice":"语音","agent":"Agent"}') as (me, _):
            browser = pw.chromium.launch(headless=True)
            try:
                page = browser.new_page(color_scheme="dark")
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
                snap("settings-dark")
                for size in (1280, 390, 320):
                    page.set_viewport_size({"width":size, "height":780})
                    for section in ("图片存储", "CDN 与图源", "提醒时间", "站点与来源"):
                        click(section)
                        for sel in ("nav",".pref-content",".pref-actions"):
                            assert dialog.locator(sel).evaluate("el=>el.scrollWidth<=el.clientWidth+1"), (size,section,sel)
                        if size == 390 and section == "提醒时间":
                            snap("settings-mobile")
                print("PASS owner menu, no secrets, all tabs at desktop and 390/320px")
                click("提醒时间")
                dialog.locator("input[type=time]").fill("08:15")
                click("保存设置")
                expect(dialog).not_to_be_visible()
                page.reload()
                open_settings()
                click("提醒时间")
                expect(dialog.locator("input[type=time]")).to_have_value("08:15")
                assert me.call("GET","/api/me")[1]["allday_time"] == "08:15"
                click("CDN 与图源")
                domain = dialog.get_by_label("私有下载域名", exact=False)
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
                click("＋ 添加存储")
                dialog.get_by_label("存储类型").select_option("qiniu")
                dialog.get_by_placeholder("例如 photos").fill("new-store")
                dialog.get_by_placeholder("Bucket").fill("demo-new")
                dialog.get_by_placeholder("Access Key").fill("fixture-ak")
                dialog.get_by_placeholder("Secret Key").fill("fixture-sk")
                dialog.get_by_label("当前登录密码").fill(PASS)
                with page.expect_navigation():
                    click("保存设置")
                open_settings()
                expect(dialog).to_contain_text("demo-new")
                assert "fixture-sk" not in dialog.inner_html()
                click("站点与来源")
                dialog.get_by_label("显示名称").first.fill("测试来源")
                click("保存设置")
                expect(dialog).not_to_be_visible()
                assert "测试来源" in me.call("GET","/api/me")[1]["source_labels"].values()
                assert not errors, errors
                print("PASS time save + reload, protected CDN edit, storage switch, new Qiniu profile, labels")
            finally:
                browser.close()


if __name__ == "__main__":
    main()
