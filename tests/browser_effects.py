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
        toast_ms=1600,
        error_ms=2600,
        timed_default=17,
        day_default=2,
        cache_entries=0,
    )
    assert set(expected) == set(current) and all(expected[k] != v for k, v in current.items())
    page.goto(user.base)
    page.locator(".topbar [title=更多]").click()
    page.get_by_role("button", name="系统设置", exact=True).click()
    dialog = page.locator("dialog")
    dialog.get_by_role("button", name="提醒时间").click()
    dialog.get_by_label("快捷日期").fill("0, 3")
    dialog.get_by_label("周五", exact=True).uncheck()
    dialog.get_by_label("周日", exact=True).check()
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
        seen.push([String(args[0]), args[1]?.method || 'GET', Date.now(), !!args[1]?.headers?.['If-None-Match']]);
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
    assert page.evaluate("() => seen.every(row => !row[3])")
    print("PASS observed actual autosave, pending upload, failure retry, search and three refresh timers")
    page.locator(".tabs button").filter(has_text="提醒").click()
    page.locator(".todo-opt-btn").click()
    page.locator(".todo-input").fill("Cycle")
    expect(page.locator(".sched").get_by_text("明天", exact=True)).to_have_count(0)
    page.locator(".sched").get_by_text("3 天后", exact=True).click()
    expect(page.locator(".sched input[type=date]")).to_have_value("2031-01-04")
    alert = page.locator(".sched select[aria-label=提醒]")
    expect(alert).to_have_value("2880")
    page.locator(".sched input[type=time]").fill("10:00")
    expect(alert).to_have_value("17")
    alert.select_option("")
    page.locator(".sched input[type=time]").fill("")
    expect(alert).to_have_value("")
    page.locator(".sched input[type=date]").fill("2031-01-09")
    repeat = page.locator(".sched select[aria-label=重复]")
    repeat.select_option(label="工作日")
    expect(repeat).to_have_value("FREQ=WEEKLY;INTERVAL=1;BYDAY=MO,TU,WE,TH,SU")
    page.locator(".sched select[aria-label=重复]").select_option("custom")
    interval = page.locator(".sched input[type=number]")
    interval.fill("145")
    page.get_by_role("button", name="添加", exact=True).click()
    assert count("/api/todos", "POST") == 0
    expect(page.locator(".todo-input")).to_have_value("Cycle")
    error = page.locator(".toast.err")
    page.clock.run_for(2599)
    expect(error).to_have_count(1)
    page.clock.run_for(1)
    expect(error).to_have_count(0)
    interval.fill("144")
    page.get_by_role("button", name="添加", exact=True).click()
    expect(page.locator(".todo-text")).to_have_text("Cycle")
    page.get_by_role("button", name="按日期", exact=True).click()
    expect(page.locator(".todo-sec").first).to_have_text("未来 10 天")
    assert user.call("GET", "/api/todos")[1]["items"][0]["repeat"]["interval"] == 144
    assert user.call("GET", "/api/todos")[1]["items"][0]["alert_minutes"] is None
    print("PASS repeat interval above 99, upcoming range, workweek, quick dates and alert defaults")
    page.locator(".topbar [title=更多]").click()
    page.get_by_role("button", name="系统设置", exact=True).click()
    dialog = page.locator("dialog")
    dialog.get_by_role("button", name="提醒时间").click()
    dialog.locator("input[type=time]").fill("08:35")
    dialog.get_by_role("button", name="保存设置").click()
    toast = page.locator(".toast:not(.err)")
    expect(toast).to_have_count(1)
    page.clock.run_for(1599)
    expect(toast).to_have_count(1)
    page.clock.run_for(1)
    expect(toast).to_have_count(0)
    page.locator(".topbar [title=更多]").click()
    page.get_by_role("button", name="系统设置", exact=True).click()
    dialog.get_by_role("button", name="使用规则").click()
    dialog.locator("summary").filter(has_text="笔记与提醒").click()
    dialog.get_by_label("最大重复间隔（周期）", exact=True).fill("1")
    dialog.locator("summary").filter(has_text="列表与同步").click()
    dialog.get_by_label("网页请求缓存，0 关闭（条）", exact=True).fill("6")
    dialog.get_by_label("当前登录密码").fill(PASS)
    with page.expect_navigation():
        dialog.get_by_role("button", name="保存设置").click()
    page.locator(".todo-opt-btn").click()
    expect(page.locator(".sched select[aria-label=重复] option").filter(has_text="每两周")).to_have_count(0)
    assert user.call("GET", "/api/todos")[1]["items"][0]["repeat"]["interval"] == 144
    expect(page.locator(".todo-text")).to_have_text("Cycle")
    page.clock.run_for(3000)
    assert page.evaluate("() => seen.some(row => row[0] === '/api/todos' && row[3])")
    print("PASS both toast timers, conditional cache off/on and repeat preset removed above limit")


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
