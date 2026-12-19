import datetime
from unittest import mock

from django.conf import settings
from django.contrib.admin.sites import site
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages.storage.fallback import FallbackStorage
from django.core.exceptions import PermissionDenied
from django.db import connection
from django.template import Context, Template
from django.test import Client, RequestFactory, override_settings
from django.urls import resolve, reverse

from apps.subscriptions.models import (Entitlement, SubscriptionEvent, SubscriptionSettings,
                                       TenantEntitlementOverride, TenantSubscription, Tier, TierEntitlement)
from apps.subscriptions.tests.utils import TODAY, SubscriptionTestCase, make_tier, set_value, subscribe

SUBSCRIPTION_MODELS = [Entitlement, Tier, TenantSubscription, TenantEntitlementOverride, SubscriptionEvent,
                       SubscriptionSettings]


def fake_user(superuser, has_perm=False):
    # A stand-in user: the admin only reads these attributes.
    return mock.Mock(pk=990, is_authenticated=True, is_active=True, is_staff=True, is_superuser=superuser,
                     has_perm=mock.Mock(return_value=has_perm),
                     get_username=mock.Mock(return_value='acme-test-root'))


class AdminTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        # Pages use {% static %}; the manifest storage has no manifest in tests.
        static = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        static.enable()
        self.addCleanup(static.disable)
        # RequestFactory requests come from 'testserver'; the platform admin only answers on listed hosts.
        hosts = override_settings(PLATFORM_ADMIN_HOSTS=['testserver'])
        hosts.enable()
        self.addCleanup(hosts.disable)
        self.sub = subscribe(self.tenant, make_tier())
        self.superuser = fake_user(superuser=True)
        self.model_admin = site._registry[TenantSubscription]
        self.factory = RequestFactory()

    def _request(self, method='get', data=None, user=None):
        request = getattr(self.factory, method)('/admin/', data or {})
        request.user = user or self.superuser
        request._dont_enforce_csrf_checks = True
        request.session = {}
        request._messages = FallbackStorage(request)
        return request

    def _public(self):
        connection.set_schema_to_public()
        self.addCleanup(connection.set_tenant, self.tenant)

    def _events(self, action=None):
        events = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk)
        return events.filter(action=action) if action else events

    # --- schema and permission gate ---------------------------------------------------------------

    def test_refused_on_store_schema(self):
        # SubscriptionTestCase leaves the connection on the store schema.
        self.assertFalse(self.model_admin.has_module_permission(self._request()))
        self.assertFalse(self.model_admin.has_view_permission(self._request()))

    def test_every_subscription_admin_refused_on_store_schema_even_for_superuser(self):
        request = self._request()
        for model in SUBSCRIPTION_MODELS:
            model_admin = site._registry[model]
            with self.subTest(model=model.__name__):
                self.assertFalse(model_admin.has_module_permission(request))
                self.assertFalse(model_admin.has_view_permission(request))
                self.assertFalse(model_admin.has_add_permission(request))
                self.assertFalse(model_admin.has_change_permission(request))
                self.assertFalse(model_admin.has_delete_permission(request))
            for inline in model_admin.get_inline_instances(request):
                with self.subTest(inline=type(inline).__name__):
                    self.assertFalse(inline.has_view_permission(request))
                    self.assertFalse(inline.has_change_permission(request))

    def test_action_views_refused_on_store_schema(self):
        for view in (self.model_admin.extend_grace_view, self.model_admin.suspend_view,
                     self.model_admin.unsuspend_view):
            with self.subTest(view=view.__name__), self.assertRaises(PermissionDenied):
                view(self._request('post', {'note': 'ACME-TEST', 'until': '2030-07-01'}), str(self.sub.pk))
        self.assertFalse(self._events().exists())

    def test_attention_tag_is_empty_on_store_schema(self):
        rendered = Template('{% load subscription_tags %}{% subscriptions_attention request as rows %}'
                            '{{ rows|length }}').render(Context({'request': self._request()}))
        self.assertEqual(rendered, '0')

    def test_allowed_on_public_schema_for_superuser_or_permission_only(self):
        self._public()
        self.assertTrue(self.model_admin.has_change_permission(self._request()))
        self.assertFalse(self.model_admin.has_change_permission(self._request(user=fake_user(False))))
        self.assertTrue(self.model_admin.has_change_permission(self._request(user=fake_user(False, True))))
        self.assertFalse(self.model_admin.has_module_permission(self._request(user=AnonymousUser())))

    def test_non_staff_or_inactive_users_are_refused_on_public_schema(self):
        self._public()
        for attrs in ({'is_staff': False}, {'is_active': False}):
            user = fake_user(True)
            for name, value in attrs.items():
                setattr(user, name, value)
            with self.subTest(**attrs):
                self.assertFalse(self.model_admin.has_view_permission(self._request(user=user)))

    def test_action_views_refused_without_permission(self):
        self._public()
        with self.assertRaises(PermissionDenied):
            self.model_admin.suspend_view(self._request('post', {'note': 'ACME-TEST'}, user=fake_user(False)),
                                          str(self.sub.pk))
        self.assertFalse(self._events().exists())

    # --- action views -----------------------------------------------------------------------------

    def test_extend_grace_view(self):
        self._public()
        until = (TODAY + datetime.timedelta(days=20)).isoformat()
        response = self.model_admin.extend_grace_view(
            self._request('post', {'until': until, 'note': 'ACME-TEST'}), str(self.sub.pk))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(TenantSubscription.objects.get(pk=self.sub.pk).grace_until.isoformat(), until)
        event = SubscriptionEvent.objects.filter(tenant_id=self.tenant.pk).first()
        self.assertEqual((event.action, event.actor_id), ('grace_extended', 990))

    def test_get_shows_the_form_and_changes_nothing(self):
        self._public()
        response = self.model_admin.suspend_view(self._request('get', {'note': 'ACME-TEST'}), str(self.sub.pk))
        self.assertEqual(response.status_code, 200)
        page = response.render().content.decode()
        self.assertIn('csrfmiddlewaretoken', page)
        self.assertIn('method="post"', page)
        self.assertIsNone(TenantSubscription.objects.get(pk=self.sub.pk).suspended_at)
        self.assertFalse(self._events().exists())

    def test_note_is_required_for_actions(self):
        self._public()
        for view, data in ((self.model_admin.suspend_view, {}),
                           (self.model_admin.unsuspend_view, {'note': '   '}),
                           (self.model_admin.extend_grace_view, {'until': '2030-07-20'})):
            with self.subTest(view=view.__name__):
                response = view(self._request('post', data), str(self.sub.pk))
                self.assertEqual(response.status_code, 200)
                self.assertIn('note', response.context_data['form'].errors)
        self.assertFalse(self._events().exists())

    def test_service_errors_are_shown_on_the_form(self):
        self._public()
        response = self.model_admin.extend_grace_view(
            self._request('post', {'until': TODAY.isoformat(), 'note': 'ACME-TEST'}), str(self.sub.pk))
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context_data['form'].errors)
        self.assertFalse(self._events().exists())

    def test_suspend_and_unsuspend_views(self):
        self._public()
        response = self.model_admin.suspend_view(self._request('post', {'note': 'ACME-TEST reason'}),
                                                 str(self.sub.pk))
        self.assertEqual(response.status_code, 302)
        sub = TenantSubscription.objects.get(pk=self.sub.pk)
        self.assertIsNotNone(sub.suspended_at)
        self.assertEqual(sub.suspended_reason, 'ACME-TEST reason')
        response = self.model_admin.unsuspend_view(self._request('post', {'note': 'ACME-TEST back'}),
                                                   str(self.sub.pk))
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(TenantSubscription.objects.get(pk=self.sub.pk).suspended_at)
        self.assertEqual(list(self._events().values_list('action', flat=True)), ['unsuspended', 'suspended'])

    def test_action_urls_enforce_csrf(self):
        self._public()
        for name in ('extend_grace', 'suspend', 'unsuspend'):
            url = reverse('admin:subscriptions_tenantsubscription_{}'.format(name), args=[self.sub.pk])
            request = self.factory.post(url, {'note': 'ACME-TEST', 'until': '2030-07-20'})
            request.user = self.superuser
            request.session = {}
            request._messages = FallbackStorage(request)
            match = resolve(url)
            with self.subTest(name=name):
                self.assertEqual(match.func(request, *match.args, **match.kwargs).status_code, 403)
        self.assertFalse(self._events().exists())

    def test_note_is_not_logged(self):
        self._public()
        with self.assertLogs('primzel.audit', level='INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            self.model_admin.suspend_view(self._request('post', {'note': 'ACME-TEST-SECRET-NOTE'}), str(self.sub.pk))
        self.assertTrue(logs.output)
        self.assertNotIn('ACME-TEST-SECRET-NOTE', '\n'.join(logs.output))

    # --- subscription and override forms ----------------------------------------------------------

    def test_subscription_save_goes_through_the_service(self):
        self._public()
        other = make_tier('acme-test-other')
        form_class = self.model_admin.get_form(self._request(), self.sub, change=True)
        form = form_class({'tier': other.pk, 'current_period_end': '2030-08-01', 'billing_cycle': 'annual',
                           'note': 'ACME-TEST upgrade'}, instance=self.sub)
        self.assertTrue(form.is_valid(), form.errors)
        obj = self.model_admin.save_form(self._request('post'), form, change=True)
        self.model_admin.save_model(self._request('post'), obj, form, change=True)
        sub = TenantSubscription.objects.get(pk=self.sub.pk)
        self.assertEqual((sub.tier, sub.billing_cycle), (other, 'annual'))
        event = self._events('tier_changed').get()
        self.assertEqual((event.details['new_tier'], event.note, event.actor_id),
                         ('acme-test-other', 'ACME-TEST upgrade', 990))

    def test_subscription_form_requires_a_note_and_keeps_the_tenant(self):
        self._public()
        request = self._request()
        self.assertIn('tenant', self.model_admin.get_readonly_fields(request, self.sub))
        form_class = self.model_admin.get_form(request, self.sub, change=True)
        form = form_class({'tier': self.sub.tier.pk, 'current_period_end': '2030-08-01',
                           'billing_cycle': 'monthly'}, instance=self.sub)
        self.assertFalse(form.is_valid())
        self.assertIn('note', form.errors)

    def test_add_forms_never_offer_the_public_tenant(self):
        from django_tenants.utils import get_public_schema_name, get_tenant_model
        self._public()
        public = get_tenant_model().objects.get(schema_name=get_public_schema_name())
        feature = Entitlement.objects.get(key='dashboard.banners')
        cases = ((TenantSubscription, {'tier': self.sub.tier.pk, 'current_period_end': '2030-08-01',
                                       'billing_cycle': 'monthly', 'note': 'ACME-TEST'}),
                 (TenantEntitlementOverride, {'entitlement': feature.pk, 'enabled': 'on', 'limit': 0,
                                              'note': 'ACME-TEST'}))
        for model, data in cases:
            form_class = site._registry[model].get_form(self._request())
            with self.subTest(model=model.__name__):
                queryset = form_class().fields['tenant'].queryset
                self.assertIn(self.tenant, queryset)
                self.assertNotIn(public, queryset)
                form = form_class(dict(data, tenant=public.pk))
                self.assertFalse(form.is_valid())
                self.assertIn('tenant', form.errors)

    def test_override_form_rejects_a_limit_on_a_feature(self):
        self._public()
        override_admin = site._registry[TenantEntitlementOverride]
        form_class = override_admin.get_form(self._request())
        feature = Entitlement.objects.get(key='dashboard.banners')
        form = form_class({'tenant': self.tenant.pk, 'entitlement': feature.pk, 'enabled': 'on', 'limit': 5,
                           'note': 'ACME-TEST'})
        self.assertFalse(form.is_valid())
        self.assertIn('limit', form.errors)

    def test_override_save_writes_an_event_with_values(self):
        self._public()
        override_admin = site._registry[TenantEntitlementOverride]
        request = self._request('post')
        form_class = override_admin.get_form(request)
        feature = Entitlement.objects.get(key='dashboard.banners')
        form = form_class({'tenant': self.tenant.pk, 'entitlement': feature.pk, 'enabled': 'on', 'limit': 0,
                           'note': 'ACME-TEST promo'})
        self.assertTrue(form.is_valid(), form.errors)
        override_admin.save_model(request, override_admin.save_form(request, form, change=False), form, False)
        event = self._events('override_set').get()
        self.assertEqual(event.details['new']['enabled'], True)

    # --- tiers ------------------------------------------------------------------------------------

    def _tier_post(self, tier, note='ACME-TEST tier edit', **row_changes):
        """POST data for the Tier change form, with the inline rows as they are now plus row_changes."""
        data = {'name': tier.name, 'slug': tier.slug, 'description': tier.description,
                'grace_days': tier.grace_days, 'display_order': tier.display_order, 'note': note}
        data.update({flag: 'on' for flag in ('is_public', 'is_fallback', 'is_trial') if getattr(tier, flag)})
        rows = list(TierEntitlement.objects.filter(tier=tier, entitlement__is_active=True)
                    .select_related('entitlement'))
        data.update({'values-TOTAL_FORMS': len(rows), 'values-INITIAL_FORMS': len(rows),
                     'values-MIN_NUM_FORMS': 0, 'values-MAX_NUM_FORMS': 1000})
        for index, row in enumerate(rows):
            values = {'enabled': row.enabled, 'limit': row.limit, 'unlimited': row.unlimited}
            values.update(row_changes.get(row.entitlement.key, {}))
            prefix = 'values-{}-'.format(index)
            data[prefix + 'id'] = row.pk
            data[prefix + 'tier'] = tier.pk
            data[prefix + 'limit'] = values['limit']
            for flag in ('enabled', 'unlimited'):
                if values[flag]:
                    data[prefix + flag] = 'on'
        return data

    def _change_tier(self, tier, data):
        tier_admin = site._registry[Tier]
        request = self._request('post', data)
        with mock.patch.object(tier_admin, 'log_change'):
            return tier_admin.changeform_view(request, str(tier.pk))

    def test_tier_value_edit_writes_an_event_for_each_subscribed_store(self):
        self._public()
        tier = self.sub.tier
        response = self._change_tier(tier, self._tier_post(tier, **{'catalogue.max_products': {'limit': 25}}))
        self.assertEqual(response.status_code, 302, getattr(response, 'context_data', {}).get('errors'))
        row = TierEntitlement.objects.get(tier=tier, entitlement__key='catalogue.max_products')
        self.assertEqual(row.limit, 25)
        event = self._events('tier_edited').get()
        self.assertEqual(event.details['tier'], tier.slug)
        self.assertEqual(event.details['keys'], ['catalogue.max_products'])
        self.assertEqual(event.details['changes']['catalogue.max_products']['new'],
                         {'enabled': False, 'limit': 25, 'unlimited': False})
        self.assertEqual((event.note, event.actor_id), ('ACME-TEST tier edit', 990))

    def test_tier_edit_requires_a_note(self):
        self._public()
        tier = self.sub.tier
        response = self._change_tier(tier, self._tier_post(tier, note='', **{'catalogue.max_products': {'limit': 25}}))
        self.assertEqual(response.status_code, 200)
        self.assertNotEqual(TierEntitlement.objects.get(tier=tier, entitlement__key='catalogue.max_products').limit, 25)
        self.assertFalse(self._events().exists())

    def test_tier_value_rejects_a_limit_on_a_feature(self):
        self._public()
        tier = self.sub.tier
        set_value(tier, 'dashboard.banners', enabled=True)
        response = self._change_tier(tier, self._tier_post(tier, **{'dashboard.banners': {'limit': 3}}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(TierEntitlement.objects.get(tier=tier, entitlement__key='dashboard.banners').limit, 0)
        self.assertFalse(self._events().exists())

    def test_fallback_tier_cannot_be_unticked(self):
        self._public()
        fallback = Tier.fallback()
        data = self._tier_post(fallback)
        data.pop('is_fallback')
        response = self._change_tier(fallback, data)
        self.assertEqual(response.status_code, 200)
        self.assertIn('is_fallback', response.context_data['adminform'].form.errors)
        self.assertTrue(Tier.objects.get(pk=fallback.pk).is_fallback)
        self.assertEqual(Tier.objects.filter(is_fallback=True).count(), 1)

    def test_unticking_the_fallback_says_to_tick_another_tier(self):
        self._public()
        fallback = Tier.fallback()
        data = self._tier_post(fallback)
        data.pop('is_fallback')
        response = self._change_tier(fallback, data)
        errors = response.context_data['adminform'].form.errors['is_fallback']
        self.assertIn('tick another tier', ' '.join(errors))

    def test_ticking_fallback_on_another_tier_moves_the_role(self):
        self._public()
        old = Tier.fallback()
        tier = self.sub.tier
        data = self._tier_post(tier, note='ACME-TEST move it')
        data['is_fallback'] = 'on'
        with self.assertLogs('primzel.audit', 'INFO') as logs, self.captureOnCommitCallbacks(execute=True):
            response = self._change_tier(tier, data)
        self.assertEqual(response.status_code, 302, getattr(response, 'context_data', {}).get('errors'))
        self.assertEqual(list(Tier.objects.filter(is_fallback=True)), [tier])
        self.assertFalse(Tier.objects.get(pk=old.pk).is_fallback)
        self.assertTrue(any('action=fallback_changed' in line for line in logs.output))
        self.assertNotIn('ACME-TEST move it', ''.join(logs.output))

    def test_ticking_fallback_on_a_new_tier_moves_the_role(self):
        self._public()
        tier_admin = site._registry[Tier]
        data = {'name': 'ACME-TEST new', 'slug': 'acme-test-new', 'description': '', 'is_fallback': 'on',
                'grace_days': 7, 'display_order': 0, 'note': 'ACME-TEST add',
                'values-TOTAL_FORMS': 0, 'values-INITIAL_FORMS': 0, 'values-MIN_NUM_FORMS': 0,
                'values-MAX_NUM_FORMS': 1000}
        request = self._request('post', data)
        with mock.patch.object(tier_admin, 'log_addition'):
            response = tier_admin.changeform_view(request)
        self.assertEqual(response.status_code, 302, getattr(response, 'context_data', {}).get('errors'))
        self.assertEqual([t.slug for t in Tier.objects.filter(is_fallback=True)], ['acme-test-new'])

    def test_the_fallback_help_text_explains_the_move(self):
        self._public()
        model_admin = site._registry[Tier]
        text = ' '.join(str(options.get('description', '')) for _, options in
                        model_admin.get_fieldsets(self._request(), None))
        self.assertIn('moves the fallback role', text)
        self.assertIn('5 minutes', text)

    def test_fallback_tier_can_still_be_edited(self):
        self._public()
        fallback = Tier.fallback()
        data = self._tier_post(fallback)
        data['grace_days'] = fallback.grace_days + 1
        response = self._change_tier(fallback, data)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Tier.objects.get(pk=fallback.pk).is_fallback)

    def test_fallback_tier_cannot_be_bulk_deleted(self):
        self._public()
        tier_admin = site._registry[Tier]
        spare = make_tier('acme-test-spare')
        with self.assertRaises(PermissionDenied):
            tier_admin.delete_queryset(self._request('post'), Tier.objects.filter(pk__in=[Tier.fallback().pk, spare.pk]))
        self.assertIsNotNone(Tier.fallback())
        self.assertTrue(Tier.objects.filter(pk=spare.pk).exists())
        with self.assertRaises(PermissionDenied):
            tier_admin.delete_model(self._request('post'), Tier.fallback())
        self.assertIsNotNone(Tier.fallback())

    def test_admin_pages_explain_the_cache_delay(self):
        self._public()
        for model in (Tier, TenantSubscription):
            model_admin = site._registry[model]
            text = ' '.join(str(options.get('description', '')) for _, options in
                            model_admin.get_fieldsets(self._request(), None))
            with self.subTest(model=model.__name__):
                self.assertIn('5 minutes', text)

    # --- read-only events and protected tiers -----------------------------------------------------

    def test_events_are_read_only_and_fallback_tier_undeletable(self):
        self._public()
        event_admin = site._registry[SubscriptionEvent]
        request = self._request()
        self.assertTrue(event_admin.has_view_permission(request))
        self.assertFalse(event_admin.has_add_permission(request))
        self.assertFalse(event_admin.has_change_permission(request))
        self.assertFalse(event_admin.has_delete_permission(request))
        tier_admin = site._registry[Tier]
        self.assertFalse(tier_admin.has_delete_permission(request, Tier.fallback()))

    def test_attention_tag_lists_stores_on_public_schema(self):
        self._public()
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - datetime.timedelta(days=1),
                                                                 grace_until=TODAY + datetime.timedelta(days=3))
        rendered = Template('{% load subscription_tags %}{% subscriptions_attention request as rows %}'
                            '{% for row in rows %}{{ row.status }};{% endfor %}').render(
            Context({'request': self._request()}))
        self.assertIn('grace', rendered)

    def test_admin_index_shows_attention_block_on_public_schema_only(self):
        TenantSubscription.objects.filter(pk=self.sub.pk).update(current_period_end=TODAY - datetime.timedelta(days=1),
                                                                 grace_until=TODAY + datetime.timedelta(days=3))
        store_page = site.index(self._request()).render().content.decode()
        self.assertNotIn('Stores that need attention', store_page)
        self.assertNotIn('Tiers and subscriptions', store_page)
        self._public()
        public_page = site.index(self._request()).render().content.decode()
        self.assertIn('Stores that need attention', public_page)
        self.assertIn(reverse('admin:subscriptions_tenantsubscription_extend_grace', args=[self.sub.pk]),
                      public_page)


ALLOWED_HOST = 'acme-test-admin.example.test'
OTHER_HOST = 'acme-test-other.example.test'


class PlatformAdminHostTests(SubscriptionTestCase):
    """The platform admin answers only on PLATFORM_ADMIN_HOSTS; an empty setting means nowhere."""

    def setUp(self):
        super().setUp()
        static = override_settings(STORAGES={
            'default': {'BACKEND': 'django.core.files.storage.FileSystemStorage'},
            'staticfiles': {'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage'},
        })
        static.enable()
        self.addCleanup(static.disable)
        self.factory = RequestFactory()
        # Pages look up the Site for the request's host.
        from django.contrib.sites.models import Site
        for host in (ALLOWED_HOST, OTHER_HOST, self.domain.domain):
            Site.objects.get_or_create(domain=host, defaults={'name': 'ACME-TEST'})
        Site.objects.clear_cache()
        self.addCleanup(Site.objects.clear_cache)

    def _hosts(self, hosts):
        hosts = override_settings(PLATFORM_ADMIN_HOSTS=hosts)
        hosts.enable()
        self.addCleanup(hosts.disable)

    def _request(self, host):
        request = self.factory.get('/admin/', HTTP_HOST=host)
        request.user = fake_user(superuser=True)
        return request

    def _public(self):
        connection.set_schema_to_public()
        self.addCleanup(connection.set_tenant, self.tenant)

    def test_can_manage_only_on_an_allowed_host(self):
        from apps.subscriptions.admin import can_manage
        self._hosts([ALLOWED_HOST])
        self._public()
        self.assertTrue(can_manage(self._request(ALLOWED_HOST)))
        self.assertTrue(can_manage(self._request(ALLOWED_HOST.upper() + ':8443')))
        self.assertFalse(can_manage(self._request(OTHER_HOST)))

    def test_empty_setting_denies_everywhere(self):
        from apps.subscriptions.admin import can_manage
        self._public()
        for hosts in ([], ['']):
            self._hosts(hosts)
            with self.subTest(hosts=hosts):
                self.assertFalse(can_manage(self._request(ALLOWED_HOST)))
                self.assertFalse(can_manage(self._request('testserver')))

    def test_public_admin_login_refused_on_other_hosts(self):
        self._hosts([ALLOWED_HOST])
        url = reverse('admin:login')
        self.assertEqual(Client(HTTP_HOST=OTHER_HOST).get(url).status_code, 404)
        self.assertEqual(Client(HTTP_HOST=OTHER_HOST).post(url, {'username': 'acme-test', 'password': 'x'})
                         .status_code, 404)
        self.assertEqual(Client(HTTP_HOST=ALLOWED_HOST).get(url).status_code, 200)

    def test_public_admin_login_refused_when_setting_empty(self):
        self._hosts([])
        self.assertEqual(Client(HTTP_HOST=ALLOWED_HOST).get(reverse('admin:login')).status_code, 404)

    def test_action_urls_need_an_integer_id(self):
        from django.contrib.auth import get_user_model
        self._hosts([ALLOWED_HOST])
        changelist = reverse('admin:subscriptions_tenantsubscription_changelist')
        for name in ('extend-grace', 'suspend', 'unsuspend'):
            url_name = 'subscriptions_tenantsubscription_' + name.replace('-', '_')
            with self.subTest(name=name):
                self.assertEqual(resolve('{}12/{}/'.format(changelist, name)).url_name, url_name)
                self.assertNotEqual(resolve('{}acme-test/{}/'.format(changelist, name)).url_name, url_name)
        # End to end on the public schema: a non-integer id is never a server error.
        self._public()
        admin_user = get_user_model().objects.create_superuser('acme-test-platform', 'acme-test@example.test',
                                                               None)
        client = Client(HTTP_HOST=ALLOWED_HOST)
        client.force_login(admin_user)
        events = SubscriptionEvent.objects.count()
        response = client.get('{}acme-test/suspend/'.format(changelist), follow=True)
        self.assertIn(response.status_code, (200, 404))
        self.assertEqual(SubscriptionEvent.objects.count(), events)

    def test_store_admin_login_unchanged(self):
        from django_tenants.test.client import TenantClient
        self._hosts([])
        self.assertEqual(TenantClient(self.tenant).get(reverse('admin:login')).status_code, 200)


class SharedAuthSettingsTests(SubscriptionTestCase):
    def test_auth_apps_are_shared_and_installed_once(self):
        from e_store_primzel.settings import install_apps
        for app in ('django.contrib.contenttypes', 'django.contrib.auth', 'django.contrib.sessions',
                    'django.contrib.admin', 'django.contrib.messages'):
            with self.subTest(app=app):
                self.assertIn(app, install_apps.SHARED_APPS)
                self.assertIn(app, install_apps.TENANT_APPS)
        shared = install_apps.SHARED_APPS
        self.assertLess(shared.index('django.contrib.contenttypes'), shared.index('django.contrib.auth'))
        self.assertEqual(len(settings.INSTALLED_APPS), len(set(settings.INSTALLED_APPS)))
        # That the public schema really gets the tables is tested in test_public_auth_migration.
