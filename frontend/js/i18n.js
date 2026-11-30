/**
 * 足迹 (Footprint) - 国际化与多语言配置模块 (i18n)
 */

const i18n = {
    zh: {
        // Header
        add: '+ 添加',
        guide: '使用指南',
        settings: '设置',
        
        // Hero
        badge: '记录旅行的每一刻',
        title: '用<span class="hero-gradient">食光机</span>记录<br>你的旅行',
        subtitle: '记录每一次旅行，探索世界的美好',
        startBtn: '开始记录',
        viewBtn: '查看记录',
        stat1: '旅行',
        stat2: '地点',
        stat3: '照片',
        
        // Features
        featuresTitle: '✨ 功能',
        recordsTitle: '📸 我的记录',
        
        // Empty
        emptyTitle: '开始你的记录之旅',
        emptyDesc: '记录生活中的美好瞬间，让回忆永不褪色',
        emptyBtn: '添加第一条记录',
        
        // Modal - Add
        addTitle: '添加记录',
        uploadTitle: '📷 添加照片',
        localUpload: '📁 本地上传',
        urlUpload: '🔗 链接添加',
        dragDrop: '拖拽图片或点击上传',
        fileSupport: '支持 JPG、PNG、GIF、WebP 格式',
        selectFile: '📁 选择文件',
        selectFolder: '📂 选择文件夹',
        album: '🖼️ 相册',
        camera: '📸 拍照',
        urlPlaceholder: '粘贴图片链接',
        batchPlaceholder: '每行一个图片链接',
        batchAdd: '批量添加',
        titlePlaceholder: '起个名字',
        descPlaceholder: '写下你的感受...',
        locationPlaceholder: '搜索地点',
        dateLabel: '📅 日期',
        cancel: '取消',
        save: '💾 保存',
        
        // Modal - Guide
        guideTitle: '使用指南',
        guideWelcome: '欢迎使用足迹',
        guideWelcomeDesc: '记录你的美好生活',
        guideUpload: '拖拽上传',
        guideUploadDesc: '支持批量、文件夹、URL链接上传',
        guideMap: '地图视图',
        guideMapDesc: '在地图上查看足迹',
        prevBtn: '上一步',
        nextBtn: '下一步',
        guideStartBtn: '开始使用',
        
        // Features - Travel
        exif: 'EXIF定位',
        footprintMap: '足迹地图',
        trackReplay: '轨迹回放',
        timeline: '时间线',
        stats: '统计报告',
        album: '旅行相册',
        badges: '成就徽章',
        weather: '天气',
        plan: '行程规划',
        cost: '费用',
        diary: '日记',
        checkin: '打卡',
        
        // Features - Food
        restaurant: '餐厅打卡',
        rating: '美食评分',
        foodAlbum: '美食相册',
        tags: '分类标签',
        foodMap: '美食地图',
        wishlist: '推荐清单',
        price: '价格记录',
        taste: '口味偏好',
        foodDiary: '美食日记',
        ingredients: '食材追踪',
        
        // Features - Love
        coupleDiary: '情侣日记',
        anniversary: '纪念日',
        coupleAlbum: '情侣相册',
        loveNotes: '爱情笔记',
        loveWishlist: '愿望清单',
        loveStats: '恋爱统计',
        datePlan: '约会计划',
        tasks: '情侣任务',
        loveMap: '爱情地图',
        daysTogether: '在一起',
        
        // Toast
        saveSuccess: '✅ 保存成功',
        deleteSuccess: '已删除',
        uploadSuccess: '✅ 图片已添加',
        batchSuccess: '✅ 已添加 {count} 张图片',
        enterTitle: '请输入标题',
        enterPhotos: '请上传照片',
        enterUrl: '请输入图片链接',
        enterValidUrl: '请输入有效的链接',
        noValidLinks: '未找到有效链接',
        
        // Months
        months: ['一月', '二月', '三月', '四月', '五月', '六月', '七月', '八月', '九月', '十月', '十一月', '十二月'],

        // Nearby Food Explorer 附近觅食
        nearbyBtn: '附近觅食',
        nearbyTitle: '附近觅食 · 探店雷达',
        nearbyRelocate: '重新定位',
        nearbyKeywordsPlaceholder: '想吃什么？如：火锅、日料…',
        nearbySearchBtn: '搜索',
        nearbyLocating: '正在获取定位',
        nearbyLocateFailed: '定位失败，已改用地图中心搜索',
        nearbyUseMapCenter: '已使用当前地图中心作为搜索原点',
        nearbyNoLocation: '无法获取位置，请先打开地图或允许定位权限',
        nearbySearching: '正在探索附近的美味',
        nearbyFound: '发现 {count} 家附近餐厅',
        nearbyOrigin: '原点',
        nearbyNone: '附近暂无发现，试试扩大半径或换个关键词',
        nearbyReqFailed: '请求失败',
        loginRequired: '登录后才能使用这个功能',
        loginRequiredAction: '去登录',
        discardTitle: '放弃未保存的内容？',
        discardMessage: '你填写的内容还没有保存，关闭后会丢失。',
        discardConfirm: '放弃',
        nearbyNoMore: '没有更多结果了',
        nearbyLoadMore: '加载更多',
        nearbyPerPerson: '人',
        nearbyNoAddress: '暂无地址信息',
        nearbyViewMap: '地图',
        nearbyRecordBtn: '记入足迹',
        nearbyLocated: '已定位到',
        nearbyPrefilled: '已预填，补照片后即可保存',

        // City Food Ranking 城市美食榜
        foodRankBtn: '城市美食榜',
        foodRankTitle: '🏆 城市美食榜',
        foodRankEmpty: '还没有美食打卡记录，去「附近觅食」探索并记录第一家吧',
        foodRankVisited: '打卡 {count} 次',
        foodRankHigh: '高分店 {count} 家',
        foodRankBest: '当地最佳',

        // Share Links 只读分享
        shareTitle: '只读分享',
        shareCreateNew: '创建新分享',
        shareScopeAll: '全部足迹',
        shareScopeFood: '仅美食',
        shareScopeTravel: '仅旅行',
        shareHighOnly: '只看高分(⭐≥4)',
        shareExpiryForever: '永久有效',
        shareDays: '天',
        sharePasswordPlaceholder: '访问密码（可选，≥4位）',
        shareCreateBtn: '生成链接',
        shareCreated: '分享链接已生成',
        shareCopy: '复制链接',
        shareCopied: '✅ 链接已复制',
        shareCopyFailed: '复制失败，请手动选择复制',
        sharePwNote: '已加密：好友需输入密码，图片访问同样受保护',
        shareQrLoading: '二维码生成中',
        shareQrOffline: '二维码需联网生成，可直接复制链接',
        shareMyLinks: '我的分享',
        shareLoading: '加载中...',
        shareNoLinks: '还没有分享链接，创建一个发给好友吧',
        shareUntil: '有效期至',
        shareRevoke: '撤销',
        shareRevoked: '已撤销该分享',
        shareCreateFailed: '创建失败'
    },
    en: {
        // Header
        add: '+ Add',
        guide: 'Guide',
        settings: 'Settings',
        
        // Hero
        badge: 'Record every moment of travel',
        title: 'Record your journey with<br><span class="hero-gradient">FoodTimeMachine</span>',
        subtitle: 'Record every trip, explore the beauty of the world',
        startBtn: 'Start Recording',
        viewBtn: 'View Records',
        stat1: 'Trips',
        stat2: 'Places',
        stat3: 'Photos',
        
        // Features
        featuresTitle: '✨ Features',
        recordsTitle: '📸 My Records',
        
        // Empty
        emptyTitle: 'Start Your Journey',
        emptyDesc: 'Record beautiful moments in life, keep memories alive',
        emptyBtn: 'Add First Record',
        
        // Modal - Add
        addTitle: 'Add Record',
        uploadTitle: '📷 Upload Photos',
        localUpload: '📁 Local Upload',
        urlUpload: '🔗 URL Link',
        dragDrop: 'Drag images or click to upload',
        fileSupport: 'Support JPG, PNG, GIF, WebP formats',
        selectFile: '📁 Select Files',
        selectFolder: '📂 Select Folder',
        album: '🖼️ Album',
        camera: '📸 Camera',
        urlPlaceholder: 'Paste image URL',
        batchPlaceholder: 'One image URL per line',
        batchAdd: 'Batch Add',
        titlePlaceholder: 'Give it a name',
        descPlaceholder: 'Write your feelings...',
        locationPlaceholder: 'Search location',
        dateLabel: '📅 Date',
        cancel: 'Cancel',
        save: '💾 Save',
        
        // Modal - Guide
        guideTitle: 'User Guide',
        guideWelcome: 'Welcome to Footprint',
        guideWelcomeDesc: 'Record your beautiful life',
        guideUpload: 'Drag & Drop',
        guideUploadDesc: 'Support batch, folder, URL upload',
        guideMap: 'Map View',
        guideMapDesc: 'View footprints on the map',
        prevBtn: 'Previous',
        nextBtn: 'Next',
        guideStartBtn: 'Get Started',
        
        // Features - Travel
        exif: 'EXIF Locate',
        footprintMap: 'Footprint Map',
        trackReplay: 'Track Replay',
        timeline: 'Timeline',
        stats: 'Statistics',
        album: 'Photo Album',
        badges: 'Badges',
        weather: 'Weather',
        plan: 'Itinerary',
        cost: 'Expenses',
        diary: 'Diary',
        checkin: 'Check-in',
        
        // Features - Food
        restaurant: 'Restaurant',
        rating: 'Rating',
        foodAlbum: 'Food Album',
        tags: 'Tags',
        foodMap: 'Food Map',
        wishlist: 'Wishlist',
        price: 'Price',
        taste: 'Taste',
        foodDiary: 'Food Diary',
        ingredients: 'Ingredients',
        
        // Features - Love
        coupleDiary: 'Couple Diary',
        anniversary: 'Anniversary',
        coupleAlbum: 'Couple Album',
        loveNotes: 'Love Notes',
        loveWishlist: 'Wishlist',
        loveStats: 'Love Stats',
        datePlan: 'Date Plan',
        tasks: 'Couple Tasks',
        loveMap: 'Love Map',
        daysTogether: 'Together',
        
        // Toast
        saveSuccess: '✅ Saved successfully',
        deleteSuccess: 'Deleted',
        uploadSuccess: '✅ Image added',
        batchSuccess: '✅ Added {count} images',
        enterTitle: 'Please enter a title',
        enterPhotos: 'Please upload photos',
        enterUrl: 'Please enter image URL',
        enterValidUrl: 'Please enter a valid URL',
        noValidLinks: 'No valid links found',
        
        // Months
        months: ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'],

        // Nearby Food Explorer
        nearbyBtn: 'Nearby Eats',
        nearbyTitle: 'Nearby Eats · Food Radar',
        nearbyRelocate: 'Relocate',
        nearbyKeywordsPlaceholder: 'Craving? e.g. hotpot, sushi…',
        nearbySearchBtn: 'Search',
        nearbyLocating: 'Getting location',
        nearbyLocateFailed: 'Location failed, using map center instead',
        nearbyUseMapCenter: 'Using current map center as origin',
        nearbyNoLocation: 'No location available, open the map or allow location access',
        nearbySearching: 'Exploring nearby restaurants',
        nearbyFound: 'Found {count} restaurants nearby',
        nearbyOrigin: 'Origin',
        nearbyNone: 'Nothing found nearby, try a larger radius or different keywords',
        nearbyReqFailed: 'Request failed',
        loginRequired: 'Sign in to use this feature',
        loginRequiredAction: 'Sign in',
        discardTitle: 'Discard unsaved changes?',
        discardMessage: 'You have unsaved content that will be lost if you close this.',
        discardConfirm: 'Discard',
        nearbyNoMore: 'No more results',
        nearbyLoadMore: 'Load more',
        nearbyPerPerson: 'pp',
        nearbyNoAddress: 'No address info',
        nearbyViewMap: 'Map',
        nearbyRecordBtn: 'Log it',
        nearbyLocated: 'Located at',
        nearbyPrefilled: 'Prefilled, add photos then save',

        // City Food Ranking
        foodRankBtn: 'Food Ranking',
        foodRankTitle: '🏆 City Food Ranking',
        foodRankEmpty: 'No food check-ins yet. Explore with Nearby Eats and log your first one!',
        foodRankVisited: '{count} visits',
        foodRankHigh: '{count} high-rated',
        foodRankBest: 'Top pick',

        // Share Links
        shareTitle: 'Read-only Share',
        shareCreateNew: 'Create a Share',
        shareScopeAll: 'All records',
        shareScopeFood: 'Food only',
        shareScopeTravel: 'Travel only',
        shareHighOnly: 'High-rated only (⭐≥4)',
        shareExpiryForever: 'Never expires',
        shareDays: 'days',
        sharePasswordPlaceholder: 'Password (optional, 4+ chars)',
        shareCreateBtn: 'Create link',
        shareCreated: 'Share link created',
        shareCopy: 'Copy link',
        shareCopied: '✅ Link copied',
        shareCopyFailed: 'Copy failed, please copy manually',
        sharePwNote: 'Protected: friends need the password, images too',
        shareQrLoading: 'Generating QR',
        shareQrOffline: 'QR needs network; copy the link instead',
        shareMyLinks: 'My Shares',
        shareLoading: 'Loading...',
        shareNoLinks: 'No shares yet — create one and send it to a friend',
        shareUntil: 'Valid until',
        shareRevoke: 'Revoke',
        shareRevoked: 'Share revoked',
        shareCreateFailed: 'Create failed'
    }
};

window.currentLang = (typeof localStorage !== 'undefined' && localStorage.getItem('lang')) || 'zh';

function t(key, params = {}) {
    const lang = window.currentLang || 'zh';
    let text = (typeof i18n !== 'undefined' && i18n[lang]?.[key]) || (typeof i18n !== 'undefined' && i18n.zh?.[key]) || key;
    Object.keys(params).forEach(k => {
        text = text.replace(`{${k}}`, params[k]);
    });
    return text;
}

if (typeof window !== 'undefined') {
    window.i18n = i18n;
    window.t = t;
}
