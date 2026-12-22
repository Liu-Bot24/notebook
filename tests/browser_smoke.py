"""Optional local browser check. Uses only disposable data and an isolated Chromium context."""
import base64
import datetime
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright
from test_storage import PASS, PNG, server


def main():
    with tempfile.TemporaryDirectory() as d, server(
        Path(d), NOTEBOOK_TIMEZONE="America/New_York", NOTEBOOK_ALLDAY_TIME="07:45",
        NOTEBOOK_IMAGE_SOURCES="https://media.example.org"
    ) as (me, _), sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(timezone_id="America/Los_Angeles")
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.set_default_timeout(8000)
            page.clock.set_fixed_time(datetime.datetime(2026, 11, 1, 4, 30, tzinfo=datetime.timezone.utc))
            page.goto(me.base)
            page.locator("input[autocomplete=username]").fill("tester")
            page.locator("input[type=password]").fill(PASS)
            page.get_by_role("button", name="登录").click()
            editor = page.locator(".pad-view .rich")
            expect(editor).to_be_editable()
            expect(page.locator(".pad-view .status")).to_contain_text("已保存")
            editor.click()
            with page.expect_response(lambda r: r.request.method == "PUT" and "/api/docs/pad" in r.url) as saved:
                # Synthesize a file paste without reading or modifying the user's clipboard.
                transfer = page.evaluate_handle("""b64 => {
                    const dt = new DataTransfer();
                    dt.items.add(new File([Uint8Array.from(atob(b64), c => c.charCodeAt(0))],
                                          'tiny.png', {type: 'image/png'}));
                    return dt;
                }""", base64.b64encode(PNG).decode())
                editor.evaluate("(el, data) => el.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, cancelable: true}))", transfer)
            assert saved.value.ok
            page.reload()
            image = editor.locator("img")
            expect(image).to_be_visible()
            expect(image).to_have_js_property("naturalWidth", 1)
            print("PASS login, paste, save, reload and full-resolution local download")
            seen = []
            def image_source(route):
                seen.append(route.request.url)
                route.fulfill(status=200, content_type="image/png", body=PNG)
            page.route("https://**/*", image_source)
            good = "![cover](https://media.example.org/book.png)"
            bad = "![other](https://other.example.org/book.png)"
            status, _, _ = me.call("PUT", "/api/docs/pad", {"content": good + " " + bad})
            assert status == 200
            page.reload()
            expect(editor.locator("img")).to_have_count(1)
            expect(editor.locator("img")).to_have_js_property("naturalWidth", 1)
            expect(editor).to_contain_text(bad)
            assert seen == ["https://media.example.org/book.png"]
            with page.expect_response(lambda r: r.request.method == "PUT" and "/api/docs/pad" in r.url):
                editor.press("Control+End")
                page.keyboard.insert_text(" more")
            assert good + " " + bad in me.call("GET", "/api/docs/pad")[1]["content"]
            print("PASS allowlisted image source, untrusted text and lossless Markdown save")
            page.locator(".tabs button").filter(has_text="提醒").click()
            page.locator(".todo-opt-btn").click()
            for width in (1280, 390):
                page.set_viewport_size({"width": width, "height": 844})
                page.get_by_role("button", name="今天", exact=True).click()
                expect(page.locator(".sched input[type=date]")).to_have_value("2026-11-01")
                page.get_by_role("button", name="明天", exact=True).click()
                expect(page.locator(".sched input[type=date]")).to_have_value("2026-11-02")
                expect(page.locator(".sched select[aria-label=提醒]")).to_contain_text("07:45")
                expect(page.locator(".sched")).to_contain_text("America/New_York")
                assert page.locator(".sched").evaluate("e => e.scrollWidth <= e.clientWidth + 1")
            page.locator(".todo-input").fill("Browser reminder")
            page.get_by_role("button", name="添加", exact=True).click()
            expect(page.get_by_text("Browser reminder", exact=True)).to_be_visible()
            assert me.call("GET", "/api/todos")[1]["items"][0]["remind_at"] == "2026-11-02T07:45:00-05:00"
            assert not errors, errors
            print("PASS desktop + mobile date controls across a 25-hour day in another browser timezone")
        finally:
            browser.close()


if __name__ == "__main__":
    main()
