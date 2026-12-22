"""Edit every numeric setting and verify real browser requests using Chromium's clock."""

import datetime as dt
import tempfile
from pathlib import Path

from playwright.sync_api import sync_playwright, expect
from test_storage import server, PASS


def configure(page, user):
    initial = user.call("GET", "/api/settings")[1]
    current = initial["values"]["rules"]
    expected = {
        row["key"]: current[row["key"]] + (1 if current[row["key"]] < row["maximum"] else -1)
        for row in initial["rule_schema"]
    }
    expected.update(
        save_ms=360,
        poll_seconds=3,
        tree_seconds=7,
        badge_seconds=5,
        retry_ms=1300,
        search_ms=450,
        pending_ms=550,
        repeat_interval=144,
        upcoming_days=10,
    )
    assert set(expected) == set(current) and all(expected[k] != v for k, v in current.items())
    page.goto(user.base)
    page.locator(".topbar [title=更多]").click()
    page.get_by_role("button", name="系统设置", exact=True).click()
    dialog = page.locator("dialog")
    dialog.get_by_role("button", name="使用规则").click()
    for row in initial["rule_schema"]:
        group = dialog.locator(".pref-rule").filter(has=page.get_by_text(row["group"], exact=True))
        if group.get_attribute("open") is None:
            group.locator("summary").click()
        dialog.get_by_label(row["label"] + "（" + row["unit"] + "）", exact=True).fill(
            str(expected[row["key"]])
        )
    dialog.get_by_label("当前登录密码").fill(PASS)
    with page.expect_navigation():
        dialog.get_by_role("button", name="保存设置").click()
    assert user.call("GET", "/api/settings")[1]["values"]["rules"] == expected
    print("PASS changed all", len(expected), "numeric controls through the owner dialog")
    return expected


def observe(context, user):
    page = context.new_page()
    base = dt.datetime(2031, 1, 1, tzinfo=dt.timezone.utc)
    page.clock.install(time=base)
    page.clock.pause_at(base + dt.timedelta(minutes=1))
    page.add_init_script("""{
      const original = window.fetch;
      window.seen = [];
      window.fetch = (...args) => {
        seen.push([String(args[0]), args[1]?.method || 'GET', Date.now()]);
        return original(...args);
      };
    }""")
    page.goto(user.base)
    pad = page.locator(".pad-view .rich")
    state = page.locator(".pad-view .status")
    expect(state).to_contain_text("已保存")

    def count(path, method="GET"):
        return page.evaluate(
            "([p,m])=>seen.filter(([url,verb])=>url.startsWith(p)&&verb===m).length", [path, method]
        )

    def fires_after(ms, path, method="GET"):
        before = count(path, method)
        page.clock.run_for(ms - 1)
        assert count(path, method) == before, ("early", path)
        page.clock.run_for(1)
        assert count(path, method) == before + 1, ("late", path)

    fires_after(3000, "/api/docs/pad?meta")
    fires_after(2000, "/api/me")
    pad.fill("first")
    fires_after(360, "/api/docs/pad", "PUT")
    expect(state).to_contain_text("已保存")
    assert user.call("GET", "/api/docs/pad")[1]["content"] == "first"
    page.route("**/api/docs/pad", lambda route: route.fulfill(status=503, json={"error": "fixture"}), times=1)
    pad.fill("retry")
    fires_after(360, "/api/docs/pad", "PUT")
    expect(state).to_contain_text("保存失败")
    fires_after(1300, "/api/docs/pad", "PUT")
    expect(state).to_contain_text("已保存")
    pad.evaluate("""el=>{const img=document.createElement('img');img.className='uploading';el.append(img);
        el.dispatchEvent(new Event('input',{bubbles:true}));}""")
    page.clock.run_for(360)
    expect(state).to_contain_text("图片上传中")
    pad.locator("img.uploading").evaluate("img=>img.remove()")
    fires_after(550, "/api/docs/pad", "PUT")
    expect(state).to_contain_text("已保存")
    page.locator(".tabs button").filter(has_text="笔记").click()
    search = page.locator(".search")
    expect(search).to_be_visible()
    # The page clock is at 7930ms. The next seven-second poll occurs at 14000ms.
    fires_after(6070, "/api/tree")
    search.fill("note")
    fires_after(450, "/api/search")
    print("PASS observed actual autosave, pending upload, failure retry, search and three refresh timers")
    page.locator(".tabs button").filter(has_text="提醒").click()
    page.locator(".todo-opt-btn").click()
    page.locator(".todo-input").fill("Cycle")
    page.locator(".sched input[type=date]").fill("2031-01-09")
    page.locator(".sched select[aria-label=重复]").select_option("custom")
    interval = page.locator(".sched input[type=number]")
    interval.fill("145")
    page.get_by_role("button", name="添加", exact=True).click()
    assert count("/api/todos", "POST") == 0
    expect(page.locator(".todo-input")).to_have_value("Cycle")
    interval.fill("144")
    page.get_by_role("button", name="添加", exact=True).click()
    expect(page.locator(".todo-text")).to_have_text("Cycle")
    page.get_by_role("button", name="按日期", exact=True).click()
    expect(page.locator(".todo-sec").first).to_have_text("未来 10 天")
    assert user.call("GET", "/api/todos")[1]["items"][0]["repeat"]["interval"] == 144
    print("PASS repeat interval above 99 persisted and configured upcoming range applied")


def main():
    with sync_playwright() as pw, tempfile.TemporaryDirectory() as d:
        browser = pw.chromium.launch(headless=True)
        try:
            with server(Path(d)) as (user, _):
                ctx = browser.new_context()
                ctx.set_default_timeout(6000)
                auth = ctx.request.post(user.base + "/api/login", data={"username": "tester", "password": PASS})
                assert auth.ok
                values = configure(ctx.new_page(), user)
                ctx.close()
            with server(Path(d)) as (user, _):
                assert user.call("GET", "/api/settings")[1]["values"]["rules"] == values
                ctx = browser.new_context()
                ctx.set_default_timeout(6000)
                auth = ctx.request.post(user.base + "/api/login", data={"username": "tester", "password": PASS})
                assert auth.ok
                observe(ctx, user)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
