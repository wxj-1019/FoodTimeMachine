import base64
import http.server
import os
import shutil
import socket
import threading
import time
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import pytest

pytest.importorskip("playwright")
from playwright.sync_api import sync_playwright

from backend.app import create_app


def get_free_port():
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(('', 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def live_server(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("e2e_data")
    db_path = str(tmp_path / "e2e_footprint.db")
    upload_dir = str(tmp_path / "uploads")
    os.makedirs(upload_dir, exist_ok=True)
    cfg_file = str(tmp_path / "runtime_config.json")
    sec_file = str(tmp_path / "runtime_secrets.json")

    os.environ["DB_TYPE"] = "sqlite"
    os.environ["DB_NAME"] = db_path
    os.environ["STORAGE_PROVIDER"] = "local"
    os.environ["JWT_SECRET_KEY"] = "e2e-secret-key-12345678"
    os.environ["FOOTPRINT_CONFIG_FILE"] = cfg_file
    os.environ["FOOTPRINT_SECRETS_FILE"] = sec_file

    import backend.helpers as helpers
    import backend.database as db_mod
    helpers.UPLOAD_FOLDER = upload_dir
    db_mod.RUNTIME_CONFIG_FILE = cfg_file
    db_mod.RUNTIME_SECRETS_FILE = sec_file

    app = create_app()
    for limiter in app.extensions.get('limiter', set()):
        limiter.enabled = False
    port = get_free_port()

    from werkzeug.serving import make_server
    server = make_server("127.0.0.1", port, app)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    time.sleep(0.5)
    base_url = f"http://127.0.0.1:{port}"
    yield base_url

    server.shutdown()


@pytest.fixture(scope="module")
def browser():
    try:
        with sync_playwright() as p:
            b = p.chromium.launch(headless=True)
            yield b
            b.close()
    except Exception as e:
        pytest.skip(f"Playwright chromium browser not available: {e}")


def test_browser_page_load_and_navigation(live_server, browser):
    """测试浏览器首页加载与核心界面元素渲染"""
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()

    # 1. 打开首页
    page.goto(f"{live_server}/")
    page.wait_for_load_state("domcontentloaded")
    assert "食光机" in page.title()

    # 2. 检查模式切换按钮存在并可点击
    mode_nav = page.locator(".mode-switcher")
    page.wait_for_selector(".mode-switcher", timeout=5000)
    assert mode_nav.is_visible()

    # 3. 访问设置页
    page.goto(f"{live_server}/settings.html")
    page.wait_for_load_state("domcontentloaded")
    assert "食光机" in page.title() or "管理后台" in page.title()

    # 4. 访问使用指南页
    page.goto(f"{live_server}/guide.html")
    page.wait_for_load_state("domcontentloaded")
    assert "Footprint" in page.title() or "指南" in page.title() or "足迹" in page.title()

    context.close()


def test_browser_auth_flow(live_server, browser):
    """测试浏览器中注册与鉴权交互流程"""
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    page = context.new_page()

    page.goto(f"{live_server}/")
    page.wait_for_load_state("domcontentloaded")

    # 打开登录/注册弹窗；未自动展开时点击真实登录按钮。
    if not page.locator("#modal-auth.active").is_visible():
        page.click("#btn-login")
    page.wait_for_selector("#modal-auth.active", timeout=3000)

    # 切换到注册模式。
    if not page.locator("#auth-confirm-group").is_visible():
        page.click("#auth-toggle-btn")
    page.fill("#auth-username", "playwright_user")
    page.fill("#auth-password", "short")
    page.fill("#auth-confirm-password", "short")
    page.click("#auth-submit-btn")

    # 验证短密码错误拦截。
    err_el = page.locator("#auth-error")
    page.wait_for_selector("#auth-error", state="visible", timeout=3000)
    assert "8" in err_el.inner_text()

    # 合法注册后关闭弹窗并显示用户名。
    page.fill("#auth-password", "password1234")
    page.fill("#auth-confirm-password", "password1234")
    page.click("#auth-submit-btn")
    page.wait_for_selector("#modal-auth", state="hidden", timeout=5000)
    assert page.locator("#user-name").inner_text() == "playwright_user"

    context.close()


def test_warm_home_theme_filter_and_mobile_layout(live_server, browser):
    context = browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce")
    page = context.new_page()
    page.goto(f"{live_server}/")
    page.wait_for_selector("#home-hero", state="visible")
    page.wait_for_selector("#hero-spotlight > *", state="visible")
    assert page.locator("#hero-spotlight").is_visible()
    assert page.locator("#mode-switcher svg").count() >= 3
    assert page.locator("#toast").evaluate("el => el.getBoundingClientRect().height") < 100
    page.wait_for_function("() => { const img = document.querySelector('.photo-card img'); return img && img.complete && img.naturalWidth === 1280; }")

    page.locator('.mode-pill[data-filter="food"]').click()
    assert page.locator("html").get_attribute("data-mode") == "food"
    assert page.locator('.mode-pill[data-filter="food"] svg').count() == 1
    page.locator("#theme-btn").click()
    assert page.locator("html").get_attribute("data-theme") == "dark"
    overflow = page.evaluate("""() => [...document.querySelectorAll('body *')].map(el => {
        const r = el.getBoundingClientRect();
        return {tag: el.tagName, id: el.id, cls: el.className, left: r.left, right: r.right, width: r.width};
    }).filter(x => x.width > 0 && (x.right > innerWidth + 1 || x.left < -1)).slice(0, 12)""")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), overflow
    context.close()


def test_public_share_album_and_accessible_gallery(live_server, browser):
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    image = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='800' height='500'%3E%3Crect width='800' height='500' fill='%23c46640'/%3E%3C/svg%3E"
    page.route("**/api/share/visual-token", lambda route: route.fulfill(
        status=200, content_type="application/json", body=json.dumps({
            "owner_name": "测试好友", "mode_filter": "all", "high_score_only": False,
            "records": [{"id": "r1", "mode": "food", "title": "一碗温暖的面", "description": "值得记住的味道。", "location": "上海", "date": "2026-01-02", "rating": 5, "images": [image, image]}]
        })
    ))
    page.goto(f"{live_server}/share.html?token=visual-token")
    page.wait_for_selector(".share-card", state="visible")
    assert page.locator(".share-title").inner_text() == "一碗温暖的面"
    assert page.locator(".share-thumbnail").count() == 2
    page.locator(".share-cover").click()
    assert page.locator("#share-gallery").evaluate("el => el.open")
    page.keyboard.press("Escape")
    assert not page.locator("#share-gallery").evaluate("el => el.open")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1")
    context.close()


def test_admin_semantic_navigation_and_mobile_shell(live_server, browser):
    context = browser.new_context(viewport={"width": 390, "height": 844})
    page = context.new_page()
    response = page.request.post(
        f"{live_server}/api/auth/register",
        data=json.dumps({"username": "admin_visual", "password": "password1234"}),
        headers={"Content-Type": "application/json"},
    )
    assert response.ok
    payload = response.json()
    context.add_init_script(f"""
        localStorage.setItem('footprint_token', {json.dumps(payload['token'])});
        localStorage.setItem('footprint_user', {json.dumps(json.dumps(payload['user'], ensure_ascii=False))});
    """)
    page.goto(f"{live_server}/admin.html")
    page.wait_for_selector('.nav-item[data-tab="overview"]', state="visible")
    assert page.locator(".sidebar-menu button.nav-item").count() == 8
    page.locator('.nav-item[data-tab="settings"]').click()
    assert page.locator("#tab-settings").is_visible()
    assert "tab=settings" in page.url
    assert page.locator(".main-wrapper").evaluate("el => getComputedStyle(el).marginLeft") == "0px"
    context.close()


@pytest.mark.parametrize("width, reduced_motion", [(1440, "no-preference"), (390, "no-preference"), (390, "reduce")])
def test_home_motion_and_dialog_close(live_server, browser, width, reduced_motion):
    with browser.new_context(viewport={"width": width, "height": 844}, reduced_motion=reduced_motion) as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#hero-spotlight > *")
        page.evaluate("""() => {
            window.filterTransitions = 0;
            const refresh = AppMotion.refreshResults;
            AppMotion.refreshResults = element => {
                refresh(element);
                window.filterTransitions += element.getAnimations().length;
            };
        }""")
        food = page.locator('.mode-pill[data-filter="food"]')
        food.click()
        assert food.get_attribute("aria-pressed") == "true"
        food.click()
        assert page.evaluate("filterTransitions") == (1 if reduced_motion == "no-preference" else 0)
        assert food.evaluate("el => document.activeElement === el")

        trigger = page.locator(".hero-actions .btn-primary")
        trigger.click()
        page.wait_for_selector("#modal-add.active", timeout=3000)
        page.wait_for_function("document.activeElement.closest('#modal-add') !== null", timeout=3000)
        assert page.evaluate("document.body.style.overflow") == "hidden"
        page.evaluate("AppDialog.confirm({ title: '测试确认' }) && undefined")
        page.wait_for_function("document.activeElement.closest('#app-dialog-overlay') !== null")
        page.keyboard.press("Escape")
        assert page.locator("#modal-add").evaluate("el => el.classList.contains('active') && !el.inert")
        assert page.evaluate("document.body.style.overflow") == "hidden"
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-add", state="hidden")
        assert trigger.evaluate("el => document.activeElement === el")
        assert page.evaluate("document.body.style.overflow") == ""

        # Reopening during the exit transition keeps the new dialog active.
        trigger.click()
        page.evaluate("""() => {
            closeModal('add');
            openModal('add');
        }""")
        page.wait_for_function("document.activeElement.closest('#modal-add') !== null")
        page.mouse.click(2, 2)
        page.wait_for_selector("#modal-add", state="hidden")
        assert page.evaluate("document.body.style.overflow") == ""

        if reduced_motion == "reduce":
            page.locator('.feature-pill-btn[data-feature="food-wheel"]').click()
            idle = page.locator("#wheel-result-name").inner_text()
            page.locator("#btn-spin-wheel").click()
            assert page.locator("#btn-spin-wheel").is_enabled()
            assert page.locator("#wheel-result-name").inner_text() != idle


@pytest.mark.parametrize("width", [320, 390, 1440])
def test_album_map_and_tools_layout(live_server, browser, width):
    with browser.new_context(viewport={"width": width, "height": 844}, reduced_motion="reduce") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        assert page.evaluate("""() => {
            const album = document.querySelector('.album-section');
            return ['#main-map-section', '.explorer-hub'].every(selector =>
                album.compareDocumentPosition(document.querySelector(selector)) & Node.DOCUMENT_POSITION_FOLLOWING);
        }""")
        cover = page.locator("#photo-grid .photo-mosaic-wrap").first
        assert cover.evaluate("el => Math.abs(el.clientWidth / el.clientHeight - 1.6) < 0.02")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")

        fold = page.locator("#btn-toggle-map-fold")
        assert fold.get_attribute("aria-expanded") == ("false" if width <= 640 else "true")
        assert int(page.locator("#map-summary").inner_text().split()[0]) > 0
        if width <= 640:
            fold.click()
        page.locator('.mode-pill[data-filter="travel"]').click()
        page.locator("#btn-map-highscore").click()
        page.wait_for_selector("#map-empty", state="visible")
        assert page.locator("#btn-map-empty-action").inner_text() == "清除高分筛选"
        page.locator("#btn-map-empty-action").click()
        assert page.locator("#btn-map-highscore").get_attribute("aria-pressed") == "false"
        fold.click()
        assert not page.locator("#map-panel").is_visible()

        summary = page.locator(".tools-disclosure summary")
        assert not page.locator('.tools-disclosure [data-feature="passport"]').is_visible()
        summary.focus()
        page.keyboard.press("Enter")
        assert page.locator('.tools-disclosure [data-feature="passport"]').is_visible()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")


def test_empty_album_and_text_card(live_server, browser):
    with browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce") as context:
        page = context.new_page()
        page.add_init_script("""localStorage.setItem('footprint_user_cleared', '1');
            localStorage.setItem('footprint_guide_seen', '1');""")
        page.goto(f"{live_server}/")
        page.wait_for_selector("#empty", state="visible")
        assert page.locator("#btn-load-demo").is_visible()
        page.locator("#btn-start-record").click()
        page.wait_for_selector("#modal-add.active")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-add", state="hidden")

        page.evaluate("""() => {
            state.records = [{ id: 'text-record', title: '今日手记', mode: 'travel',
                description: '一段没有照片的记录', date: '2026-11-29', images: [] }];
            render();
            initMainMap();
        }""")
        card = page.locator(".photo-card-text")
        assert card.locator(".photo-card-excerpt").inner_text() == "一段没有照片的记录"
        assert card.locator(".photo-mosaic-wrap").count() == 0
        page.locator('.mode-pill[data-filter="food"]').click()
        assert not page.locator("#btn-load-demo").is_visible()
        page.locator("#btn-reset-record-filter").click()
        assert card.is_visible()

        # Multi-photo records retain their grid and use the same cover ratio.
        page.evaluate("""() => {
            const photo = 'assets/demo/xian-city-wall.webp';
            const original = state.records[0];
            state.records = [
                { ...original, id: 'four-grid', images: Array(3).fill(photo) },
                { ...original, id: 'nine-grid', images: Array(7).fill(photo) },
            ];
            render();
        }""")
        for cells in (4, 9):
            mosaic = page.locator(f"#photo-grid .photo-mosaic-{cells}")
            assert mosaic.locator(".photo-mosaic-cell").count() == cells
            assert mosaic.evaluate("el => Math.abs(el.clientWidth / el.clientHeight - 1.6) < 0.02")


def test_tools_and_wheel_have_no_template_accents(live_server, browser):
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce", service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        # Flat primary action, no gradient and no card grid in the tool area.
        assert page.locator(".hero-actions .btn-primary").evaluate("el => getComputedStyle(el).backgroundImage") == "none"
        assert page.locator(".hub-card").count() == 0
        page.locator(".tools-disclosure summary").click()
        assert page.locator(".tools-disclosure .feature-pill-btn").count() == 13
        assert page.locator(".explorer-hub .hub-card-title").first.evaluate("el => getComputedStyle(el).display") != "none"
        assert page.locator(".explorer-hub .hub-card-desc").first.evaluate("el => getComputedStyle(el).display") == "none"

        # The wheel uses the SVG icon system, a flat button and keeps full custom names.
        page.locator('.feature-pill-btn[data-feature="food-wheel"]').click()
        page.wait_for_selector("#modal-food-wheel.active")
        assert page.locator("#modal-food-wheel .modal-title svg").count() == 1
        assert page.locator("#btn-spin-wheel").evaluate("el => getComputedStyle(el).backgroundImage") == "none"
        # Editorial two-column layout: the result is the hero; nothing is dashed, gradient-painted or set below 12px.
        assert page.locator("#modal-food-wheel .fw-body").evaluate("el => getComputedStyle(el).display") == "grid"
        accents = page.evaluate("""() => [...document.querySelectorAll('#modal-food-wheel *')]
            .filter(el => getComputedStyle(el).borderTopStyle === 'dashed' || getComputedStyle(el).backgroundImage !== 'none').length""")
        assert accents == 0
        smallest = page.evaluate("""() => Math.min(...[...document.querySelectorAll('#modal-food-wheel *')]
            .filter(el => el.childElementCount === 0 && el.textContent.trim())
            .map(el => parseFloat(getComputedStyle(el).fontSize)))""")
        assert smallest >= 12

        page.fill("#food-custom-input", "螺蛳粉")
        page.locator('#modal-food-wheel button[onclick*="addFromInput"]').click()
        page.wait_for_timeout(150)
        text = page.locator("#modal-food-wheel").inner_text()
        assert "螺蛳粉" in text and "蛳粉" in text
        assert not any(ch in text for ch in "🎲🎰🔄➕📋⭐✨🎉")
        # The pool refreshes in place: the dialog keeps trapping keyboard focus and hands it back to the input.
        assert page.evaluate("document.getElementById('modal-food-wheel').contains(document.activeElement)")
        assert page.evaluate("document.activeElement.id") == "food-custom-input"
        # Markup typed as a custom name is rendered as text, never as HTML.
        page.fill("#food-custom-input", "<b>黄焖鸡</b>")
        page.keyboard.press("Enter")
        page.wait_for_timeout(150)
        assert page.locator("#modal-food-wheel .fw-chip b").count() == 0
        assert "<b>黄焖鸡</b>" in page.locator("#modal-food-wheel .fw-chips").inner_text()

        idle = page.locator("#wheel-result-name").inner_text()
        page.locator("#btn-spin-wheel").click()
        page.wait_for_function("!FoodWheel.isSpinning")
        result = page.locator("#wheel-result-name").inner_text()
        assert result != idle
        assert result in page.locator("#modal-food-wheel .fw-chips").inner_text()
        assert page.locator("#modal-food-wheel .fw-stage-kicker").inner_text() in ("就吃这个", "你加的候选", "打卡过的店")
        assert page.locator("#wheel-result-name").get_attribute("aria-live") == "polite"
        # The name is fitted to one line instead of wrapping in the middle of a word.
        assert page.locator("#wheel-result-name").evaluate(
            "el => Math.round(el.getBoundingClientRect().height / parseFloat(getComputedStyle(el).lineHeight))") == 1
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-food-wheel", state="hidden")


def test_wheel_and_tall_modals_scroll_on_small_screens(live_server, browser):
    """窄屏抽屉里高于屏幕的内容必须可以滚动到达：轮盘候选池、添加记录的保存按钮。"""
    with browser.new_context(viewport={"width": 375, "height": 667}, reduced_motion="reduce", service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")

        def sheet_metrics(selector):
            return page.evaluate("""(selector) => {
                const modal = document.querySelector(selector + ' .modal');
                const body = modal.querySelector('.modal-body');
                return { display: getComputedStyle(modal).display,
                         modal: [modal.clientHeight, modal.scrollHeight],
                         body: [body.clientHeight, body.scrollHeight] };
            }""", selector)

        page.evaluate("FoodWheel.open()")
        page.wait_for_selector("#modal-food-wheel.active")
        metrics = sheet_metrics("#modal-food-wheel")
        assert metrics["display"] == "flex"
        assert metrics["modal"][0] == metrics["modal"][1]  # the sheet itself never overflows
        assert metrics["body"][1] > metrics["body"][0]     # the body is the one scroll region
        last_chip = page.locator("#modal-food-wheel .fw-chip").last
        last_chip.scroll_into_view_if_needed()
        last_chip.click(trial=True)
        assert page.evaluate("document.documentElement.scrollWidth") <= 375
        assert page.locator("#modal-food-wheel .fw-quick-list").evaluate("el => el.scrollWidth > el.clientWidth")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-food-wheel", state="hidden")

        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        metrics = sheet_metrics("#modal-add")
        assert metrics["modal"][0] == metrics["modal"][1]
        page.locator("#btn-save-record").scroll_into_view_if_needed()
        page.locator("#btn-save-record").click(trial=True)
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-add", state="hidden")


def test_add_form_is_plain_and_photos_are_visible(live_server, browser):
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce", service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        first = page.locator("#photo-grid .photo-mosaic-wrap img").first
        page.wait_for_function("() => { const img = document.querySelector('#photo-grid img'); return img && img.classList.contains('is-loaded'); }")
        assert first.evaluate("el => getComputedStyle(el).opacity") == "1"

        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        emoji = re.compile(r"[\u2600-\u27b0\u2b50\U0001f300-\U0001faff]")
        labels = page.locator("#modal-add .form-label, #modal-add .record-type-btn, #modal-add option")
        assert labels.count() >= 8
        for i in range(labels.count()):
            assert not emoji.search(labels.nth(i).inner_text()), labels.nth(i).inner_text()
        assert page.locator("#input-rating option").first.inner_text().startswith("5")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-add", state="hidden")


def test_search_load_more_and_save_state(live_server, browser):
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce", service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        search = page.locator("#record-search")
        assert search.is_visible()

        # "/" focuses search from anywhere outside a field.
        page.locator("#hero-title").click()
        page.keyboard.press("/")
        assert page.evaluate("document.activeElement.id") == "record-search"

        search.fill("火锅")
        assert page.locator("#photo-grid .photo-card").count() == 1
        assert "搜索结果" in page.locator("#records-title").inner_text()
        assert page.locator("#btn-clear-search").is_visible()

        search.fill("不存在的地点zzz")
        assert page.locator("#empty").is_visible()
        assert page.locator("#empty-title").inner_text() == "没有找到相关足迹"
        assert page.locator("#btn-reset-record-filter").inner_text() == "清除搜索"
        page.locator("#btn-reset-record-filter").click()
        assert page.locator("#photo-grid .photo-card").count() == 5  # love 记录现在也显示在“全部”里
        assert search.input_value() == ""

        # More than 12 records reveal incrementally instead of hiding the rest.
        page.evaluate("""() => {
            const base = state.records[0];
            state.records = Array.from({ length: 14 }, (_, i) => ({
                ...base, id: 'bulk' + i, title: '记录 ' + i, images: [...base.images]
            }));
            state.visibleCount = 12;
            render();
        }""")
        assert page.locator("#photo-grid .photo-card").count() == 12
        more = page.locator("#btn-load-more")
        assert more.is_visible() and "2" in more.inner_text()
        more.click()
        assert page.locator("#photo-grid .photo-card").count() == 14
        assert not more.is_visible()

        # Saving locks the button while the request is in flight and restores it after.
        # Hold the POST open inside the page so Playwright is not blocked by a route handler.
        page.evaluate("""() => {
            const realFetch = window.fetch;
            window.fetch = async (...args) => {
                const response = await realFetch(...args);
                if (String(args[0]).includes('/api/records') && args[1]?.method === 'POST') {
                    await new Promise(resolve => { window.__releaseSave = resolve; });
                }
                return response;
            };
        }""")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.fill("#input-title", "测试保存")
        page.evaluate("""() => { state.images = ['data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==']; }""")
        page.locator("#btn-save-record").click()
        page.wait_for_function("document.getElementById('btn-save-record').disabled")
        assert "保存中" in page.locator("#btn-save-record").inner_text()
        page.wait_for_function("typeof window.__releaseSave === 'function'")
        page.evaluate("window.__releaseSave()")
        page.wait_for_function("!document.getElementById('btn-save-record').disabled")
        assert page.locator("#btn-save-record").inner_text() == "保存记录"


def _api_json(url, headers, method="GET", payload=None):
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(url, data=data, method=method, headers=dict(
        {"Content-Type": "application/json"}, **headers))
    try:
        with urllib.request.urlopen(request, timeout=10) as response:
            return response.status, json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        body = error.read().decode("utf-8")
        return error.code, json.loads(body) if body else None


def _register_through_ui(page, username, password):
    page.click("#btn-login")
    page.wait_for_selector("#modal-auth.active", timeout=3000)
    if not page.locator("#auth-confirm-group").is_visible():
        page.click("#auth-toggle-btn")
    page.fill("#auth-username", username)
    page.fill("#auth-password", password)
    page.fill("#auth-confirm-password", password)
    page.click("#auth-submit-btn")
    page.wait_for_selector("#modal-auth", state="hidden", timeout=5000)
    page.wait_for_function("authState.token && authState.user")
    return page.evaluate("authState.token")


def test_offline_feature_and_expense_sync_on_reconnect(live_server, browser):
    """离线修改的扩展数据与新增/删除的费用进入 Outbox，恢复联网后自动补传，服务端可查且不重复。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        token = _register_through_ui(page, f"offline_{int(time.time() * 1000)}", "offlinepass123")
        auth = {"Authorization": f"Bearer {token}"}
        api = f"{live_server}/api"

        context.set_offline(True)

        # 离线添加愿望：本地已更新，云端同步失败后进入队列
        page.evaluate("handleFeature('wishlist')")
        page.fill("#wish-input", "离线愿望")
        page.click("#modal-feature button[onclick='addWish()']")
        page.wait_for_function("FootprintDB.getAllOutbox().then(items => items.some(i => i.action === 'sync_feature'))")
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-feature", state="hidden")

        # 离线新增费用：列表回落到本地数据，新增项进入队列
        page.evaluate("handleFeature('expense')")
        page.wait_for_selector("#expense-amount")
        page.fill("#expense-amount", "66.5")
        page.click("#modal-feature button[onclick='ExpenseModule.addFromForm()']")
        page.wait_for_function("document.getElementById('toast').textContent.includes('已添加（本地）')")
        page.wait_for_function("FootprintDB.getAllOutbox().then(items => items.some(i => i.action === 'add_expense'))")

        items = page.evaluate("FootprintDB.getAllOutbox()")
        feature = next(i for i in items if i["action"] == "sync_feature")
        expense = next(i for i in items if i["action"] == "add_expense")
        owner_id = page.evaluate("authState.user.id")
        # featureKey 与所属账号随队列项保存，旧版本会在入队时丢失 featureKey 导致静默丢弃
        assert feature["featureKey"] == "wishes"
        titles = [w["title"] for w in feature["payload"]["data"]]
        assert titles[-1] == "离线愿望"  # 首次使用的账号带有示例愿望，新增项排在末尾
        assert feature["ownerId"] == owner_id
        assert expense["recordId"] == expense["payload"]["id"]
        assert expense["payload"]["id"].startswith("exp_")
        assert expense["payload"]["amount"] == 66.5
        assert expense["ownerId"] == owner_id
        page.keyboard.press("Escape")
        page.wait_for_selector("#modal-feature", state="hidden")

        # 恢复联网：online 事件触发自动补传，无需手动点击同步
        context.set_offline(False)
        page.wait_for_function("FootprintDB.getOutboxCount().then(count => count === 0)", timeout=15000)
        page.wait_for_function("!SyncEngine.isSyncing()")  # 批次收尾后释放同步锁

        status, wishes = _api_json(f"{api}/features/wishes", auth)
        assert status == 200
        assert [w["title"] for w in wishes["data"]] == titles
        status, expenses = _api_json(f"{api}/expenses", auth)
        assert status == 200
        assert [(e["id"], e["amount"]) for e in expenses] == [(expense["payload"]["id"], 66.5)]

        # 模拟补传重试：同一客户端 ID 再次入队并推送，服务端不产生重复账单
        page.evaluate("(payload) => FootprintDB.addToOutbox({ action: 'add_expense', recordId: payload.id, payload })",
                      expense["payload"])
        result = page.evaluate("SyncEngine.flushOutbox(apiFetch)")
        assert result == {"syncedCount": 1, "remaining": 0}
        assert page.evaluate("SyncEngine.isSyncing()") is False
        _, expenses = _api_json(f"{api}/expenses", auth)
        assert len(expenses) == 1

        # 离线删除费用：入队 delete_expense，联网后云端同步删除
        context.set_offline(True)
        page.evaluate("handleFeature('expense')")
        page.wait_for_selector("#expense-amount")
        page.evaluate("(id) => ExpenseModule.remove(id)", expense["payload"]["id"])
        page.wait_for_function("FootprintDB.getAllOutbox().then(items => items.some(i => i.action === 'delete_expense'))")
        context.set_offline(False)
        page.wait_for_function("FootprintDB.getOutboxCount().then(count => count === 0)", timeout=15000)
        _, expenses = _api_json(f"{api}/expenses", auth)
        assert expenses == []

        # 清掉本地缓存后刷新：页面从服务端取回已同步的数据，队列保持为空
        page.evaluate("localStorage.removeItem('wishes')")
        page.reload()
        page.wait_for_function("(JSON.parse(localStorage.getItem('wishes') || '[]').some(w => w.title === '离线愿望'))")
        assert page.evaluate("FootprintDB.getOutboxCount().then(count => count)") == 0
        context.close()


def test_account_security_change_password_and_logout_all(live_server, browser):
    """用户菜单的「账号安全」可修改密码、退出全部设备；旧 Token 立即失效，本会话换发新 Token。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        username = f"acct_{int(time.time() * 1000)}"
        old_token = _register_through_ui(page, username, "oldpass12345")
        api = f"{live_server}/api"

        page.click("#user-btn")
        page.locator("#user-dropdown button", has_text="账号安全").click()
        page.wait_for_selector("#modal-account.active")

        # 当前密码错误：服务端 401，提示原文，登录态不变
        page.fill("#account-current-password", "wrong-pass-1")
        page.fill("#account-new-password", "newpass12345")
        page.fill("#account-confirm-password", "newpass12345")
        page.click("#account-submit-btn")
        page.wait_for_function("document.getElementById('account-error').textContent.includes('当前密码不正确')")
        assert page.evaluate("authState.token") == old_token

        # 两次输入不一致：本地拦截
        page.fill("#account-current-password", "oldpass12345")
        page.fill("#account-confirm-password", "different123")
        page.click("#account-submit-btn")
        page.wait_for_function("document.getElementById('account-error').textContent.includes('不一致')")

        page.fill("#account-confirm-password", "newpass12345")
        page.click("#account-submit-btn")
        page.wait_for_selector("#modal-account", state="hidden", timeout=5000)
        new_token = page.evaluate("authState.token")
        assert new_token and new_token != old_token
        assert page.evaluate("localStorage.getItem('footprint_token')") == new_token
        assert page.input_value("#account-current-password") == ""  # 关闭即清空密码输入
        assert _api_json(f"{api}/records", {"Authorization": f"Bearer {old_token}"})[0] == 401
        assert _api_json(f"{api}/records", {"Authorization": f"Bearer {new_token}"})[0] == 200
        assert _api_json(f"{api}/auth/login", {}, "POST", {"username": username, "password": "oldpass12345"})[0] == 401
        assert _api_json(f"{api}/auth/login", {}, "POST", {"username": username, "password": "newpass12345"})[0] == 200

        # 退出全部设备：确认后版本再递增，旧 Token 失效
        page.click("#user-btn")
        page.locator("#user-dropdown button", has_text="账号安全").click()
        page.wait_for_selector("#modal-account.active")
        page.click("#account-logout-all-btn")
        page.wait_for_function("document.activeElement.closest('#app-dialog-overlay') !== null")
        page.click("#app-dialog-confirm-btn")
        page.wait_for_selector("#modal-account", state="hidden", timeout=5000)
        newest = page.evaluate("authState.token")
        assert newest not in (old_token, new_token)
        assert _api_json(f"{api}/records", {"Authorization": f"Bearer {new_token}"})[0] == 401
        assert _api_json(f"{api}/records", {"Authorization": f"Bearer {newest}"})[0] == 200
        assert page.locator("#user-name").inner_text() == username  # 本设备保持登录
        context.close()


def _static_server(roots):
    """静态文件服务：始终返回 roots[0] 指向的目录（测试中切换它即可模拟一次部署更新），响应不缓存。"""
    content_types = {".html": "text/html; charset=utf-8", ".js": "application/javascript; charset=utf-8",
                     ".css": "text/css; charset=utf-8", ".json": "application/json", ".webp": "image/webp",
                     ".svg": "image/svg+xml", ".png": "image/png"}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            root = os.path.normpath(roots[0])
            path = urllib.parse.urlparse(self.path).path
            target = os.path.normpath(os.path.join(root, path.lstrip("/") or "index.html"))
            if not target.startswith(root) or not os.path.isfile(target):
                self.send_response(404)
                self.end_headers()
                return
            with open(target, "rb") as handle:
                body = handle.read()
            self.send_response(200)
            self.send_header("Content-Type", content_types.get(os.path.splitext(target)[1], "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{port}"


def test_service_worker_update_refreshes_a_stale_shell(browser, tmp_path):
    """页面由旧版 Service Worker 控制时，新版接管后自动刷新一次即可换新；首次安装与输入过程中不刷新。"""
    frontend = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "frontend")
    stale = tmp_path / "stale"
    shutil.copytree(frontend, stale)
    # 上一版：缓存名不同，并给 wheel 脚本打上旧版标记
    stale_sw = (stale / "sw.js").read_text(encoding="utf-8")
    cache_name = re.search(r"CACHE_NAME = '([^']+)'", stale_sw).group(1)
    assert f"'{cache_name}'" in stale_sw
    (stale / "sw.js").write_text(stale_sw.replace(f"'{cache_name}'", "'footprint-test-stale'"), encoding="utf-8")
    wheel = stale / "js" / "food-wheel.js"
    wheel.write_text(wheel.read_text(encoding="utf-8") + "\nwindow.__shellBuild = 'stale';\n", encoding="utf-8")

    roots = [str(stale)]
    server, base_url = _static_server(roots)
    controlled = "navigator.serviceWorker.controller && document.readyState === 'complete'"
    new_cache = f"caches.keys().then(keys => keys.includes('{cache_name}'))"
    try:
        # 1) 旧版控制的页面：部署更新后手动刷新一次，新 Worker 接管即自动再刷新一次换新
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        loads = []
        page = context.new_page()
        page.on("load", lambda: loads.append(1))
        page.goto(base_url + "/")
        page.wait_for_function(controlled)
        page.wait_for_function("window.__shellBuild === 'stale'")
        roots[0] = frontend
        page.reload()
        page.wait_for_function("document.readyState === 'complete' && typeof FoodWheel !== 'undefined' && window.__shellBuild === undefined", timeout=20000)
        page.wait_for_function(new_cache)
        assert page.evaluate(f"caches.keys().then(keys => keys.filter(key => key !== '{cache_name}').length)") == 0
        page.wait_for_timeout(1500)
        assert len(loads) == 3  # 首次打开、手动刷新、自动刷新；没有循环刷新
        context.close()

        # 2) 已打开的页面正在输入时，后台升级不刷新
        roots[0] = str(stale)
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        loads = []
        page = context.new_page()
        page.on("load", lambda: loads.append(1))
        page.goto(base_url + "/")
        page.wait_for_function(controlled)
        page.reload()
        page.wait_for_function(controlled)
        page.focus("#record-search")
        page.keyboard.type("火锅")
        roots[0] = frontend
        page.evaluate("navigator.serviceWorker.register('./sw.js', { updateViaCache: 'none' })")
        page.wait_for_function(new_cache, timeout=20000)
        page.wait_for_timeout(1500)
        assert len(loads) == 2
        assert page.evaluate("document.activeElement.id") == "record-search"
        assert page.input_value("#record-search") == "火锅"
        context.close()

        # 3) 首次访问（此前没有 Worker）：安装并接管后不刷新
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        loads = []
        page = context.new_page()
        page.on("load", lambda: loads.append(1))
        page.goto(base_url + "/")
        page.wait_for_function(controlled)
        page.wait_for_function(new_cache)
        page.wait_for_timeout(1500)
        assert len(loads) == 1
        context.close()
    finally:
        server.shutdown()
        server.server_close()

def test_local_upload_and_stored_content_are_not_executed(live_server, browser):
    """本地选图必须能上传成功；导入的记录标题只能以文本呈现，不能执行脚本。"""
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        username = f"upload_{int(time.time() * 1000)}"
        token = _register_through_ui(page, username, "uploadpass123")
        auth = {"Authorization": f"Bearer {token}"}
        api = f"{live_server}/api"

        # 1) 本地文件上传（会经过 apiFetch；FormData 不能带 JSON Content-Type）
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.set_input_files("#file-input", files=[{
            "name": "照片.png", "mimeType": "image/png", "buffer": png,
        }])
        page.wait_for_function("() => state.images.length === 1", timeout=20000)
        uploaded = page.evaluate("state.images[0]")
        assert uploaded.startswith("/uploads/"), uploaded
        page.fill("#input-title", "本地上传记录")
        page.locator("#btn-save-record").click()
        page.wait_for_function("() => !document.getElementById('btn-save-record').disabled", timeout=20000)
        page.wait_for_timeout(500)
        saved = _api_json(f"{api}/records", auth)[1]
        record = next(r for r in saved if r["title"] == "本地上传记录")
        assert record["images"] and record["images"][0].startswith("/uploads/")
        card = page.locator(f'#photo-grid [data-record-id="{record["id"]}"]')
        page.wait_for_selector(f'#photo-grid [data-record-id="{record["id"]}"] img')
        card_src = card.locator("img").first.get_attribute("src")
        assert "variant=thumb" in card_src and "token=" in card_src
        card.click()
        page.wait_for_selector("#modal-feature.active")
        detail_src = page.locator("#feature-modal-body img").first.get_attribute("src")
        assert "variant=thumb" not in detail_src and "token=" in detail_src

        # 2) 恶意记录标题：后台表格按文本渲染，不执行
        _api_json(f"{api}/records/import", auth, "POST", {"records": [{
            "id": "xss_e2e_000001", "mode": "travel",
            "title": '<img src=x onerror="window.__xssAdmin=1">',
        }]})
        page.goto(f"{live_server}/admin.html")
        page.wait_for_timeout(1200)
        page.evaluate("switchTab('footprints')")
        page.wait_for_timeout(1200)
        assert page.evaluate("window.__xssAdmin || 0") == 0
        assert '<img src=x onerror=' in page.locator("body").inner_text()


def test_album_skeleton_appears_during_delayed_records_fetch(live_server, browser):
    """首屏请求未完成时显示骨架卡，数据返回后必须全部清除。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.add_init_script("""
            window.__albumSkeletonEvents = [];
            let previousCount = -1;
            const snapshot = () => {
                const count = document.querySelectorAll('.skeleton-card').length;
                if (count === previousCount) return;
                previousCount = count;
                window.__albumSkeletonEvents.push({
                    count,
                    readyState: document.readyState,
                });
            };
            new MutationObserver(snapshot).observe(document, {subtree: true, childList: true});
            snapshot();
        """)

        def delayed_records(route):
            time.sleep(0.8)
            route.fulfill(status=200, content_type="application/json", body="[]")

        page.route("**/api/records**", delayed_records)
        page.goto(f"{live_server}/", wait_until="domcontentloaded")
        page.wait_for_function("""() => {
            const events = window.__albumSkeletonEvents;
            return events.some(event => event.count === 6) && events.at(-1).count === 0;
        }""")
        events = page.evaluate("window.__albumSkeletonEvents")
        assert any(event["count"] == 6 and event["readyState"] == "loading" for event in events), events
        assert page.locator("#photo-grid .skeleton-card").count() == 0


def test_record_summary_copy_with_clipboard_permission(live_server, browser):
    """授权剪贴板后，记录详情应复制真实摘要并给出成功反馈。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block",
                             permissions=["clipboard-read", "clipboard-write"]) as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        title = page.locator("#photo-grid .photo-card-title").first.inner_text()
        page.locator("#photo-grid .photo-card").first.click()
        page.wait_for_selector("#modal-feature.active")
        page.get_by_role("button", name="复制摘要", exact=True).click()
        page.wait_for_function("document.querySelector('#toast').textContent.includes('摘要已复制')")
        copied = page.evaluate("navigator.clipboard.readText()")
        assert copied.startswith(title), (title, copied)
        assert "\n" in copied


def test_save_waits_for_all_draft_uploads(live_server, browser):
    """第二张图未返回时不能直接保存；整批完成后照片和元数据按顺序提交。"""
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        _register_through_ui(page, f"draft_{int(time.time() * 1000)}", "draftpass123")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.evaluate("""() => {
            const realFetch = window.fetch;
            window.__recordPosts = [];
            let uploadCount = 0;
            window.fetch = async (input, options = {}) => {
                const url = String(input);
                if (url.includes('/api/upload')) {
                    const index = ++uploadCount;
                    if (index === 2) await new Promise(resolve => { window.__releaseSecondUpload = resolve; });
                    return new Response(JSON.stringify({
                        url: `/uploads/draft-${index}.png`, filename: `draft-${index}.png`
                    }), {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                if (url.includes('/api/records') && options.method === 'POST') {
                    window.__recordPosts.push(JSON.parse(options.body));
                }
                return realFetch(input, options);
            };
        }""")
        page.fill("#input-title", "完整多图记录")
        page.set_input_files("#file-input", files=[
            {"name": "one.png", "mimeType": "image/png", "buffer": png},
            {"name": "two.png", "mimeType": "image/png", "buffer": png},
        ])
        page.wait_for_function("state.images.length === 1 && activeDraft.pendingUploads === 1")
        assert page.locator("#btn-save-record").is_disabled()
        page.evaluate("saveRecord()")
        assert page.evaluate("window.__recordPosts.length") == 0

        page.evaluate("window.__releaseSecondUpload()")
        page.wait_for_function("state.images.length === 2 && activeDraft.pendingUploads === 0")
        assert page.locator("#btn-save-record").is_enabled()
        page.locator("#btn-save-record").click()
        page.wait_for_selector("#modal-add", state="hidden")
        posts = page.evaluate("window.__recordPosts")
        assert len(posts) == 1
        assert posts[0]["images"] == ["/uploads/draft-1.png", "/uploads/draft-2.png"]
        assert [item["filename"] for item in posts[0]["metadata"]["images"]] == [
            "draft-1.png", "draft-2.png"]


def test_late_upload_cannot_pollute_reopened_edit_draft(live_server, browser):
    """关闭新增后返回的旧上传，不得修改随后打开的记录、位置或进度。"""
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.evaluate("""() => {
            const realFetch = window.fetch;
            window.__oldDraft = activeDraft;
            window.fetch = async (input, options = {}) => {
                if (String(input).includes('/api/upload')) {
                    await new Promise(resolve => { window.__releaseOldUpload = resolve; });
                    return new Response(JSON.stringify({
                        url: '/uploads/stale-old-draft.png', filename: 'stale-old-draft.png',
                        latitude: 1, longitude: 2, date_taken: '2001-01-01'
                    }), {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        page.set_input_files("#file-input", files={"name": "old.png", "mimeType": "image/png", "buffer": png})
        page.wait_for_function("activeDraft.pendingUploads === 1")
        page.locator("#btn-cancel-add").click()
        page.locator("#photo-grid .photo-card").first.click()
        page.wait_for_selector("#modal-feature.active")
        page.get_by_role("button", name="编辑", exact=True).click()
        page.wait_for_selector("#modal-add.active")
        before = page.evaluate("""() => ({
            images: [...state.images], metadata: [...state.imageMeta],
            title: document.getElementById('input-title').value,
            location: document.getElementById('input-location').value,
            date: document.getElementById('input-date').value,
            latitude: window._lat, longitude: window._lng,
        })""")
        page.evaluate("window.__releaseOldUpload()")
        page.wait_for_function("window.__oldDraft.pendingUploads === 0")
        after = page.evaluate("""() => ({
            images: [...state.images], metadata: [...state.imageMeta],
            title: document.getElementById('input-title').value,
            location: document.getElementById('input-location').value,
            date: document.getElementById('input-date').value,
            latitude: window._lat, longitude: window._lng,
        })""")
        assert after == before
        assert "stale-old-draft" not in page.locator("#preview-grid").inner_html()
        assert page.locator("#upload-progress").is_hidden()


def test_location_keyboard_selection_and_manual_coordinate_invalidation(live_server, browser):
    """候选可键盘选择；手动改址后保存空坐标而不是旧 POI/EXIF 坐标。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.evaluate("""() => {
            saveConfig({...getConfig(), mapProvider: 'tencent'});
            const realFetch = window.fetch;
            window.__savedBodies = [];
            window.fetch = async (input, options = {}) => {
                const url = String(input);
                if (url.includes('/api/search-poi')) {
                    return new Response(JSON.stringify({success: true, pois: [
                        {name: '西湖', address: '杭州', latitude: 30.24, longitude: 120.15},
                        {name: '西湖文化广场', address: '杭州', latitude: 30.28, longitude: 120.16},
                    ]}), {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                if (url.includes('/api/records') && options.method === 'POST') {
                    const body = JSON.parse(options.body);
                    window.__savedBodies.push(body);
                    return new Response(JSON.stringify(body), {status: 201, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        page.fill("#input-location", "西湖")
        page.wait_for_selector("#search-results .search-item:nth-child(2)")
        page.keyboard.press("Escape")
        assert page.locator("#search-results").is_hidden()
        assert page.locator("#modal-add").is_visible()

        page.evaluate("searchLocation()")
        page.wait_for_selector("#search-results .search-item:nth-child(2)")
        page.locator("#input-location").focus()
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        assert page.locator("#search-results [aria-selected='true']").count() == 1
        page.keyboard.press("Enter")
        assert page.locator("#input-location").input_value() == "西湖文化广场 - 杭州"
        assert page.evaluate("[window._lat, window._lng]") == [30.28, 120.16]

        page.fill("#input-location", "手动修改后的地址")
        assert page.evaluate("[window._lat, window._lng]") == [None, None]
        assert page.evaluate("activeDraft.locationSource") == "manual"
        assert page.locator("#search-results").is_hidden()
        page.fill("#input-title", "坐标一致性测试")
        page.evaluate("state.images = ['data:image/png;base64,AAAA']; state.imageMeta = [{latitude: 30.28, longitude: 120.16}];")
        page.locator("#btn-save-record").click()
        page.wait_for_selector("#modal-add", state="hidden")
        saved = page.evaluate("window.__savedBodies[0]")
        assert saved["location"] == "手动修改后的地址"
        assert saved["latitude"] is None and saved["longitude"] is None


def test_stale_geocoding_results_are_ignored(live_server, browser):
    """旧搜索及旧逆地理解码不得覆盖新输入；formatted_address 可用于当前草稿。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.evaluate("""() => {
            saveConfig({...getConfig(), mapProvider: 'tencent'});
            const realFetch = window.fetch;
            window.__holdReverse = false;
            window.fetch = async (input, options = {}) => {
                const url = String(input);
                if (url.includes('/api/search-poi')) {
                    const query = new URL(url, location.origin).searchParams.get('keywords');
                    if (query === '旧查询') {
                        window.__oldSearchStarted = true;
                        await new Promise(resolve => { window.__releaseOldSearch = resolve; });
                        window.__oldSearchFinished = true;
                    }
                    const poi = query === '新查询'
                        ? {name: '新地点', address: '新城市', latitude: 1, longitude: 2}
                        : {name: '旧地点', address: '旧城市', latitude: 3, longitude: 4};
                    return new Response(JSON.stringify({success: true, pois: [poi]}),
                        {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                if (url.includes('/api/reverse-geocode')) {
                    window.__reverseStarted = true;
                    if (window.__holdReverse) {
                        await new Promise(resolve => { window.__releaseReverse = resolve; });
                        window.__reverseFinished = true;
                    }
                    return new Response(JSON.stringify({success: true, formatted_address: '上海 · 外滩'}),
                        {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        page.fill("#input-location", "旧查询")
        page.wait_for_function("window.__oldSearchStarted")
        page.fill("#input-location", "新查询")
        page.wait_for_function("document.getElementById('search-results').textContent.includes('新地点')")
        page.evaluate("window.__releaseOldSearch()")
        page.wait_for_function("window.__oldSearchFinished")
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
        assert "旧地点" not in page.locator("#search-results").inner_text()
        assert "新地点" in page.locator("#search-results").inner_text()

        page.evaluate("""() => {
            window.__holdReverse = true;
            hideLocationSuggestions();
            setDraftLocation('', null, null, 'empty');
            syncLocationFromImageMeta({latitude: 31.23, longitude: 121.47});
        }""")
        page.wait_for_function("window.__reverseStarted")
        page.fill("#input-location", "用户手动地址")
        page.evaluate("window.__releaseReverse()")
        page.wait_for_function("window.__reverseFinished")
        page.evaluate("() => new Promise(resolve => requestAnimationFrame(resolve))")
        assert page.locator("#input-location").input_value() == "用户手动地址"
        assert page.evaluate("[window._lat, window._lng]") == [None, None]
        assert page.locator("#input-title").input_value() == ""

        page.evaluate("""() => {
            window.__holdReverse = false;
            hideLocationSuggestions();
            setDraftLocation('', null, null, 'empty');
            syncLocationFromImageMeta({latitude: 31.23, longitude: 121.47});
        }""")
        page.wait_for_function("document.getElementById('input-location').value === '上海 · 外滩'")
        assert page.evaluate("[window._lat, window._lng]") == [31.23, 121.47]
        assert "外滩" in page.locator("#input-title").input_value()


def test_late_save_does_not_close_reopened_draft(live_server, browser):
    """旧保存请求完成时，仍保留后来打开的草稿及其上传内容。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.evaluate("""() => {
            const realFetch = window.fetch;
            window.__savingDraft = activeDraft;
            window.fetch = async (input, options = {}) => {
                if (String(input).includes('/api/records') && options.method === 'POST') {
                    await new Promise(resolve => { window.__releaseOldSave = resolve; });
                    const body = JSON.parse(options.body);
                    return new Response(JSON.stringify(body),
                        {status: 201, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        page.fill("#input-title", "旧保存请求")
        page.evaluate("state.images = ['data:image/png;base64,AAAA']; state.imageMeta = [];")
        page.locator("#btn-save-record").click()
        page.wait_for_function("window.__releaseOldSave && window.__savingDraft.saving")
        page.locator("#btn-cancel-add").click()
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.fill("#input-title", "不能丢失的新草稿")
        page.evaluate("state.images = ['data:image/png;base64,BBBB']; state.imageMeta = [];")

        page.evaluate("window.__releaseOldSave()")
        page.wait_for_function("window.__savingDraft.saving === false")
        assert page.locator("#modal-add").is_visible()
        assert page.locator("#input-title").input_value() == "不能丢失的新草稿"
        assert page.evaluate("state.images") == ["data:image/png;base64,BBBB"]
        assert page.locator("#btn-save-record").is_enabled()


def test_online_conflict_preserves_draft_and_rebases_local_choice(live_server, browser):
    """在线 409 保留草稿和本地记录；保留本地时按最新 revision 提交。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        token = _register_through_ui(page, f"conflict_{int(time.time() * 1000)}", "conflictpass123")
        record_id = "conflict_e2e_001"
        status, original = _api_json(f"{live_server}/api/records", {"Authorization": f"Bearer {token}"}, "POST", {
            "id": record_id, "mode": "travel", "title": "云端原始版本",
            "images": ["/assets/demo/xian-city-wall.webp"], "revision": 1,
        })
        assert status == 201
        page.evaluate("""async (id) => { await loadRecords(); openEditModal(id); }""", record_id)
        page.wait_for_selector("#modal-add.active")
        page.evaluate("""(cloud) => {
            window.__cloudRecord = {...cloud, title: '云端已更新', revision: 2};
            window.__putBodies = [];
            const realFetch = window.fetch;
            window.fetch = async (input, options = {}) => {
                const url = String(input);
                if (url.includes(`/api/records/${cloud.id}`)) {
                    if (options.method === 'PUT') {
                        const body = JSON.parse(options.body);
                        window.__putBodies.push(body);
                        if (body.revision === 1) {
                            return new Response(JSON.stringify({
                                error: '记录版本冲突', code: 409, current_revision: 2,
                                current_record: window.__cloudRecord,
                            }), {status: 409, headers: {'Content-Type': 'application/json'}});
                        }
                        return new Response(JSON.stringify({
                            ...window.__cloudRecord, ...body, revision: 3,
                        }), {status: 200, headers: {'Content-Type': 'application/json'}});
                    }
                    return new Response(JSON.stringify(window.__cloudRecord),
                        {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""", original)
        page.fill("#input-title", "我的离线修改")
        page.locator("#btn-save-record").click()
        page.wait_for_function("""() => FootprintDB.getAllOutbox().then(items =>
            items.some(item => item.status === 'failed' && item.conflict?.current_revision === 2))""")
        assert page.locator("#modal-add").is_visible()
        assert page.locator("#input-title").input_value() == "我的离线修改"
        stored = page.evaluate("FootprintDB.getRecords().then(records => records.find(r => r.id === 'conflict_e2e_001'))")
        assert stored["title"] == "我的离线修改"

        page.locator("#btn-cancel-add").click()
        page.evaluate("showOutboxManagerModal()")
        page.get_by_role("button", name="解决冲突", exact=True).click()
        page.wait_for_function("document.getElementById('feature-modal-title').textContent === '记录版本冲突'")
        assert "我的离线修改" in page.locator("#modal-feature").inner_text()
        assert "云端已更新" in page.locator("#modal-feature").inner_text()
        page.get_by_role("button", name="保留我的修改", exact=True).click()
        page.wait_for_selector("#modal-feature", state="hidden")
        assert page.evaluate("FootprintDB.getOutboxCount()") == 0
        assert page.evaluate("state.records.find(r => r.id === 'conflict_e2e_001').revision") == 3
        assert page.evaluate("state.records.find(r => r.id === 'conflict_e2e_001').title") == "我的离线修改"
        assert [body["revision"] for body in page.evaluate("window.__putBodies")] == [1, 2]


def test_background_conflict_skips_retry_and_can_use_cloud(live_server, browser):
    """后台 409 进入失败冲突，全部重试不绕过它；可显式采用云端版本。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        _register_through_ui(page, f"bgconflict_{int(time.time() * 1000)}", "conflictpass123")
        page.evaluate("""async () => {
            const local = {id: 'bg_conflict_001', mode: 'travel', title: '本地版本', images: [], revision: 1};
            window.__cloudRecord = {...local, title: '云端最新版本', revision: 2};
            state.records = [local];
            await FootprintDB.saveRecord(local);
            await FootprintDB.addToOutbox({action: 'update', recordId: local.id, payload: local});
            const realFetch = window.fetch;
            window.fetch = async (input, options = {}) => {
                if (String(input).includes(`/api/records/${local.id}`)) {
                    if (options.method === 'PUT') {
                        return new Response(JSON.stringify({
                            error: '记录版本冲突', code: 409, current_revision: 2,
                            current_record: window.__cloudRecord,
                        }), {status: 409, headers: {'Content-Type': 'application/json'}});
                    }
                    return new Response(JSON.stringify(window.__cloudRecord),
                        {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        result = page.evaluate("SyncEngine.flushOutbox(apiFetch)")
        assert result["remaining"] == 1, (result, page.evaluate("FootprintDB.getAllOutbox()"))
        item = page.evaluate("FootprintDB.getAllOutbox().then(items => items[0])")
        assert item["status"] == "failed" and item["conflict"]["current_revision"] == 2
        assert page.evaluate("FootprintDB.retryAllFailed()") == 0
        assert page.evaluate("FootprintDB.getAllOutbox().then(items => items[0].status)") == "failed"

        page.evaluate("showOutboxManagerModal()")
        page.get_by_role("button", name="解决冲突", exact=True).click()
        page.get_by_role("button", name="使用云端版本", exact=True).click()
        page.wait_for_selector("#modal-feature", state="hidden")
        assert page.evaluate("FootprintDB.getOutboxCount()") == 0
        assert page.evaluate("state.records.find(r => r.id === 'bg_conflict_001').title") == "云端最新版本"


def test_late_conflict_does_not_close_reopened_draft(live_server, browser):
    """旧编辑请求的迟到 409 仍保存冲突，但不能清空后来打开的新草稿。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("""() => {
            const record = {id: 'late_conflict_001', mode: 'travel', title: '旧记录', images: ['old.png'], revision: 1};
            state.records = [record];
            openEditModal(record.id);
            window.__savingDraft = activeDraft;
            const realFetch = window.fetch;
            window.fetch = async (input, options = {}) => {
                if (String(input).includes(`/api/records/${record.id}`) && options.method === 'PUT') {
                    await new Promise(resolve => { window.__releaseConflict = resolve; });
                    return new Response(JSON.stringify({
                        error: '记录版本冲突', code: 409, current_revision: 2,
                        current_record: {...record, title: '云端版本', revision: 2},
                    }), {status: 409, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        page.fill("#input-title", "旧草稿的本地修改")
        page.locator("#btn-save-record").click()
        page.wait_for_function("window.__releaseConflict && window.__savingDraft.saving")
        page.locator("#btn-cancel-add").click()
        page.locator(".hero-actions .btn-primary").click()
        page.fill("#input-title", "不能受影响的新草稿")
        page.evaluate("state.images = ['new.png']; state.imageMeta = [];")
        page.evaluate("window.__releaseConflict()")
        page.wait_for_function("""() => !window.__savingDraft.saving && FootprintDB.getAllOutbox().then(items =>
            items.some(item => item.recordId === 'late_conflict_001' && item.conflict))""")
        assert page.locator("#modal-add").is_visible()
        assert page.locator("#input-title").input_value() == "不能受影响的新草稿"
        assert page.evaluate("state.images") == ["new.png"]


def test_optional_script_download_does_not_block_skeleton(live_server):
    """可选脚本仍在下载时，首屏骨架必须已经完成解析。"""
    import asyncio
    from playwright.async_api import async_playwright

    async def run():
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(service_workers="block", reduced_motion="reduce")
            page = await context.new_page()
            release = asyncio.Event()

            async def hold_optional(route):
                await release.wait()
                await route.continue_()

            await page.route("**/js/food-wheel.js", hold_optional)
            try:
                await page.goto(f"{live_server}/", wait_until="commit")
                await page.wait_for_selector("#photo-grid .skeleton-card", timeout=4000)
                assert await page.locator("#photo-grid .skeleton-card").count() == 6
                assert await page.locator("script[src='js/food-wheel.js']").get_attribute("defer") is not None
            finally:
                release.set()
            await page.wait_for_selector("#photo-grid .photo-card")
            assert await page.locator("#photo-grid .skeleton-card").count() == 0
            await context.close()
            await browser.close()

    errors = []

    def run_in_isolated_loop():
        try:
            asyncio.run(run())
        except BaseException as exc:
            errors.append(exc)

    worker = threading.Thread(target=run_in_isolated_loop)
    worker.start()
    worker.join()
    if errors:
        raise errors[0]


def test_search_preserves_map_view_and_hero_node(live_server, browser):
    """搜索合并地图更新且不重置视野；相同 Hero 不重复重建。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("setMapCollapsed(false); initMainMap();")
        page.wait_for_function("window.leafletMapInstance")
        page.evaluate("""() => {
            const map = window.leafletMapInstance;
            map.setView([31.2, 121.5], 12);
            map.invalidateSize();
            window.__mapViewBefore = {center: [map.getCenter().lat, map.getCenter().lng], zoom: map.getZoom()};
            window.__mapFitCount = 0;
            const originalFit = map.fitBounds.bind(map);
            map.fitBounds = (...args) => { window.__mapFitCount++; return originalFit(...args); };
            window.__heroButton = document.querySelector('#hero-spotlight button');
        }""")
        page.fill("#record-search", "西")
        page.wait_for_timeout(350)
        view = page.evaluate("""() => ({
            center: [window.leafletMapInstance.getCenter().lat, window.leafletMapInstance.getCenter().lng],
            zoom: window.leafletMapInstance.getZoom(), fits: window.__mapFitCount,
            sameHero: window.__heroButton === document.querySelector('#hero-spotlight button'),
        })""")
        assert view["center"] == page.evaluate("window.__mapViewBefore.center")
        assert view["zoom"] == 12
        assert view["fits"] == 0
        assert view["sameHero"] is True


def test_share_list_uses_thumbnails_and_gallery_uses_original(live_server, browser):
    """分享列表只取缩略图并保留 mt，打开画廊后才请求原始媒体。"""
    png = base64.b64decode(
        'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==')
    with browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        media_requests = []

        def serve_media(route):
            media_requests.append(route.request.url)
            route.fulfill(status=200, content_type="image/png", body=png)

        images = [
            "/api/share/visual-token/media/photo-1.jpg?mt=signed-token",
            "/api/share/visual-token/media/photo-2.jpg?mt=signed-token",
        ]
        page.route("**/api/share/visual-token", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "owner_name": "测试好友", "mode_filter": "all", "high_score_only": False,
                "records": [{"id": "r1", "mode": "food", "title": "分享照片", "images": images}],
            })))
        page.route("**/api/share/visual-token/media/*", serve_media)
        page.goto(f"{live_server}/share.html?token=visual-token")
        page.wait_for_selector(".share-card", state="visible")
        list_sources = page.locator(".share-card img").evaluate_all("imgs => imgs.map(img => img.src)")
        assert list_sources
        assert all("variant=thumb" in url and "mt=signed-token" in url for url in list_sources)
        assert page.locator(".share-card img").evaluate_all("imgs => imgs.every(img => img.loading === 'lazy')")
        assert media_requests and all("variant=thumb" in url for url in media_requests)
        before_gallery = len(media_requests)
        page.locator(".share-cover").click()
        page.wait_for_function(f"document.getElementById('gallery-image').src.includes('photo-1.jpg')")
        assert len(media_requests) > before_gallery
        latest = media_requests[-1]
        assert "variant=thumb" not in latest and "mt=signed-token" in latest
