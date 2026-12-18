/* Banners list: create (modal), rename (inline), delete. User content is only ever set with .text()/.val(). */
(function ($) {
  'use strict';

  $(function () {
    var $root = $('#banner-list');
    if (!$root.length) { return; }
    var strings = JSON.parse(document.getElementById('banner-list-strings').textContent);
    var csrf = $root.find('input[name=csrfmiddlewaretoken]').val();
    var $message = $root.find('[data-role=message]');

    function post(url, payload) {
      return $.ajax({
        url: url, method: 'POST', contentType: 'application/json', dataType: 'json',
        data: JSON.stringify(payload || {}), headers: {'X-CSRFToken': csrf}
      });
    }

    function firstError(xhr) {
      var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
      var keys = Object.keys(errors);
      return keys.length ? errors[keys[0]][0] : strings.failed;
    }

    function showError(xhr) { $message.text(firstError(xhr)).removeClass('d-none'); }

    function format(template, values) {
      return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
    }

    var $createForm = $root.find('[data-role=create-form]');
    $('#new-banner-modal').on('shown.bs.modal', function () { $('#new-banner-input').trigger('focus'); });
    $createForm.on('submit', function (event) {
      event.preventDefault();
      var $input = $createForm.find('[name=title]');
      $input.removeClass('is-invalid');
      post($root.data('createUrl'), {title: $.trim($input.val())})
        .done(function (data) { window.location.href = data.url; })
        .fail(function (xhr) {
          $input.addClass('is-invalid');
          $createForm.find('[data-error-for=title]').text(firstError(xhr));
        });
    });

    $root.on('click', '.banner-card [data-action]', function () {
      var $card = $(this).closest('.banner-card');
      var action = $(this).data('action');
      if (action === 'rename') {
        $card.find('[data-role=title]').addClass('d-none');
        $card.find('[data-role=rename-form]').removeClass('d-none').find('input').trigger('focus').trigger('select');
      } else if (action === 'cancel-rename') {
        $card.find('[data-role=rename-form]').addClass('d-none');
        $card.find('[data-role=title]').removeClass('d-none');
      } else if (action === 'delete') {
        var values = {title: $card.data('title'), count: $card.data('count'), placement: $card.data('placement')};
        var template = values.placement ? strings.confirmDeletePlaced : strings.confirmDelete;
        if (window.confirm(format(template, values))) {
          post($card.data('deleteUrl')).done(function () { window.location.reload(); }).fail(showError);
        }
      }
    });

    $root.on('submit', '[data-role=rename-form]', function (event) {
      event.preventDefault();
      var $card = $(this).closest('.banner-card');
      post($card.data('updateUrl'), {title: $.trim($(this).find('[name=title]').val())})
        .done(function () { window.location.reload(); }).fail(showError);
    });

    $root.on('keydown', '[data-role=rename-form] input', function (event) {
      if (event.key === 'Escape') { $(this).closest('.banner-card').find('[data-action=cancel-rename]').trigger('click'); }
    });
  });
})(jQuery);
