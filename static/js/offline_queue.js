/* offline_queue.js - queue-and-retry wrapper for scan-triggered fetch() calls
 * that fail due to a network interruption. Loaded before ui.js.
 *
 * Contract: queuedFetch(url, options, meta) behaves exactly like fetch() when
 * the network is up (resolves to the real Response, HTTP error statuses like
 * 409/400 included - those are legitimate app-level responses, not queued).
 * It only queues on an actual network failure (fetch() throwing, or
 * navigator.onLine === false) - in that case it throws an OfflineQueuedError
 * instead of resolving, so callers can tell "the server said no" apart from
 * "this never reached the server yet."
 *
 * Only wire in an endpoint here if a retried duplicate POST is safe - see the
 * call sites in ui.js/checkout for the specific reasoning per endpoint
 * (checkout retries are restricted to serialized tools by the server).
 *
 * Two ways a queued item resolves:
 * - Same tab, still open: the in-memory callback registered at enqueue time
 *   fires with the real response once the retry succeeds, so the UI updates
 *   normally (e.g. the cart row actually gets added).
 * - Tab was reloaded/reopened: only the persisted (url, options) survive -
 *   no callback to call. Checkout results are sent to the open cart by event.
 */
(function () {
  var STORAGE_KEY = 'toolroom_offline_queue';
  var MAX_RETRIES = 5;
  var BASE_BACKOFF_MS = 2000;
  var pendingCallbacks = {}; // queue item id -> function(Response) - in-memory only, see module doc

  function OfflineQueuedError(message) {
    this.name = 'OfflineQueuedError';
    this.message = message;
    this.offlineQueued = true;
  }
  OfflineQueuedError.prototype = Object.create(Error.prototype);

  function loadQueue() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      var items = raw ? JSON.parse(raw) : [];
      return Array.isArray(items) ? items : [];
    } catch (err) {
      return [];
    }
  }

  function saveQueue(items) {
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(items));
      return true;
    } catch (err) {
      return false;
    }
  }

  function queueLength(url) {
    var items = loadQueue();
    return url ? items.filter(function (item) { return item.url === url; }).length : items.length;
  }

  function notifyQueueChanged(external) {
    document.dispatchEvent(new CustomEvent('offline-queue-changed', {
      detail: { length: queueLength(), external: Boolean(external) },
    }));
  }

  function isCheckoutScan(url) {
    return /^\/api\/v1\/checkout-sessions\/\d+\/items\/add$/.test(url);
  }

  function isLikelyNetworkError(err) {
    // fetch() rejects with a generic TypeError ("Failed to fetch" / "NetworkError...")
    // for DNS/connection failures - there's no more specific error type to check.
    return err instanceof TypeError || navigator.onLine === false;
  }

  /**
   * @param {string} url
   * @param {object} options - fetch() init object
   * @param {object} [meta]
   * @param {string} [meta.label] - short human label used in the "will retry" toast
   * @returns {Promise<Response>}
   */
  function queuedFetch(url, options, meta) {
    meta = meta || {};
    if (navigator.onLine === false) {
      return Promise.reject(enqueue(url, options, meta));
    }
    return fetch(url, options).catch(function (err) {
      if (!isLikelyNetworkError(err)) throw err;
      throw enqueue(url, options, meta);
    });
  }

  function enqueue(url, options, meta) {
    var id = 'q' + Date.now() + '-' + Math.random().toString(36).slice(2, 8);
    var item = {
      id: id,
      url: url,
      options: options,
      label: meta.label || 'a pending scan',
      queuedAt: Date.now(),
      attempts: 0,
    };
    var items = loadQueue();
    items.push(item);
    if (!saveQueue(items)) {
      var error = new Error('Scan not saved. Reconnect and check the cart or loan before trying again.');
      error.scanNotSaved = true;
      return error;
    }
    if (typeof meta.onSuccess === 'function') {
      pendingCallbacks[id] = meta.onSuccess;
    }
    notifyQueueChanged();
    if (typeof window.showToast === 'function') {
      window.showToast('Saved offline - ' + item.label + ' will sync when back online.', 'warning');
    }
    scheduleDrain(BASE_BACKOFF_MS);
    return new OfflineQueuedError('Queued for retry: ' + item.label);
  }

  var drainTimer = null;
  function scheduleDrain(delayMs) {
    if (drainTimer) return;
    drainTimer = setTimeout(function () {
      drainTimer = null;
      drainQueue();
    }, delayMs);
  }

  var draining = false;
  async function drainQueue() {
    if (draining) return;
    draining = true;
    try {
      if (navigator.locks && navigator.locks.request) {
        await navigator.locks.request(STORAGE_KEY, drainOnce);
      } else {
        await drainOnce();
      }
    } finally {
      draining = false;
    }
  }

  function notifyCheckoutResult(item, scan, response, data) {
    document.dispatchEvent(new CustomEvent('checkout-scan-settled', {
      detail: { url: item.url, scan: scan, ok: Boolean(response?.ok), data: data },
    }));
  }

  async function drainOnce() {
    if (navigator.onLine === false) return;
    var items = loadQueue();
    if (items.length === 0) return;

    var remaining = [];
    var syncedCount = 0;
    for (var i = 0; i < items.length; i++) {
      var item = items[i];
      var checkout = isCheckoutScan(item.url);
      var scan = null;
      try {
        var options = item.options;
        if (checkout) {
          scan = JSON.parse(options.body);
          options = { ...options, body: JSON.stringify({ ...scan, retry_serialized_only: true }) };
        }
        var res = await fetch(item.url, options);
        if (res.ok || (res.status >= 400 && res.status < 500 && res.status !== 429 && res.status !== 408)) {
          // Either it worked, or the server has a definitive (non-retryable)
          // answer for it now (e.g. the cart/session it targeted no longer
          // exists) - either way, stop retrying this item.
          var batch = item.url === '/api/v1/transactions/batch-return';
          var data = null;
          if (checkout || (batch && res.ok)) {
            data = await res.json().catch(function () { return {}; });
          }
          // A login page or truncated response is not proof that a write succeeded.
          if (res.ok && ((checkout && !data?.item_id) ||
              (batch && (!Array.isArray(data?.returned) || !Array.isArray(data?.skipped))))) {
            throw new Error('Missing scan confirmation');
          }
          var cb = pendingCallbacks[item.id];
          if (cb) {
            try { cb(res); } catch (cbErr) { /* UI callback errors shouldn't break draining the rest */ }
            delete pendingCallbacks[item.id];
          }
          if (checkout) notifyCheckoutResult(item, scan, res, data);
          if (res.ok && batch && data.skipped.length) {
            window.showToast?.(data.returned.length + ' returned, ' + data.skipped.length +
              ' skipped. Check Borrow & Return before retrying.', 'warning');
          } else if (res.ok) syncedCount++;
          else if (data?.code !== 'already_in_cart' && typeof window.showToast === 'function') {
            var next = res.status === 401 || res.status === 403
              ? 'Sign in with the original account and check the cart or loan.'
              : 'Check the cart or loan before scanning again.';
            window.showToast('Could not sync ' + item.label + '. ' + next, 'error');
          }
          continue;
        }
        throw new Error('Server error ' + res.status);
      } catch (err) {
        // Do not exhaust retries for an entire batch if the LAN drops mid-drain.
        if (navigator.onLine === false) {
          remaining.push(...items.slice(i));
          break;
        }
        item.attempts = (item.attempts || 0) + 1;
        if (item.attempts >= MAX_RETRIES) {
          // Give up on this one - drop it rather than retry forever, and
          // say so, since it's otherwise a silent data-loss point.
          delete pendingCallbacks[item.id];
          if (checkout) notifyCheckoutResult(item, scan, null, {});
          if (typeof window.showToast === 'function') {
            window.showToast('Could not sync ' + item.label + '. Check the cart or loan before scanning again.', 'error');
          }
          continue;
        }
        remaining.push(item);
      }
    }
    // Keep scans added while a request was in flight.
    var processed = new Set(items.map(function (item) { return item.id; }));
    saveQueue(remaining.concat(loadQueue().filter(function (item) {
      return !processed.has(item.id);
    })));
    notifyQueueChanged();
    if (syncedCount > 0 && typeof window.showToast === 'function') {
      window.showToast('Synced ' + syncedCount + ' pending scan' + (syncedCount === 1 ? '' : 's') + '.', 'success');
    }
    if (remaining.length > 0) {
      // Exponential-ish backoff shared across the whole queue, capped.
      var nextDelay = Math.min(BASE_BACKOFF_MS * Math.pow(2, Math.min.apply(null, remaining.map(function (r) { return r.attempts; }))), 60000);
      scheduleDrain(nextDelay);
    }
  }

  window.addEventListener('online', function () { drainQueue(); });
  window.addEventListener('storage', function (event) {
    if (event.key === STORAGE_KEY) notifyQueueChanged(true);
  });
  // Periodic safety net in case the 'online' event doesn't fire reliably
  // (some browsers/OS network-stack combinations are inconsistent about it).
  setInterval(function () { if (queueLength() > 0) drainQueue(); }, 20000);
  document.addEventListener('DOMContentLoaded', function () { if (queueLength() > 0) drainQueue(); });

  window.OfflineQueue = {
    queuedFetch: queuedFetch,
    isOfflineQueuedError: function (err) { return !!(err && err.offlineQueued); },
    getQueueLength: queueLength,
    drainNow: drainQueue,
  };
})();
