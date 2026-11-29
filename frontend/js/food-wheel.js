/**
 * 足迹 (Footprint) - “今天吃什么” 寻味轮盘 (Food Decision Wheel)
 * 解决情侣/单人出行世纪难题，基于已打卡足迹与经典菜系随机摇号，搭配礼花动效。
 */

const FoodWheel = {
    defaultCuisines: [
        { name: '热辣火锅', desc: '红汤沸腾，毛肚鸭肠七上八下' },
        { name: '精致日料', desc: '刺身厚切，鳗鱼饭与炙烤寿司' },
        { name: '炭火烤肉', desc: '滋滋作响，生菜包肉大快朵颐' },
        { name: '川湘小馆', desc: '麻辣下饭，干锅辣子鸡香气扑鼻' },
        { name: '咖啡甜品', desc: '巴斯克蛋糕与拿铁的惬意下午' },
        { name: '潮汕牛肉', desc: '鲜切吊龙，沙茶酱与牛骨清汤' },
        { name: '地道面食', desc: '热气腾腾，劲道爽滑的大碗面' },
        { name: '粤式早茶', desc: '水晶虾饺皇、豉汁蒸排骨' },
        { name: '披萨意面', desc: '拉丝芝士与意式浓郁肉酱' },
        { name: '减脂轻食', desc: '羽衣甘蓝、慢烤鸡胸与油醋汁' }
    ],

    quickPicks: ['麻辣烫', '螺蛳粉', '汉堡炸鸡', '烤冷面', '老火锅', '羊肉泡馍', '黄焖鸡', '兰州拉面', '日式寿喜烧', '酸菜鱼'],

    isSpinning: false,

    // 读取用户本地保存的自定义美味
    getCustomFoods() {
        try {
            return JSON.parse(localStorage.getItem('footprint_custom_foods') || '[]');
        } catch {
            return [];
        }
    },

    saveCustomFoods(list) {
        localStorage.setItem('footprint_custom_foods', JSON.stringify(list));
    },

    addCustomFood(name, desc) {
        if (!name || !name.trim()) return;
        const list = this.getCustomFoods();
        const trimmed = name.trim();
        if (list.some(item => (typeof item === 'string' ? item : item.name) === trimmed)) {
            toast('已经在候选池里了');
            return;
        }
        list.push({
            name: trimmed,
            desc: desc ? desc.trim() : '自己加入的候选',
            isCustom: true
        });
        this.saveCustomFoods(list);
        toast(`已将「${trimmed}」加入候选池`);
        this.open();
    },

    addFromInput() {
        const input = document.getElementById('food-custom-input');
        if (!input) return;
        const val = input.value.trim();
        if (!val) {
            toast('请输入你想吃的美食名称');
            return;
        }
        this.addCustomFood(val);
    },

    removeCustomFood(index) {
        const list = this.getCustomFoods();
        if (index >= 0 && index < list.length) {
            const removed = list.splice(index, 1);
            this.saveCustomFoods(list);
            const itemName = removed[0].name || removed[0];
            toast(`已从轮盘移除「${itemName}」`);
            this.open();
        }
    },

    // 获取当前候选名单（优先结合用户自定义美味 + 真实录入的美食记录 + 经典菜系兜底）
    getCandidates() {
        const records = (typeof state !== 'undefined' && state.records) ? state.records : [];
        const foodRecords = records.filter(r => r.mode === 'food');

        const candidates = [];

        // 1. 用户自定义添加的专属美味（最高优先级）
        const customFoods = this.getCustomFoods();
        customFoods.forEach((c, idx) => {
            const name = typeof c === 'string' ? c : c.name;
            const desc = typeof c === 'string' ? '自己加入的候选' : (c.desc || '自己加入的候选');
            candidates.push({
                name: name,
                rawName: name,
                desc: desc,
                isCustom: true,
                customIndex: idx
            });
        });

        // 2. 如果用户有探店打卡记录，融合进转盘
        foodRecords.forEach(r => {
            if (!candidates.some(item => item.name.includes(r.title))) {
                candidates.push({
                    name: r.title,
                    desc: `${r.location || '已打卡探店'} · ${r.rating ? '评分 ' + r.rating : '推荐'}`,
                    id: r.id,
                    isRecord: true
                });
            }
        });

        // 3. 融合经典菜系保证选项丰富度
        this.defaultCuisines.forEach(c => {
            if (!candidates.some(item => item.name.includes(c.name))) {
                candidates.push(c);
            }
        });

        return candidates.slice(0, 24);
    },

    // 候选名称来自用户输入与记录标题，写入 HTML 前必须转义
    esc(value) {
        return String(value == null ? '' : value).replace(/[&<>"']/g,
            char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[char]));
    },

    _markup() {
        const candidates = this.getCandidates();
        const customCount = candidates.filter(c => c.isCustom).length;
        const recordCount = candidates.filter(c => c.isRecord).length;
        const legend = [
            customCount ? `<span class="fw-legend"><i class="fw-dot"></i>自己加的 ${customCount}</span>` : '',
            recordCount ? `<span class="fw-legend"><i class="fw-dot"></i>打卡过 ${recordCount}</span>` : ''
        ].filter(Boolean).join('<span aria-hidden="true">·</span>');

        return `
            <div class="modal-header">
                <div class="fw-heading">
                    <div class="modal-title fw-title" id="food-wheel-title"><span data-icon="dices"></span><span>今天吃什么</span></div>
                    <div class="fw-subtitle">从你的美食记录和候选池里随机抽一个</div>
                </div>
                <button class="modal-close" aria-label="关闭" onclick="FoodWheel.close()">✕</button>
            </div>
            <div class="modal-body fw-body">
                <div class="fw-main">
                    <!-- 结果舞台：抽到的菜是主角 -->
                    <div id="wheel-display-card" class="fw-stage is-idle">
                        <div class="fw-stage-ornament"><span data-icon="dices" data-icon-class="fw-ornament-icon"></span></div>
                        <div class="fw-stage-kicker"></div>
                        <div id="wheel-result-name" class="fw-stage-name">还没想好</div>
                        <div id="wheel-result-desc" class="fw-stage-desc">点一下「随机选一个」，替你拿主意</div>
                    </div>
                    <div class="fw-actions">
                        <button id="btn-spin-wheel" class="btn btn-primary" onclick="FoodWheel.spin()">随机选一个</button>
                        <button class="btn btn-ghost" onclick="FoodWheel.close()">稍后再选</button>
                    </div>
                </div>
                <div class="fw-side">
                    <section class="fw-section">
                        <div class="fw-section-head">加一个候选</div>
                        <div class="fw-add-row">
                            <input type="text" id="food-custom-input" class="form-input" placeholder="想吃的餐厅或菜品" maxlength="30" autocomplete="off" onkeydown="if(event.key==='Enter')FoodWheel.addFromInput()">
                            <button type="button" class="btn btn-ghost" data-focus="input" onclick="FoodWheel.addFromInput()">加入</button>
                        </div>
                        <div class="fw-quick">
                            <span class="fw-quick-label">快捷加入</span>
                            <div class="fw-quick-list">${this.quickPicks.map(name => `<button type="button" class="fw-quick-item" data-quick="${name}" onclick="FoodWheel.addCustomFood('${name}')">${name}</button>`).join('')}</div>
                        </div>
                    </section>
                    <section class="fw-section">
                        <div class="fw-section-head">
                            <span>候选池 <small>${candidates.length} 项</small></span>
                            <small>${legend}</small>
                        </div>
                        <div class="fw-chips" role="list" aria-label="候选池">
                            ${candidates.map(c => `
                                <span class="fw-chip${c.isCustom ? ' is-custom' : ''}${c.isRecord ? ' is-record' : ''}" role="listitem" title="${this.esc(c.desc)}">
                                    ${c.isCustom || c.isRecord ? '<i class="fw-dot" aria-hidden="true"></i>' : ''}
                                    <span>${this.esc(c.name)}</span>
                                    ${c.isCustom ? `<button type="button" class="fw-chip-x" data-remove="${c.customIndex}" aria-label="移除 ${this.esc(c.name)}" onclick="FoodWheel.removeCustomFood(${c.customIndex})">×</button>` : ''}
                                </span>`).join('')}
                        </div>
                    </section>
                </div>
            </div>`;
    },

    // 弹窗外壳只创建一次：AppMotion 在打开时记住了 .modal 节点，整块重建会让键盘焦点圈定失效
    _shell() {
        let modal = document.getElementById('modal-food-wheel');
        if (!modal) {
            modal = document.createElement('div');
            modal.id = 'modal-food-wheel';
            modal.className = 'modal-overlay';
            modal.innerHTML = '<div class="modal fw-modal"></div>';
            document.body.appendChild(modal);
        }
        return modal;
    },

    _render(modal) {
        modal.firstElementChild.innerHTML = this._markup();
        if (window.AppIcons) AppIcons.renderAll(modal);
    },

    open() {
        this.stopSpin();
        const modal = this._shell();
        if (modal.classList.contains('active')) {
            // 已打开：只刷新内容，不重播入场动画，并把键盘焦点还给刚才操作的控件
            const active = document.activeElement;
            let refocus = null;
            if (modal.contains(active)) {
                if (active.id) refocus = () => document.getElementById(active.id);
                else if (active.dataset.focus === 'input') refocus = () => document.getElementById('food-custom-input');
                else if (active.dataset.quick) refocus = () => modal.querySelector(`.fw-quick-item[data-quick="${active.dataset.quick}"]`);
                else if (active.classList.contains('fw-chip-x')) refocus = () => modal.querySelector('.fw-chip-x') || document.getElementById('btn-spin-wheel');
            }
            this._render(modal);
            if (refocus) refocus().focus({ preventScroll: true });
            return;
        }
        this._render(modal);
        if (window.AppMotion) AppMotion.setDialogState(modal, true, { dismiss: () => this.close() });
        else modal.classList.add('active');
    },

    close() {
        const modal = document.getElementById('modal-food-wheel');
        this.stopSpin();
        if (window.AppMotion) AppMotion.setDialogState(modal, false);
        else modal?.classList.remove('active');
    },

    // 让菜名尽量排成一行：中文没有词边界，折行会断在词中间。按文本宽度与舞台宽度的一次测量
    // 算出 2px 一档的适配字号；小于 20px 的下限时不再缩小，交给自动折行
    fitName(nameEl) {
        const stage = nameEl.parentElement;
        if (!stage) return;
        const style = getComputedStyle(stage);
        const available = stage.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
        nameEl.style.removeProperty('font-size');
        nameEl.style.whiteSpace = 'nowrap';
        const base = parseFloat(getComputedStyle(nameEl).fontSize);
        const widthPerPx = (nameEl.scrollWidth + 1) / base;
        nameEl.style.whiteSpace = '';
        const fitted = Math.floor(available / widthPerPx / 2) * 2;
        if (fitted < base) nameEl.style.fontSize = `${Math.max(fitted, 20)}px`;
    },

    stopSpin() {
        clearTimeout(this.spinTimer);
        this.isSpinning = false;
    },

    spin() {
        if (this.isSpinning) return;
        const candidates = this.getCandidates();
        const displayCard = document.getElementById('wheel-display-card');
        const nameEl = document.getElementById('wheel-result-name');
        const descEl = document.getElementById('wheel-result-desc');
        const btn = document.getElementById('btn-spin-wheel');
        if (!candidates.length || !displayCard || !nameEl || !descEl || !btn) return;

        this.isSpinning = true;
        btn.disabled = true;
        btn.textContent = '正在挑选…';
        // 关掉菜名的过渡：滚动过程中字号不渐变，且计算样式在类名切换的同一帧内即时生效（fitName 依赖它测量）
        nameEl.style.setProperty('transition', 'none', 'important');
        displayCard.classList.remove('is-idle');
        displayCard.classList.add('is-rolling');
        displayCard.querySelector('.fw-stage-ornament')?.remove();
        // 滚动过程中不朗读，停稳后再播报结果
        nameEl.setAttribute('aria-live', 'off');

        const show = current => {
            nameEl.textContent = current.name;
            this.fitName(nameEl);
            descEl.textContent = current.desc;
        };

        let count = 0;
        const totalSpins = 10;
        let speed = 48;

        const rollStep = () => {
            const current = candidates[Math.floor(Math.random() * candidates.length)];
            show(current);

            count++;
            const reduced = window.AppMotion?.reduced;
            if (!reduced && count < totalSpins) {
                speed += 11;
                this.spinTimer = setTimeout(rollStep, speed);
            } else {
                // 停稳！
                this.isSpinning = false;
                btn.disabled = false;
                btn.textContent = '再选一次';
                displayCard.classList.remove('is-rolling');
                displayCard.classList.add('is-result');
                displayCard.querySelector('.fw-stage-kicker').textContent =
                    current.isCustom ? '你加的候选' : current.isRecord ? '打卡过的店' : '就吃这个';
                nameEl.setAttribute('aria-live', 'polite');

                if (!reduced) {
                    nameEl.animate([{ opacity: .2, transform: 'translateY(5px)' }, { opacity: 1, transform: 'none' }],
                        { duration: 320, easing: 'cubic-bezier(.22, 1, .36, 1)' });
                    displayCard.animate([{ transform: 'scale(.985)' }, { transform: 'scale(1)' }], { duration: 240, easing: 'ease-out' });
                    if (typeof confetti === 'function') {
                        confetti({
                            particleCount: 26,
                            spread: 55,
                            origin: { y: 0.6 },
                            colors: ['#B95D38', '#337767', '#A5752B', '#B85E6B']
                        });
                    }
                }
                toast(`今晚吃：${current.name}`);
            }
        };

        rollStep();
    }
};

window.FoodWheel = FoodWheel;
