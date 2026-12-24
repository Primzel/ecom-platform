/* Navigation menus list: create (modal), rename (inline), set primary, footer menu, delete. */
(function ($) {
  'use strict';

  $(function () {
    var $root = $('#menu-list');
    if (!$root.length) { return; }
    var strings = JSON.parse(document.getElementById('menu-list-strings').textContent);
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

    function showError(xhr) {
      $message.text(firstError(xhr)).removeClass('d-none');
    }

    function format(template, values) {
      return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
    }

    // Create
    var $createForm = $root.find('[data-role=create-form]');
    $('#new-menu-modal').on('shown.bs.modal', function () { $('#new-menu-input').trigger('focus'); });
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

    // Row actions
    $root.on('click', '[data-action]', function () {
      var $row = $(this).closest('tr');
      var action = $(this).data('action');
      if (action === 'rename') {
        $row.find('[data-role=title]').addClass('d-none');
        $row.find('[data-role=rename-form]').removeClass('d-none').find('input').trigger('focus').trigger('select');
      } else if (action === 'cancel-rename') {
        $row.find('[data-role=rename-form]').addClass('d-none');
        $row.find('[data-role=title]').removeClass('d-none');
      } else if (action === 'make-primary') {
        post($row.data('updateUrl'), {make_primary: true})
          .done(function () { window.location.reload(); }).fail(showError);
      } else if (action === 'make-footer' || action === 'unset-footer') {
        post($row.data('updateUrl'), {make_footer: action === 'make-footer'})
          .done(function () { window.location.reload(); }).fail(showError);
      } else if (action === 'delete') {
        var template = String($row.data('primary')) === '1' ? strings.confirmDeletePrimary
          : String($row.data('footer')) === '1' ? strings.confirmDeleteFooter : strings.confirmDelete;
        if (window.confirm(format(template, {title: $row.data('title')}))) {
          post($row.data('deleteUrl')).done(function () { window.location.reload(); }).fail(showError);
        }
      }
    });

    $root.on('submit', '[data-role=rename-form]', function (event) {
      event.preventDefault();
      var $row = $(this).closest('tr');
      post($row.data('updateUrl'), {title: $.trim($(this).find('[name=title]').val())})
        .done(function () { window.location.reload(); }).fail(showError);
    });

    $root.on('keydown', '[data-role=rename-form] input', function (event) {
      if (event.key === 'Escape') { $(this).closest('tr').find('[data-action=cancel-rename]').trigger('click'); }
    });
  });
})(jQuery);
