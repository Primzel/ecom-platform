from django.contrib.auth import get_user_model
from django_tenants.utils import get_tenant_domain_model
from oscar.core.loading import get_model

from apps.subscriptions.guards import FeatureDisabled, LimitReached, check_can_create, require_feature
from apps.subscriptions.tests.utils import (SubscriptionTestCase, make_category, make_product, make_tier, make_user,
                                            set_value, subscribe)
from apps.subscriptions.usage import count_usage

Product = get_model('catalogue', 'Product')


class GuardTests(SubscriptionTestCase):
    def setUp(self):
        super().setUp()
        self.tier = make_tier()
        set_value(self.tier, 'catalogue.max_products', limit=2)
        set_value(self.tier, 'catalogue.max_categories', limit=1)
        set_value(self.tier, 'staff.max_users', limit=1)
        set_value(self.tier, 'domains.max_custom', limit=0)
        subscribe(self.tenant, self.tier)

    def test_require_feature(self):
        with self.assertRaises(FeatureDisabled):
            require_feature(self.tenant, 'dashboard.banners')
        set_value(self.tier, 'dashboard.banners', enabled=True)
        require_feature(self.tenant, 'dashboard.banners')

    def test_product_limit_blocks_create_only(self):
        first = make_product('ACME-TEST 1')
        make_product('ACME-TEST 2')
        with self.assertRaises(LimitReached) as ctx:
            make_product('ACME-TEST 3')
        self.assertEqual(ctx.exception.limit_value, 2)
        first.title = 'ACME-TEST edited'
        first.save()  # edits are never blocked
        first.delete()  # deletes are never blocked
        make_product('ACME-TEST 3')

    def test_child_products_are_not_counted(self):
        parent = make_product('ACME-TEST parent')
        parent.structure = Product.PARENT
        parent.save()
        Product.objects.create(parent=parent, structure=Product.CHILD, title='ACME-TEST child')
        self.assertEqual(count_usage(self.tenant, 'catalogue.max_products'), 1)

    def test_category_limit(self):
        make_category('ACME-TEST A')
        with self.assertRaises(LimitReached):
            make_category('ACME-TEST B')

    def test_staff_limit_on_create_and_promotion(self):
        make_user('acme-test-staff-1', staff=True)
        customer = make_user('acme-test-customer')
        customer.is_staff = True
        with self.assertRaises(LimitReached):
            customer.save()
        with self.assertRaises(LimitReached):
            make_user('acme-test-staff-2', staff=True)
        get_user_model().objects.filter(username='acme-test-staff-1').update(is_active=False)
        make_user('acme-test-staff-3', staff=True)

    def test_custom_domain_limit(self):
        Domain = get_tenant_domain_model()
        with self.assertRaises(LimitReached):
            Domain.objects.create(tenant=self.tenant, domain='acme-test-extra.example.test', is_primary=False)

    def test_check_can_create_unlimited(self):
        set_value(self.tier, 'catalogue.max_products', unlimited=True)
        for n in range(3):
            make_product('ACME-TEST {}'.format(n))
        check_can_create(self.tenant, 'catalogue.max_products')
