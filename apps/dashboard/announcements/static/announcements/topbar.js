/* Loaded right after the top bar's message carousel, before the theme starts its carousels: turns rotation off
   for shoppers whose browser asks for reduced motion. */
(function () {
  'use strict';
  if (!window.matchMedia || !window.matchMedia('(prefers-reduced-motion: reduce)').matches) { return; }
  var carousels = document.querySelectorAll('[data-announcement-carousel]');
  for (var i = 0; i < carousels.length; i++) {
    try {
      var options = JSON.parse(carousels[i].getAttribute('data-carousel-options') || '{}');
      options.autoplay = false;
      carousels[i].setAttribute('data-carousel-options', JSON.stringify(options));
    } catch (error) { /* leave the theme defaults */ }
  }
}());
