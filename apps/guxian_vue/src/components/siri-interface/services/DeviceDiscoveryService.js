/**
 * DeviceDiscoveryService.js
 * 浏览器端设备自动发现服务 - 三重保险策略
 * M02: localStorage缓存 → mDNS探测 → LAN扫描
 */

const CACHE_KEY = 'device_discovery_cache';
const CACHE_TTL = 5 * 60 * 1000; // 5分钟
const DEFAULT_PORTS = [8080, 8443, 3000, 5000, 7860];
const MDNS_HOSTNAMES = [
  'raspberrypi.local',
  'multimodal-system.local',
  'smart-hub.local',
  'rockchip.local',
];

class DeviceDiscoveryService {
  constructor() {
    this.discoveredDevices = [];
    this.isScanning = false;
    this.listeners = [];
  }

  // ─── 策略一：localStorage 缓存 ───────────────────────────────────────────

  _loadCache() {
    try {
      const raw = localStorage.getItem(CACHE_KEY);
      if (!raw) return null;
      const { devices, timestamp } = JSON.parse(raw);
      if (Date.now() - timestamp > CACHE_TTL) {
        localStorage.removeItem(CACHE_KEY);
        return null;
      }
      return devices;
    } catch {
      return null;
    }
  }

  _saveCache(devices) {
    try {
      localStorage.setItem(
        CACHE_KEY,
        JSON.stringify({ devices, timestamp: Date.now() })
      );
    } catch {
      // 存储失败时静默忽略
    }
  }

  _clearCache() {
    localStorage.removeItem(CACHE_KEY);
  }

  // ─── 策略二：mDNS / .local 主机名探测 ────────────────────────────────────

  async _probeMdns(timeoutMs = 2000) {
    const results = [];
    const probes = MDNS_HOSTNAMES.flatMap((host) =>
      DEFAULT_PORTS.map((port) =>
        this._probeEndpoint(`http://${host}:${port}`, timeoutMs).then((ok) =>
          ok ? { host, port, url: `http://${host}:${port}`, source: 'mdns' } : null
        )
      )
    );
    const settled = await Promise.allSettled(probes);
    settled.forEach(({ status, value }) => {
      if (status === 'fulfilled' && value) results.push(value);
    });
    return results;
  }

  // ─── 策略三：LAN 子网扫描 ─────────────────────────────────────────────────

  _detectSubnet() {
    // 尝试从当前页面 URL 推断子网；回退到 192.168.1
    const { hostname } = window.location;
    const parts = hostname.split('.');
    if (parts.length === 4 && parts.every((p) => !isNaN(p))) {
      return parts.slice(0, 3).join('.');
    }
    return '192.168.1';
  }

  async _scanLan(subnet, timeoutMs = 1500, concurrency = 30) {
    const results = [];
    const hosts = Array.from({ length: 254 }, (_, i) => `${subnet}.${i + 1}`);

    // 分批并发扫描
    for (let i = 0; i < hosts.length; i += concurrency) {
      const batch = hosts.slice(i, i + concurrency);
      const probes = batch.flatMap((host) =>
        DEFAULT_PORTS.map((port) =>
          this._probeEndpoint(`http://${host}:${port}`, timeoutMs).then((ok) =>
            ok ? { host, port, url: `http://${host}:${port}`, source: 'lan' } : null
          )
        )
      );
      const settled = await Promise.allSettled(probes);
      settled.forEach(({ status, value }) => {
        if (status === 'fulfilled' && value) results.push(value);
      });
      this._notify({ type: 'progress', scanned: i + batch.length, total: hosts.length });
    }
    return results;
  }

  // ─── HTTP 探测 ────────────────────────────────────────────────────────────

  async _probeEndpoint(url, timeoutMs = 2000) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const res = await fetch(`${url}/api/ping`, {
        method: 'GET',
        signal: controller.signal,
        mode: 'cors',
        cache: 'no-store',
      });
      return res.ok;
    } catch {
      return false;
    } finally {
      clearTimeout(timer);
    }
  }

  // ─── 主入口 ───────────────────────────────────────────────────────────────

  /**
   * 发现设备（三重保险）
   * @param {Object} options
   * @param {boolean} options.forceRefresh - 忽略缓存强制重新发现
   * @param {boolean} options.lanScan      - 是否启用 LAN 扫描（耗时较长）
   * @returns {Promise<Array>} 发现的设备列表
   */
  async discover({ forceRefresh = false, lanScan = true } = {}) {
    if (this.isScanning) {
      return this.discoveredDevices;
    }
    this.isScanning = true;
    this._notify({ type: 'start' });

    try {
      // 策略一：缓存
      if (!forceRefresh) {
        const cached = this._loadCache();
        if (cached && cached.length > 0) {
          this.discoveredDevices = cached;
          this._notify({ type: 'done', devices: cached, source: 'cache' });
          return cached;
        }
      }

      // 策略二：mDNS
      this._notify({ type: 'phase', phase: 'mdns' });
      const mdnsDevices = await this._probeMdns();
      if (mdnsDevices.length > 0) {
        this.discoveredDevices = mdnsDevices;
        this._saveCache(mdnsDevices);
        this._notify({ type: 'done', devices: mdnsDevices, source: 'mdns' });
        return mdnsDevices;
      }

      // 策略三：LAN 扫描
      if (lanScan) {
        this._notify({ type: 'phase', phase: 'lan' });
        const subnet = this._detectSubnet();
        const lanDevices = await this._scanLan(subnet);
        this.discoveredDevices = lanDevices;
        if (lanDevices.length > 0) this._saveCache(lanDevices);
        this._notify({ type: 'done', devices: lanDevices, source: 'lan' });
        return lanDevices;
      }

      this._notify({ type: 'done', devices: [], source: 'none' });
      return [];
    } finally {
      this.isScanning = false;
    }
  }

  /**
   * 手动添加设备（并写入缓存）
   */
  addDevice(device) {
    const exists = this.discoveredDevices.some((d) => d.url === device.url);
    if (!exists) {
      this.discoveredDevices.push({ ...device, source: 'manual' });
      this._saveCache(this.discoveredDevices);
      this._notify({ type: 'device_added', device });
    }
  }

  /**
   * 移除设备
   */
  removeDevice(url) {
    this.discoveredDevices = this.discoveredDevices.filter((d) => d.url !== url);
    this._saveCache(this.discoveredDevices);
    this._notify({ type: 'device_removed', url });
  }

  // ─── 事件监听 ─────────────────────────────────────────────────────────────

  on(listener) {
    this.listeners.push(listener);
    return () => {
      this.listeners = this.listeners.filter((l) => l !== listener);
    };
  }

  _notify(event) {
    this.listeners.forEach((l) => {
      try {
        l(event);
      } catch {
        // 忽略监听器异常
      }
    });
  }
}

// 单例导出
const deviceDiscoveryService = new DeviceDiscoveryService();
export default deviceDiscoveryService;
export { DeviceDiscoveryService };
