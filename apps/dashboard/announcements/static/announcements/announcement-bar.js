/* Announcement bar page: settings and an ordered message list, saved together with one Save, and a live preview.
   Uses jQuery, jquery-sortable and select2, which the Oscar dashboard layout already loads. Requests run one at a
   time, and each sends the version the previous one returned. User content is only ever inserted with .text(),
   .val() or .attr(). */
(function ($) {
  'use strict';

  var STATUS_BADGES = {
    live: 'badge-success', scheduled: 'badge-info', ended: 'badge-dark', hidden: 'badge-secondary',
    unsaved: 'badge-warning'
  };
  var TARGET_TYPES = ['category', 'product', 'page'];
  var keys = 0;

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  /* "2030-01-02T09:00:00" -> "2030-01-02T09:00", the value a datetime-local input takes. */
  function inputTime(iso) { return iso ? iso.slice(0, 16) : ''; }

  /* A message as the editor keeps it, from the server's JSON (or a new, empty one). */
  function fromServer(message) {
    message = message || {};
    keys += 1;
    return {
      key: 'm' + keys,
      id: message.id || null,
      text: message.text || '',
      link_type: message.link_type || '',
      target_id: message.target_id || null,
      target_label: message.target_label || '',
      link_url: message.link_url || '',
      is_visible: message.is_visible !== false,
      starts_at: inputTime(message.starts_at),
      ends_at: inputTime(message.ends_at),
      status: message.status || 'unsaved',
      broken: !!message.broken
    };
  }

  /* What the server takes for one message. */
  function toPayload(message) {
    var payload = {
      id: message.id, text: message.text, link_type: message.link_type, link_url: '',
      link_category: null, link_product: null, link_page: null, is_visible: message.is_visible,
      starts_at: message.starts_at || null, ends_at: message.ends_at || null
    };
    if (message.link_type === 'url') { payload.link_url = message.link_url; }
    if (TARGET_TYPES.indexOf(message.link_type) !== -1 && message.target_id) {
      payload['link_' + message.link_type] = +message.target_id;
    }
    return payload;
  }

  function AnnouncementBar(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {data: data.dataUrl, save: data.saveUrl, targets: data.targetsUrl};
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$settings = this.find('settings');
    this.$list = this.find('messages');
    this.template = this.find('message-template').get(0);
    this.$toast = this.find('toast');
    this.saved = null;       // the last state the server returned
    this.savedJson = null;   // its payload, to tell whether anything changed
    this.messages = [];
    this.clockOffset = 0;    // server time minus browser time, in ms
    this.previewIndex = 0;
    this.leaving = false;
    this.chain = Promise.resolve();
    this.bind();
    this.load();
  }

  AnnouncementBar.prototype.find = function (role) { return this.$root.find('[data-role=' + role + ']'); };
  AnnouncementBar.prototype.setting = function (name) { return this.$settings.find('[name=' + name + ']'); };
  AnnouncementBar.prototype.button = function (action) { return this.$root.find('[data-action=' + action + ']'); };
  AnnouncementBar.prototype.byKey = function (key) {
    for (var i = 0; i < this.messages.length; i++) { if (this.messages[i].key === key) { return this.messages[i]; } }
    return null;
  };

  /* ---------- server ---------- */

  /* Runs task() (returning a jQuery promise) after every earlier task has finished, so requests never overlap. */
  AnnouncementBar.prototype.enqueue = function (task) {
    var run = function () {
      return new Promise(function (resolve) {
        try { task().always(resolve); } catch (error) { resolve(); }
      });
    };
    this.chain = this.chain.then(run, run);
  };

  /* Wraps a response handler so that an exception is logged and shown instead of breaking jQuery's callbacks. */
  AnnouncementBar.prototype.safe = function (fn) {
    var self = this;
    return function () {
      try {
        return fn.apply(this, arguments);
      } catch (error) {
        console.error(error);
        try { self.toast(self.strings.failed, 'danger'); } catch (ignored) { /* nothing more to do */ }
        return undefined;
      }
    };
  };

  AnnouncementBar.prototype.load = function () {
    var self = this;
    this.enqueue(function () {
      return $.getJSON(self.urls.data)
        .done(self.safe(function (data) { self.fill(data); }))
        .fail(self.safe(function () { self.toast(self.strings.loadFailed, 'danger'); }));
    });
  };

  AnnouncementBar.prototype.send = function (payload) {
    return $.ajax({
      url: this.urls.save, method: 'POST', dataType: 'json', contentType: 'application/json',
      data: JSON.stringify(payload), headers: {'X-CSRFToken': this.csrf}
    });
  };

  /* ---------- state ---------- */

  AnnouncementBar.prototype.fill = function (data) {
    this.saved = data;
    this.limits = data.limits;
    if (data.now) { this.clockOffset = Date.parse(data.now + 'Z') - Date.now(); }
    this.setting('show_messages').prop('checked', data.show_messages);
    this.setting('autoplay').prop('checked', data.autoplay);
    this.setting('interval_seconds').val(data.interval_seconds);
    this.$settings.find('[name=style]').prop('checked', false).filter('[value="' + data.style + '"]').prop('checked', true);
    this.messages = data.messages.map(fromServer);
    this.savedJson = JSON.stringify(this.payload());
    this.clearErrors();
    this.renderList();
    this.update();
  };

  AnnouncementBar.prototype.payload = function () {
    var interval = this.setting('interval_seconds').val();
    return {
      version: this.saved ? this.saved.version : null,
      show_messages: this.setting('show_messages').prop('checked'),
      autoplay: this.setting('autoplay').prop('checked'),
      interval_seconds: /^[0-9]+$/.test(interval) ? +interval : interval,
      style: this.$settings.find('[name=style]:checked').val() || 'dark',
      messages: this.messages.map(toPayload)
    };
  };

  AnnouncementBar.prototype.isDirty = function () {
    return this.saved !== null && JSON.stringify(this.payload()) !== this.savedJson;
  };

  /* The server's clock now, as "YYYY-MM-DDTHH:MM" like the schedule inputs (server time, no zone). */
  AnnouncementBar.prototype.serverNow = function () {
    return new Date(Date.now() + this.clockOffset).toISOString().slice(0, 16);
  };

  AnnouncementBar.prototype.isLive = function (message, now) {
    return message.is_visible && message.text.trim() !== '' &&
      (!message.starts_at || now >= message.starts_at) && (!message.ends_at || now < message.ends_at);
  };

  /* ---------- rendering ---------- */

  AnnouncementBar.prototype.renderList = function () {
    var self = this;
    if (this.$list.data('sortable')) { this.$list.sortable('destroy'); }
    this.$list.empty();
    this.messages.forEach(function (message) { self.$list.append(self.buildRow(message)); });
    this.find('empty').text(this.strings.noMessages).prop('hidden', this.messages.length > 0);
    this.initSortable();
  };

  AnnouncementBar.prototype.buildRow = function (message) {
    var self = this;
    var $row = $(document.importNode(this.template.content, true).firstElementChild);
    $row.attr('data-key', message.key);
    // Unique ids so every label points at its own control.
    $row.find('.custom-control').each(function (index) {
      var id = 'ab-' + message.key + '-' + index;
      $(this).find('input').attr('id', id);
      $(this).find('label').attr('for', id);
    });
    $row.find('[data-field=link_type]').attr('name', 'link_type_' + message.key);
    $row.find('[data-field=text]').val(message.text);
    $row.find('[data-field=is_visible]').prop('checked', message.is_visible);
    $row.find('[data-field=link_url]').val(message.link_url);
    $row.find('[data-field=starts_at]').val(message.starts_at);
    $row.find('[data-field=ends_at]').val(message.ends_at);
    $row.find('[data-action=up]').attr({title: this.strings.moveUp, 'aria-label': this.strings.moveUp});
    $row.find('[data-action=down]').attr({title: this.strings.moveDown, 'aria-label': this.strings.moveDown});
    $row.find('[data-action=details]').attr({title: this.strings.edit, 'aria-label': this.strings.edit});
    $row.find('[data-action=delete]').attr({title: this.strings.delete, 'aria-label': this.strings.delete});
    $row.find('select[data-target-type]').each(function () {
      var $select = $(this), type = $select.data('targetType');
      if (message.link_type === type && message.target_id) {
        $select.append(new Option(message.target_label, message.target_id, true, true));
      }
      $select.select2({
        width: '100%',
        dropdownParent: $row,
        ajax: {
          url: self.urls.targets,
          delay: 250,
          data: function (params) { return {type: type, q: params.term || ''}; },
          processResults: function (data) { return data; }
        }
      });
    });
    this.setLinkType($row, message.link_type);
    this.updateRow($row, message);
    return $row;
  };

  AnnouncementBar.prototype.setLinkType = function ($row, type) {
    $row.find('[data-field=link_type]').prop('checked', false).filter('[value="' + type + '"]').prop('checked', true);
    $row.find('[data-link-field]').each(function () { $(this).prop('hidden', $(this).data('linkField') !== type); });
  };

  /* Status badge, link summary and arrows for one row, from the message's current values. */
  AnnouncementBar.prototype.updateRow = function ($row, message) {
    var index = this.messages.indexOf(message);
    var changed = !message.id || message.changed;
    var status = changed ? 'unsaved' : message.status;
    $row.find('[data-role=status]').attr('class', 'badge ' + STATUS_BADGES[status]).text(this.strings.status[status]);
    var summary = [];
    if (message.link_type === 'url' && message.link_url) { summary.push('→ ' + message.link_url); }
    else if (message.link_type && message.target_label) { summary.push('→ ' + message.target_label); }
    if (message.starts_at || message.ends_at) {
      summary.push((message.starts_at || '…').replace('T', ' ') + ' – ' + (message.ends_at || '…').replace('T', ' '));
    }
    $row.find('[data-role=summary]').text(summary.join(' · '));
    $row.find('[data-role=broken]').text(this.strings.linkBroken).prop('hidden', changed || !message.broken);
    $row.find('[data-action=up]').prop('disabled', index === 0);
    $row.find('[data-action=down]').prop('disabled', index === this.messages.length - 1);
  };

  AnnouncementBar.prototype.update = function () {
    var dirty = this.isDirty();
    var max = this.limits ? this.limits.max_messages : 10;
    this.find('unsaved').prop('hidden', !dirty);
    this.find('review').prop('hidden', !(this.saved && this.saved.needs_review));
    this.find('count').text('(' + this.messages.length + ' / ' + max + ')');
    this.button('add').prop('disabled', this.messages.length >= max)
      .attr('title', this.messages.length >= max ? format(this.strings.limitReached, {count: max}) : null);
    this.setting('interval_seconds').prop('disabled', !this.setting('autoplay').prop('checked'));
    this.renderPreview();
  };

  AnnouncementBar.prototype.liveMessages = function () {
    var self = this, now = this.serverNow();
    if (!this.setting('show_messages').prop('checked')) { return []; }
    return this.messages.filter(function (message) { return self.isLive(message, now); });
  };

  AnnouncementBar.prototype.renderPreview = function () {
    var live = this.liveMessages();
    var style = this.$settings.find('[name=style]:checked').val() || 'dark';
    var $bar = this.find('preview-bar');
    $bar.attr('class', 'ab-preview-bar ab-style-' + style);
    if (this.previewIndex >= live.length) { this.previewIndex = 0; }
    var current = live[this.previewIndex];
    this.find('preview-text').text(current ? current.text : '').toggleClass('is-link', !!(current && current.link_type));
    this.find('preview-prev').add(this.find('preview-next')).prop('hidden', live.length < 2);
    var note = '';
    if (!this.setting('show_messages').prop('checked')) { note = this.strings.previewOff; }
    else if (!live.length) { note = this.strings.previewEmpty; }
    this.find('preview-note').text(note);
    this.schedulePreview(live.length);
  };

  /* Rotates the preview like the storefront does, while rotation is on and two or more messages are live. */
  AnnouncementBar.prototype.schedulePreview = function (count) {
    var self = this;
    var seconds = +this.setting('interval_seconds').val();
    var key = [count, this.setting('autoplay').prop('checked'), seconds].join('|');
    if (key === this.previewKey) { return; }
    this.previewKey = key;
    clearInterval(this.previewTimer);
    if (count < 2 || !this.setting('autoplay').prop('checked') || !(seconds >= 3 && seconds <= 15)) { return; }
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) { return; }
    this.previewTimer = setInterval(function () { self.stepPreview(1); }, seconds * 1000);
  };

  AnnouncementBar.prototype.stepPreview = function (step) {
    var count = this.liveMessages().length;
    if (count < 2) { return; }
    this.previewIndex = (this.previewIndex + step + count) % count;
    this.renderPreview();
  };

  AnnouncementBar.prototype.initSortable = function () {
    var self = this;
    if (!$.fn.sortable || !this.messages.length) { return; }
    this.$list.sortable({
      group: 'ab-messages',
      nested: false,
      handle: '.ab-handle',
      itemSelector: 'li.ab-message',
      containerSelector: 'ol.ab-messages',
      placeholder: '<li class="ab-placeholder"></li>',
      onDrop: function ($item, container, _super, event) {
        _super($item, container, _super, event);
        var order = self.$list.children('li.ab-message').map(function () { return $(this).attr('data-key'); }).get();
        self.messages = order.map(function (key) { return self.byKey(key); });
        self.refreshRows();
        self.update();
      }
    });
  };

  AnnouncementBar.prototype.refreshRows = function () {
    var self = this;
    this.$list.children('li.ab-message').each(function () {
      self.updateRow($(this), self.byKey($(this).attr('data-key')));
    });
  };

  /* ---------- actions ---------- */

  AnnouncementBar.prototype.add = function () {
    if (!this.saved || this.messages.length >= this.limits.max_messages) { return; }
    var message = fromServer(null);
    this.messages.push(message);
    this.renderList();
    this.update();
    this.$list.find('li[data-key=' + message.key + '] [data-field=text]').trigger('focus');
  };

  AnnouncementBar.prototype.move = function (key, step) {
    var message = this.byKey(key), index = this.messages.indexOf(message), target = index + step;
    if (target < 0 || target >= this.messages.length) { return; }
    this.messages.splice(index, 1);
    this.messages.splice(target, 0, message);
    this.renderList();
    this.update();
    this.$list.find('li[data-key=' + key + '] [data-action=' + (step < 0 ? 'up' : 'down') + ']:enabled').trigger('focus');
  };

  AnnouncementBar.prototype.remove = function (key) {
    var message = this.byKey(key);
    if (message.text.trim() && !window.confirm(this.strings.confirmDelete)) { return; }
    this.messages.splice(this.messages.indexOf(message), 1);
    this.renderList();
    this.update();
  };

  AnnouncementBar.prototype.save = function (successMessage) {
    var self = this;
    if (!this.saved) { return; }
    var payload = this.payload();
    this.clearErrors();
    this.button('save').prop('disabled', true);
    this.enqueue(function () {
      return self.send(payload)
        .done(self.safe(function (data) {
          self.fill(data);
          self.toast(successMessage || self.strings.saved, 'success');
        }))
        .fail(self.safe(function (xhr) { self.handleError(xhr); }))
        .always(self.safe(function () { self.button('save').prop('disabled', false); }));
    });
  };

  AnnouncementBar.prototype.discard = function () {
    if (this.saved) { this.fill(this.saved); }
  };

  /* ---------- feedback ---------- */

  AnnouncementBar.prototype.handleError = function (xhr) {
    var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
    if (xhr.status === 409) { this.find('stale').prop('hidden', false); return; }
    if (xhr.status === 403) { this.toast(this.strings.forbidden, 'danger'); return; }
    if (xhr.status === 400 && this.showErrors(errors)) { this.toast(this.strings.fixErrors, 'danger'); return; }
    this.toast((errors.__all__ || [])[0] || this.strings.failed, 'danger');
  };

  /* Puts field errors next to their fields: "name" for a setting, "messages.<index>.<field>" for a message.
     Returns false when none of them belongs to a field. */
  AnnouncementBar.prototype.showErrors = function (errors) {
    var self = this, shown = false;
    var $rows = this.$list.children('li.ab-message');
    Object.keys(errors).forEach(function (key) {
      var match = /^messages\.([0-9]+)\.([a-z_]+)$/.exec(key);
      var $scope = self.$root, field = key;
      if (match) {
        $scope = $rows.eq(+match[1]);
        field = match[2];
        if (!$scope.length) { return; }
        if (field !== 'text' && field !== 'is_visible') { self.openDetails($scope, true); }
      } else if (key !== 'messages' && !/^[a-z_]+$/.test(key)) {
        return;
      }
      // Match against the attribute instead of building a selector from server-supplied text.
      var $target = $scope.find('[data-error-for]').filter(function () {
        return $(this).attr('data-error-for') === field && (match || !$(this).closest('li.ab-message').length);
      }).first();
      if (key !== '__all__' && $target.length) {
        $target.text([].concat(errors[key]).map(String).join(' '));
        $scope.find('[data-field=' + field + '], [name=' + field + ']').filter(':not([type=radio])').addClass('is-invalid');
        shown = true;
      }
    });
    return shown;
  };

  AnnouncementBar.prototype.clearErrors = function () {
    this.$root.find('[data-error-for]').text('');
    this.$root.find('.is-invalid').removeClass('is-invalid');
    this.find('stale').prop('hidden', true);
  };

  AnnouncementBar.prototype.openDetails = function ($row, open) {
    $row.find('[data-role=details]').prop('hidden', !open);
    $row.find('[data-action=details]').attr('aria-expanded', String(open)).toggleClass('active', open);
  };

  AnnouncementBar.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert ab-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  /* ---------- events ---------- */

  AnnouncementBar.prototype.bind = function () {
    var self = this;
    var rowOf = function (element) {
      var $row = $(element).closest('li.ab-message');
      return {$row: $row, message: self.byKey($row.attr('data-key'))};
    };
    var changed = function ($row, message) {
      message.changed = true;
      self.updateRow($row, message);
      self.update();
    };

    this.$settings.on('input change', 'input', function () { $(this).removeClass('is-invalid'); self.update(); });
    this.$settings.on('submit', function (event) { event.preventDefault(); });

    this.$list.on('input change', '[data-field]', function () {
      var row = rowOf(this), field = $(this).data('field'), $input = $(this);
      if (!row.message) { return; }
      $input.removeClass('is-invalid');
      if (field === 'is_visible') { row.message.is_visible = $input.prop('checked'); }
      else if (field === 'link_type') {
        if (!$input.prop('checked')) { return; }
        row.message.link_type = $input.val();
        row.message.target_id = null;
        row.message.target_label = '';
        row.$row.find('select[data-target-type]').val(null).trigger('change.select2');
        self.setLinkType(row.$row, row.message.link_type);
      } else { row.message[field] = $input.val(); }
      changed(row.$row, row.message);
    });
    this.$list.on('select2:select select2:clear', 'select[data-target-type]', function (event) {
      var row = rowOf(this), item = event.params && event.params.data;
      row.message.target_id = item && item.id ? item.id : null;
      row.message.target_label = item && item.text ? item.text : '';
      changed(row.$row, row.message);
    });
    this.$list.on('click', '[data-action]', function () {
      var row = rowOf(this), action = $(this).data('action');
      if (action === 'up') { self.move(row.message.key, -1); }
      if (action === 'down') { self.move(row.message.key, 1); }
      if (action === 'delete') { self.remove(row.message.key); }
      if (action === 'details') { self.openDetails(row.$row, row.$row.find('[data-role=details]').prop('hidden')); }
    });
    this.$root.on('click', '[data-action=add]', function () { self.add(); });
    this.$root.on('click', '[data-action=save]', function () { self.save(); });
    this.$root.on('click', '[data-action=discard]', function () { self.discard(); });
    this.$root.on('click', '[data-action=mark-reviewed]', function () { self.save(self.strings.reviewed); });
    this.$root.on('click', '[data-action=reload]', function () { self.leaving = true; window.location.reload(); });
    this.$root.on('click', '[data-role=preview-prev]', function () { self.stepPreview(-1); });
    this.$root.on('click', '[data-role=preview-next]', function () { self.stepPreview(1); });
    this.$root.on('click', '[data-preview-mode]', function () {
      var mobile = $(this).data('previewMode') === 'mobile';
      self.find('preview').toggleClass('is-mobile', mobile);
      self.$root.find('[data-preview-mode]').each(function () {
        var active = ($(this).data('previewMode') === 'mobile') === mobile;
        $(this).toggleClass('active', active).attr('aria-pressed', String(active));
      });
    });
    $(window).on('beforeunload', function (event) {
      if (self.leaving || !self.isDirty()) { return undefined; }
      event.preventDefault();
      event.originalEvent.returnValue = self.strings.leave;
      return self.strings.leave;
    });
  };

  $(function () {
    var element = document.getElementById('announcement-bar');
    if (!element) { return; }
    var strings = JSON.parse(document.getElementById('announcement-bar-strings').textContent);
    new AnnouncementBar(element, strings);  // eslint-disable-line no-new
  });
}(jQuery));
