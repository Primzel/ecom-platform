/* Store settings page: one form saved with one Save, an instant logo upload and a live preview.
   Uses jQuery, which the Oscar dashboard layout already loads. Requests run one at a time, and each reads the
   version the previous one returned. User content is only ever inserted with .text(), .val() or .attr(). */
(function ($) {
  'use strict';

  var FIELDS = ['store_name', 'tagline', 'store_from_email', 'store_phone_number'];
  var IMAGE_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
  var MAX_LOGO_BYTES = 2 * 1024 * 1024;
  var SIZE = /^([0-9]{2,3})x([0-9]{2,3})$/;

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  /* Sets a <select>'s value and redraws the select2 widget the dashboard puts on every select, so it shows that
     value. The namespaced event only reaches select2: the page's own change handlers (which treat a change as the
     user's choice) do not run. */
  function setSelect($select, value) {
    return $select.val(value).trigger('change.select2');
  }

  /* "100x60" -> {width: 100, height: 60}, or null outside 16-600 (the server's rule). */
  function parseSize(value) {
    var match = SIZE.exec(value || '');
    if (!match) { return null; }
    var width = +match[1], height = +match[2];
    var inRange = function (side) { return side >= 16 && side <= 600; };
    return inRange(width) && inRange(height) ? {width: width, height: height} : null;
  }

  function StoreSettings(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {data: data.dataUrl, save: data.saveUrl, logo: data.logoUrl, testEmail: data.testEmailUrl,
                 currency: data.currencyUrl, currencyPreview: data.currencyPreviewUrl};
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$form = this.$root.find('[data-role=form]');
    this.$toast = this.find('toast');
    this.saved = null;      // the last values the server returned
    this.leaving = false;
    this.chain = Promise.resolve();
    this.bind();
    this.load();
  }

  StoreSettings.prototype.find = function (role) { return this.$root.find('[data-role=' + role + ']'); };
  StoreSettings.prototype.field = function (name) { return this.$form.find('[name=' + name + ']'); };
  StoreSettings.prototype.button = function (action) { return this.$root.find('[data-action=' + action + ']'); };

  /* ---------- server ---------- */

  /* Runs task() (returning a jQuery promise) after every earlier task has finished, so requests never overlap
     and each one reads the latest version. A failing task does not stop the queue: every handler a task attaches
     is wrapped in safe(), because in jQuery an exception in one callback skips the rest, including resolve. */
  StoreSettings.prototype.enqueue = function (task) {
    var run = function () {
      return new Promise(function (resolve) {
        try {
          task().always(resolve);
        } catch (error) {
          resolve();
        }
      });
    };
    this.chain = this.chain.then(run, run);
  };

  /* Wraps a response handler so that an exception is logged and shown as the generic failure toast instead of
     escaping into jQuery's callback list. */
  StoreSettings.prototype.safe = function (fn) {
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

  StoreSettings.prototype.load = function () {
    var self = this;
    this.enqueue(function () {
      return $.getJSON(self.urls.data)
        .done(self.safe(function (data) { self.saved = data; self.fill(data); }))
        .fail(self.safe(function () { self.toast(self.strings.loadFailed, 'danger'); }));
    });
  };

  StoreSettings.prototype.send = function (url, payload, multipart) {
    var options = {url: url, method: 'POST', dataType: 'json', headers: {'X-CSRFToken': this.csrf}};
    if (multipart) {
      options.data = payload;
      options.processData = false;
      options.contentType = false;
    } else {
      options.data = JSON.stringify(payload);
      options.contentType = 'application/json';
    }
    return $.ajax(options);
  };

  /* ---------- form state ---------- */

  StoreSettings.prototype.fill = function (data) {
    var self = this;
    FIELDS.forEach(function (name) { self.field(name).val(data[name]); });
    this.setSize(data.logo_size);
    this.clearErrors();
    this.update();
  };

  StoreSettings.prototype.setSize = function (value) {
    var $presets = this.$form.find('[name=size_preset]');
    var $match = $presets.filter(function () { return $(this).data('size') === value; });
    var size = parseSize(value) || {width: '', height: ''};
    ($match.length ? $match : $presets.filter('[value=custom]')).prop('checked', true);
    this.field('logo_width').val(size.width);
    this.field('logo_height').val(size.height);
  };

  StoreSettings.prototype.sizeValue = function () {
    var $checked = this.$form.find('[name=size_preset]:checked');
    if ($checked.val() !== 'custom') { return String($checked.data('size')); }
    return this.field('logo_width').val() + 'x' + this.field('logo_height').val();
  };

  StoreSettings.prototype.values = function () {
    var self = this;
    var values = {logo_size: this.sizeValue()};
    FIELDS.forEach(function (name) { values[name] = self.field(name).val(); });
    return values;
  };

  /* The fields that differ from the last saved values. */
  StoreSettings.prototype.changes = function () {
    var saved = this.saved, values = this.values(), changes = {};
    if (!saved) { return changes; }
    Object.keys(values).forEach(function (name) {
      if (values[name] !== saved[name]) { changes[name] = values[name]; }
    });
    return changes;
  };

  StoreSettings.prototype.isDirty = function () { return Object.keys(this.changes()).length > 0; };

  /* Shows or hides everything that depends on the form: the unsaved bar, the custom size boxes, the logo box,
     the test email button and the preview. */
  StoreSettings.prototype.update = function () {
    var saved = this.saved || {};
    var dirty = this.isDirty();
    var hasSettings = !!saved.version;
    var $logo = this.find('logo');
    this.find('unsaved').prop('hidden', !dirty);
    this.find('custom-size').prop('hidden', this.$form.find('[name=size_preset]:checked').val() !== 'custom');
    if (saved.logo_url) { $logo.attr('src', saved.logo_url).prop('hidden', false); }
    else { $logo.removeAttr('src').prop('hidden', true); }
    this.find('logo-empty').prop('hidden', !!saved.logo_url || !hasSettings);
    this.find('logo-locked').prop('hidden', hasSettings);
    this.find('dropzone').toggleClass('is-locked', !hasSettings);
    this.button('choose-logo').prop('disabled', !hasSettings);
    this.button('remove-logo').prop('hidden', !saved.logo_url);
    this.button('test-email').prop('disabled', dirty || !hasSettings);
    this.find('test-hint').text(dirty ? this.strings.testUnsaved : '');
    this.renderPreview();
    this.renderCurrency();
  };

  StoreSettings.prototype.renderCurrency = function () {
    var saved = this.saved || {};
    this.find('currency-current').text(saved.currency || '');
    var $select = this.find('currency-select');
    if ($select.length && !this.currencyTouched && saved.currency) { setSelect($select, saved.currency); }
  };

  StoreSettings.prototype.renderPreview = function () {
    var values = this.values(), saved = this.saved || {};
    var name = values.store_name.trim() || this.strings.storeNameEmpty;
    var email = values.store_from_email.trim();
    var size = parseSize(values.logo_size);
    var $logo = this.find('preview-logo');
    this.find('preview-name').text(name);
    this.find('preview-tagline').text(values.tagline).prop('hidden', !values.tagline.trim());
    this.find('preview-phone').text(values.store_phone_number);
    this.find('preview-phone-row').prop('hidden', !values.store_phone_number.trim());
    if (saved.logo_url) {
      $logo.attr({src: saved.logo_url, alt: name}).prop('hidden', false);
      if (size) { $logo.css({width: size.width + 'px', height: size.height + 'px'}); }
    } else {
      $logo.removeAttr('src').prop('hidden', true);
    }
    this.find('preview-from').text(email ? format(this.strings.fromLine, {name: name, email: email})
                                         : this.strings.fromDefault);
  };

  /* ---------- actions ---------- */

  StoreSettings.prototype.save = function () {
    var self = this;
    var changes = this.changes();
    if (!Object.keys(changes).length) { return; }
    this.clearErrors();
    this.button('save').prop('disabled', true);
    this.enqueue(function () {
      return self.send(self.urls.save, $.extend({version: self.saved.version}, changes))
        .done(self.safe(function (data) {
          self.saved = data;
          self.afterSave(changes);
          self.toast(self.strings.saved, 'success');
        }))
        .fail(self.safe(function (xhr) { self.handleError(xhr); }))
        .always(self.safe(function () { self.button('save').prop('disabled', false); }));
    });
  };

  /* Puts the server's cleaned values (for example without surrounding spaces) into the fields that still hold
     what was sent, so anything typed while the save was running is kept. */
  StoreSettings.prototype.afterSave = function (sent) {
    var self = this;
    FIELDS.forEach(function (name) {
      if (name in sent && self.field(name).val() === sent[name]) { self.field(name).val(self.saved[name]); }
    });
    if ('logo_size' in sent && this.sizeValue() === sent.logo_size) { this.setSize(this.saved.logo_size); }
    this.update();
  };

  StoreSettings.prototype.discard = function () {
    if (this.saved) { this.fill(this.saved); }
  };

  StoreSettings.prototype.uploadLogo = function (file) {
    if (!file) { return; }
    if (!this.saved || !this.saved.version) { this.toast(this.strings.saveFirst, 'warning'); return; }
    if (IMAGE_TYPES.indexOf(file.type) === -1) { this.toast(this.strings.badType, 'danger'); return; }
    if (file.size > MAX_LOGO_BYTES) { this.toast(this.strings.tooBig, 'danger'); return; }
    var form = new FormData();
    form.append('file', file);
    this.sendLogo(form, this.strings.logoUploaded);
  };

  StoreSettings.prototype.removeLogo = function () {
    if (!window.confirm(this.strings.confirmRemoveLogo)) { return; }
    var form = new FormData();
    form.append('remove', '1');
    this.sendLogo(form, this.strings.logoRemoved);
  };

  /* The logo saves at once. Only the version and the logo change, so unsaved typing in the form is kept. */
  StoreSettings.prototype.sendLogo = function (form, message) {
    var self = this;
    this.clearErrors();
    this.enqueue(function () {
      form.append('version', self.saved.version);
      return self.send(self.urls.logo, form, true)
        .done(self.safe(function (data) {
          self.saved.version = data.version;
          self.saved.logo_url = data.logo_url;
          self.update();
          self.toast(message, 'success');
        }))
        .fail(self.safe(function (xhr) { self.handleError(xhr); }));
    });
  };

  StoreSettings.prototype.sendTestEmail = function () {
    var self = this;
    if (this.isDirty()) { this.toast(this.strings.testUnsaved, 'warning'); return; }
    this.button('test-email').prop('disabled', true);
    this.enqueue(function () {
      return self.send(self.urls.testEmail, {})
        .done(self.safe(function (data) { self.toast(format(self.strings.testSent, {email: data.sent_to}), 'success'); }))
        .fail(self.safe(function (xhr) { self.handleError(xhr); }))
        .always(self.safe(function () { self.update(); }));
    });
  };

  /* ---------- currency ---------- */

  /* Asks the server what the change would touch and shows it for confirmation. Nothing is saved yet. */
  StoreSettings.prototype.previewCurrency = function () {
    var self = this;
    var code = this.find('currency-select').val();
    this.clearErrors();
    this.hideCurrencyPreview();
    if (!this.saved || !this.saved.version) { this.toast(this.strings.currencySaveFirst, 'warning'); return; }
    if (code === this.saved.currency) {
      this.toast(format(this.strings.currencyUnchanged, {currency: code}), 'info');
      return;
    }
    this.enqueue(function () {
      return $.getJSON(self.urls.currencyPreview, {code: code})
        .done(self.safe(function (data) { self.showCurrencyPreview(data); }))
        .fail(self.safe(function (xhr) { self.handleError(xhr); }));
    });
  };

  StoreSettings.prototype.showCurrencyPreview = function (data) {
    var strings = this.strings;
    var $list = this.find('currency-preview-list').empty();
    var $off = this.find('currency-deactivated-list').empty();
    [format(strings.previewPrices, {count: data.stockrecords}),
     format(strings.previewBaskets, {count: data.basket_lines}),
     format(strings.previewMethods, {count: data.payment_methods, currency: data.currency, factor: data.factor}),
     strings.previewOrders].forEach(function (line) { $list.append($('<li>').text(line)); });
    data.deactivated.forEach(function (method) { $off.append($('<li>').text(method.title)); });
    this.find('currency-deactivated-text').text(format(strings.previewDeactivated, {currency: data.currency}));
    this.find('currency-deactivated').prop('hidden', !data.deactivated.length);
    this.pendingCurrency = data.currency;
    this.find('currency-preview').prop('hidden', false);
  };

  StoreSettings.prototype.hideCurrencyPreview = function () {
    this.pendingCurrency = null;
    this.find('currency-preview').prop('hidden', true);
  };

  /* Saves the previewed currency. Only the version and the currency change, so unsaved typing is kept. */
  StoreSettings.prototype.changeCurrency = function () {
    var self = this;
    var code = this.pendingCurrency;
    if (!code) { return; }
    this.button('confirm-currency').prop('disabled', true);
    this.enqueue(function () {
      return self.send(self.urls.currency, {code: code, version: self.saved.version})
        .done(self.safe(function (data) {
          self.saved.version = data.version;
          self.saved.currency = data.currency;
          self.currencyTouched = false;
          self.hideCurrencyPreview();
          self.update();
          self.toast(format(self.strings.currencyChanged, {currency: data.currency}), 'success');
        }))
        .fail(self.safe(function (xhr) { self.handleError(xhr); }))
        .always(self.safe(function () { self.button('confirm-currency').prop('disabled', false); }));
    });
  };

  /* ---------- feedback ---------- */

  StoreSettings.prototype.handleError = function (xhr) {
    var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
    if (xhr.status === 409) { this.find('stale').prop('hidden', false); return; }
    if (xhr.status === 403) { this.toast(this.strings.forbidden, 'danger'); return; }
    if (xhr.status === 400 && this.showErrors(errors)) { this.toast(this.strings.fixErrors, 'danger'); return; }
    this.toast((errors.__all__ || [])[0] || this.strings.failed, 'danger');
  };

  /* Puts field errors next to their fields. Returns false when none of them belongs to a field. */
  StoreSettings.prototype.showErrors = function (errors) {
    var self = this, shown = false;
    Object.keys(errors).forEach(function (field) {
      // Match the key against the attribute instead of building a selector from server-supplied text.
      var $target = self.$root.find('[data-error-for]').filter(function () {
        return $(this).attr('data-error-for') === field;
      });
      if (field !== '__all__' && $target.length) {
        $target.text([].concat(errors[field]).map(String).join(' '));
        if (/^[a-z_]+$/.test(field)) { self.field(field).addClass('is-invalid'); }
        shown = true;
      }
    });
    return shown;
  };

  StoreSettings.prototype.clearErrors = function () {
    this.$root.find('[data-error-for]').text('');
    this.$form.find('.is-invalid').removeClass('is-invalid');
  };

  StoreSettings.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert settings-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  /* ---------- events ---------- */

  StoreSettings.prototype.bind = function () {
    var self = this;
    var $dropzone = this.find('dropzone');
    var $file = this.find('logo-file');

    this.$form.on('input change', 'input:not([type=file])', function () {
      $(this).removeClass('is-invalid');
      self.update();
    });
    this.$form.on('submit', function (event) { event.preventDefault(); self.save(); });
    this.$root.on('click', '[data-action=save]', function () { self.save(); });
    this.$root.on('click', '[data-action=discard]', function () { self.discard(); });
    this.$root.on('click', '[data-action=reload]', function () { self.leaving = true; window.location.reload(); });
    this.$root.on('click', '[data-action=choose-logo]', function () { $file.trigger('click'); });
    this.$root.on('click', '[data-action=remove-logo]', function () { self.removeLogo(); });
    this.$root.on('click', '[data-action=test-email]', function () { self.sendTestEmail(); });
    this.$root.on('click', '[data-action=preview-currency]', function () { self.previewCurrency(); });
    this.$root.on('click', '[data-action=confirm-currency]', function () { self.changeCurrency(); });
    this.$root.on('click', '[data-action=cancel-currency]', function () { self.hideCurrencyPreview(); });
    this.find('currency-select').on('change', function () {
      self.currencyTouched = true;
      self.hideCurrencyPreview();  // a preview is only valid for the currency it was made for
    });
    $file.on('change', function () {
      self.uploadLogo(this.files[0]);
      this.value = '';
    });
    $dropzone.on('dragenter dragover', function (event) {
      event.preventDefault();
      $dropzone.addClass('is-dragover');
    }).on('dragleave drop', function () {
      $dropzone.removeClass('is-dragover');
    }).on('drop', function (event) {
      event.preventDefault();
      var files = event.originalEvent.dataTransfer && event.originalEvent.dataTransfer.files;
      self.uploadLogo(files && files[0]);
    });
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

  /* ---------- email server (shown only to superusers and staff allowed to change it) ---------- */

  /* Its own form, endpoint and version. The password is write-only: the server only says whether one is saved,
     and the field is never filled in. An empty password keeps the saved one. */
  function MailServer(element, settings) {
    this.$root = $(element);
    this.settings = settings;  // the page's controller: toast, csrf and the request queue
    this.strings = settings.strings;
    this.url = this.$root.data('mailUrl');
    this.saved = null;
    this.bind();
    this.load();
  }

  MailServer.prototype.field = function (name) { return this.$root.find('[name=' + name + ']'); };

  MailServer.prototype.load = function () {
    var self = this, settings = this.settings;
    settings.enqueue(function () {
      return $.getJSON(self.url)
        .done(settings.safe(function (data) { self.fill(data); }))
        .fail(settings.safe(function () { settings.toast(self.strings.loadFailed, 'danger'); }));
    });
  };

  MailServer.prototype.fill = function (data) {
    this.saved = data;
    this.field('enabled').prop('checked', !!data.enabled);
    this.field('host').val(data.host);
    this.field('port').val(data.port);
    setSelect(this.field('security'), data.security);
    this.field('username').val(data.username);
    this.field('password').val('');
    this.field('clear_password').prop('checked', false);
    this.clearErrors();
    this.update();
  };

  MailServer.prototype.values = function () {
    var port = this.field('port').val();
    return {
      enabled: this.field('enabled').prop('checked'),
      host: this.field('host').val().trim(),
      port: /^[0-9]{1,5}$/.test(port) ? parseInt(port, 10) : port,
      security: this.field('security').val(),
      username: this.field('username').val(),
      password: this.field('password').val(),
      clear_password: this.field('clear_password').prop('checked')
    };
  };

  MailServer.prototype.isDirty = function () {
    var saved = this.saved, values = this.values();
    if (!saved) { return false; }
    return values.password !== '' || values.clear_password ||
      ['enabled', 'host', 'port', 'security', 'username'].some(function (name) { return values[name] !== saved[name]; });
  };

  MailServer.prototype.update = function () {
    var saved = this.saved || {};
    var enabled = this.field('enabled').prop('checked');
    this.$root.find('[data-role=mail-fields]').prop('disabled', !enabled);
    this.$root.find('[data-role=mail-off-hint]').prop('hidden', enabled);
    this.$root.find('[data-role=mail-password-saved]').prop('hidden', !saved.password_set);
    this.$root.find('[data-role=mail-clear-row]').prop('hidden', !saved.password_set);
    this.$root.find('[data-action=save-mail]').prop('disabled', !this.isDirty());
  };

  MailServer.prototype.save = function () {
    var self = this, settings = this.settings;
    if (!this.isDirty()) { return; }
    var payload = $.extend({version: this.saved.version}, this.values());
    if (payload.password === '') { delete payload.password; }
    this.clearErrors();
    this.$root.find('[data-action=save-mail]').prop('disabled', true);
    settings.enqueue(function () {
      return settings.send(self.url, payload)
        .done(settings.safe(function (data) {
          self.fill(data);
          settings.toast(self.strings.mailSaved, 'success');
        }))
        .fail(settings.safe(function (xhr) { self.handleError(xhr); }))
        .always(settings.safe(function () { self.update(); }));
    });
  };

  MailServer.prototype.handleError = function (xhr) {
    var errors = (xhr.responseJSON && xhr.responseJSON.errors) || {};
    if (xhr.status === 409) { this.settings.find('stale').prop('hidden', false); return; }
    if (xhr.status === 403) { this.settings.toast(this.strings.mailForbidden, 'danger'); return; }
    if (xhr.status === 400 && this.showErrors(errors)) { this.settings.toast(this.strings.fixErrors, 'danger'); return; }
    this.settings.toast((errors.__all__ || [])[0] || this.strings.failed, 'danger');
  };

  MailServer.prototype.showErrors = function (errors) {
    var self = this, shown = false;
    Object.keys(errors).forEach(function (field) {
      var $target = self.$root.find('[data-mail-error-for]').filter(function () {
        return $(this).attr('data-mail-error-for') === field;
      });
      if (field !== '__all__' && $target.length) {
        $target.text([].concat(errors[field]).map(String).join(' '));
        if (/^[a-z_]+$/.test(field)) { self.field(field).addClass('is-invalid'); }
        shown = true;
      }
    });
    return shown;
  };

  MailServer.prototype.clearErrors = function () {
    this.$root.find('[data-mail-error-for]').text('');
    this.$root.find('.is-invalid').removeClass('is-invalid');
  };

  MailServer.prototype.bind = function () {
    var self = this;
    this.$root.on('input change', 'input, select', function () {
      var name = this.name;
      $(this).removeClass('is-invalid');
      // the field's message belongs to the value that was refused, not to what is being typed now
      self.$root.find('[data-mail-error-for]').filter(function () {
        return $(this).attr('data-mail-error-for') === name;
      }).text('');
      self.update();
    });
    this.$root.on('submit', function (event) { event.preventDefault(); self.save(); });
    $(window).on('beforeunload', function (event) {
      if (self.settings.leaving || !self.isDirty()) { return undefined; }
      event.preventDefault();
      event.originalEvent.returnValue = self.strings.mailUnsaved;
      return self.strings.mailUnsaved;
    });
  };

  $(function () {
    var element = document.getElementById('store-settings');
    if (!element) { return; }
    var strings = JSON.parse(document.getElementById('store-settings-strings').textContent);
    var settings = new StoreSettings(element, strings);
    var mail = $(element).find('[data-role=mail]')[0];
    if (mail) { new MailServer(mail, settings); }  // eslint-disable-line no-new
  });
}(jQuery));
