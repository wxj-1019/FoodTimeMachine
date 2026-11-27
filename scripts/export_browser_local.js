/*
 * 食光机：浏览器本地数据完整快照导出器（只读，无网络请求）。
 *
 * 在仍能看到旧数据的食光机页面打开开发者工具 Console，粘贴本文件全部内容并回车。
 * 会下载 foodtime-browser-snapshot-*.json；不会修改 localStorage 或 IndexedDB。
 */
(async () => {
    'use strict';

    const FORMAT = 'foodtime-machine-browser-snapshot';
    const VERSION = 1;
    const DB_NAME = 'footprint_storage_v1';
    const warnings = [];
    const parseErrors = [];

    function parseJSON(raw, key) {
        if (raw == null) return null;
        try {
            return JSON.parse(raw);
        } catch (error) {
            parseErrors.push({ key, error: String(error) });
            return { unparseableRaw: raw };
        }
    }

    function sanitizeConfig(value) {
        if (Array.isArray(value)) return value.map(sanitizeConfig);
        if (!value || typeof value !== 'object') return value;
        const clean = {};
        for (const [key, item] of Object.entries(value)) {
            // apiBase/dbUrl 与密钥不属于目标 PostgreSQL 用户数据，仅记录名称便于审计。
            if (/(token|secret|password|credential|api.?key|access.?key|dbUrl|apiBase)/i.test(key)) {
                clean[key] = '[EXCLUDED]';
            } else {
                clean[key] = sanitizeConfig(item);
            }
        }
        return clean;
    }

    function readLocalStorage() {
        const values = {};
        const excludedKeys = [];
        for (let index = 0; index < localStorage.length; index += 1) {
            const key = localStorage.key(index);
            if (!key) continue;
            const relevant = key.startsWith('footprint_') || [
                'couple_mode', 'together_date', 'partner_name', 'theme', 'lang',
                'packing_list', 'love_capsules', 'travel_plans', 'wishes', 'ingredients',
                'anniversaries', 'love_notes', 'date_plans', 'couple_tasks'
            ].includes(key);
            if (!relevant) continue;
            if (key === 'footprint_token' || key === 'footprint_user') {
                excludedKeys.push(key);
                continue;
            }
            const parsed = parseJSON(localStorage.getItem(key), key);
            values[key] = key === 'footprint_config' ? sanitizeConfig(parsed) : parsed;
        }
        return { values, excludedKeys };
    }

    async function readIndexedDB() {
        const empty = { records: [], outbox: [], meta: [], found: false };
        if (typeof indexedDB === 'undefined') {
            warnings.push('当前浏览器不支持 IndexedDB，仅导出 localStorage。');
            return empty;
        }
        if (typeof indexedDB.databases !== 'function') {
            warnings.push('浏览器不支持 indexedDB.databases()；为避免创建空库，未读取 IndexedDB。请使用最新版 Chrome/Edge 导出。');
            return empty;
        }
        const databases = await indexedDB.databases();
        if (!databases.some(item => item.name === DB_NAME)) return empty;

        const db = await new Promise((resolve, reject) => {
            const request = indexedDB.open(DB_NAME);
            request.onsuccess = () => resolve(request.result);
            request.onerror = () => reject(request.error);
            request.onblocked = () => reject(new Error('IndexedDB 被其他连接阻塞'));
        });
        try {
            const result = { records: [], outbox: [], meta: [], found: true };
            for (const storeName of ['records', 'outbox', 'meta']) {
                if (!db.objectStoreNames.contains(storeName)) continue;
                result[storeName] = await new Promise((resolve, reject) => {
                    const tx = db.transaction(storeName, 'readonly');
                    const request = tx.objectStore(storeName).getAll();
                    request.onsuccess = () => resolve(request.result || []);
                    request.onerror = () => reject(request.error);
                    tx.onabort = () => reject(tx.error || new Error(`读取 ${storeName} 失败`));
                });
            }
            return result;
        } finally {
            db.close();
        }
    }

    function countDataImages(records) {
        return records.reduce((count, record) => count + (
            Array.isArray(record?.images)
                ? record.images.filter(url => typeof url === 'string' && url.startsWith('data:image/')).length
                : 0
        ), 0);
    }

    let local;
    let indexed;
    try {
        local = readLocalStorage();
        indexed = await readIndexedDB();
    } catch (error) {
        throw new Error(`快照导出失败，未修改任何数据：${error?.message || error}`);
    }

    const localRecords = Array.isArray(local.values.footprint_data) ? local.values.footprint_data : [];
    const snapshot = {
        format: FORMAT,
        version: VERSION,
        exportedAt: new Date().toISOString(),
        sourceOrigin: location.origin,
        localStorage: local.values,
        indexedDB: {
            records: indexed.records,
            outbox: indexed.outbox,
            meta: indexed.meta
        },
        audit: {
            indexedDBFound: indexed.found,
            excludedKeys: local.excludedKeys,
            parseErrors,
            warnings
        },
        stats: {
            localRecords: localRecords.length,
            indexedRecords: indexed.records.length,
            indexedOutbox: indexed.outbox.length,
            dataImages: countDataImages(localRecords) + countDataImages(indexed.records),
            expenses: Array.isArray(local.values.footprint_expenses) ? local.values.footprint_expenses.length : 0,
            featureContainers: Object.keys(local.values).filter(key => /feature|plans|wishes|ingredients|anniversaries|notes|tasks|packing|capsules|foods/i.test(key)).length
        }
    };

    const json = JSON.stringify(snapshot, null, 2);
    const blob = new Blob([json], { type: 'application/json;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const timestamp = snapshot.exportedAt.replace(/[:.]/g, '-');
    link.href = url;
    link.download = `foodtime-browser-snapshot-${timestamp}.json`;
    document.body.appendChild(link);
    link.click();
    link.remove();
    setTimeout(() => URL.revokeObjectURL(url), 1000);

    console.log('%c食光机浏览器快照已生成（原数据未修改）', 'color:#0D9488;font-weight:bold');
    console.table(snapshot.stats);
    if (parseErrors.length || warnings.length) console.warn('导出审计信息', snapshot.audit);
    console.log(`快照大小：${blob.size.toLocaleString()} 字节。请把下载的 JSON 文件提供给迁移工具。`);
    return { fileName: link.download, stats: snapshot.stats, audit: snapshot.audit };
})().catch(error => console.error(error));
