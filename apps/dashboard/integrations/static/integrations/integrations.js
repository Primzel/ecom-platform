/* Storefront integrations: consent banner, consent-gated tags and e-commerce events. No dependencies. */
(function () {
  'use strict';
  var COOKIE = 'store_consent';
  var MAX_AGE = 180 * 24 * 3600;

  function readJson(id) {
    var el = document.getElementById(id);
    if (!el) { return null; }
    try { return JSON.parse(el.textContent); } catch (e) { return null; }
  }

  var config = readJson('integrations-config');
  if (!config) { return; }

  function readConsent() {
    if (!config.gated) { return {a: true, m: true}; }
    var match = document.cookie.match(/(?:^|;\s*)store_consent=([^;]*)/);
    if (!match) { return null; }
    var value;
    try { value = JSON.parse(decodeURIComponent(match[1])); } catch (e) { return null; }
    if (!value || value.v !== config.consentVersion) { return null; }
    return {a: value.a === true, m: value.m === true};
  }

  function writeConsent(c) {
    var value = encodeURIComponent(JSON.stringify({v: config.consentVersion, a: c.a, m: c.m}));
    document.cookie = COOKIE + '=' + value + ';path=/;max-age=' + MAX_AGE + ';SameSite=Lax' +
      (location.protocol === 'https:' ? ';Secure' : '');
  }

  function granted(c, category) {
    return category === 'necessary' || (category === 'analytics' && c.a) || (category === 'marketing' && c.m);
  }

  function activate(c) {
    if (typeof window.gtag === 'function') {
      window.gtag('consent', 'update', {
        analytics_storage: c.a ? 'granted' : 'denied', ad_storage: c.m ? 'granted' : 'denied',
        ad_user_data: c.m ? 'granted' : 'denied', ad_personalization: c.m ? 'granted' : 'denied'
      });
    }
    var nodes = document.querySelectorAll('script[type="text/plain"][data-consent]');
    Array.prototype.forEach.call(nodes, function (old) {
      if (!granted(c, old.getAttribute('data-consent'))) { return; }
      var s = document.createElement('script');
      Array.prototype.forEach.call(old.attributes, function (attr) {
        if (attr.name !== 'type' && attr.name !== 'data-consent' && attr.name !== 'nonce') {
          s.setAttribute(attr.name, attr.value);
        }
      });
      if (!old.hasAttribute('async')) { s.async = false; } // keep execution order for dependent scripts
      s.nonce = old.nonce; // browsers hide the nonce attribute; the property still holds it
      if (!old.src) { s.text = old.text; }
      old.parentNode.replaceChild(s, old);
    });
  }

  function ids(e) { return e.ecommerce.items.map(function (i) { return i.item_id; }); }

  var ADAPTERS = {
    ga4: function (e) { window.gtag('event', e.event, e.ecommerce); },
    meta_pixel: function (e) {
      var name = {view_item: 'ViewContent', add_to_cart: 'AddToCart', begin_checkout: 'InitiateCheckout',
                  purchase: 'Purchase'}[e.event];
      if (name && window.fbq) {
        window.fbq('track', name, {value: Number(e.ecommerce.value), currency: e.ecommerce.currency,
                                   content_ids: ids(e), content_type: 'product'});
      }
    },
    tiktok_pixel: function (e) {
      var name = {view_item: 'ViewContent', add_to_cart: 'AddToCart', begin_checkout: 'InitiateCheckout',
                  purchase: 'CompletePayment'}[e.event];
      if (name && window.ttq) {
        window.ttq.track(name, {value: Number(e.ecommerce.value), currency: e.ecommerce.currency,
          contents: e.ecommerce.items.map(function (i) {
            return {content_id: i.item_id, quantity: i.quantity, price: Number(i.price)};
          })});
      }
    }
  };

  var sent = false;
  function sendEvents(c) {
    if (sent) { return; }
    sent = true;
    var events = readJson('integrations-events') || [];
    window.dataLayer = window.dataLayer || [];
    events.forEach(function (e) {
      if (config.providers.gtm && granted(c, config.providers.gtm)) {
        window.dataLayer.push({ecommerce: null});
        window.dataLayer.push(e);
      }
      Object.keys(ADAPTERS).forEach(function (key) {
        if (config.providers[key] && granted(c, config.providers[key])) {
          try { ADAPTERS[key](e); } catch (err) { /* a vendor error must not break the page */ }
        }
      });
    });
  }

  function setup() {
    var banner = document.getElementById('integrations-consent');
    var reopen = document.querySelector('[data-consent-open]');
    var current = readConsent();
    if (current) {
      activate(current);
      sendEvents(current);
      if (reopen) { reopen.hidden = false; }
    } else if (banner) {
      banner.hidden = false;
    }
    if (!banner) { return; }

    function choose(choice) {
      var changing = current !== null;
      writeConsent(choice);
      if (changing) { location.reload(); return; } // scripts already running can't be unloaded
      current = choice;
      banner.hidden = true;
      if (reopen) { reopen.hidden = false; }
      activate(choice);
      sendEvents(choice);
    }

    if (reopen) {
      reopen.addEventListener('click', function () {
        banner.querySelector('input[name="analytics"]').checked = !!(current && current.a);
        banner.querySelector('input[name="marketing"]').checked = !!(current && current.m);
        banner.hidden = false;
        reopen.hidden = true;
      });
    }
    banner.addEventListener('click', function (event) {
      var action = event.target.getAttribute && event.target.getAttribute('data-consent-action');
      if (action === 'accept') { choose({a: true, m: true}); }
      else if (action === 'reject') { choose({a: false, m: false}); }
      else if (action === 'customise') {
        document.getElementById('integrations-consent-choices').hidden = false;
        banner.querySelector('[data-consent-action="save"]').hidden = false;
      } else if (action === 'save') {
        choose({a: banner.querySelector('input[name="analytics"]').checked,
                m: banner.querySelector('input[name="marketing"]').checked});
      }
    });
  }

  if (document.readyState === 'loading') { document.addEventListener('DOMContentLoaded', setup); } else { setup(); }
})();
