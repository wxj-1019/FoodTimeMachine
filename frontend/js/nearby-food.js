/**
 * 足迹 (Footprint) - 附近觅食引擎 (Nearby Food Explorer)
 * 基于当前位置（GPS WGS-84 → GCJ-02 转换，或地图中心）搜索附近餐厅，
 * 展示距离/评分/人均，支持一键记入美食足迹。
 */

const NearbyFood = {
    lat: null,
    lng: null,
    radius: 1000,
    keywords: '',
    page: 1,
    loading: false,
    pois: [],

    open() {
        let modal = document.getElementById('modal-nearby-food');
        if (!modal) {
            modal = document.createElement('div');
            modal.id = 'modal-nearby-food';
            modal.className = 'modal-overlay';
            document.body.appendChild(modal);
        }
        modal.innerHTML = this.renderShell();
        if (window.AppIcons) AppIcons.renderAll(modal);
        if (window.AppMotion) AppMotion.setDialogState(modal, true, { dismiss: () => this.close() });
        else modal.classList.add('active');
        // 首次打开自动定位；定位失败回退地图中心
        this.locate();
    },

    close() {
        const modal = document.getElementById('modal-nearby-food');
        if (window.AppMotion) AppMotion.setDialogState(modal, false);
        else modal?.classList.remove('active');
    },

    renderShell() {
        return `
            <div class="modal" style="max-width: 560px; max-height: 86vh; display: flex; flex-direction: column;">
                <div class="modal-header">
                    <div class="modal-title" style="display:flex;align-items:center;gap:8px">
                        <span data-icon="map-pin"></span>
                        <span>${t('nearbyTitle')}</span>
                    </div>
                    <button class="modal-close" aria-label="关闭" onclick="NearbyFood.close()">✕</button>
                </div>
                <div class="modal-body" style="padding: 16px 20px; overflow-y: auto; flex: 1;">
                    <!-- 定位与筛选控制条 -->
                    <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center; margin-bottom: 14px;">
                        <button class="btn btn-ghost" style="padding:6px 12px; font-size:12px;" onclick="NearbyFood.locate()" id="nearby-loc-btn">
                            ${t('nearbyRelocate')}
                        </button>
                        <select id="nearby-radius" class="form-select" style="width:auto; padding:6px 10px; font-size:12px;" onchange="NearbyFood.changeRadius()">
                            <option value="500">500m</option>
                            <option value="1000" selected>1km</option>
                            <option value="3000">3km</option>
                            <option value="5000">5km</option>
                        </select>
                        <input type="text" class="form-input" id="nearby-keywords" style="flex:1; min-width:120px; padding:6px 10px; font-size:12px;"
                            placeholder="${t('nearbyKeywordsPlaceholder')}"
                            onkeypress="if(event.key==='Enter')NearbyFood.search()">
                        <button class="btn btn-primary" style="padding:6px 14px; font-size:12px;" onclick="NearbyFood.search()">
                            ${t('nearbySearchBtn')}
                        </button>
                    </div>
                    <div id="nearby-status" style="font-size:12px; color: var(--text-muted); margin-bottom: 10px;"></div>
                    <div id="nearby-results"></div>
                </div>
            </div>
        `;
    },

    setStatus(msg) {
        const el = document.getElementById('nearby-status');
        if (el) el.innerHTML = msg;
    },

    /** GPS 定位（WGS-84 → GCJ-02），失败回退地图中心 */
    locate() {
        this.setStatus(`${t('nearbyLocating')}…`);
        if (!navigator.geolocation) {
            this.fallbackToMapCenter();
            return;
        }
        navigator.geolocation.getCurrentPosition(
            (pos) => {
                const converted = CoordTransform.wgs84ToGcj84(pos.coords.latitude, pos.coords.longitude);
                this.lat = converted.lat;
                this.lng = converted.lng;
                this.search();
            },
            () => {
                toast(t('nearbyLocateFailed'));
                this.fallbackToMapCenter();
            },
            { enableHighAccuracy: true, timeout: 8000 }
        );
    },

    /** 获取当前生效的 Leaflet 地图实例（主页面按需加载的引擎） */
    getActiveMap() {
        return window.leafletMapInstance || window.mapInstance || null;
    },

    /** 使用地图中心作为检索原点（瓦片即 GCJ-02，无需转换） */
    fallbackToMapCenter() {
        const map = this.getActiveMap();
        if (map) {
            const center = map.getCenter();
            this.lat = center.lat;
            this.lng = center.lng;
            this.setStatus(t('nearbyUseMapCenter'));
            this.search();
        } else {
            this.setStatus(t('nearbyNoLocation'));
        }
    },

    changeRadius() {
        const sel = document.getElementById('nearby-radius');
        this.radius = parseInt(sel.value, 10);
        this.search();
    },

    async search() {
        if (this.lat === null || this.loading) return;
        this.loading = true;
        this.page = 1;
        this.keywords = (document.getElementById('nearby-keywords')?.value || '').trim();
        this.setStatus(`${t('nearbySearching')}…`);
        try {
            const params = new URLSearchParams({
                lat: this.lat, lng: this.lng, radius: this.radius, page: 1
            });
            if (this.keywords) params.set('keywords', this.keywords);
            const result = await apiFetch(`/api/nearby-restaurants?${params}`);
            if (result.success) {
                this.pois = result.pois || [];
                this.renderResults();
                this.setStatus(`${t('nearbyFound', { count: this.pois.length })} · ${t('nearbyOrigin')}: ${this.lat.toFixed(4)}, ${this.lng.toFixed(4)}`);
            } else {
                this.pois = [];
                this.renderResults();
                this.setStatus(result.error || t('nearbyNone'));
            }
        } catch (e) {
            // 未登录：给出明确的登录引导，而不是裸露后端的“未认证”文案，也不能显示“附近暂无发现”（根本没搜）
            if (e.requiresLogin) {
                this.pois = [];
                const container = document.getElementById('nearby-results');
                if (container) {
                    container.innerHTML = `
                        <div style="text-align:center; padding: 40px 0; color: var(--text-muted); font-size: 13px; line-height: 1.8;">
                            <span data-icon="key"></span><br>${escapeHtml(t('loginRequired'))}<br>
                            <button type="button" class="btn btn-sm btn-primary" style="margin-top:12px" onclick="NearbyFood.close();openModal('auth')">${escapeHtml(t('loginRequiredAction'))}</button>
                        </div>`;
                    if (window.AppIcons) AppIcons.renderAll(container);
                }
                this.setStatus('');
            } else {
                this.setStatus(`${t('nearbyReqFailed')}: ${e.message}`);
            }
        } finally {
            this.loading = false;
        }
    },

    async loadMore() {
        if (this.lat === null || this.loading || !this.pois.length) return;
        this.loading = true;
        this.page += 1;
        try {
            const params = new URLSearchParams({
                lat: this.lat, lng: this.lng, radius: this.radius, page: this.page
            });
            if (this.keywords) params.set('keywords', this.keywords);
            const result = await apiFetch(`/api/nearby-restaurants?${params}`);
            if (result.success && (result.pois || []).length) {
                const existing = new Set(this.pois.map(p => p.name + p.address));
                this.pois.push(...result.pois.filter(p => !existing.has(p.name + p.address)));
                this.renderResults();
            } else {
                toast(t('nearbyNoMore'));
                this.page -= 1;
            }
        } catch (e) {
            this.page -= 1;
        } finally {
            this.loading = false;
        }
    },

    formatDistance(m) {
        if (m === null || m === undefined || isNaN(m)) return '';
        return m >= 1000 ? `${(m / 1000).toFixed(1)}km` : `${Math.round(m)}m`;
    },

    formatRating(rating) {
        if (rating === null || rating === undefined || isNaN(rating)) return '';
        return `★ ${Number(rating).toFixed(1)}`;
    },

    formatCost(cost) {
        if (cost === null || cost === undefined || isNaN(cost) || cost <= 0) return '';
        return `¥${Math.round(cost)}/${t('nearbyPerPerson')}`;
    },

    renderResults() {
        const container = document.getElementById('nearby-results');
        if (!container) return;
        if (!this.pois.length) {
            container.innerHTML = `
                <div style="text-align:center; padding: 40px 0; color: var(--text-muted); font-size: 13px;">
                    <span data-icon="utensils"></span><br>${t('nearbyNone')}
                </div>`;
            return;
        }
        container.innerHTML = this.pois.map((poi, i) => `
            <div style="display:flex; gap:12px; padding:12px; margin-bottom:10px; border-radius: var(--radius-sm);
                background: var(--bg-elevated); border: 1px solid rgba(245, 158, 11, 0.15); transition: border-color 0.2s;"
                onmouseover="this.style.borderColor='rgba(245,158,11,0.5)'" onmouseout="this.style.borderColor='rgba(245,158,11,0.15)'">
                ${poi.photo ? `
                    <div style="width:64px; height:64px; border-radius:10px; flex-shrink:0; overflow:hidden;">
                        <img src="${poi.photo}" alt="" style="width:100%; height:100%; object-fit:cover;"
                            onerror="this.parentElement.style.display='none'">
                    </div>` : `
                    <div style="width:64px; height:64px; border-radius:10px; flex-shrink:0; background:var(--primary-soft);
                        display:flex; align-items:center; justify-content:center; font-size:24px; color:var(--primary-strong);">★</div>`}
                <div style="flex:1; min-width:0;">
                    <div style="display:flex; justify-content:space-between; align-items:baseline; gap:8px;">
                        <div style="font-weight:700; font-size:14px; color: var(--text-pri); overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(poi.name)}</div>
                        <div style="font-size:11px; color:var(--primary-strong); white-space:nowrap;">${this.formatDistance(poi.distance)}</div>
                    </div>
                    <div style="font-size:11px; color: var(--text-muted); margin: 3px 0; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">
                        ${(poi.type || '').split(';').slice(0, 2).map(s => escapeHtml(s)).join(' · ')}
                    </div>
                    <div style="font-size:11px; color: var(--text-sec); margin-bottom: 6px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(poi.address || t('nearbyNoAddress'))}</div>
                    <div style="display:flex; gap:10px; align-items:center; flex-wrap:wrap;">
                        ${poi.rating ? `<span style="font-size:12px; font-weight:700; color:var(--primary-strong);">${this.formatRating(poi.rating)}</span>` : ''}
                        ${poi.avg_cost ? `<span style="font-size:11px; color: var(--text-muted);">${this.formatCost(poi.avg_cost)}</span>` : ''}
                        <span style="flex:1"></span>
                        <button class="btn btn-ghost" style="padding:3px 10px; font-size:11px;" onclick="NearbyFood.viewOnMap(${i})">${t('nearbyViewMap')}</button>
                        <button class="btn btn-primary" style="padding:3px 12px; font-size:11px;" onclick="NearbyFood.recordPoi(${i})">${t('nearbyRecordBtn')}</button>
                    </div>
                </div>
            </div>
        `).join('') + `
            <div style="text-align:center; padding: 8px 0 4px;">
                <button class="btn btn-ghost" style="font-size:12px; padding:6px 20px;" onclick="NearbyFood.loadMore()">${t('nearbyLoadMore')}</button>
            </div>
        `;
    },

    /** 在主地图查看该店位置 */
    async viewOnMap(i) {
        const poi = this.pois[i];
        if (!poi || poi.latitude === null) return;
        this.close();
        // 先展开主地图，让移动端有可用的地图容器。
        showMainMap();
        if (typeof window.ensureMainMapReady === 'function') {
            let ready = false;
            try {
                ready = await window.ensureMainMapReady();
            } catch (_) {
                ready = false;
            }
            if (!ready) return;
        }
        const map = window.leafletMapInstance;
        if (!map || typeof L === 'undefined') return;
        if (window.AppMotion?.reduced) map.setView([poi.latitude, poi.longitude], 15, { animate: false });
        else map.flyTo([poi.latitude, poi.longitude], 15, { duration: 1.2 });
        // 放置临时标记
        if (this._tempMarker) map.removeLayer(this._tempMarker);
        this._tempMarker = L.marker([poi.latitude, poi.longitude], {
            icon: L.divIcon({
                html: '<div style="width:14px;height:14px;border-radius:50%;background:var(--primary);border:3px solid #fff;box-shadow:0 2px 8px rgba(0,0,0,0.4);"></div>',
                className: '',
                iconSize: [20, 20]
            })
        }).addTo(map).bindPopup(`<b>${escapeHtml(poi.name)}</b><br>${escapeHtml(poi.address || '')}`);
        this._tempMarker.openPopup();
        toast(`${t('nearbyLocated')}: ${poi.name}`);
    },

    /** 一键记入美食足迹：预填添加记录弹窗 */
    recordPoi(i) {
        const poi = this.pois[i];
        if (!poi || poi.latitude === null) return;
        this.close();
        if (typeof switchMode === 'function') switchMode('food');
        if (typeof selectRecordType === 'function') selectRecordType('food');
        openModal('add');
        // 预填表单（title/location/rating/price + GCJ-02 坐标，与底图坐标系一致）
        const titleInput = document.getElementById('input-title');
        const locInput = document.getElementById('input-location');
        const dateInput = document.getElementById('input-date');
        const ratingInput = document.getElementById('input-rating');
        const priceInput = document.getElementById('input-price');
        if (titleInput) titleInput.value = poi.name;
        if (locInput) locInput.value = poi.address || poi.name;
        if (dateInput && !dateInput.value) dateInput.value = new Date().toISOString().split('T')[0];
        if (ratingInput && poi.rating) {
            const rounded = Math.round(Number(poi.rating));
            if ([1, 2, 3, 4, 5].includes(rounded)) ratingInput.value = String(rounded);
        }
        if (priceInput && poi.avg_cost) priceInput.value = String(Math.round(poi.avg_cost));
        window._lat = poi.latitude;
        window._lng = poi.longitude;
        toast(`${t('nearbyPrefilled')}: ${poi.name}`);
    }
};

window.NearbyFood = NearbyFood;
