/**
 * 足迹 (Footprint) - 城市美食榜 (City Food Ranking)
 * 基于个人美食打卡足迹，按地区聚合统计：打卡数、平均评分、高分店数与当地最佳。
 */

const FoodRankModule = {

    /** 从 location 文本提取地区标签（取「·」前的第一段） */
    extractRegion(location) {
        if (!location) return '';
        return location.split('·')[0].trim() || location.trim();
    },

    /** 聚合美食足迹：地区 -> { count, ratings[], topShop } */
    aggregate() {
        const foods = (typeof state !== 'undefined' && state.records)
            ? state.records.filter(r => r.mode === 'food')
            : [];
        const regions = new Map();
        foods.forEach(r => {
            const region = this.extractRegion(r.location);
            if (!region) return;
            if (!regions.has(region)) {
                regions.set(region, { region, count: 0, ratingSum: 0, ratingCount: 0, highScore: 0, topShop: null, topThumb: null });
            }
            const item = regions.get(region);
            item.count += 1;
            if (r.rating) {
                item.ratingSum += Number(r.rating);
                item.ratingCount += 1;
                if (Number(r.rating) >= 4) item.highScore += 1;
                if (!item.topShop || Number(r.rating) > Number(item.topShop.rating)) {
                    item.topShop = { title: r.title, rating: r.rating, id: r.id };
                    item.topThumb = (r.images && r.images[0]) ? r.images[0] : null;
                }
            }
        });
        return Array.from(regions.values())
            .sort((a, b) => b.count - a.count || b.highScore - a.highScore);
    },

    render() {
        const data = this.aggregate();
        const container = document.getElementById('modal-body-food-rank');
        if (!container) return;

        if (!data.length) {
            container.innerHTML = `
                <div style="text-align:center;padding:40px 0;color:var(--text-muted);font-size:13px;">
                    🍜<br>${t('foodRankEmpty')}
                </div>`;
            return;
        }

        const medal = ['🥇', '🥈', '🥉'];
        container.innerHTML = data.slice(0, 20).map((item, i) => {
            const avg = item.ratingCount ? (item.ratingSum / item.ratingCount).toFixed(1) : null;
            const thumbHtml = item.topThumb
                ? `<img src="${resolveAssetUrl(item.topThumb, 'thumb')}" alt="" loading="lazy" decoding="async" style="width:52px;height:52px;border-radius:10px;object-fit:cover;" onerror="this.style.display='none'">`
                : `<div style="width:52px;height:52px;border-radius:10px;background:rgba(245,158,11,0.12);display:flex;align-items:center;justify-content:center;font-size:22px;">🏙️</div>`;
            return `
                <div style="display:flex;align-items:center;gap:14px;padding:12px;margin-bottom:10px;border-radius:var(--radius-sm);
                    background:var(--bg-elevated);border:1px solid ${i < 3 ? 'rgba(245,158,11,0.4)' : 'rgba(148,163,184,0.15)'};${i < 3 ? 'box-shadow:0 4px 18px rgba(245,158,11,0.08);' : ''}">
                    <div style="font-size:22px;width:32px;text-align:center;flex-shrink:0;">${medal[i] || (i + 1)}</div>
                    ${thumbHtml}
                    <div style="flex:1;min-width:0;">
                        <div style="display:flex;align-items:baseline;gap:8px;">
                            <span style="font-weight:800;font-size:15px;color:var(--text-pri);">${escapeHtml(item.region)}</span>
                            ${avg ? `<span style="font-size:12px;font-weight:700;color:#F59E0B;">⭐ ${avg}</span>` : ''}
                        </div>
                        <div style="font-size:11px;color:var(--text-muted);margin-top:3px;">
                            ${t('foodRankVisited', { count: item.count })}${item.highScore ? ` · ${t('foodRankHigh', { count: item.highScore })}` : ''}
                        </div>
                        ${item.topShop ? `
                            <div style="font-size:12px;color:var(--text-sec);margin-top:3px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">
                                ${t('foodRankBest')}: <b style="color:#F59E0B">${escapeHtml(item.topShop.title)}</b> ⭐${escapeHtml(String(item.topShop.rating))}
                            </div>` : ''}
                    </div>
                </div>`;
        }).join('');
    }
};

window.FoodRankModule = FoodRankModule;
