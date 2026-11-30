/**
 * 足迹 (Footprint) - 只读分享管理模块 (Share Link Manager)
 * 生成公开只读链接（可选密码/有效期/范围/仅高分），支持二维码与撤销管理。
 * 二维码按需从 CDN 懒加载 qrcode-generator，离线时优雅降级为纯链接。
 */

const ShareLinkModule = {

    open() {
        let modal = document.getElementById('modal-share-link');
        if (!modal) {
            modal = document.createElement('div');
            modal.id = 'modal-share-link';
            modal.className = 'modal-overlay';
            document.body.appendChild(modal);
        }
        modal.innerHTML = this.renderShell();
        if (window.AppIcons) AppIcons.renderAll(modal);
        if (window.AppMotion) AppMotion.setDialogState(modal, true, { dismiss: () => this.close() });
        else modal.classList.add('active');
        this.refreshList();
    },

    close() {
        const modal = document.getElementById('modal-share-link');
        if (window.AppMotion) AppMotion.setDialogState(modal, false);
        else modal?.classList.remove('active');
    },

    renderShell() {
        return `
            <div class="modal" style="max-width: 540px; max-height: 86vh; display:flex; flex-direction:column;">
                <div class="modal-header">
                    <div class="modal-title" style="display:flex;align-items:center;gap:8px">
                        <span data-icon="share"></span><span>${t('shareTitle')}</span>
                    </div>
                    <button class="modal-close" aria-label="关闭" onclick="ShareLinkModule.close()">✕</button>
                </div>
                <div class="modal-body" style="padding:16px 20px; overflow-y:auto;">
                    <div style="background:var(--bg-elevated);border-radius:var(--radius-sm);padding:14px 16px;margin-bottom:16px;">
                        <div class="field-label" style="margin-bottom:10px;">${t('shareCreateNew')}</div>
                        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
                            <select id="share-scope" class="form-select" style="width:auto;padding:6px 10px;font-size:12px;">
                                <option value="all">${t('shareScopeAll')}</option>
                                <option value="food">${t('shareScopeFood')}</option>
                                <option value="travel">${t('shareScopeTravel')}</option>
                            </select>
                            <label style="font-size:12px;display:flex;align-items:center;gap:4px;cursor:pointer;">
                                <input type="checkbox" id="share-highscore"> ${t('shareHighOnly')}
                            </label>
                            <select id="share-expiry" class="form-select" style="width:auto;padding:6px 10px;font-size:12px;">
                                <option value="0">${t('shareExpiryForever')}</option>
                                <option value="1">1 ${t('shareDays')}</option>
                                <option value="7">7 ${t('shareDays')}</option>
                                <option value="30">30 ${t('shareDays')}</option>
                                <option value="90">90 ${t('shareDays')}</option>
                                <option value="365">365 ${t('shareDays')}</option>
                            </select>
                        </div>
                        <div style="display:flex;gap:8px;margin-top:10px;">
                            <input type="text" id="share-password" class="form-input" style="flex:1;padding:6px 10px;font-size:12px;"
                                placeholder="${t('sharePasswordPlaceholder')}" maxlength="32">
                            <button class="btn btn-primary" style="padding:6px 16px;font-size:12px;" onclick="ShareLinkModule.create()">
                                ${t('shareCreateBtn')}
                            </button>
                        </div>
                    </div>
                    <div id="share-result"></div>
                    <div class="field-label" style="margin:6px 0 10px;">${t('shareMyLinks')}</div>
                    <div id="share-links-list" style="font-size:12px;color:var(--text-muted);">${t('shareLoading')}</div>
                </div>
            </div>
        `;
    },

    async create() {
        const scope = document.getElementById('share-scope')?.value || 'all';
        const highScore = !!document.getElementById('share-highscore')?.checked;
        const expiry = parseInt(document.getElementById('share-expiry')?.value || '0', 10);
        const password = (document.getElementById('share-password')?.value || '').trim();

        const body = { modeFilter: scope, highScoreOnly: highScore, expiresInDays: expiry };
        if (password) body.password = password;

        try {
            const result = await apiFetch('/api/share-links', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify(body)
            });
            const url = `${location.origin}/share.html?token=${result.token}`;
            this.showResult(url, !!password);
            this.refreshList();
        } catch (e) {
            const box = document.getElementById('share-result');
            if (box) box.innerHTML = `<div style="color:var(--danger);font-size:12px;padding:8px;">${escapeHtml(e.message || t('shareCreateFailed'))}</div>`;
        }
    },

    showResult(url, hasPassword) {
        const box = document.getElementById('share-result');
        if (!box) return;
        box.innerHTML = `
            <div style="background:var(--primary-soft);border:1px solid var(--border);border-radius:var(--radius-sm);padding:14px 16px;margin-bottom:16px;">
                <div style="font-size:12px;font-weight:700;color:var(--primary-strong);margin-bottom:8px;">${t('shareCreated')}</div>
                <div style="display:flex;gap:10px;align-items:flex-start;">
                    <div id="share-qr-box" style="flex-shrink:0;background:#fff;border-radius:10px;padding:6px;min-width:96px;min-height:96px;display:flex;align-items:center;justify-content:center;">
                        <span style="color:var(--text-faint);font-size:10px;">${t('shareQrLoading')}</span>
                    </div>
                    <div style="flex:1;min-width:0;">
                        <div style="font-size:11px;word-break:break-all;color:var(--text-sec);background:var(--bg-subtle);border-radius:8px;padding:8px 10px;margin-bottom:8px;">${escapeHtml(url)}</div>
                        <div style="display:flex;gap:8px;">
                            <button class="btn btn-primary" style="padding:5px 14px;font-size:11px;" onclick="ShareLinkModule.copyUrl('${escapeHtml(url)}')">${t('shareCopy')}</button>
                            ${hasPassword ? `<span style="font-size:10px;color:var(--text-muted);align-self:center;">${t('sharePwNote')}</span>` : ''}
                        </div>
                    </div>
                </div>
            </div>
        `;
        if (window.AppIcons) AppIcons.renderAll(box);
        this.renderQr(url);
    },

    copyUrl(url) {
        navigator.clipboard?.writeText(url).then(
            () => toast(t('shareCopied')),
            () => toast(t('shareCopyFailed'))
        );
    },

    /** 懒加载 CDN 二维码库；离线或加载失败时保持占位提示 */
    async renderQr(url) {
        const box = document.getElementById('share-qr-box');
        if (!box) return;
        try {
            if (typeof window.qrcode !== 'function') {
                await new Promise((resolve, reject) => {
                    const s = document.createElement('script');
                    s.src = 'https://cdn.jsdelivr.net/npm/qrcode-generator@1.4.4/qrcode.min.js';
                    s.onload = resolve;
                    s.onerror = reject;
                    document.head.appendChild(s);
                });
            }
            if (typeof window.qrcode !== 'function') throw new Error('qrcode lib unavailable');
            const qr = window.qrcode(0, 'M');
            qr.addData(url);
            qr.make();
            box.innerHTML = qr.createSvgTag({ cellSize: 3, margin: 1 });
            box.querySelector('svg')?.setAttribute('width', '84');
            box.querySelector('svg')?.setAttribute('height', '84');
        } catch (e) {
            box.innerHTML = `<span style="color:var(--text-faint);font-size:10px;padding:8px;text-align:center;">${t('shareQrOffline')}</span>`;
        }
    },

    async refreshList() {
        const listEl = document.getElementById('share-links-list');
        if (!listEl) return;
        try {
            const result = await apiFetch('/api/share-links');
            const links = result.links || [];
            if (!links.length) {
                listEl.innerHTML = `<div style="color:var(--text-muted);font-size:12px;">${t('shareNoLinks')}</div>`;
                return;
            }
            const scopeName = { all: t('shareScopeAll'), food: t('shareScopeFood'), travel: t('shareScopeTravel') };
            listEl.innerHTML = links.map(l => {
                const url = `${location.origin}/share.html?token=${l.token}`;
                const created = (l.created_at || '').slice(0, 10);
                const expires = l.expires_at ? `${t('shareUntil')} ${(l.expires_at || '').slice(0, 10)}` : t('shareExpiryForever');
                return `
                    <div style="display:flex;align-items:center;gap:8px;padding:9px 10px;margin-bottom:8px;border-radius:10px;background:var(--bg-elevated);border:1px solid var(--border);">
                        <div style="flex:1;min-width:0;">
                            <div style="font-size:12px;font-weight:600;">
                                ${escapeHtml(scopeName[l.mode_filter] || l.mode_filter)}${l.high_score_only ? ' · 4分以上' : ''}${l.has_password ? ' · 需密码' : ''}
                            </div>
                            <div style="font-size:10px;color:var(--text-muted);">${created} · ${escapeHtml(expires)}</div>
                        </div>
                        <button class="btn btn-ghost" style="padding:3px 10px;font-size:11px;" aria-label="${t('shareCopy')}" onclick="ShareLinkModule.copyUrl('${escapeHtml(url)}')">${t('shareCopy')}</button>
                        <button class="btn btn-ghost" style="padding:3px 10px;font-size:11px;color:var(--danger);" onclick="ShareLinkModule.revoke('${escapeHtml(l.token)}')">${t('shareRevoke')}</button>
                    </div>
                `;
            }).join('');
        } catch (e) {
            // 未登录：在列表区给出登录引导，而不是裸露后端的“未认证”文案
            if (e.requiresLogin) {
                listEl.innerHTML = `<div style="color:var(--text-muted);font-size:12px;line-height:1.8;">${escapeHtml(t('loginRequired'))}<br><button type="button" class="btn btn-sm btn-primary" style="margin-top:6px" onclick="ShareLinkModule.close();openModal('auth')">${escapeHtml(t('loginRequiredAction'))}</button></div>`;
                return;
            }
            listEl.innerHTML = `<div style="color:var(--danger);font-size:12px;">${escapeHtml(e.message || '')}</div>`;
        }
    },

    async revoke(token) {
        try {
            await apiFetch(`/api/share-links/${token}`, { method: 'DELETE' });
            toast(t('shareRevoked'));
            this.refreshList();
        } catch (e) {
            toast(e.message);
        }
    }
};

window.ShareLinkModule = ShareLinkModule;
