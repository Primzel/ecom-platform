/* "Copy" buttons next to a banner's slug (list and editor pages). */
(function ($) {
  'use strict';

  $(document).on('click', '[data-action=copy-slug]', function () {
    var $button = $(this);
    var $input = $button.closest('[data-copy-scope]').find('[data-role=slug]');
    var done = function () {
      var original = $button.data('label') || $button.text();
      $button.data('label', original).text($button.data('copiedText'));
      setTimeout(function () { $button.text(original); }, 1500);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText($input.val()).then(done);
    } else {
      $input.trigger('select');
      if (document.execCommand('copy')) { done(); }
    }
  });
})(jQuery);
