/**
 * Rock5A 连接健康监控。
 *
 * 该类只观察并复用 Rock5aDeviceSession，绝不自行创建 8770 WebSocket。
 * 心跳、退避重连和设备切换均由共享会话统一负责，避免 Orb、手势和语音
 * 各自建立控制连接后产生状态冲突。
 */

import {
  buildRock5aWsUrl,
  getRock5aDeviceSession,
} from '../../../services/rock5aDeviceSession.js';

export const CONNECTION_STATES = Object.freeze({
  OFFLINE: 'offline',
  CONNECTING: 'connecting',
  CONNECTED: 'connected',
  RECONNECTING: 'reconnecting',
});

function deviceFromTarget(target) {
  if (target && typeof target === 'object') return { ...target };
  if (typeof target !== 'string' || !target) {
    throw new Error('[ConnHealth] connect() 需要 Rock5A 设备或 WebSocket URL');
  }

  let parsed;
  try {
    parsed = new URL(target);
  } catch (_) {
    throw new Error('[ConnHealth] WebSocket URL 无效');
  }
  if (parsed.protocol !== 'ws:' && parsed.protocol !== 'wss:') {
    throw new Error('[ConnHealth] 仅支持 ws:// 或 wss:// URL');
  }

  const path = parsed.pathname && parsed.pathname !== '/' ? parsed.pathname : '';
  return {
    ip: parsed.hostname.replace(/^\[|\]$/g, ''),
    port: parsed.port ? Number(parsed.port) : 8770,
    secure: parsed.protocol === 'wss:',
    control_path: path,
    token: parsed.searchParams.get('token') || '',
  };
}

class ConnectionHealthMonitor {
  constructor(opts = {}) {
    this.opts = { ...opts };
    this._session = opts.session || getRock5aDeviceSession();
    this._owner = opts.owner || Symbol('connection-health-monitor');
    this.state = CONNECTION_STATES.OFFLINE;
    this.listeners = new Map();
    this.url = null;
    this.device = null;
    this._unsubscribers = [];
    this._lastMessageTs = 0;
    this._heartbeatTimedOut = false;
  }

  get ws() {
    return this._session.controlWs;
  }

  get status() {
    return this._session.getStatus();
  }

  get _reconnectAttempts() {
    return this.status.reconnectAttempt.control;
  }

  on(event, callback) {
    if (typeof callback !== 'function') return () => {};
    if (!this.listeners.has(event)) this.listeners.set(event, new Set());
    this.listeners.get(event).add(callback);
    return () => this.off(event, callback);
  }

  off(event, callback) {
    const callbacks = this.listeners.get(event);
    if (!callbacks) return;
    callbacks.delete(callback);
    if (callbacks.size === 0) this.listeners.delete(event);
  }

  emit(event, payload) {
    const callbacks = this.listeners.get(event);
    if (!callbacks) return;
    for (const callback of Array.from(callbacks)) {
      try {
        callback(payload);
      } catch (error) {
        console.error(`[ConnHealth] listener error on "${event}":`, error);
      }
    }
  }

  _setState(nextState) {
    if (this.state === nextState) return;
    const previous = this.state;
    this.state = nextState;
    this.emit('stateChange', { from: previous, to: nextState });
    if (nextState === CONNECTION_STATES.CONNECTED) {
      this.emit('connected', { url: this.url, status: this.status });
    } else if (previous === CONNECTION_STATES.CONNECTED) {
      this.emit('disconnected', { status: this.status });
    }
  }

  connect(target) {
    const device = deviceFromTarget(target || this.device);
    this.device = device;
    this.url = typeof target === 'string' ? target : buildRock5aWsUrl(device, 'control');
    this._subscribe();
    this._session.acquire(device, this._owner, { audio: false });
    this._handleStatus(this.status);
    return this.status;
  }

  disconnect() {
    this._unsubscribe();
    this._session.release(this._owner);
    this.device = null;
    this.url = null;
    this._heartbeatTimedOut = false;
    this._setState(CONNECTION_STATES.OFFLINE);
  }

  reconnect() {
    return this._session.reconnectNow('control');
  }

  send(data) {
    const payload = data && typeof data === 'object' ? JSON.stringify(data) : data;
    return this._session.sendControl(payload);
  }

  _subscribe() {
    this._unsubscribe();
    this._unsubscribers = [
      this._session.on('status', (status) => this._handleStatus(status)),
      this._session.on('message', (message) => {
        this._lastMessageTs = Date.now();
        this._heartbeatTimedOut = false;
        this.emit('message', message);
      }),
      this._session.on('pong', (message) => this.emit('pong', message)),
      this._session.on('error', (error) => this.emit('error', error)),
      this._session.on('reconnectScheduled', (event) => this.emit('reconnectScheduled', event)),
      this._session.on('reconnectGiveUp', (event) => this.emit('reconnectGiveUp', event)),
      this._session.on('authorizationRequired', (event) => {
        this.emit('authorizationRequired', event);
      }),
    ];
  }

  _unsubscribe() {
    for (const unsubscribe of this._unsubscribers) unsubscribe();
    this._unsubscribers = [];
  }

  _handleStatus(status) {
    const nextState = Object.values(CONNECTION_STATES).includes(status.control)
      ? status.control
      : CONNECTION_STATES.OFFLINE;
    this._setState(nextState);
    this.emit('status', status);

    const timedOut = status.control === CONNECTION_STATES.CONNECTED
      && status.freshness.control.lastFrameAt > 0
      && !status.freshness.control.fresh;
    if (timedOut && !this._heartbeatTimedOut) {
      this._heartbeatTimedOut = true;
      this.emit('heartbeatTimeout', {
        lastMessageTs: this._lastMessageTs,
        ageMs: status.freshness.control.ageMs,
      });
    } else if (!timedOut) {
      this._heartbeatTimedOut = false;
    }
  }

  getState() {
    return this.state;
  }

  isConnected() {
    return this.state === CONNECTION_STATES.CONNECTED;
  }

  getLastMessageAge() {
    const ageMs = this.status.freshness.control.ageMs;
    return Number.isFinite(ageMs) ? ageMs : Infinity;
  }
}

const connectionHealthMonitor = new ConnectionHealthMonitor();
export default connectionHealthMonitor;
export { ConnectionHealthMonitor, deviceFromTarget };
