"""Navigation menus (the storefront "Departments" mega-menu) and the flat pages they link to."""
from django.contrib.flatpages.models import FlatPage
from django.contrib.sites.models import Site
from django.core.files.base import ContentFile
from django.db import connection, transaction
from django.utils.text import slugify
from django_tenants.utils import get_tenant_domain_model
from oscar.core.loading import get_model

from apps.sandbox import scenarios
from apps.sandbox.seeders.base import PREFIX, Seeder
from apps.sandbox.seeders.catalogue import IMAGE_COLORS, png_bytes
from apps.sandbox.seeders.links import FLAT_PAGE_PREFIX, link_fields

Menu = get_model('configurable_menu', 'PartnerConfigurableMenu')
MenuItem = get_model('configurable_menu', 'PartnerConfigurableMenuItem')

TARGET_FIELDS = tuple(MenuItem.TARGET_FIELDS.values())


class MenusSeeder(Seeder):
    name = 'menus'
    depends_on = ('catalogue', 'site')

    def seed(self, ctx):
        self.seed_flat_pages(ctx)
        for spec in scenarios.MENUS:
            if ctx.wants(spec):
                self.seed_menu(ctx, spec)

    def seed_flat_pages(self, ctx):
        domains = get_tenant_domain_model().objects.filter(tenant=connection.tenant).values_list('domain', flat=True)
        sites = list(Site.objects.filter(domain__in=list(domains)))
        for spec in scenarios.FLAT_PAGES:
            if not ctx.wants(spec):
                continue
            page, _ = FlatPage.objects.update_or_create(url=spec['url'], defaults={
                'title': spec['title'], 'content': spec['content']})
            page.sites.set(sites)
            ctx.manifest.add('page', spec['url'], spec['purpose'])

    def seed_menu(self, ctx, spec):
        menu, _ = Menu.objects.get_or_create(title=spec['title'])
        self.seed_items(ctx, menu, None, spec['items'])
        status = 'ok'
        if spec.get('primary'):
            current = Menu.objects.filter(is_primary=True).exclude(pk=menu.pk).first()
            if current is None or current.title.startswith(PREFIX):
                if not menu.is_primary:
                    menu.make_primary()
            else:
                # The store has its own primary menu: never take over its real navigation.
                status = 'not primary'
        if spec.get('footer'):
            current = Menu.objects.filter(is_footer=True).exclude(pk=menu.pk).first()
            if current is None or current.title.startswith(PREFIX):
                if not menu.is_footer:
                    menu.make_footer()
            else:
                # The store has its own footer menu: never take over its real footer.
                status = 'not footer'
        # A new version, so the storefront's cached menu tree is rebuilt.
        menu.touch()
        ctx.manifest.add('menu', spec['title'], spec['purpose'], status=status)

    def seed_items(self, ctx, menu, parent, items):
        for spec in items:
            if not ctx.wants(spec):
                continue
            fields = link_fields(spec['link'])
            if fields is None:
                ctx.manifest.add('menu item', spec['label'][:40], 'link target not seeded', status='skipped')
                continue
            siblings = (parent.get_children() if parent is not None
                        else MenuItem.get_root_nodes().filter(patner_menu=menu))
            node = siblings.filter(name=spec['label']).first()
            values = dict({field: '' if field == 'link_url' else None for field in TARGET_FIELDS}, **fields)
            values.update(name=spec['label'], is_public=spec.get('visible', True),
                          open_in_new_tab=spec.get('new_tab', False),
                          description='ACME-TEST: {}'.format(spec['purpose']))
            if node is None:
                node = MenuItem(patner_menu=menu, **values)
                self.set_image(node, spec)
                node = parent.add_child(instance=node) if parent is not None else MenuItem.add_root(instance=node)
            else:
                for field, value in values.items():
                    setattr(node, field, value)
                self.set_image(node, spec)
                node.save()
            self.seed_items(ctx, menu, node, spec.get('children', []))

    def set_image(self, node, spec):
        if not spec.get('image') or node.image:
            return  # keep the stored file rather than uploading a new copy on every run
        color = IMAGE_COLORS[sum(map(ord, spec['label'])) % len(IMAGE_COLORS)]
        node.image.save('acme-test-menu-{}-{}.png'.format(slugify(spec['label'])[:40], color[1:]),
                        ContentFile(png_bytes('ACME-TEST {}'.format(spec['label']), color, (700, 650))), save=False)

    def reset(self, ctx):
        menus = Menu.objects.filter(title__startswith=PREFIX)
        items = MenuItem.objects.filter(patner_menu__in=menus)
        files = [item.image for item in items.exclude(image='')]
        # Files are removed only once the deletion commits, so a cancelled reset keeps them.
        transaction.on_commit(lambda: [f.delete(save=False) for f in files])
        counts = {'menu items': items.count(), 'menus': menus.count()}
        menus.delete()
        pages = FlatPage.objects.filter(url__startswith=FLAT_PAGE_PREFIX)
        counts['flat pages'] = pages.count()
        pages.delete()
        return counts
