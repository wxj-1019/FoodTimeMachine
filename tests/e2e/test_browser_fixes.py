"""账号隔离、示例清理、草稿保护与按需加载的浏览器回归（复用主套件的 fixture）。"""
import asyncio
import json
import os
import re
import shutil
import threading
import time

from tests.e2e.test_browser_flows import (  # noqa: F401
    _register_through_ui, _static_server, browser, live_server,
)


def test_demo_cleanup_keeps_user_entries_and_does_not_resurrect(live_server, browser):
    """清空示例只删示例条目；用户自建内容保留，刷新后示例记录不会复活。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("""() => {
            const foods = JSON.parse(localStorage.getItem('footprint_custom_foods') || '[]');
            foods.push({name: '我自己的店', desc: '用户自建', isCustom: true});
            localStorage.setItem('footprint_custom_foods', JSON.stringify(foods));
            const expenses = JSON.parse(localStorage.getItem('footprint_expenses') || '[]');
            expenses.push({id: 'exp_user_1', title: '用户自己的账单', amount: 42, category: '餐饮', date: '2026-07-01', location: '杭州'});
            localStorage.setItem('footprint_expenses', JSON.stringify(expenses));
        }""")
        page.click("#btn-clear-demo")
        page.get_by_role("button", name="确认清空", exact=True).click()
        page.wait_for_function("localStorage.getItem('footprint_demo') === null")
        foods = page.evaluate("JSON.parse(localStorage.getItem('footprint_custom_foods'))")
        expenses = page.evaluate("JSON.parse(localStorage.getItem('footprint_expenses'))")
        assert [item["name"] for item in foods] == ["我自己的店"]
        assert [item["id"] for item in expenses] == ["exp_user_1"]
        assert page.evaluate("state.records.length") == 0

        page.reload()
        page.wait_for_selector("#empty", state="visible")
        assert page.locator("#photo-grid .photo-card").count() == 0


def test_account_switch_scopes_outbox_and_keeps_queue_for_original_owner(live_server, browser):
    """其他标签页换账号后：本页跟随、在途同步中止且不删队列，另一账号的条目不可见。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("""() => {
            const userA = {id: 'user-a', username: 'a'};
            authState.token = 'token-a'; authState.user = userA;
            localStorage.setItem('footprint_token', 'token-a');
            localStorage.setItem('footprint_user', JSON.stringify(userA));
            window.__requests = [];
            window.__putImmediate = false;
            const realFetch = window.fetch;
            window.fetch = async (input, options = {}) => {
                const url = String(input);
                if (url.includes('/api/records/rec-a') && options.method === 'PUT') {
                    window.__requests.push('PUT');
                    if (!window.__putImmediate) await new Promise(resolve => { window.__releasePut = resolve; });
                    return new Response(JSON.stringify({id: 'rec-a', revision: 2}),
                        {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                if (url.includes('/api/records')) {
                    window.__requests.push('LIST');
                    return new Response('[]', {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
        }""")
        page.evaluate("""async () => {
            await FootprintDB.addToOutbox({action: 'update', recordId: 'rec-a', payload: {id: 'rec-a', title: 'A 的离线修改', revision: 1}});
            window.__flushResult = SyncEngine.flushOutbox(apiFetch);
        }""")
        page.wait_for_function("window.__releasePut && window.__requests.includes('PUT')")
        page.evaluate("""() => {
            const userB = {id: 'user-b', username: 'b'};
            localStorage.setItem('footprint_token', 'token-b');
            localStorage.setItem('footprint_user', JSON.stringify(userB));
            window.dispatchEvent(new StorageEvent('storage', {key: 'footprint_user', newValue: JSON.stringify(userB)}));
        }""")
        page.wait_for_function("authState.user && authState.user.id === 'user-b'")
        page.evaluate("window.__releasePut()")
        result = page.evaluate("window.__flushResult")
        assert result["syncedCount"] == 0
        assert page.evaluate("FootprintDB.getAllOutbox().then(items => items.length)") == 0
        assert page.evaluate("window.__requests.filter(item => item === 'PUT').length") == 1

        # 切回 A 时让同步再次挂起，这样可以在它被正常同步掉之前验证条目仍在
        page.evaluate("""() => {
            const userA = {id: 'user-a', username: 'a'};
            localStorage.setItem('footprint_token', 'token-a');
            localStorage.setItem('footprint_user', JSON.stringify(userA));
            window.dispatchEvent(new StorageEvent('storage', {key: 'footprint_user', newValue: JSON.stringify(userA)}));
        }""")
        page.wait_for_function("authState.user && authState.user.id === 'user-a'")
        item = page.evaluate("FootprintDB.getAllOutbox().then(items => items[0])")
        assert item["ownerId"] == "user-a" and item["recordId"] == "rec-a"


def test_legacy_ownerless_queue_item_is_not_flushed_after_login(live_server, browser):
    """未登录时入队的无归属条目，登录后不会借着别人的 token 上云。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("FootprintDB.addToOutbox({action: 'update', recordId: 'legacy-rec', payload: {id: 'legacy-rec', title: '匿名旧条目', revision: 1}})")
        assert page.evaluate("FootprintDB.getAllOutbox().then(items => items.length)") == 1

        _register_through_ui(page, f"legacy_{int(time.time() * 1000)}", "legacypass123")
        assert page.evaluate("FootprintDB.getAllOutbox().then(items => items.length)") == 0
        assert page.evaluate("SyncEngine.flushOutbox(apiFetch)")["syncedCount"] == 0
        raw_count = page.evaluate("""() => new Promise((resolve, reject) => {
            const request = indexedDB.open('footprint_storage_v1');
            request.onsuccess = () => {
                const db = request.result;
                const count = db.transaction('outbox', 'readonly').objectStore('outbox').count();
                count.onsuccess = () => { resolve(count.result); db.close(); };
            };
            request.onerror = () => reject(request.error);
        })""")
        assert raw_count == 1


def test_offline_save_keeps_draft_when_queue_write_fails(live_server, browser):
    """离线保存时队列写入失败：不关闭编辑器、不报成功，草稿完整保留。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.add_init_script("""
            const originalPut = IDBObjectStore.prototype.put;
            IDBObjectStore.prototype.put = function(...args) {
                if (this.name === 'outbox') throw new DOMException('simulated quota', 'QuotaExceededError');
                return originalPut.apply(this, args);
            };
        """)
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.fill("#input-title", "不能丢失的离线草稿")
        page.evaluate("state.images = ['data:image/png;base64,AAAA']; state.imageMeta = [];")
        context.set_offline(True)
        page.locator("#btn-save-record").click()
        page.wait_for_function("document.getElementById('toast').textContent.includes('草稿尚未保存')")
        assert page.locator("#modal-add").is_visible()
        assert page.locator("#input-title").input_value() == "不能丢失的离线草稿"
        assert page.evaluate("state.images.length") == 1


def test_conflict_keep_local_reopens_when_cloud_changed_again(live_server, browser):
    """对比后云端又变了：点“保留我的修改”不提交，而是刷新对比让用户重新决定。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("""() => {
            const record = {id: 'review-rec-01', mode: 'travel', title: '原始', images: ['old.png'], revision: 1};
            state.records = [record];
            window.__cloud = {...record, title: '云端第二版', revision: 2};
            window.__putCount = 0;
            const realFetch = window.fetch;
            window.fetch = async (input, options = {}) => {
                const url = String(input);
                if (url.includes('/api/records/review-rec-01')) {
                    if (options.method === 'PUT') {
                        window.__putCount++;
                        return new Response(JSON.stringify({error: '记录版本冲突', code: 409, current_revision: 2, current_record: window.__cloud}),
                            {status: 409, headers: {'Content-Type': 'application/json'}});
                    }
                    return new Response(JSON.stringify(window.__cloud), {status: 200, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
            openEditModal(record.id);
        }""")
        page.fill("#input-title", "我的修改")
        page.locator("#btn-save-record").click()
        page.wait_for_function("FootprintDB.getAllOutbox().then(items => items.some(item => item.conflict))")
        page.evaluate("closeModal('add', true); showOutboxManagerModal();")
        page.get_by_role("button", name="解决冲突", exact=True).click()
        page.wait_for_function("document.getElementById('feature-modal-title').textContent === '记录版本冲突'")
        page.evaluate("window.__cloud = {...window.__cloud, title: '云端第三版', revision: 3}")
        page.get_by_role("button", name="保留我的修改", exact=True).click()
        page.wait_for_function("document.getElementById('modal-feature').innerText.includes('云端第三版')")
        assert page.evaluate("window.__putCount") == 1
        assert page.evaluate("document.getElementById('feature-modal-title').textContent") == "记录版本冲突"


def test_signed_out_save_opens_login_and_keeps_draft(live_server, browser):
    """未登录保存时登录框叠在编辑器上；登录成功后草稿仍在。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.fill("#input-title", "未登录时的草稿")
        page.evaluate("state.images = ['data:image/png;base64,AAAA']; state.imageMeta = [];")
        page.locator("#btn-save-record").click()
        page.wait_for_selector("#modal-auth.active")
        assert page.locator("#modal-add").is_visible()
        assert page.locator("#input-title").input_value() == "未登录时的草稿"

        page.click("#auth-toggle-btn")
        page.fill("#auth-username", f"guest_{int(time.time() * 1000)}")
        page.fill("#auth-password", "guestpass123")
        page.fill("#auth-confirm-password", "guestpass123")
        page.click("#auth-submit-btn")
        page.wait_for_selector("#modal-auth", state="hidden")
        assert page.locator("#modal-add").is_visible()
        assert page.locator("#input-title").input_value() == "未登录时的草稿"


def test_record_type_change_triggers_discard_confirm(live_server, browser):
    """只切换记录类型后取消，也要确认是否放弃修改。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.locator(".hero-actions .btn-primary").click()
        page.wait_for_selector("#modal-add.active")
        page.click("#type-btn-food")
        page.click("#btn-cancel-add")
        page.wait_for_selector("#app-dialog-overlay.active")
        page.click("#app-dialog-cancel-btn")
        assert page.locator("#modal-add").is_visible()
        page.evaluate("closeModal('add', true)")


def _run_async(run):
    """在独立线程里跑 asyncio，避免与套件里其他异步测试共用事件循环。"""
    errors = []

    def worker():
        try:
            asyncio.run(run())
        except BaseException as exc:  # pragma: no cover - 诊断信息透传
            errors.append(exc)

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    if errors:
        raise errors[0]


def test_album_does_not_wait_for_map_sdk(live_server):
    """地图 SDK 未返回时相册已完整可用；SDK 就绪后地图自动补上。"""
    from playwright.async_api import async_playwright

    async def run():
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(viewport={"width": 1280, "height": 900}, service_workers="block")
            page = await context.new_page()
            release = asyncio.Event()

            async def hold_leaflet(route):
                await release.wait()
                await route.continue_()

            await page.route("**/leaflet.js", hold_leaflet)
            try:
                await page.goto(f"{live_server}/", wait_until="domcontentloaded")
                await page.wait_for_selector("#photo-grid .photo-card", timeout=10000)
                assert await page.evaluate("document.getElementById('footprint-map').innerText.includes('正在加载地图')")
            finally:
                release.set()
            await page.wait_for_function("window.leafletMapInstance", timeout=20000)
            await context.close()
            await browser.close()

    _run_async(run)


def test_map_and_confetti_are_lazy_on_mobile(live_server, browser):
    """移动端默认折叠地图：冷启动不请求地图和庆祝脚本，展开地图后才加载。"""
    with browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        requests = []
        page.on("request", lambda request: requests.append(request.url))
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        assert not any("leaflet" in url or "confetti" in url for url in requests)
        page.evaluate("AppMotion.celebrate({particleCount: 1})")
        page.wait_for_timeout(300)
        assert not any("confetti" in url for url in requests)

        page.evaluate("setMapCollapsed(false)")
        page.wait_for_function("window.leafletMapInstance", timeout=20000)
        assert any("leaflet.js" in url for url in requests)


def test_map_sdk_failure_keeps_album_and_search_working(live_server, browser):
    """地图 SDK 加载失败只影响地图区域，相册与搜索照常可用。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.route("**/leaflet.js", lambda route: route.abort())
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.wait_for_function("document.getElementById('footprint-map').innerText.includes('未能加载')", timeout=20000)
        page.fill("#record-search", "火锅")
        assert page.locator("#photo-grid .photo-card").count() == 1


def test_service_worker_upgrade_runs_new_fetch_handler(browser, tmp_path):
    """真实升级：新旧 Worker 的 fetch 逻辑不同，接管后必须由新 Worker 处理请求并清掉旧缓存。"""
    frontend = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "frontend")
    stale = tmp_path / "stale-probe"
    new = tmp_path / "new-probe"
    shutil.copytree(frontend, stale)
    shutil.copytree(frontend, new)
    fetch_pattern = re.compile(r"self\.addEventListener\('fetch', event => \{\s*const request = event\.request;")

    def add_probe(root, value):
        sw = (root / "sw.js").read_text(encoding="utf-8")
        assert fetch_pattern.search(sw)
        probe = ("self.addEventListener('fetch', event => {\n"
                 f"    if (new URL(event.request.url).pathname === '/__sw_probe') {{ event.respondWith(new Response('{value}')); return; }}\n"
                 "    const request = event.request;")
        (root / "sw.js").write_text(fetch_pattern.sub(probe, sw, count=1), encoding="utf-8")

    add_probe(stale, "stale")
    add_probe(new, "new")
    stale_sw = (stale / "sw.js").read_text(encoding="utf-8")
    cache_name = re.search(r"CACHE_NAME = '([^']+)'", stale_sw).group(1)
    (stale / "sw.js").write_text(stale_sw.replace(f"'{cache_name}'", "'footprint-test-probe-stale'"), encoding="utf-8")

    roots = [str(stale)]
    server, base_url = _static_server(roots)
    controlled = "navigator.serviceWorker.controller && document.readyState === 'complete'"
    try:
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        loads = []
        page = context.new_page()
        page.on("load", lambda: loads.append(1))
        page.goto(base_url + "/")
        page.wait_for_function(controlled)
        assert page.evaluate("fetch('/__sw_probe').then(response => response.text())") == "stale"

        roots[0] = str(new)
        page.reload()
        # 新 Worker 接管后页面会自动刷新一次；等这次 load 事件而不是猜时间
        page.wait_for_event("load", timeout=20000)
        assert len(loads) == 3  # 首次打开、手动刷新、新 Worker 接管后的自动刷新
        page.wait_for_function(f"caches.keys().then(keys => keys.includes('{cache_name}'))", timeout=20000)
        assert page.evaluate("fetch('/__sw_probe').then(response => response.text())") == "new"
        assert page.evaluate(f"caches.keys().then(keys => keys.filter(key => key !== '{cache_name}').length)") == 0
        context.close()
    finally:
        server.shutdown()
        server.server_close()

def test_concurrent_outbox_enqueue_does_not_lose_items(live_server, browser):
    """并发入队使用单条原子写入，10 条修改必须全部保留。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        result = page.evaluate("""async () => {
            const count = () => new Promise((resolve, reject) => {
                const request = indexedDB.open('footprint_storage_v1');
                request.onsuccess = () => {
                    const store = request.result.transaction('outbox', 'readonly').objectStore('outbox');
                    const total = store.count();
                    total.onsuccess = () => { resolve(total.result); request.result.close(); };
                };
                request.onerror = () => reject(request.error);
            });
            const before = await count();
            await Promise.all(Array.from({length: 10}, (_, i) =>
                FootprintDB.addToOutbox({action: 'update', recordId: 'race-' + i, payload: {id: 'race-' + i}})));
            return {before, after: await count()};
        }""")
        assert result["after"] - result["before"] == 10


def test_leaving_editor_after_save_failure_persists_record(live_server, browser):
    """保存中离开编辑器后请求失败：修改必须落盘为失败队列项并提示，不能静默丢失。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        page.evaluate("""() => {
            const record = state.records[0];
            window.__recId = record.id;
            const realFetch = window.fetch;
            window.fetch = async (input, options = {}) => {
                if (String(input).includes('/api/records/' + record.id) && options.method === 'PUT') {
                    await new Promise(resolve => { window.__releaseSave = resolve; });
                    return new Response(JSON.stringify({error: '模拟服务端错误'}),
                        {status: 500, headers: {'Content-Type': 'application/json'}});
                }
                return realFetch(input, options);
            };
            openEditModal(record.id);
        }""")
        page.fill("#input-title", "离开后失败的修改")
        page.locator("#btn-save-record").click()
        page.wait_for_function("window.__releaseSave && activeDraft.saving")
        page.locator("#btn-cancel-add").click()
        page.wait_for_selector("#modal-add", state="hidden")
        page.evaluate("window.__releaseSave()")
        page.wait_for_function("document.getElementById('toast').textContent.includes('已保存在本机待处理')")
        item = page.evaluate("FootprintDB.getAllOutbox().then(items => items.find(entry => entry.recordId === window.__recId))")
        assert item["status"] == "failed"
        assert item["payload"]["title"] == "离开后失败的修改"
        assert page.evaluate("state.records.find(r => r.id === window.__recId).title") == "离开后失败的修改"

def test_primary_button_and_search_placeholder_meet_contrast(live_server, browser):
    """浅色主题下主按钮与搜索占位文字达到 WCAG AA（>=4.5:1）。"""
    with browser.new_context(viewport={"width": 1280, "height": 900}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.goto(f"{live_server}/")
        page.wait_for_selector("#photo-grid .photo-card")
        ratios = page.evaluate(r"""() => {
            const parse = c => { const m = c.match(/rgba?\(([^)]+)\)/); const p = m[1].split(/[ ,\/]+/).filter(Boolean).map(Number); return {r:p[0], g:p[1], b:p[2], a: p.length > 3 ? p[3] : 1}; };
            const lum = ({r,g,b}) => { const f = v => { v /= 255; return v <= 0.03928 ? v/12.92 : ((v+0.055)/1.055) ** 2.4; }; return 0.2126*f(r)+0.7152*f(g)+0.0722*f(b); };
            const ratio = (a, b) => { const [l1, l2] = [lum(a), lum(b)].sort((x,y)=>y-x); return (l1+0.05)/(l2+0.05); };
            const bgOf = el => { let e = el; while (e) { const c = parse(getComputedStyle(e).backgroundColor); if (c.a > 0.9) return c; e = e.parentElement; } return {r:255,g:255,b:255,a:1}; };
            const measure = (sel, pseudo) => { const el = document.querySelector(sel); const cs = getComputedStyle(el, pseudo || null); return ratio(parse(cs.color), bgOf(el)); };
            return {
                button: measure('.hero-actions .btn-primary'),
                placeholder: measure('#record-search', '::placeholder'),
            };
        }""")
        assert ratios["button"] >= 4.5, ratios
        assert ratios["placeholder"] >= 4.5, ratios


def test_share_media_recovery_keeps_text_and_offers_retry(live_server, browser):
    """分享图片加载失败时保留文字内容，并提供重新加载入口。"""
    with browser.new_context(viewport={"width": 390, "height": 844}, reduced_motion="reduce",
                             service_workers="block") as context:
        page = context.new_page()
        page.route("**/api/share/retry-token", lambda route: route.fulfill(
            status=200, content_type="application/json", body=json.dumps({
                "owner_name": "测试好友", "mode_filter": "all", "high_score_only": False,
                "records": [{"id": "r1", "mode": "food", "title": "文字仍然可读", "description": "这是一段描述。",
                             "images": ["/api/share/retry-token/media/photo.jpg"]}],
            })))
        page.route("**/api/share/retry-token/media/*", lambda route: route.fulfill(status=503, body=""))
        page.goto(f"{live_server}/share.html?token=retry-token")
        page.wait_for_selector(".share-card", state="visible")
        page.wait_for_selector(".share-media-expired", state="visible")
        assert page.locator(".share-title").inner_text() == "文字仍然可读"
        assert "重新加载" in page.locator(".share-media-expired").inner_text()
        page.get_by_role("button", name="重新加载", exact=True).click()
        page.wait_for_selector(".share-card", state="visible")
        assert page.locator(".share-title").inner_text() == "文字仍然可读"
