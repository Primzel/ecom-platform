/* Menu editor: drag-and-drop/keyboard tree, edit panel, preview.
   Uses jQuery, jquery-sortable and select2, which the Oscar dashboard layout already loads.
   Every change is saved at once; after each save (or error) the tree is reloaded from the server,
   so the server stays the source of truth. User content is always inserted with .text(). */
(function ($) {
  'use strict';

  var MAX_DEPTH = 3;

  function format(template, values) {
    return template.replace(/%\((\w+)\)s/g, function (_, key) { return values[key]; });
  }

  function MenuEditor(element, strings) {
    var data = $(element).data();
    this.$root = $(element);
    this.strings = strings;
    this.urls = {
      tree: data.treeUrl, create: data.createUrl, update: data.updateUrl, move: data.moveUrl,
      remove: data.deleteUrl, image: data.imageUrl, targets: data.targetsUrl, preview: data.previewUrl
    };
    this.csrf = this.$root.find('input[name=csrfmiddlewaretoken]').val();
    this.$tree = this.$root.find('[data-role=tree]');
    this.$panel = this.$root.find('[data-role=panel]');
    this.$panelEmpty = this.$root.find('[data-role=panel-empty]');
    this.$form = this.$root.find('[data-role=item-form]');
    this.$preview = this.$root.find('[data-role=preview]');
    this.$toast = this.$root.find('[data-role=toast]');
    this.version = null;
    this.roots = [];
    this.items = {};
    this.collapsed = {};
    this.selectedId = null;
    this.newParentId = null;
    this.editing = false;
    this.focusId = null;
    this.renders = 0;
    this.bind();
    this.initPickers();
    this.loadTree();
  }

  MenuEditor.prototype.itemUrl = function (template, id) {
    return template.replace(/\/items\/0\//, '/items/' + id + '/');
  };

  /* ---------- server ---------- */

  MenuEditor.prototype.post = function (url, payload) {
    var self = this;
    return $.ajax({
      url: url, method: 'POST', contentType: 'application/json', dataType: 'json',
      data: JSON.stringify($.extend({version: this.version}, payload || {})),
      headers: {'X-CSRFToken': this.csrf}
    }).fail(function (xhr) { self.handleError(xhr); });
  };

  MenuEditor.prototype.handleError = function (xhr) {
    var body = xhr.responseJSON || {};
    var errors = body.errors || {};
    if (xhr.status === 409) {
      this.toast(this.strings.stale, 'warning');
    } else if (xhr.status === 400) {
      var shown = this.showFieldErrors(errors);
      this.toast(shown ? this.strings.fixErrors : ((errors.__all__ || [])[0] || this.strings.failed), 'danger');
    } else if (xhr.status === 403) {
      this.toast(this.strings.forbidden, 'danger');
    } else {
      this.toast(this.strings.failed, 'danger');
    }
    this.loadTree();
  };

  MenuEditor.prototype.loadTree = function () {
    var self = this;
    return $.getJSON(this.urls.tree).done(function (data) {
      self.version = data.version;
      self.roots = data.items;
      self.items = {};
      self.index(data.items, null, 1);
      if (self.selectedId && !self.items[self.selectedId]) { self.closePanel(); }
      self.renderTree();
      self.refreshPreview();
    });
  };

  MenuEditor.prototype.index = function (nodes, parentId, depth) {
    var self = this;
    nodes.forEach(function (node) {
      node.parentId = parentId;
      node.depth = depth;
      self.items[node.id] = node;
      self.index(node.children, node.id, depth + 1);
    });
  };

  MenuEditor.prototype.siblingsOf = function (node) {
    return node.parentId ? this.items[node.parentId].children : this.roots;
  };

  MenuEditor.prototype.subtreeHeight = function (id) {
    var self = this;
    return this.items[id].children.reduce(function (height, child) {
      return Math.max(height, 1 + self.subtreeHeight(child.id));
    }, 0);
  };

  MenuEditor.prototype.countDescendants = function (node) {
    var self = this;
    return node.children.reduce(function (sum, child) { return sum + 1 + self.countDescendants(child); }, 0);
  };

  /* ---------- tree ---------- */

  MenuEditor.prototype.renderTree = function () {
    var $old = this.$tree.children('ol.menu-tree');
    if ($old.length && $old.data('sortable')) { $old.sortable('destroy'); }
    this.$tree.empty();
    if (!this.roots.length) {
      this.$tree.append($('<p class="text-muted mb-2">').text(this.strings.empty));
    }
    this.$tree.append(this.buildList(this.roots));
    this.initSortable();
    if (this.focusId && this.items[this.focusId]) {
      this.$tree.find('li[data-id=' + this.focusId + '] > .menu-row').trigger('focus');
    }
  };

  MenuEditor.prototype.buildList = function (nodes) {
    var self = this;
    var $list = $('<ol class="menu-tree" role="group">');
    nodes.forEach(function (node, index) { $list.append(self.buildItem(node, index, nodes.length)); });
    return $list;
  };

  MenuEditor.prototype.button = function (action, text, extraClass) {
    return $('<button type="button">').addClass(extraClass || 'dropdown-item').attr('data-action', action).text(text);
  };

  MenuEditor.prototype.buildItem = function (node, index, count) {
    var s = this.strings;
    var a = s.actions;
    var $li = $('<li class="menu-node">').attr('data-id', node.id);
    var $row = $('<div class="menu-row" tabindex="0" role="treeitem">')
      .attr('aria-level', node.depth)
      .toggleClass('active', node.id === this.selectedId);

    if (node.children.length) {
      var collapsed = !!this.collapsed[node.id];
      $row.attr('aria-expanded', String(!collapsed));
      $row.append(this.button('toggle', collapsed ? '▸' : '▾', 'btn btn-link btn-sm menu-toggle')
        .attr('aria-label', collapsed ? a.expand : a.collapse));
    } else {
      $row.append('<span class="menu-toggle-spacer"></span>');
    }
    $row.append($('<span class="menu-handle" aria-hidden="true">').text('☰'));
    $row.append($('<span class="menu-label">').text(node.label));
    $row.append($('<span class="badge badge-light">')
      .text(s.types[node.link_type] + (node.target_label ? ': ' + node.target_label : '')));
    if (!node.visible) { $row.append($('<span class="badge badge-secondary">').text(s.hidden)); }
    if (node.broken) { $row.append($('<span class="badge badge-warning">').text(s.broken)); }

    var canNest = node.depth < MAX_DEPTH;
    var canIndent = index > 0 && node.depth + this.subtreeHeight(node.id) < MAX_DEPTH;
    var $menu = $('<div class="dropdown-menu dropdown-menu-right">')
      .append(this.button('add-child', a.addChild).prop('disabled', !canNest))
      .append(this.button('move-up', a.moveUp).prop('disabled', index === 0))
      .append(this.button('move-down', a.moveDown).prop('disabled', index === count - 1))
      .append(this.button('indent', a.indent).prop('disabled', !canIndent))
      .append(this.button('outdent', a.outdent).prop('disabled', !node.parentId))
      .append('<div class="dropdown-divider"></div>')
      .append(this.button('delete', a.delete).addClass('text-danger'));
    var $actions = $('<span class="menu-actions">');
    if (canNest) {
      $actions.append(this.button('add-child', '+', 'btn btn-sm btn-outline-primary mr-1').attr('aria-label', a.addChild));
    }
    $actions.append($('<span class="dropdown d-inline-block">')
      .append($('<button type="button" class="btn btn-sm btn-light" data-toggle="dropdown" aria-haspopup="true" aria-expanded="false">')
        .attr('aria-label', a.more).text('⋯'))
      .append($menu));
    $row.append($actions);

    $li.append($row);
    var $children = this.buildList(node.children);
    if (this.collapsed[node.id]) { $children.addClass('d-none'); }
    $li.append($children);
    return $li;
  };

  MenuEditor.prototype.initSortable = function () {
    var self = this;
    this.renders += 1;
    this.$tree.children('ol.menu-tree').sortable({
      group: 'menu-tree-' + this.renders,
      handle: '.menu-handle',
      itemSelector: 'li.menu-node',
      containerSelector: 'ol.menu-tree',
      placeholder: '<li class="menu-placeholder"></li>',
      isValidTarget: function ($item, container) {
        if ($.contains($item[0], container.el[0])) { return false; }
        var depth = container.el.parents('li.menu-node').not($item).length + 1;
        return depth + self.subtreeHeight(+$item.data('id')) <= MAX_DEPTH;
      },
      onDrop: function ($item, container, _super, event) {
        _super($item, container, _super, event);
        self.dropped($item);
      }
    });
  };

  MenuEditor.prototype.dropped = function ($item) {
    var id = +$item.data('id');
    var $prev = $item.prev('li.menu-node');
    var $next = $item.next('li.menu-node');
    var $parent = $item.parent().closest('li.menu-node');
    var payload;
    if ($prev.length) {
      payload = {target_id: +$prev.data('id'), position: 'after'};
    } else if ($next.length) {
      payload = {target_id: +$next.data('id'), position: 'before'};
    } else if ($parent.length) {
      payload = {target_id: +$parent.data('id'), position: 'first-child'};
    } else {
      payload = {target_id: null};
    }
    this.move(id, payload);
  };

  MenuEditor.prototype.move = function (id, payload) {
    var self = this;
    this.focusId = id;
    this.post(this.itemUrl(this.urls.move, id), payload).done(function () {
      self.toast(self.strings.moved, 'success');
      self.loadTree();
    });
  };

  MenuEditor.prototype.action = function (name, id) {
    var node = this.items[id];
    var siblings = node ? this.siblingsOf(node) : [];
    var index = node ? siblings.indexOf(node) : -1;
    switch (name) {
      case 'toggle':
        this.collapsed[id] = !this.collapsed[id];
        this.focusId = id;
        this.renderTree();
        break;
      case 'add-child':
        if (node.depth < MAX_DEPTH) { this.collapsed[id] = false; this.openNew(id); }
        break;
      case 'move-up':
        if (index > 0) { this.move(id, {target_id: siblings[index - 1].id, position: 'before'}); }
        break;
      case 'move-down':
        if (index < siblings.length - 1) { this.move(id, {target_id: siblings[index + 1].id, position: 'after'}); }
        break;
      case 'indent':
        if (index > 0 && node.depth + this.subtreeHeight(id) < MAX_DEPTH) {
          this.collapsed[siblings[index - 1].id] = false;
          this.move(id, {target_id: siblings[index - 1].id, position: 'last-child'});
        }
        break;
      case 'outdent':
        if (node.parentId) { this.move(id, {target_id: node.parentId, position: 'after'}); }
        break;
      case 'delete':
        this.deleteItem(id);
        break;
    }
  };

  MenuEditor.prototype.deleteItem = function (id) {
    var self = this;
    var node = this.items[id];
    var descendants = this.countDescendants(node);
    var question = descendants
      ? format(this.strings.confirmDeleteTree, {label: node.label, count: descendants})
      : format(this.strings.confirmDelete, {label: node.label});
    if (!window.confirm(question)) { return; }
    this.post(this.itemUrl(this.urls.remove, id)).done(function () {
      if (self.selectedId === id) { self.closePanel(); }
      self.toast(self.strings.deleted, 'success');
      self.loadTree();
    });
  };

  /* ---------- panel ---------- */

  MenuEditor.prototype.initPickers = function () {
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

  MenuEditor.prototype.setLinkType = function (type) {
    this.$form.find('[name=link_type]').prop('checked', false)
      .filter('[value="' + type + '"]').prop('checked', true);
    this.$form.find('[data-link-field]').each(function () {
      $(this).prop('hidden', $(this).data('linkField') !== type);
    });
  };

  MenuEditor.prototype.setPicker = function (type, id, label) {
    var $select = this.$form.find('select[data-target-type=' + type + ']');
    $select.empty();
    if (id) { $select.append(new Option(label, id, true, true)); }
    $select.trigger('change');
  };

  MenuEditor.prototype.fillForm = function (node) {
    var self = this;
    this.clearFieldErrors();
    this.$form.find('[name=name]').val(node ? node.label : '');
    ['category', 'product', 'page'].forEach(function (type) {
      var current = node && node.link_type === type;
      self.setPicker(type, current ? node.target_id : null, current ? node.target_label : '');
    });
    this.$form.find('[name=link_url]').val(node ? node.link_url : '');
    this.$form.find('[name=is_public]').prop('checked', node ? node.visible : true);
    this.$form.find('[name=open_in_new_tab]').prop('checked', node ? node.new_tab : false);
    this.setLinkType(node ? node.link_type : 'category');
    this.fillImage(node);
  };

  /* Images belong to saved items, so the field shows only when editing one. */
  MenuEditor.prototype.fillImage = function (node) {
    var $field = this.$form.find('[data-role=image-field]');
    $field.prop('hidden', !node);
    $field.find('input[type=file]').val('');
    $field.find('.custom-file-label').text(this.imageLabel || (this.imageLabel = $field.find('.custom-file-label').text()));
    $field.find('[data-role=image-preview]').prop('hidden', !(node && node.image_url)).attr('src', (node && node.image_url) || '');
    $field.find('[data-action=remove-image]').prop('hidden', !(node && node.image_url));
  };

  MenuEditor.prototype.sendImage = function (file) {
    var self = this;
    var id = this.selectedId;
    var form = new FormData();
    form.append('version', this.version);
    if (file) { form.append('image', file); } else { form.append('remove', '1'); }
    this.clearFieldErrors();
    return $.ajax({
      url: this.itemUrl(this.urls.image, id), method: 'POST', data: form, dataType: 'json',
      processData: false, contentType: false, headers: {'X-CSRFToken': this.csrf}
    }).done(function () {
      self.toast(file ? self.strings.imageSaved : self.strings.imageRemoved, 'success');
      self.loadTree().done(function () { if (self.items[id]) { self.select(id); } });
    }).fail(function (xhr) { self.handleError(xhr); });
  };

  MenuEditor.prototype.showPanel = function (title) {
    this.$panel.find('[data-role=panel-title]').text(title);
    this.$panelEmpty.prop('hidden', true);
    this.$panel.prop('hidden', false);
    this.editing = true;
  };

  MenuEditor.prototype.closePanel = function () {
    this.selectedId = null;
    this.newParentId = null;
    this.editing = false;
    this.$panel.prop('hidden', true);
    this.$panelEmpty.prop('hidden', false);
    this.$tree.find('.menu-row.active').removeClass('active');
  };

  MenuEditor.prototype.select = function (id) {
    this.selectedId = id;
    this.newParentId = null;
    this.focusId = id;
    this.$tree.find('.menu-row.active').removeClass('active');
    this.$tree.find('li[data-id=' + id + '] > .menu-row').addClass('active');
    this.fillForm(this.items[id]);
    this.showPanel(this.strings.editItem);
    this.$form.find('[data-action=delete-selected]').prop('hidden', false);
  };

  MenuEditor.prototype.openNew = function (parentId) {
    this.selectedId = null;
    this.newParentId = parentId;
    this.$tree.find('.menu-row.active').removeClass('active');
    this.fillForm(null);
    this.showPanel(this.strings.newItem);
    this.$form.find('[data-action=delete-selected]').prop('hidden', true);
    this.$form.find('[name=name]').trigger('focus');
  };

  MenuEditor.prototype.formData = function () {
    var type = this.$form.find('[name=link_type]:checked').val() || '';
    var picked = function (form, name) { return type === name ? (form.find('[name=link_' + name + ']').val() || null) : null; };
    return {
      name: $.trim(this.$form.find('[name=name]').val()),
      link_type: type,
      link_category: picked(this.$form, 'category'),
      link_product: picked(this.$form, 'product'),
      link_page: picked(this.$form, 'page'),
      link_url: type === 'url' ? $.trim(this.$form.find('[name=link_url]').val()) : '',
      is_public: this.$form.find('[name=is_public]').is(':checked'),
      open_in_new_tab: this.$form.find('[name=open_in_new_tab]').is(':checked')
    };
  };

  MenuEditor.prototype.save = function () {
    var self = this;
    var data = this.formData();
    this.clearFieldErrors();
    if (this.selectedId) {
      var id = this.selectedId;
      this.post(this.itemUrl(this.urls.update, id), data).done(function () {
        self.toast(self.strings.saved, 'success');
        self.loadTree();
      });
    } else {
      this.post(this.urls.create, $.extend(data, {parent_id: this.newParentId})).done(function (response) {
        self.toast(self.strings.created, 'success');
        self.loadTree().done(function () { self.select(response.item.id); });
      });
    }
  };

  MenuEditor.prototype.clearFieldErrors = function () {
    this.$form.find('.is-invalid').removeClass('is-invalid');
    this.$form.find('[data-error-for]').text('');
  };

  MenuEditor.prototype.showFieldErrors = function (errors) {
    var self = this;
    var shown = false;
    if (!this.editing) { return false; }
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

  /* ---------- feedback ---------- */

  MenuEditor.prototype.toast = function (message, kind) {
    var $toast = this.$toast;
    clearTimeout(this.toastTimer);
    $toast.attr('class', 'alert menu-toast alert-' + kind).text(message).show();
    this.toastTimer = setTimeout(function () { $toast.fadeOut(200); }, kind === 'success' ? 2000 : 5000);
  };

  MenuEditor.prototype.refreshPreview = function () {
    this.$preview.attr('src', this.urls.preview + '?v=' + encodeURIComponent(this.version));
  };

  /* ---------- events ---------- */

  MenuEditor.prototype.bind = function () {
    var self = this;

    this.$root.on('click', '[data-action=add-root]', function () { self.openNew(null); });
    this.$root.on('click', '[data-action=expand-all]', function () { self.collapsed = {}; self.renderTree(); });
    this.$root.on('click', '[data-action=collapse-all]', function () {
      Object.keys(self.items).forEach(function (id) { if (self.items[id].children.length) { self.collapsed[id] = true; } });
      self.renderTree();
    });

    this.$tree.on('click', '[data-action]', function (event) {
      event.stopPropagation();
      if ($(this).prop('disabled')) { return; }
      self.action($(this).data('action'), +$(this).closest('li.menu-node').data('id'));
    });
    this.$tree.on('click', '.menu-row', function (event) {
      if ($(event.target).closest('.menu-actions, .menu-handle').length) { return; }
      self.select(+$(this).closest('li.menu-node').data('id'));
    });

    this.$tree.on('keydown', '.menu-row', function (event) {
      if (event.target !== this) { return; }
      var id = +$(this).closest('li.menu-node').data('id');
      var key = event.key;
      if (event.altKey && key === 'ArrowUp') { self.action('move-up', id); }
      else if (event.altKey && key === 'ArrowDown') { self.action('move-down', id); }
      else if (event.altKey && key === 'ArrowRight') { self.action('indent', id); }
      else if (event.altKey && key === 'ArrowLeft') { self.action('outdent', id); }
      else if (key === 'ArrowUp' || key === 'ArrowDown') {
        var $rows = self.$tree.find('.menu-row:visible');
        var next = $rows.index(this) + (key === 'ArrowUp' ? -1 : 1);
        if (next >= 0 && next < $rows.length) { $rows.eq(next).trigger('focus'); }
      }
      else if (key === 'Enter' || key === ' ') { self.select(id); }
      else if (key === 'Delete') { self.action('delete', id); }
      else { return; }
      event.preventDefault();
    });

    this.$form.on('change', '[name=link_type]', function () { self.setLinkType($(this).val()); });
    this.$form.on('submit', function (event) { event.preventDefault(); self.save(); });
    this.$form.on('change', 'input[name=image]', function () {
      if (this.files && this.files[0] && self.selectedId) {
        $(this).siblings('.custom-file-label').text(this.files[0].name);
        self.sendImage(this.files[0]);
      }
    });
    this.$form.on('click', '[data-action=remove-image]', function () {
      if (self.selectedId && window.confirm(self.strings.confirmRemoveImage)) { self.sendImage(null); }
    });
    this.$form.on('click', '[data-action=cancel]', function () { self.closePanel(); });
    this.$form.on('click', '[data-action=delete-selected]', function () {
      if (self.selectedId) { self.deleteItem(self.selectedId); }
    });
  };

  $(function () {
    var element = document.getElementById('menu-editor');
    if (element) {
      new MenuEditor(element, JSON.parse(document.getElementById('menu-editor-strings').textContent));
    }
  });
})(jQuery);
