"""Test customers (with and without addresses) and a store staff user. All emails end in @example.test."""
import os
import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from oscar.core.loading import get_model

from apps.sandbox import scenarios
from apps.sandbox.seeders.base import Seeder
from apps.sandbox.seeders.shipping import ensure_countries

Country = get_model('address', 'Country')
UserAddress = get_model('address', 'UserAddress')

PASSWORD_ENV = 'SEED_USER_PASSWORD'


def seed_user(ctx, spec, is_staff=False):
    """Create or update a user. A new user gets SEED_USER_PASSWORD or a generated password (printed once)."""
    User = get_user_model()
    user = User.objects.filter(email__iexact=spec['email']).first()
    created = user is None
    if created:
        user = User(email=spec['email'], username=spec['email'][:150])
    user.first_name, user.last_name = spec['first_name'], spec['last_name']
    user.is_staff, user.is_active = is_staff, True
    password = os.getenv(PASSWORD_ENV, '')
    if password:
        user.set_password(password)
    elif created:
        generated = secrets.token_urlsafe(12)
        user.set_password(generated)
        ctx.passwords[spec['email']] = generated
    user.save()
    return user


def seed_address(user, country_code, index):
    country = Country.objects.filter(iso_3166_1_a2=country_code).first()
    if country is None:
        return
    line1 = 'ACME-TEST {} Test Street'.format(index + 1)
    UserAddress.objects.update_or_create(user=user, line1=line1, defaults={
        'first_name': user.first_name, 'last_name': user.last_name, 'line4': 'ACME-TEST City',
        'postcode': 'AC{} 1ME'.format(index + 1), 'country': country,
        'phone_number': '', 'is_default_for_shipping': index == 0, 'is_default_for_billing': index == 0})


class CustomersSeeder(Seeder):
    name = 'customers'

    def seed(self, ctx):
        ensure_countries()
        for spec in scenarios.CUSTOMERS:
            if not ctx.wants(spec):
                continue
            user = seed_user(ctx, spec)
            for index, code in enumerate(spec['addresses']):
                seed_address(user, ctx.domestic_country if code == 'domestic' else code, index)
            ctx.manifest.add('user', spec['email'], spec['purpose'])
        if ctx.wants(scenarios.STAFF):
            staff = seed_user(ctx, scenarios.STAFF, is_staff=True)
            permissions = []
            for name in scenarios.STAFF['permissions']:
                app_label, codename = name.split('.')
                permissions += list(Permission.objects.filter(content_type__app_label=app_label, codename=codename))
            staff.user_permissions.set(permissions)
            ctx.manifest.add('user', scenarios.STAFF['email'], scenarios.STAFF['purpose'])

    def reset(self, ctx):
        emails = [spec['email'] for spec in scenarios.CUSTOMERS] + [scenarios.STAFF['email']]
        users = get_user_model().objects.filter(email__in=emails)
        count = users.count()
        users.delete()
        return {'users': count}
