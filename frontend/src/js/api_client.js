/**
 * 集中化 API 連線客戶端 (Single API Client)
 * 預設同源模式 (LOGISTICS_API_BASE = '')；跨源部署時可由全域設定覆寫 Base URL。
 */
(function (global) {
  'use strict';

  function normalizeBase(raw) {
    if (typeof raw !== 'string') return '';
    return raw.trim().replace(/\/+$/, '');
  }

  function getApiBase() {
    if (typeof global.LOGISTICS_API_BASE === 'string' && global.LOGISTICS_API_BASE.trim() !== '') {
      return normalizeBase(global.LOGISTICS_API_BASE);
    }
    return '';
  }

  function setApiBase(baseUrl) {
    global.LOGISTICS_API_BASE = normalizeBase(baseUrl);
    return global.LOGISTICS_API_BASE;
  }

  function apiUrl(path) {
    if (typeof path !== 'string') return '';
    if (/^https?:\/\//i.test(path)) return path;
    const normalizedPath = path.startsWith('/') ? path : '/' + path;
    return getApiBase() + normalizedPath;
  }

  function apiFetch(path, options) {
    return global.fetch(apiUrl(path), options);
  }

  global.LogisticsApi = {
    getApiBase,
    setApiBase,
    apiUrl,
    apiFetch,
  };
  global.apiUrl = apiUrl;
  global.apiFetch = apiFetch;

  if (global.document) {
    global.document.addEventListener('DOMContentLoaded', function () {
      if (!getApiBase()) return;
      global.document.querySelectorAll('a[href^="/api/"]').forEach(function (a) {
        const rawHref = a.getAttribute('href');
        if (rawHref) a.setAttribute('href', apiUrl(rawHref));
      });
    });
  }
})(window);
