/**
 * 足迹 (Footprint) - 坐标系转换模块 (WGS-84 <-> GCJ-02)
 * GPS/EXIF 原始坐标为 WGS-84，高德地图瓦片与 POI 均为 GCJ-02 火星坐标系，
 * 混用会产生数百米偏移。本模块提供国标偏移算法的双向转换。
 * 算法为业界通用近似实现（非官方，误差约 1-2 米，足够展示用途）。
 */

const CoordTransform = {
    // 国测局加密常量
    _a: 6378245.0,
    _ee: 0.00669342162296594323,

    _outOfChina(lat, lng) {
        return lng < 72.004 || lng > 137.8347 || lat < 0.8293 || lat > 55.8271;
    },

    _transformLat(x, y) {
        let ret = -100.0 + 2.0 * x + 3.0 * y + 0.2 * y * y + 0.1 * x * y + 0.2 * Math.sqrt(Math.abs(x));
        ret += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
        ret += (20.0 * Math.sin(y * Math.PI) + 40.0 * Math.sin(y / 3.0 * Math.PI)) * 2.0 / 3.0;
        ret += (160.0 * Math.sin(y / 12.0 * Math.PI) + 320 * Math.sin(y * Math.PI / 30.0)) * 2.0 / 3.0;
        return ret;
    },

    _transformLng(x, y) {
        let ret = 300.0 + x + 2.0 * y + 0.1 * x * x + 0.1 * x * y + 0.1 * Math.sqrt(Math.abs(x));
        ret += (20.0 * Math.sin(6.0 * x * Math.PI) + 20.0 * Math.sin(2.0 * x * Math.PI)) * 2.0 / 3.0;
        ret += (20.0 * Math.sin(x * Math.PI) + 40.0 * Math.sin(x / 3.0 * Math.PI)) * 2.0 / 3.0;
        ret += (150.0 * Math.sin(x / 12.0 * Math.PI) + 300.0 * Math.sin(x / 30.0 * Math.PI)) * 2.0 / 3.0;
        return ret;
    },

    /** WGS-84 (GPS原始) -> GCJ-02 (高德/火星坐标) */
    wgs84ToGcj84(lat, lng) {
        if (this._outOfChina(lat, lng)) return { lat, lng };
        let dLat = this._transformLat(lng - 105.0, lat - 35.0);
        let dLng = this._transformLng(lng - 105.0, lat - 35.0);
        const radLat = lat / 180.0 * Math.PI;
        let magic = Math.sin(radLat);
        magic = 1 - this._ee * magic * magic;
        const sqrtMagic = Math.sqrt(magic);
        dLat = (dLat * 180.0) / ((this._a * (1 - this._ee)) / (magic * sqrtMagic) * Math.PI);
        dLng = (dLng * 180.0) / (this._a / sqrtMagic * Math.cos(radLat) * Math.PI);
        return { lat: lat + dLat, lng: lng + dLng };
    },

    /** GCJ-02 -> WGS-84 粗略逆变换（一次迭代逼近，误差米级） */
    gcj84ToWgs84(lat, lng) {
        if (this._outOfChina(lat, lng)) return { lat, lng };
        const gcj = this.wgs84ToGcj84(lat, lng);
        const dLat = gcj.lat - lat;
        const dLng = gcj.lng - lng;
        return { lat: lat - dLat, lng: lng - dLng };
    }
};

window.CoordTransform = CoordTransform;
