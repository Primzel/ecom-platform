/*
 * Swap an image whose file can't be loaded (for example, a deleted media file)
 * for the URL in its data-fallback-src attribute.
 *
 * It's an external script because the storefront CSP blocks inline handlers
 * such as onerror="...". Loaded in <head>, so the capturing listener is in
 * place before any <img> loads. It also covers images added later, such as
 * the quick view.
 */
(function (document) {
    'use strict';

    function useFallback(img) {
        var fallback = img.getAttribute('data-fallback-src');
        // Compare attributes, not img.src, so a failing fallback can't loop.
        if (fallback && img.getAttribute('src') !== fallback) {
            img.setAttribute('src', fallback);
            img.removeAttribute('srcset');
        }
    }

    document.addEventListener('error', function (event) {
        var target = event.target;
        if (target && target.tagName === 'IMG' && target.hasAttribute('data-fallback-src')) {
            useFallback(target);
        }
    }, true);

    // Images that had already failed before this script ran.
    function sweep() {
        var images = document.querySelectorAll('img[data-fallback-src]');
        for (var i = 0; i < images.length; i++) {
            if (images[i].complete && images[i].naturalWidth === 0) { useFallback(images[i]); }
        }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', sweep);
    } else {
        sweep();
    }
}(document));
