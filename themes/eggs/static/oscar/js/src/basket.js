/*
 * Add-to-cart for parent products (variants) on listing cards, the quick view
 * and the product page.
 *
 * Markup contract (partials/product.html, partials/options/option_control.html):
 *   <form data-variant-form data-add-url-template="/basket/add/0/"
 *         data-variants-id="<json_script id>" data-msg-choose="... %(attr)s ..."
 *         data-msg-unavailable="...">
 *     inputs/selects with data-variant-attr="<attribute>"; each value is the
 *     comma-separated ids of the children with that attribute value.
 *     <div data-variant-error hidden></div>
 *   </form>
 *   <script type="application/json" id="<json_script id>">{"<child id>": {"price": "£10.00", ...}}</script>
 *   An element with data-variant-price in the enclosing .product-card / .product-details.
 *
 * The child is the one id in every selected value list. Each form is handled on
 * its own, so cards on the same page don't affect each other.
 */
(function (window, $) {
    'use strict';

    var FORM = 'form[data-variant-form]';

    function idsOf(value) {
        return value ? String(value).split(',') : [];
    }

    function intersect(lists) {
        return lists.reduce(function (acc, list) {
            return acc.filter(function (id) { return list.indexOf(id) !== -1; });
        });
    }

    /* Attribute names in the form, in page order. */
    function attributes($form) {
        var names = [];
        $form.find('[data-variant-attr]').each(function () {
            var name = $(this).attr('data-variant-attr');
            if (names.indexOf(name) === -1) { names.push(name); }
        });
        return names;
    }

    /* The selected value's id list for each attribute, or null if nothing is selected. */
    function selections($form) {
        var selected = {};
        $.each(attributes($form), function (_, name) {
            var $fields = $form.find('[data-variant-attr]').filter(function () {
                return $(this).attr('data-variant-attr') === name;
            });
            var value = $fields.is('select') ? $fields.val() : $fields.filter(':checked').val();
            selected[name] = value ? idsOf(value) : null;
        });
        return selected;
    }

    /* {complete, missing, childId}. childId is set only when the selection names exactly one child. */
    function resolve($form) {
        var selected = selections($form), lists = [], missing = null;
        $.each(selected, function (name, ids) {
            if (ids === null) { missing = missing || name; } else { lists.push(ids); }
        });
        if (missing !== null) { return {complete: false, missing: missing, childId: null}; }
        var matches = lists.length ? intersect(lists) : [];
        return {complete: true, missing: null, childId: matches.length ? matches[0] : null};
    }

    function variants($form) {
        var data = $form.data('variantsCache');
        if (data === undefined) {
            var script = document.getElementById($form.attr('data-variants-id'));
            try { data = script ? JSON.parse(script.textContent) : {}; } catch (e) { data = {}; }
            $form.data('variantsCache', data);
        }
        return data;
    }

    function showError($form, message) {
        var $error = $form.find('[data-variant-error]');
        $error.text(message || '');
        $error.prop('hidden', !message);
    }

    function priceElement($form) {
        return $form.closest('.product-card, .product-details').find('[data-variant-price]').first();
    }

    /* Show the selected child's price, or put the "From" price back. */
    function updatePrice($form, childId) {
        var $price = priceElement($form);
        if (!$price.length) { return; }
        if ($price.data('defaultHtml') === undefined) { $price.data('defaultHtml', $price.html()); }
        var variant = childId ? variants($form)[childId] : null;
        if (variant && variant.price) {
            $price.text(variant.price);
        } else {
            $price.html($price.data('defaultHtml'));
        }
    }

    /*
     * Dim the values that can't go with the other selections. They stay clickable,
     * so the customer can always change their mind. When a value is picked that
     * conflicts with another attribute's selection, that selection is cleared.
     */
    function refreshOptions($form, changedAttr) {
        var selected = selections($form);
        if (changedAttr && selected[changedAttr]) {
            $.each(selected, function (name, ids) {
                if (name !== changedAttr && ids && !intersect([ids, selected[changedAttr]]).length) {
                    clearAttribute($form, name);
                    selected[name] = null;
                }
            });
        }
        $form.find('[data-variant-attr]').each(function () {
            var $field = $(this), name = $field.attr('data-variant-attr');
            var others = [];
            $.each(selected, function (other, ids) { if (other !== name && ids) { others.push(ids); } });
            var mark = function ($el, value) {
                var ok = !value || !others.length || intersect(others.concat([idsOf(value)])).length > 0;
                $el.toggleClass('variant-unavailable', !ok);
                if ($el.is('input')) { $form.find('label[for="' + $el.attr('id') + '"]').toggleClass('variant-unavailable', !ok); }
            };
            if ($field.is('select')) {
                $field.find('option').each(function () { mark($(this), $(this).val()); });
            } else {
                mark($field, $field.val());
            }
        });
    }

    function clearAttribute($form, name) {
        $form.find('[data-variant-attr]').filter(function () {
            return $(this).attr('data-variant-attr') === name;
        }).each(function () {
            if ($(this).is('select')) { $(this).val(''); } else { $(this).prop('checked', false); }
        });
    }

    function onChange() {
        var $form = $(this).closest(FORM);
        refreshOptions($form, $(this).attr('data-variant-attr'));
        var result = resolve($form);
        showError($form, result.complete && !result.childId ? $form.attr('data-msg-unavailable') : '');
        updatePrice($form, result.childId);
    }

    /* Returns true if the form may submit; on success its action points at the child. */
    function prepareSubmit(form) {
        var $form = $(form);
        if (!$form.is(FORM)) { return true; }
        var result = resolve($form);
        if (!result.complete) {
            showError($form, ($form.attr('data-msg-choose') || '').replace('%(attr)s', result.missing));
            return false;
        }
        if (!result.childId || !/^\d+$/.test(result.childId)) {
            showError($form, $form.attr('data-msg-unavailable'));
            return false;
        }
        showError($form, '');
        $form.attr('action', $form.attr('data-add-url-template').replace(/\/0\/$/, '/' + result.childId + '/'));
        return true;
    }

    /*
     * Oscar's ui.js puts a clicked [data-loading-text] button into its "Adding..."
     * state on the next tick. When the submit is blocked here, undo that after it
     * runs, so the customer can try again.
     */
    function releaseButtons($form) {
        $form.find('[data-loading-text]').each(function () {
            var $btn = $(this), isInput = $btn.is('input');
            var original = isInput ? $btn.val() : $btn.html();
            setTimeout(function () {
                if (isInput) { $btn.val(original); } else { $btn.html(original); }
                $btn.removeClass('disabled').removeAttr('disabled').prop('disabled', false);
            });
        });
    }

    $(document).on('change', FORM + ' [data-variant-attr]', onChange);
    $(document).on('submit', FORM, function (event) {
        if (!prepareSubmit(this)) {
            event.preventDefault();
            releaseButtons($(this));
        }
    });

    // Kept for any template that still uses onsubmit="return addToBasketFormHandler(this)".
    window.addToBasketFormHandler = prepareSubmit;
}(window, window.jQuery));
