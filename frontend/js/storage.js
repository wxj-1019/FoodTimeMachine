/**
 * 足迹 (Footprint) - 本地存储引擎、客户端图片智能压缩与离线同步队列
 * - FootprintDB: 基于 IndexedDB 的海量持久化存储，平滑替代并兼容 localStorage；
 * - ImageCompressor: 客户端等比缩放与 JPEG 压缩流水线（消除超大 Base64 导致的卡顿与超限）；
 * - SyncEngine: 离线 Outbox 突变队列与后台自动重试同步。
 */

// 当前登录会话由页面注册：ownerId 只取页面内存中的 authState，不读 localStorage，
// 保证“入队归属”和“实际发请求的 token”始终是同一个账号。
let sessionProvider = null;
function setSessionProvider(provider) {
    sessionProvider = typeof provider === 'function' ? provider : null;
}
function activeSession() {
    if (!sessionProvider) return {};
    try { return sessionProvider() || {}; } catch { return {}; }
}
function activeOwnerId() {
    const session = activeSession();
    return session.ownerId ?? null;
}
// 归属比较必须严格：旧的无归属条目（ownerId 为空）只会在未登录时可见，登录后不再匹配任何账号。
function ownsItem(item, ownerId = activeOwnerId()) {
    return !!item && (item.ownerId ?? null) === (ownerId ?? null);
}
function visibleTo(items, ownerId = activeOwnerId()) {
    return (items || []).filter(item => ownsItem(item, ownerId));
}

// ========== 1. IndexedDB 存储引擎 ==========
const FootprintDB = (() => {
    const DB_NAME = 'footprint_storage_v1';
    const DB_VERSION = 1;
    let dbInstance = null;
    let initPromise = null;

    function openDB() {
        if (dbInstance) return Promise.resolve(dbInstance);
        if (initPromise) return initPromise;

        initPromise = new Promise((resolve, reject) => {
            if (typeof indexedDB === 'undefined') {
                console.warn('[FootprintDB] 当前环境不支持 IndexedDB，将回退至 localStorage');
                return resolve(null);
            }

            const req = indexedDB.open(DB_NAME, DB_VERSION);

            req.onupgradeneeded = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains('records')) {
                    db.createObjectStore('records', { keyPath: 'id' });
                }
                if (!db.objectStoreNames.contains('outbox')) {
                    db.createObjectStore('outbox', { keyPath: 'id' });
                }
                if (!db.objectStoreNames.contains('meta')) {
                    db.createObjectStore('meta', { keyPath: 'key' });
                }
            };

            req.onsuccess = (e) => {
                dbInstance = e.target.result;
                resolve(dbInstance);
            };

            req.onerror = (e) => {
                console.error('[FootprintDB] IndexedDB 打开失败:', e.target.error);
                resolve(null); // 优雅降级
            };
        });

        return initPromise;
    }

    // 所有写入统一走这里：事务出错或被中止时 reject，不再把失败当成成功。
    function runWrite(db, storeName, operation) {
        return new Promise((resolve, reject) => {
            let tx;
            try {
                tx = db.transaction(storeName, 'readwrite');
                operation(tx.objectStore(storeName));
            } catch (err) {
                reject(err);
                return;
            }
            tx.oncomplete = () => resolve(true);
            tx.onerror = () => reject(tx.error || new Error('本地存储写入失败'));
            tx.onabort = () => reject(tx.error || new Error('本地存储写入被中止'));
        });
    }

    async function getRecords() {
        const db = await openDB();
        if (!db) {
            try {
                return JSON.parse(localStorage.getItem('footprint_data') || '[]');
            } catch {
                return [];
            }
        }

        return new Promise((resolve) => {
            try {
                const tx = db.transaction('records', 'readonly');
                const store = tx.objectStore('records');
                const req = store.getAll();
                req.onsuccess = () => resolve(req.result || []);
                req.onerror = () => resolve([]);
            } catch (err) {
                console.warn('[FootprintDB] 读取 records 失败:', err);
                resolve([]);
            }
        });
    }

    async function saveRecord(record) {
        if (!record || !record.id) return false;
        const db = await openDB();
        if (!db) {
            const list = JSON.parse(localStorage.getItem('footprint_data') || '[]');
            const idx = list.findIndex(r => r.id === record.id);
            if (idx >= 0) list[idx] = record;
            else list.unshift(record);
            localStorage.setItem('footprint_data', JSON.stringify(list));
            return true;
        }
        return runWrite(db, 'records', store => store.put(record));
    }

    async function saveRecords(recordsList) {
        if (!Array.isArray(recordsList)) return false;
        const db = await openDB();
        if (!db) {
            localStorage.setItem('footprint_data', JSON.stringify(recordsList));
            return true;
        }
        const saved = await runWrite(db, 'records', store => {
            store.clear();
            for (const r of recordsList) {
                if (r && r.id) store.put(r);
            }
        });
        if (saved) {
            // 已落盘 IndexedDB 后清掉旧的 localStorage 副本，避免空相册刷新后被迁移逻辑“复活”。
            try { localStorage.removeItem('footprint_data'); } catch {}
        }
        return saved;
    }

    async function deleteRecord(id) {
        const db = await openDB();
        if (!db) {
            const list = JSON.parse(localStorage.getItem('footprint_data') || '[]');
            const filtered = list.filter(r => r.id !== id);
            localStorage.setItem('footprint_data', JSON.stringify(filtered));
            return true;
        }
        return runWrite(db, 'records', store => store.delete(id));
    }

    // 自动从 localStorage 无损迁移老数据至 IndexedDB
    async function migrateFromLocalStorage() {
        try {
            const raw = localStorage.getItem('footprint_data');
            if (!raw) return;
            const localList = JSON.parse(raw);
            if (!Array.isArray(localList) || localList.length === 0) return;

            const db = await openDB();
            if (!db) return;

            const current = await getRecords();
            if (current.length === 0) {
                console.log(`[FootprintDB] 正在将 localStorage 中的 ${localList.length} 条历史足迹无损迁移至 IndexedDB...`);
                await saveRecords(localList);
                console.log('[FootprintDB] 历史数据迁移完成！');
            }
        } catch (e) {
            console.warn('[FootprintDB] 数据迁移检测跳过:', e.message);
        }
    }

    // ========== Outbox 离线突变队列 ==========
    // 读写始终基于完整队列（不能丢掉其他账号的条目），但对外只暴露当前登录会话的条目。
    async function readOutboxStore() {
        const db = await openDB();
        if (!db) {
            return { items: JSON.parse(localStorage.getItem('footprint_outbox') || '[]') };
        }
        return new Promise((resolve, reject) => {
            let tx;
            try {
                tx = db.transaction('outbox', 'readonly');
            } catch (err) {
                reject(err);
                return;
            }
            const req = tx.objectStore('outbox').getAll();
            req.onsuccess = () => resolve({ items: req.result || [] });
            req.onerror = () => reject(req.error || new Error('读取离线队列失败'));
        });
    }

    // 单条写入：IndexedDB 下 put/delete 本身是原子的，不同条目的并发写不会互相覆盖。
    async function putOutboxItem(item) {
        const db = await openDB();
        if (!db) {
            // localStorage 降级路径：同步读改写，只在单标签页内安全。
            const items = JSON.parse(localStorage.getItem('footprint_outbox') || '[]');
            const idx = items.findIndex(entry => entry.id === item.id);
            if (idx >= 0) items[idx] = item;
            else items.push(item);
            localStorage.setItem('footprint_outbox', JSON.stringify(items));
            return true;
        }
        return runWrite(db, 'outbox', store => store.put(item));
    }

    // 在同一个 readwrite 事务内完成“读取 → 校验归属 → 写入/删除”，避免覆盖其他条目的并发更新。
    async function mutateOutboxItem(id, mutate) {
        const db = await openDB();
        if (!db) {
            const items = JSON.parse(localStorage.getItem('footprint_outbox') || '[]');
            const idx = items.findIndex(entry => entry.id === id);
            if (idx < 0 || !ownsItem(items[idx])) return false;
            const next = mutate({ ...items[idx] });
            if (next === false || next === undefined) return false;
            if (next === null) items.splice(idx, 1);
            else items[idx] = next;
            localStorage.setItem('footprint_outbox', JSON.stringify(items));
            return true;
        }
        return new Promise((resolve, reject) => {
            let tx;
            try {
                tx = db.transaction('outbox', 'readwrite');
            } catch (err) {
                reject(err);
                return;
            }
            const store = tx.objectStore('outbox');
            const request = store.get(id);
            let changed = false;
            request.onsuccess = () => {
                const current = request.result;
                if (!current || !ownsItem(current)) return;
                const next = mutate(current);
                if (next === false || next === undefined) return;
                if (next === null) store.delete(id);
                else store.put(next);
                changed = true;
            };
            tx.oncomplete = () => resolve(changed);
            tx.onerror = () => reject(tx.error || new Error('离线队列写入失败'));
            tx.onabort = () => reject(tx.error || new Error('离线队列写入被中止'));
        });
    }

    async function addToOutbox(mutation) {
        const item = {
            id: mutation.id || `outbox_${Date.now()}_${Math.random().toString(36).substr(2, 6)}`,
            action: mutation.action, // 'create' | 'update' | 'delete' | 'sync_feature' | 'add_expense' | 'delete_expense'
            recordId: mutation.recordId || null,
            featureKey: mutation.featureKey || null,
            payload: mutation.payload || null,
            ownerId: mutation.ownerId ?? activeOwnerId(),
            createdAt: mutation.createdAt || new Date().toISOString(),
            retryCount: mutation.retryCount || 0,
            status: mutation.status || 'pending', // 'pending' | 'failed'
            lastError: mutation.lastError || null,
            lastAttemptAt: mutation.lastAttemptAt || null,
            conflict: mutation.conflict || null
        };
        await putOutboxItem(item);
        return item;
    }

    async function updateOutbox(item) {
        if (!ownsItem(item)) return item;
        await mutateOutboxItem(item.id, () => item);
        return item;
    }

    async function getPendingOutbox() {
        const { items } = await readOutboxStore();
        return visibleTo(items).filter(i => i.status !== 'failed');
    }

    async function getAllOutbox() {
        const { items } = await readOutboxStore();
        return visibleTo(items);
    }

    async function removeOutbox(id) {
        return mutateOutboxItem(id, () => null);
    }

    async function getOutboxCount() {
        // failed（尤其是版本冲突）仍是未解决修改，不能误报为已全部同步。
        const items = await getAllOutbox();
        return items.length;
    }

    async function getOutboxStatusSummary() {
        const all = await getAllOutbox();
        const pending = all.filter(i => i.status !== 'failed').length;
        const failed = all.filter(i => i.status === 'failed').length;
        return { pending, failed, total: all.length };
    }

    async function retryFailed(id) {
        const all = await getAllOutbox();
        const item = all.find(i => i.id === id);
        if (item) {
            if (item.conflict) return item;
            item.status = 'pending';
            item.retryCount = 0;
            item.lastError = null;
            await updateOutbox(item);
            return item;
        }
        return null;
    }

    async function retryAllFailed() {
        const all = await getAllOutbox();
        const failedItems = all.filter(i => i.status === 'failed' && !i.conflict);
        for (const item of failedItems) {
            item.status = 'pending';
            item.retryCount = 0;
            item.lastError = null;
            await updateOutbox(item);
        }
        return failedItems.length;
    }

    async function discardFailed(id) {
        await removeOutbox(id);
    }

    return {
        setSessionProvider,
        openDB,
        getRecords,
        saveRecord,
        saveRecords,
        deleteRecord,
        migrateFromLocalStorage,
        addToOutbox,
        updateOutbox,
        getPendingOutbox,
        getAllOutbox,
        removeOutbox,
        getOutboxCount,
        getOutboxStatusSummary,
        retryFailed,
        retryAllFailed,
        discardFailed
    };
})();


// ========== 2. 客户端图片智能压缩器 ==========
const ImageCompressor = (() => {
    /**
     * 智能压缩图片文件：
     * - 等比缩放至最大边长 maxDimension（默认 1600px）
     * - JPEG/WebP 质量压缩（默认 0.82）
     * - 从 10MB 降至约 150KB-250KB，消除存储超限与卡顿
     */
    async function compressImageFile(file, options = {}) {
        const maxDimension = options.maxDimension || 1600;
        const quality = options.quality !== undefined ? options.quality : 0.82;
        const mimeType = options.mimeType || 'image/jpeg';

        // GIF 动图或 SVG 矢量图直接保留，不进行有损重绘
        if (file.type === 'image/gif' || file.type === 'image/svg+xml') {
            const dataUrl = await readFileAsDataURL(file);
            return {
                dataUrl,
                width: 0,
                height: 0,
                originalSize: file.size,
                compressedSize: file.size,
                skipped: true
            };
        }

        return new Promise((resolve) => {
            const img = new Image();
            const url = URL.createObjectURL(file);

            img.onload = () => {
                URL.revokeObjectURL(url);
                let w = img.naturalWidth || img.width;
                let h = img.naturalHeight || img.height;

                // 若原图较小且体积适中，直接返回
                if (w <= maxDimension && h <= maxDimension && file.size < 400 * 1024) {
                    readFileAsDataURL(file).then(dataUrl => {
                        resolve({
                            dataUrl,
                            width: w,
                            height: h,
                            originalSize: file.size,
                            compressedSize: file.size
                        });
                    }).catch(() => fallback());
                    return;
                }

                // 计算等比缩放
                if (w > maxDimension || h > maxDimension) {
                    if (w > h) {
                        h = Math.round((h * maxDimension) / w);
                        w = maxDimension;
                    } else {
                        w = Math.round((w * maxDimension) / h);
                        h = maxDimension;
                    }
                }

                const canvas = document.createElement('canvas');
                canvas.width = w;
                canvas.height = h;
                const ctx = canvas.getContext('2d');
                if (!ctx) return fallback();

                // 填充白色背景（防止透明 PNG 转 JPEG 后变黑底）
                ctx.fillStyle = '#FFFFFF';
                ctx.fillRect(0, 0, w, h);
                ctx.drawImage(img, 0, 0, w, h);

                const dataUrl = canvas.toDataURL(mimeType, quality);
                const approxSize = Math.round((dataUrl.length * 3) / 4);

                resolve({
                    dataUrl,
                    width: w,
                    height: h,
                    originalSize: file.size,
                    compressedSize: approxSize
                });
            };

            img.onerror = () => {
                URL.revokeObjectURL(url);
                fallback();
            };

            function fallback() {
                readFileAsDataURL(file).then(dataUrl => {
                    resolve({
                        dataUrl,
                        width: 0,
                        height: 0,
                        originalSize: file.size,
                        compressedSize: file.size,
                        fallback: true
                    });
                }).catch(() => {
                    resolve({ dataUrl: '', originalSize: file.size, compressedSize: 0, error: true });
                });
            }

            img.src = url;
        });
    }

    function readFileAsDataURL(file) {
        return new Promise((resolve, reject) => {
            const reader = new FileReader();
            reader.onload = e => resolve(e.target.result);
            reader.onerror = () => reject(reader.error);
            reader.readAsDataURL(file);
        });
    }

    return {
        compressImageFile
    };
})();


// ========== 3. 离线 Outbox 同步调度器 ==========
const SyncEngine = (() => {
    let isSyncing = false;
    let abortController = null;

    // 登出 / 切换账号时调用：中止在途请求，后续条目留待原账号登录后再同步。
    function abortFlush() {
        if (abortController) {
            try { abortController.abort(); } catch {}
        }
    }

    async function getOutboxCountSafe() {
        try { return await FootprintDB.getOutboxCount(); } catch { return 0; }
    }

    async function flushOutbox(apiFetchImpl) {
        if (isSyncing) return { inProgress: true };
        if (typeof apiFetchImpl !== 'function') return { error: 'No apiFetch' };

        const session = activeSession();
        const ownerId = session.ownerId ?? null;
        const sessionVersion = session.sessionVersion;
        // 未登录时不推送：匿名或归属不明的条目绝不能借着别人的 token 上云。
        if (!ownerId || sessionVersion === undefined) {
            return { syncedCount: 0, remaining: await getOutboxCountSafe() };
        }

        // 在首个 await 之前上锁：并发调用（如 online 事件与手动同步同时触发）只会有一个真正推送
        isSyncing = true;
        abortController = (typeof AbortController !== 'undefined') ? new AbortController() : null;
        const signal = abortController ? abortController.signal : undefined;
        const sessionChanged = () => {
            const current = activeSession();
            return current.sessionVersion !== sessionVersion || (current.ownerId ?? null) !== ownerId;
        };
        const withSignal = options => (signal ? { ...options, signal } : options);

        try {
            const pending = await FootprintDB.getPendingOutbox();
            if (sessionChanged()) return { syncedCount: 0, remaining: await getOutboxCountSafe(), aborted: true };
            if (!pending || pending.length === 0) return { syncedCount: 0, remaining: 0 };

            let successCount = 0;
            const JSON_HEADERS = { 'Content-Type': 'application/json' };

            console.log(`[SyncEngine] 检测到 ${pending.length} 项离线待同步记录，正在尝试同步至云端...`);

            for (const item of pending) {
                if (sessionChanged()) break;
                // 只推送与当前请求 token 同属一个账号的条目；其他账号的修改留在队列里
                if (!ownsItem(item, ownerId)) continue;

                // 旧版本入队时丢失了 featureKey 的 sync_feature 无法安全重放，直接移除避免永久滞留队列
                if (item.action === 'sync_feature' && !item.featureKey) {
                    console.warn(`[SyncEngine] 项目 ${item.id} 缺少 featureKey，已跳过并移除`);
                    await FootprintDB.removeOutbox(item.id);
                    continue;
                }

                try {
                    if (item.action === 'create' && item.payload) {
                        await apiFetchImpl('/api/records', withSignal({
                            method: 'POST',
                            headers: JSON_HEADERS,
                            body: JSON.stringify(item.payload)
                        }));
                    } else if (item.action === 'update' && item.payload && item.recordId) {
                        await apiFetchImpl(`/api/records/${item.recordId}`, withSignal({
                            method: 'PUT',
                            headers: JSON_HEADERS,
                            body: JSON.stringify(item.payload)
                        }));
                    } else if (item.action === 'delete' && item.recordId) {
                        await apiFetchImpl(`/api/records/${item.recordId}`, withSignal({ method: 'DELETE' }));
                    } else if (item.action === 'sync_feature' && item.payload) {
                        await apiFetchImpl(`/api/features/${item.featureKey}`, withSignal({
                            method: 'PUT',
                            headers: JSON_HEADERS,
                            body: JSON.stringify(item.payload)
                        }));
                    } else if (item.action === 'add_expense' && item.payload) {
                        // 服务端按 payload.id 幂等入库，重复补传不会产生重复账单
                        await apiFetchImpl('/api/expenses', withSignal({
                            method: 'POST',
                            headers: JSON_HEADERS,
                            body: JSON.stringify(item.payload)
                        }));
                    } else if (item.action === 'delete_expense' && item.recordId) {
                        await apiFetchImpl(`/api/expenses/${encodeURIComponent(item.recordId)}`, withSignal({ method: 'DELETE' }));
                    }

                    // 请求期间账号可能已切换：此时不删除队列项，留给原账号下次登录重放（服务端幂等）
                    if (sessionChanged()) break;
                    await FootprintDB.removeOutbox(item.id);
                    successCount++;
                } catch (err) {
                    // 会话切换或请求被主动中止：不计失败、不改写队列
                    if (sessionChanged() || err?.name === 'AbortError') break;

                    console.warn(`[SyncEngine] 同步项目 ${item.id} 失败:`, err.message);

                    if (err.status === 409) {
                        item.conflict = err.data || { error: err.message };
                    }

                    // 幂等处理：如果云端返回 404 且操作是删除，说明云端已经不存在该记录，安全视为同步完成并从队列移除
                    if (err.status === 404 && (item.action === 'delete' || item.action === 'delete_expense')) {
                        await FootprintDB.removeOutbox(item.id);
                        successCount++;
                        continue;
                    }

                    // 401（未登录 / 登录已失效）不是变更本身的问题：不计入重试次数，保持 pending 等登录后继续
                    const isAuthError = err.status === 401;
                    if (!isAuthError) {
                        item.retryCount = (item.retryCount || 0) + 1;
                        item.lastAttemptAt = new Date().toISOString();
                    }
                    item.lastError = err.message || String(err);

                    // 区分可重试错误与永久失败：
                    // 401、408 超时、429 限流、网络中断与 5xx 均可重试；
                    // 其余 4xx 业务错误或重试超过 5 次，标记为 failed，避免无限重试阻塞
                    const isClientBusinessError = err.status && err.status >= 400 && err.status < 500
                        && err.status !== 401 && err.status !== 408 && err.status !== 429;
                    if (item.retryCount >= 5 || isClientBusinessError) {
                        item.status = 'failed';
                        console.error(`[SyncEngine] 项目 ${item.id} 无法自动同步，已标记为失败:`, item.lastError);
                    }

                    await FootprintDB.updateOutbox(item);

                    // 如果遇到认证失效或网络再次中断，暂停本次同步流程
                    if (isAuthError || err.isNetworkError || (typeof navigator !== 'undefined' && !navigator.onLine)) {
                        break;
                    }
                }
            }

            const remaining = await getOutboxCountSafe();
            console.log(`[SyncEngine] 同步批次结束: 成功 ${successCount} 项，剩余 ${remaining} 项`);
            return { syncedCount: successCount, remaining };
        } finally {
            isSyncing = false;
            abortController = null;
        }
    }

    return {
        flushOutbox,
        abortFlush,
        isSyncing: () => isSyncing
    };
})();

// 暴露为全局模块
if (typeof window !== 'undefined') {
    window.FootprintDB = FootprintDB;
    window.ImageCompressor = ImageCompressor;
    window.SyncEngine = SyncEngine;
}
