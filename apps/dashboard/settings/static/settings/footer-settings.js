/* Storefront footer page: load the footer settings, edit them and save them in one request.
   Uses jQuery, which the Oscar dashboard layout already loads. User content is only ever inserted with .val()
   or .text(). */
(function ($) {
  'use strict';

  $(function () {
    var $root = $('#footer-settings');
    if (!$root.length) { return; }
    var strings = JSON.parse(document.getElementById('footer-settings-strings').textContent);
    var config = JSON.parse(document.getElementById('footer-settings-config').textContent);
    var csrf = $root.find('input[name=csrfmiddlewaretoken]').val();
    var $form = $root.find('[data-role=form]');
    var $features = $root.find('[data-role=features]');
    var template = document.getElementById('footer-feature-template');
    var BOOLEANS = ['show_account_links', 'show_contact', 'show_payment_methods'];
    var version = null;
    var saving = false;

    function field(name) { return $form.find('[name="' + name + '"]'); }

    function toast(message, kind) {
      $root.find('[data-role=toast]').attr('class', 'alert alert-' + kind).text(message).prop('hidden', false);
    }

    function updateAddButton() {
      $root.find('[data-action=add-feature]').prop('disabled', $features.children().length >= config.maxFeatures);
    }

    function addFeature(box) {
      var $row = $(template.content.cloneNode(true)).children().first();
      $row.find('[data-name=icon]').val(box.icon || config.icons[0]);
      $row.find('[data-name=title]').val(box.title || '');
      $row.find('[data-name=text]').val(box.text || '');
      $features.append($row);
      updateAddButton();
    }

    function clearErrors() { $root.find('[data-error-for]').text(''); }

    function showErrors(errors) {
      Object.keys(errors).forEach(function (name) {
        var $target = $root.find('[data-error-for]').filter(function () { return $(this).data('errorFor') === name; });
        if (!$target.length) { $target = $root.find('[data-error-for=__all__]'); }
        $target.text(errors[name].join(' '));
      });
    }

    function fill(data) {
      version = data.version;
      $features.empty();
      data.features.forEach(addFeature);
      updateAddButton();
      config.networks.forEach(function (key) { field('social_' + key).val(data.social_links[key] || ''); });
      BOOLEANS.forEach(function (name) { field(name).prop('checked', data[name]); });
      field('copyright_text').val(data.copyright_text);
      clearErrors();
    }

    function values() {
      var social = {};
      config.networks.forEach(function (key) {
        var url = $.trim(field('social_' + key).val());
        if (url) { social[key] = url; }
      });
      var payload = {
        version: version,
        features: $features.children().map(function () {
          var $row = $(this);
          return {icon: $row.find('[data-name=icon]').val(), title: $row.find('[data-name=title]').val(),
                  text: $row.find('[data-name=text]').val()};
        }).get(),
        social_links: social,
        copyright_text: field('copyright_text').val()
      };
      BOOLEANS.forEach(function (name) { payload[name] = field(name).prop('checked'); });
      return payload;
    }

    function save() {
      if (saving) { return; }
      saving = true;
      clearErrors();
      $.ajax({url: $root.data('saveUrl'), method: 'POST', contentType: 'application/json', dataType: 'json',
              data: JSON.stringify(values()), headers: {'X-CSRFToken': csrf}})
        .done(function (data) { fill(data); toast(strings.saved, 'success'); })
        .fail(function (xhr) {
          if (xhr.status === 409) {
            $root.find('[data-role=stale]').prop('hidden', false);
          } else if (xhr.status === 400 && xhr.responseJSON) {
            showErrors(xhr.responseJSON.errors || {});
            toast(strings.fixErrors, 'danger');
          } else if (xhr.status === 403) {
            toast(strings.forbidden, 'danger');
          } else {
            toast(strings.failed, 'danger');
          }
        })
        .always(function () { saving = false; });
    }

    $root.on('click', '[data-action]', function () {
      var action = $(this).data('action');
      var $row = $(this).closest('[data-role=feature]');
      if (action === 'add-feature') {
        addFeature({});
      } else if (action === 'feature-remove') {
        $row.remove();
        updateAddButton();
      } else if (action === 'feature-up') {
        $row.prev().before($row);
      } else if (action === 'reload') {
        window.location.reload();
      } else if (action === 'save') {
        save();
      }
    });

    $.getJSON($root.data('dataUrl')).done(fill).fail(function () { toast(strings.loadFailed, 'danger'); });
  });
})(jQuery);
