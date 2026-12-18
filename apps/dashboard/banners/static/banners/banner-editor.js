/* Banner editor: slide list (drag or keyboard reorder), edit panel, image uploads and preview.
   Uses jQuery, jquery-sortable and select2, which the Oscar dashboard layout already loads.
   Every change is saved at once; after each save (or error) the slides are reloaded from the server,
   so the server stays the source of truth. Requests run one at a time (each sends the version the previous
   one returned), and the first one waits for the first load. User content is only ever inserted with
   .text() or .val(). */
(function ($) {
  'use strict';

  var IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
  var MAX_IMAGE_BYTES = 5 * 1024 * 1024;
  var STATUS_BADGES = {
    live: 'badge-success', scheduled: 'badge-info', ended: 'badge-dark', hidden: 'badge-secondary',
    no_image: 'badge-danger'
  };
  var TEXT_FIELDS = ['heading', 'subheading', 'button_text', 'alt_text', 'link_url'];

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  /* "2030-01-02T09:00:00" -> "2030-01-02T09:00", the value a datetime-local input takes. */
  function inputTime(iso) { return iso ? iso.slice(0, 16) : ''; }

  function BannerEditor(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {
      slides: data.slidesUrl, update: data.updateUrl, reorder: data.reorderUrl, remove: data.deleteUrl,
      image: data.imageUrl, targets: data.targetsUrl, preview: data.previewUrl
    };
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$list = this.$root.find('[data-role=slides]');
    this.$panel = this.$root.find('[data-role=panel]');
    this.$panelEmpty = this.$root.find('[data-role=panel-empty]');
    this.$form = this.$root.find('[data-role=slide-form]');
    this.$preview = this.$root.find('[data-role=preview]');
    this.$previewAt = this.$root.find('[data-role=preview-at]');
    this.$toast = this.$root.find('[data-role=toast]');
    this.version = null;
    this.slides = [];
    this.byId = {};
    this.selectedId = null;
    this.focusId = null;
    this.renders = 0;
    this.chain = Promise.resolve();
    this.bind();
    this.initPickers();
    this.refresh();
  }

  BannerEditor.prototype.slideUrl = function (template, id) {
    return template.replace(/\/slides\/0\//, '/slides/' + id + '/');
  };

  BannerEditor.prototype.title = function (slide) { return slide.heading || this.strings.untitled; };

  /* ---------- server ---------- */

  /* Runs task() (returning a jQuery promise) after every earlier task has finished, so requests never overlap
     and each one reads the latest version. A failing task does not stop the queue. */
  BannerEditor.prototype.enqueue = function (task) {
    var result = $.Deferred();
    var run = function () {
      return new Promise(function (resolve) {
        try {
          task().done(function () { result.resolve.apply(result, arguments); })
            .fail(function () { result.reject.apply(result, arguments); })
            .always(resolve);
        } catch (error) {
          result.reject({status: 0});
          resolve();
        }
      });
    };
    this.chain = this.chain.then(run, run);
    return result.promise();
  };

  /* Reloads the slides in turn with the other requests. */
  BannerEditor.prototype.refresh = function (refill) {
    var self = this;
    return this.enqueue(function () { return self.load(refill); });
  };

  /* Sends one change. send(version) returns a jqXHR. The response's version is applied at once. On failure,
     handled(xhr) may return true to skip the default error handling (which reloads). */
  BannerEditor.prototype.mutate = function (send, handled) {
    var self = this;
    return this.enqueue(function () {
      var done = $.Deferred();
      var ready = self.version === null ? self.load() : $.Deferred().resolve();
      ready.fail(function () { done.reject({status: 0}); }).done(function () {
        send(self.version).done(function (response) {
          if (response && response.version) { self.version = response.version; }
          done.resolve(response);
        }).fail(function (xhr) {
          if (handled && handled(xhr)) { done.reject(xhr); return; }
          self.handleError(xhr).always(function () { done.reject(xhr); });
        });
      });
      return done.promise();
    });
  };

  BannerEditor.prototype.post = function (url, payload) {
    var self = this;
    return this.mutate(function (version) {
      return $.ajax({
        url: url, method: 'POST', contentType: 'application/json', dataType: 'json',
        data: JSON.stringify($.extend({version: version}, payload || {})),
        headers: {'X-CSRFToken': self.csrf}
      });
    });
  };

  /* Shows the error, then reloads and re-fills the open slide from the server, dropping unsaved edits that
     may be out of date. Field errors (400) keep the form as it is, so they can be fixed. */
  BannerEditor.prototype.handleError = function (xhr) {
    var errors = (xhr.responseJSON || {}).errors || {};
    var refill = true;
    if (xhr.status === 409) {
      this.toast(this.strings.stale, 'warning');
    } else if (xhr.status === 400) {
      var shown = this.showFieldErrors(errors);
      refill = !shown;
      this.toast(shown ? this.strings.fixErrors : ((errors.__all__ || [])[0] || this.strings.failed), 'danger');
    } else if (xhr.status === 403) {
      this.toast(this.strings.forbidden, 'danger');
    } else {
      this.toast(this.strings.failed, 'danger');
    }
    return this.load(refill);
  };

  /* Loads the slides. Its own failure only shows a message (no reload, so no loop). */
  BannerEditor.prototype.load = function (refill) {
    var self = this;
    return $.getJSON(this.urls.slides).done(function (data) {
      self.version = data.version;
      self.slides = data.slides;
      self.byId = {};
      data.slides.forEach(function (slide) { self.byId[slide.id] = slide; });
      if (self.selectedId && !self.byId[self.selectedId]) { self.closePanel(); }
      self.render();
      if (refill && self.selectedId) { self.fillForm(self.byId[self.selectedId]); }
      self.refreshPreview();
    }).fail(function (xhr) {
      self.toast(xhr.status === 403 ? self.strings.forbidden : self.strings.failed, 'danger');
    });
  };

  /* ---------- slide list ---------- */

  BannerEditor.prototype.render = function () {
    var self = this;
    var $old = this.$list.children('ol.banner-slides');
    if ($old.length && $old.data('sortable')) { $old.sortable('destroy'); }
    this.$list.empty();
    if (!this.slides.length) {
      this.$list.append($('<p class="text-muted mb-0">').text(this.strings.empty));
      return;
    }
    var $ol = $('<ol class="banner-slides">');
    this.slides.forEach(function (slide, index) { $ol.append(self.buildRow(slide, index)); });
    this.$list.append($ol);
    this.initSortable($ol);
    if (this.focusId && this.byId[this.focusId]) {
      this.$list.find('li[data-id=' + this.focusId + '] > .banner-row').trigger('focus');
    }
  };

  BannerEditor.prototype.button = function (action, text, extraClass) {
    return $('<button type="button">').addClass(extraClass || 'dropdown-item').attr('data-action', action).text(text);
  };

  BannerEditor.prototype.buildRow = function (slide, index) {
    var s = this.strings;
    var a = s.actions;
    var $li = $('<li class="banner-slide">').attr('data-id', slide.id);
    var $row = $('<div class="banner-row" tabindex="0" role="button">')
      .toggleClass('active', slide.id === this.selectedId)
      .attr('aria-label', this.title(slide) + ', ' + s.statuses[slide.status]);
    $row.append($('<span class="banner-handle" aria-hidden="true">').text('☰'));
    if (slide.image_url) {
      $row.append($('<img class="banner-thumb" alt="">').attr('src', slide.image_url));
    } else {
      $row.append($('<span class="banner-thumb" aria-hidden="true">').text('?'));
    }
    var $text = $('<span class="banner-text">').append($('<span class="banner-title d-block">').text(this.title(slide)));
    if (slide.status === 'scheduled' && slide.starts_at) {
      $text.append($('<span class="banner-when d-block">')
        .text(format(s.from, {time: inputTime(slide.starts_at).replace('T', ' ')})));
    }
    $row.append($text);
    $row.append($('<span class="badge">').addClass(STATUS_BADGES[slide.status]).text(s.statuses[slide.status]));
    if (slide.broken) { $row.append($('<span class="badge badge-warning">').text(s.broken)); }
    var $menu = $('<div class="dropdown-menu dropdown-menu-right">')
      .append(this.button('move-up', a.moveUp).prop('disabled', index === 0))
      .append(this.button('move-down', a.moveDown).prop('disabled', index === this.slides.length - 1))
      .append('<div class="dropdown-divider"></div>')
      .append(this.button('delete', a.delete).addClass('text-danger'));
    $row.append($('<span class="banner-actions dropdown">')
      .append($('<button type="button" class="btn btn-sm btn-light" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false">')
        .attr('aria-label', a.more).text('⋯'))
      .append($menu));
    return $li.append($row);
  };

  BannerEditor.prototype.initSortable = function ($ol) {
    var self = this;
    this.renders += 1;
    $ol.sortable({
      group: 'banner-slides-' + this.renders,
      nested: false,
      handle: '.banner-handle',
      itemSelector: 'li.banner-slide',
      containerSelector: 'ol.banner-slides',
      placeholder: '<li class="banner-placeholder"></li>',
      onDrop: function ($item, container, _super, event) {
        _super($item, container, _super, event);
        self.reorder(self.listedOrder(), +$item.data('id'));
      }
    });
  };

  BannerEditor.prototype.listedOrder = function () {
    return this.$list.find('li.banner-slide').map(function () { return +$(this).data('id'); }).get();
  };

  BannerEditor.prototype.currentOrder = function () {
    return this.slides.map(function (slide) { return slide.id; });
  };

  BannerEditor.prototype.reorder = function (order, focusId) {
    var self = this;
    this.focusId = focusId;
    if (order.join() === this.currentOrder().join()) { return; }
    this.post(this.urls.reorder, {order: order}).done(function () {
      self.toast(self.strings.reordered, 'success');
      self.refresh();
    });
  };

  BannerEditor.prototype.move = function (id, delta) {
    var order = this.currentOrder();
    var from = order.indexOf(id);
    var to = from + delta;
    if (from < 0 || to < 0 || to >= order.length) { return; }
    order.splice(to, 0, order.splice(from, 1)[0]);
    this.reorder(order, id);
  };

  BannerEditor.prototype.addSlide = function () {
    var self = this;
    this.post(this.urls.slides).done(function (response) {
      self.toast(self.strings.created, 'success');
      self.refresh().done(function () { self.select(response.slide.id); });
    });
  };

  BannerEditor.prototype.deleteSlide = function (id) {
    var self = this;
    var slide = this.byId[id];
    if (!slide || !window.confirm(format(this.strings.confirmDelete, {label: this.title(slide)}))) { return; }
    this.post(this.slideUrl(this.urls.remove, id)).done(function () {
      if (self.selectedId === id) { self.closePanel(); }
      self.toast(self.strings.deleted, 'success');
      self.refresh();
    });
  };

  /* ---------- panel ---------- */

  BannerEditor.prototype.initPickers = function () {
    var self = this;
    this.$form.find('select[data-target-type]').each(function () {
      var $select = $(this);
      $select.select2({
        width: '100%',
        ajax: {
          url: self.urls.targets,
          delay: 250,
          data: function (params) { return {type: $select.data('targetType'), q: params.term || ''}; },
          processResults: function (data) { return data; }
        }
      });
    });
  };

  BannerEditor.prototype.setLinkType = function (type) {
    this.$form.find('[name=link_type]').prop('checked', false).filter('[value="' + type + '"]').prop('checked', true);
    this.$form.find('[data-link-field]').each(function () {
      $(this).prop('hidden', $(this).data('linkField') !== type);
    });
  };

  BannerEditor.prototype.setPicker = function (type, id, label) {
    var $select = this.$form.find('select[data-target-type=' + type + ']');
    $select.empty();
    if (id) { $select.append(new Option(label, id, true, true)); }
    $select.trigger('change');
  };

  BannerEditor.prototype.fillForm = function (slide) {
    var self = this;
    var $f = this.$form;
    this.clearFieldErrors();
    TEXT_FIELDS.forEach(function (name) { $f.find('[name=' + name + ']').val(slide[name] || ''); });
    ['category', 'product', 'page'].forEach(function (type) {
      var current = slide.link_type === type;
      self.setPicker(type, current ? slide.target_id : null, current ? slide.target_label : '');
    });
    $f.find('[name=color]').val((slide.color || '#ffffff').toLowerCase());
    $f.find('[name=text_color]').val((slide.text_color || '#222222').toLowerCase());
    $f.find('[name=is_visible]').prop('checked', slide.visible);
    $f.find('[name=starts_at]').val(inputTime(slide.starts_at));
    $f.find('[name=ends_at]').val(inputTime(slide.ends_at));
    this.setLinkType(slide.link_type || '');
    this.fillImage('desktop', slide.image_url);
    this.fillImage('mobile', slide.mobile_image_url);
    var $legacy = $f.find('[data-role=legacy]');
    $legacy.prop('hidden', !slide.legacy_content);
    $legacy.find('[data-role=legacy-text]').text(slide.legacy_content || '');
  };

  BannerEditor.prototype.fillImage = function (kind, url) {
    var $field = this.$form.find('[data-image-kind=' + kind + ']');
    var $label = $field.find('.custom-file-label');
    if (!$label.data('original')) { $label.data('original', $label.text()); }
    $label.text($label.data('original'));
    $field.find('input[type=file]').val('');
    $field.find('[data-role=image-preview]').prop('hidden', !url).attr('src', url || '');
    $field.find('[data-action=remove-image]').prop('hidden', !url);
    $field.find('[data-role=image-error]').text('');
  };

  BannerEditor.prototype.checkFile = function (file) {
    if (IMAGE_TYPES.indexOf(file.type) === -1) { return this.strings.badType; }
    if (file.size > MAX_IMAGE_BYTES) { return this.strings.tooBig; }
    return null;
  };

  /* Uploads (or removes, when file is null) one image. Unsaved text in the panel is kept. */
  BannerEditor.prototype.sendImage = function (kind, file) {
    var self = this;
    var id = this.selectedId;
    var $error = this.$form.find('[data-image-kind=' + kind + '] [data-role=image-error]');
    $error.text('');
    var problem = file ? this.checkFile(file) : null;
    if (problem) { $error.text(problem); return; }
    this.mutate(function (version) {
      var form = new FormData();
      form.append('version', version);
      form.append('kind', kind);
      if (file) { form.append('file', file); } else { form.append('remove', '1'); }
      return $.ajax({
        url: self.slideUrl(self.urls.image, id), method: 'POST', data: form, dataType: 'json',
        processData: false, contentType: false, headers: {'X-CSRFToken': self.csrf}
      });
    }, function (xhr) {
      var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
      if (xhr.status === 400 && errors.image) {
        $error.text(errors.image.join(' '));
        return true;
      }
      return false;
    }).done(function () {
      self.toast(file ? self.strings.imageSaved : self.strings.imageRemoved, 'success');
      self.refresh().done(function () {
        var slide = self.byId[id];
        if (slide && self.selectedId === id) {
          self.fillImage('desktop', slide.image_url);
          self.fillImage('mobile', slide.mobile_image_url);
        }
      });
    });
  };

  BannerEditor.prototype.select = function (id) {
    this.selectedId = id;
    this.focusId = id;
    this.$list.find('.banner-row.active').removeClass('active');
    this.$list.find('li[data-id=' + id + '] > .banner-row').addClass('active');
    this.fillForm(this.byId[id]);
    this.$panelEmpty.prop('hidden', true);
    this.$panel.prop('hidden', false);
  };

  BannerEditor.prototype.closePanel = function () {
    this.selectedId = null;
    this.$panel.prop('hidden', true);
    this.$panelEmpty.prop('hidden', false);
    this.$list.find('.banner-row.active').removeClass('active');
  };

  BannerEditor.prototype.formData = function () {
    var $f = this.$form;
    var type = $f.find('[name=link_type]:checked').val() || '';
    var picked = function (name) { return type === name ? ($f.find('[name=link_' + name + ']').val() || null) : null; };
    var text = function (name) { return $.trim($f.find('[name=' + name + ']').val()); };
    return {
      heading: text('heading'),
      subheading: text('subheading'),
      button_text: text('button_text'),
      alt_text: text('alt_text'),
      link_type: type,
      link_category: picked('category'),
      link_product: picked('product'),
      link_page: picked('page'),
      link_url: type === 'url' ? text('link_url') : '',
      color: $f.find('[name=color]').val(),
      text_color: $f.find('[name=text_color]').val(),
      is_visible: $f.find('[name=is_visible]').is(':checked'),
      starts_at: $f.find('[name=starts_at]').val() || null,
      ends_at: $f.find('[name=ends_at]').val() || null
    };
  };

  BannerEditor.prototype.save = function () {
    var self = this;
    if (!this.selectedId) { return; }
    this.clearFieldErrors();
    this.post(this.slideUrl(this.urls.update, this.selectedId), this.formData()).done(function () {
      self.toast(self.strings.saved, 'success');
      self.refresh();
    });
  };

  BannerEditor.prototype.clearFieldErrors = function () {
    this.$form.find('.is-invalid').removeClass('is-invalid');
    this.$form.find('[data-error-for]').text('');
  };

  BannerEditor.prototype.showFieldErrors = function (errors) {
    var self = this;
    var shown = false;
    if (!this.selectedId) { return false; }
    Object.keys(errors).forEach(function (field) {
      var $target = self.$form.find('[data-error-for="' + field + '"]');
      if ($target.length) {
        $target.text(errors[field].join(' '));
        self.$form.find('[name="' + field + '"]').addClass('is-invalid');
        shown = true;
      }
    });
    return shown;
  };

  /* ---------- feedback and preview ---------- */

  BannerEditor.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert banner-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  BannerEditor.prototype.refreshPreview = function () {
    var url = this.urls.preview + '?v=' + encodeURIComponent(this.version);
    var at = this.$previewAt.val();
    if (at) { url += '&at=' + encodeURIComponent(at); }
    this.$preview.attr('src', url);
  };

  /* ---------- events ---------- */

  BannerEditor.prototype.bind = function () {
    var self = this;
    var kindOf = function (element) { return $(element).closest('[data-image-kind]').data('imageKind'); };

    this.$root.on('click', '[data-action=add-slide]', function () { self.addSlide(); });

    this.$list.on('click', '[data-action]', function (event) {
      event.stopPropagation();
      if ($(this).prop('disabled')) { return; }
      var id = +$(this).closest('li.banner-slide').data('id');
      var action = $(this).data('action');
      if (action === 'move-up') { self.move(id, -1); }
      else if (action === 'move-down') { self.move(id, 1); }
      else if (action === 'delete') { self.deleteSlide(id); }
    });
    this.$list.on('click', '.banner-row', function (event) {
      if ($(event.target).closest('.banner-actions, .banner-handle').length) { return; }
      self.select(+$(this).closest('li.banner-slide').data('id'));
    });
    this.$list.on('keydown', '.banner-row', function (event) {
      if (event.target !== this) { return; }
      var id = +$(this).closest('li.banner-slide').data('id');
      var key = event.key;
      if (event.altKey && key === 'ArrowUp') { self.move(id, -1); }
      else if (event.altKey && key === 'ArrowDown') { self.move(id, 1); }
      else if (key === 'ArrowUp' || key === 'ArrowDown') {
        var $rows = self.$list.find('.banner-row');
        var next = $rows.index(this) + (key === 'ArrowUp' ? -1 : 1);
        if (next >= 0 && next < $rows.length) { $rows.eq(next).trigger('focus'); }
      }
      else if (key === 'Enter' || key === ' ') { self.select(id); }
      else if (key === 'Delete') { self.deleteSlide(id); }
      else { return; }
      event.preventDefault();
    });

    this.$form.on('change', '[name=link_type]', function () { self.setLinkType($(this).val()); });
    this.$form.on('submit', function (event) { event.preventDefault(); self.save(); });
    this.$form.on('change', 'input[type=file]', function () {
      if (this.files && this.files[0] && self.selectedId) {
        $(this).siblings('.custom-file-label').text(this.files[0].name);
        self.sendImage(kindOf(this), this.files[0]);
      }
    });
    this.$form.on('dragover dragenter', '[data-role=drop]', function (event) {
      event.preventDefault();
      $(this).addClass('is-over');
    });
    this.$form.on('dragleave dragend', '[data-role=drop]', function () { $(this).removeClass('is-over'); });
    this.$form.on('drop', '[data-role=drop]', function (event) {
      event.preventDefault();
      $(this).removeClass('is-over');
      var files = event.originalEvent.dataTransfer && event.originalEvent.dataTransfer.files;
      if (files && files[0] && self.selectedId) { self.sendImage(kindOf(this), files[0]); }
    });
    this.$form.on('click', '[data-action=remove-image]', function () {
      if (self.selectedId && window.confirm(self.strings.confirmRemoveImage)) { self.sendImage(kindOf(this), null); }
    });
    this.$form.on('click', '[data-action=cancel]', function () { self.closePanel(); });
    this.$form.on('click', '[data-action=delete-selected]', function () {
      if (self.selectedId) { self.deleteSlide(self.selectedId); }
    });

    this.$root.on('click', '[data-preview-mode]', function () {
      self.$preview.toggleClass('is-mobile', $(this).data('previewMode') === 'mobile');
      self.$root.find('[data-preview-mode]').removeClass('active').attr('aria-pressed', 'false');
      $(this).addClass('active').attr('aria-pressed', 'true');
    });
    this.$previewAt.on('change', function () { self.refreshPreview(); });
    this.$root.on('click', '[data-action=preview-now]', function () {
      self.$previewAt.val('');
      self.refreshPreview();
    });
  };

  $(function () {
    var element = document.getElementById('banner-editor');
    if (element) {
      new BannerEditor(element, JSON.parse(document.getElementById('banner-editor-strings').textContent));
    }
  });
})(jQuery);
