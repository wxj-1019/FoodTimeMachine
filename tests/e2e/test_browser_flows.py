import os
import socket
import threading
import time
import json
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
            page.locator("#btn-spin-wheel").click()
            assert page.locator("#btn-spin-wheel").is_enabled()
            assert page.locator("#wheel-result-name").inner_text() != "准备就绪"
