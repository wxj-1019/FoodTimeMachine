/* 食光机 · 地图依赖按需加载器（Leaflet + MarkerCluster） */
(function (window, document) {
    'use strict';

    const STYLESHEETS = [
        'https://unpkg.com/leaflet@1.9.4/dist/leaflet.css',
        'https://cdn.jsdelivr.net/npm/leaflet.markercluster@1.5.3/dist/MarkerCluster.css',
        'https://cdn.jsdelivr.net/npm/leaflet.markercluster@1.5.3/dist/MarkerCluster.Default.css'
    ];
    const LEAFLET_SCRIPT = 'https://unpkg.com/leaflet@1.9.4/dist/leaflet.js';
    const CLUSTER_SCRIPT = 'https://cdn.jsdelivr.net/npm/leaflet.markercluster@1.5.3/dist/leaflet.markercluster.min.js';
    const TIMEOUT_MS = 15000;

    let cachedPromise = null;

    function loadStylesheet(url) {
        const existing = Array.from(document.querySelectorAll('link[rel="stylesheet"][data-vendor="leaflet"]'))
            .find(el => el.getAttribute('href') === url);
        if (existing && existing.dataset.loaded === 'true') {
            return Promise.resolve();
        }

        return new Promise(resolve => {
            const link = document.createElement('link');
            link.rel = 'stylesheet';
            link.href = url;
            link.setAttribute('data-vendor', 'leaflet');

            let settled = false;
            const finish = loaded => {
                if (settled) return;
                settled = true;
                clearTimeout(timer);
                link.removeEventListener('load', onLoad);
                link.removeEventListener('error', onError);
                if (loaded) link.dataset.loaded = 'true';
                else link.remove();
                resolve();
            };
            const onLoad = () => finish(true);
            const onError = () => finish(false);
            const timer = setTimeout(() => finish(false), TIMEOUT_MS);

            link.addEventListener('load', onLoad);
            link.addEventListener('error', onError);
            (document.head || document.documentElement).appendChild(link);
        });
    }

    function loadScript(src, timeoutMs) {
        return new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.src = src;
            script.async = false;
            script.setAttribute('data-vendor', 'leaflet');

            let settled = false;
            const cleanup = () => {
                clearTimeout(timer);
                script.removeEventListener('load', onLoad);
                script.removeEventListener('error', onError);
            };
            const onLoad = () => {
                if (settled) return;
                settled = true;
                cleanup();
                resolve();
            };
            const onError = () => {
                if (settled) return;
                settled = true;
                cleanup();
                script.remove();
                reject(new Error(`Failed to load script: ${src}`));
            };
            const timer = setTimeout(() => {
                if (settled) return;
                settled = true;
                cleanup();
                script.remove();
                reject(new Error(`Timed out after ${timeoutMs}ms loading script: ${src}`));
            }, timeoutMs);

            script.addEventListener('load', onLoad);
            script.addEventListener('error', onError);
            (document.head || document.documentElement).appendChild(script);
        });
    }

    function load() {
        if (cachedPromise) return cachedPromise;
        if (typeof window.L !== 'undefined') {
            cachedPromise = Promise.resolve(window.L);
            return cachedPromise;
        }

        cachedPromise = (async () => {
            await Promise.all(STYLESHEETS.map(loadStylesheet));
            await loadScript(LEAFLET_SCRIPT, TIMEOUT_MS);
            if (typeof window.L === 'undefined') {
                throw new Error('Leaflet loaded but window.L is unavailable');
            }
            try {
                await loadScript(CLUSTER_SCRIPT, TIMEOUT_MS);
            } catch (_) {
                // MarkerCluster 为可选增强；加载失败时仍保留 L.layerGroup 降级路径
            }
            return window.L;
        })().catch(error => {
            cachedPromise = null;
            throw error;
        });

        return cachedPromise;
    }

    window.MapLoader = {
        load,
        isLoaded() {
            return typeof window.L !== 'undefined';
        }
    };
})(window, document);
