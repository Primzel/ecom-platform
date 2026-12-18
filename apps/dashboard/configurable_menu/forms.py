"""Validation for menu JSON payloads. ModelForm runs the model's clean() as well."""
from django import forms
from oscar.core.loading import get_model

PartnerConfigurableMenu = get_model('configurable_menu', 'PartnerConfigurableMenu')
PartnerConfigurableMenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')


class MenuForm(forms.ModelForm):
    class Meta:
        model = PartnerConfigurableMenu
        fields = ['title']


class MenuItemDataForm(forms.ModelForm):
    class Meta:
        model = PartnerConfigurableMenuItem
        fields = ['name', 'link_type', 'link_category', 'link_product', 'link_page', 'link_url', 'is_public',
                  'open_in_new_tab']


# Legacy forms used by the old dashboard views; removed together with those views (plan Task 4).
from treebeard.forms import movenodeform_factory  # noqa: E402

PartnerMenuItemForm = movenodeform_factory(
    PartnerConfigurableMenuItem,
    fields=['name', 'description', 'image', 'patner_menu', 'included_categories'])


class PartnerConfigurableMenuForm(forms.ModelForm):
    class Meta:
        model = PartnerConfigurableMenu
        fields = '__all__'
