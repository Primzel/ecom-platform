"""Product classes, attributes of every type, options, categories, standalone and variant products."""
import datetime
import io

from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone
from oscar.apps.catalogue.categories import create_from_breadcrumbs
from oscar.core.loading import get_model

from apps.sandbox import scenarios
from apps.sandbox.seeders.base import PREFIX, Seeder

AttributeOption = get_model('catalogue', 'AttributeOption')
AttributeOptionGroup = get_model('catalogue', 'AttributeOptionGroup')
Category = get_model('catalogue', 'Category')
Option = get_model('catalogue', 'Option')
Partner = get_model('partner', 'Partner')
Product = get_model('catalogue', 'Product')
ProductAttribute = get_model('catalogue', 'ProductAttribute')
ProductClass = get_model('catalogue', 'ProductClass')
ProductImage = get_model('catalogue', 'ProductImage')
ProductRecommendation = get_model('catalogue', 'ProductRecommendation')

# Option types that pick from an option group.
GROUP_OPTION_TYPES = {'select', 'radio', 'multi_select', 'checkbox'}
GROUP_ATTRIBUTE_TYPES = {'option', 'multi_option'}
IMAGE_COLORS = ['#f4c542', '#e76f51', '#2a9d8f', '#264653', '#8ab17d']


def png_bytes(label, color, size=(600, 600)):
    """A generated PNG with a label (product key, slide heading) written on it."""
    from PIL import Image, ImageDraw
    width, height = size
    image = Image.new('RGB', size, color)
    draw = ImageDraw.Draw(image)
    draw.rectangle((20, 20, width - 20, height - 20), outline='white', width=6)
    draw.text((40, height // 2 - 20), label, fill='white', font_size=34)
    buffer = io.BytesIO()
    image.save(buffer, format='PNG')
    return buffer.getvalue()


def option_groups():
    groups = {}
    for code, (name, values) in scenarios.OPTION_GROUPS.items():
        group, _ = AttributeOptionGroup.objects.update_or_create(code=code, defaults={'name': name})
        for value in values:
            AttributeOption.objects.get_or_create(group=group, option=value)
        groups[code] = group
    return groups


def attribute_types():
    return [choice[0] for choice in ProductAttribute.TYPE_CHOICES]


def option_types():
    return [choice[0] for choice in Option.TYPE_CHOICES]


def sample_attribute_value(attribute, partner):
    """A fake value for an attribute of any type."""
    group_options = list(attribute.option_group.options.order_by('id')) if attribute.option_group else []
    values = {
        'text': 'ACME-TEST text', 'integer': 42, 'boolean': True, 'float': 1.5,
        'richtext': '<p><strong>ACME-TEST</strong> rich text</p>',
        'date': datetime.date(2026, 1, 1),
        'datetime': timezone.make_aware(datetime.datetime(2026, 1, 1, 12, 0)),
        'option': group_options[0] if group_options else None,
        'multi_option': group_options[:2],
        'entity': partner,
        'file': ContentFile(b'ACME-TEST file attribute\n', name='acme-test.txt'),
        'image': ContentFile(png_bytes('ACME-TEST attr', '#888888'), name='acme-test-attribute.png'),
    }
    return values.get(attribute.type)


class CatalogueSeeder(Seeder):
    name = 'catalogue'

    def seed(self, ctx):
        self.partners = {name: Partner.objects.get_or_create(name=name)[0] for name in scenarios.PARTNERS}
        self.groups = option_groups()
        self.classes = self.seed_classes(ctx)
        self.options = self.seed_options()
        self.categories = self.seed_categories(ctx)
        for scenario in scenarios.STANDALONE:
            if ctx.wants(scenario) and scenario['class'] in self.classes:
                self.seed_standalone(scenario)
                ctx.manifest.add('product', scenario['upc'], scenario['purpose'])
        for scenario in scenarios.PARENTS:
            if ctx.wants(scenario):
                self.seed_parent(scenario)
                ctx.manifest.add('product', scenario['upc'], scenario['purpose'])
        self.seed_recommendations()

    # -- classes, attributes, options, categories ---------------------------------------------------------

    def seed_classes(self, ctx):
        classes = {}
        for key, spec in scenarios.PRODUCT_CLASSES.items():
            if not ctx.wants(spec):
                continue
            product_class, _ = ProductClass.objects.update_or_create(name=spec['name'], defaults={
                'requires_shipping': spec['requires_shipping'], 'track_stock': spec['track_stock']})
            attributes = list(spec['attributes'])
            if spec.get('all_attribute_types'):
                attributes += [('acme_{}'.format(kind), 'ACME-TEST {}'.format(kind), kind, False,
                                'acme-test-colors' if kind in GROUP_ATTRIBUTE_TYPES else None)
                               for kind in attribute_types()]
            for code, name, kind, required, group in attributes:
                ProductAttribute.objects.update_or_create(product_class=product_class, code=code, defaults={
                    'name': name, 'type': kind, 'required': required,
                    'option_group': self.groups[group] if group else None})
            classes[key] = product_class
            ctx.manifest.add('class', spec['name'], 'shipping={} track_stock={}'.format(
                spec['requires_shipping'], spec['track_stock']))
        return classes

    def seed_options(self):
        options = []
        for code, name, kind, required in scenarios.OPTIONS:
            options.append(Option.objects.update_or_create(code=code, defaults={
                'name': name, 'type': kind, 'required': required})[0])
        for kind in option_types():
            options.append(Option.objects.update_or_create(code='acme-test-opt-{}'.format(kind), defaults={
                'name': 'ACME-TEST {} option'.format(kind), 'type': kind, 'required': False,
                'option_group': self.groups['acme-test-colors'] if kind in GROUP_OPTION_TYPES else None})[0])
        return options

    def seed_categories(self, ctx):
        categories = {}
        for spec in scenarios.CATEGORIES:
            if not ctx.wants(spec):
                continue
            category = create_from_breadcrumbs(' > '.join(spec['path']))
            is_public = spec.get('is_public', True)
            if category.is_public != is_public:
                category.is_public = is_public
                category.save()
            categories[spec['path'][-1]] = category
        return categories

    # -- products ---------------------------------------------------------------------------------------

    def seed_standalone(self, scenario):
        product, _ = Product.objects.update_or_create(upc=scenario['upc'], defaults={
            'structure': Product.STANDALONE, 'title': scenario['title'], 'slug': scenario['upc'].lower(),
            'description': scenario.get('description', 'ACME-TEST synthetic product. Not for sale.'),
            'product_class': self.classes[scenario['class']], 'is_public': scenario.get('is_public', True),
            'parent': None})
        self.set_category(product, scenario.get('category'))
        self.set_images(product, scenario['images'])
        if scenario.get('all_options'):
            product.product_options.set(self.options)
        if scenario.get('all_attribute_values'):
            partner = self.partners[scenarios.PARTNER]
            filled = set(product.attribute_values.values_list('attribute__code', flat=True))
            for attribute in product.product_class.attributes.all():
                if attribute.type in ('file', 'image') and attribute.code in filled:
                    continue  # keep the stored file rather than uploading a new copy on every run
                value = sample_attribute_value(attribute, partner)
                if value is not None and value != []:
                    attribute.save_value(product, value)
        return product

    def seed_parent(self, scenario):
        product_class = self.classes['apparel']
        attributes = {a.code: a for a in product_class.attributes.filter(code__in=['color', 'size'])}
        parent, _ = Product.objects.update_or_create(upc=scenario['upc'], defaults={
            'structure': Product.PARENT, 'title': scenario['title'], 'product_class': product_class,
            'slug': scenario['upc'].lower(),
            'description': 'ACME-TEST synthetic parent product. Not for sale.', 'is_public': True, 'parent': None})
        self.set_category(parent, scenario.get('category'))
        self.set_images(parent, 1)
        for color, size, _price, _stock, is_public in scenario['variants']:
            upc = child_upc(scenario['upc'], color, size)
            child, _ = Product.objects.update_or_create(upc=upc, defaults={'slug': upc.lower(),
                'structure': Product.CHILD, 'parent': parent, 'product_class': None, 'is_public': is_public,
                'title': '{} {} {}'.format(scenario['title'], color, size)})
            attributes['color'].save_value(child, color)
            attributes['size'].save_value(child, size)
        return parent

    def set_category(self, product, name):
        if name and name in self.categories:
            product.categories.set([self.categories[name]])

    def set_images(self, product, count):
        existing = product.images.count()
        if existing == count:
            return
        for image in product.images.all():
            image.original.delete(save=False)
            image.delete()
        offset = sum(map(ord, product.upc))  # a stable colour per product, so cards are easy to tell apart
        for index in range(count):
            label = '{} #{}'.format(product.upc, index + 1)
            color = IMAGE_COLORS[(offset + index) % len(IMAGE_COLORS)]
            # The colour is in the name: thumbnail caches key on it, so a changed image gets a new thumbnail.
            ProductImage.objects.create(
                product=product, display_order=index, caption='ACME-TEST image {}'.format(index + 1),
                original=ContentFile(png_bytes(label, color),
                                     name='{}-{}-{}.png'.format(product.upc.lower(), index + 1, color[1:])))

    def seed_recommendations(self):
        for primary_upc, upcs in scenarios.RECOMMENDATIONS.items():
            primary = Product.objects.filter(upc=primary_upc).first()
            if primary is None:
                continue
            for ranking, upc in enumerate(upcs):
                recommendation = Product.objects.filter(upc=upc).first()
                if recommendation is not None:
                    ProductRecommendation.objects.update_or_create(
                        primary=primary, recommendation=recommendation, defaults={'ranking': len(upcs) - ranking})

    # -- reset ------------------------------------------------------------------------------------------

    def reset(self, ctx):
        counts = {}
        products = Product.objects.filter(upc__startswith=PREFIX)
        files = [image.original for image in ProductImage.objects.filter(product__in=products)]
        # Files are removed only once the deletion commits, so a cancelled reset keeps them.
        transaction.on_commit(lambda: [f.delete(save=False) for f in files])
        counts['products'] = products.count()
        products.filter(structure=Product.CHILD).delete()
        products.delete()
        roots = list(Category.get_root_nodes().filter(name__startswith=PREFIX))
        counts['categories'] = sum(root.get_descendant_count() + 1 for root in roots)
        for root in roots:
            root.delete()
        counts['options'] = delete_counted(Option.objects.filter(code__startswith='acme-test'))
        for label, queryset in (('product classes', ProductClass.objects.filter(name__startswith=PREFIX)),
                                ('option groups', AttributeOptionGroup.objects.filter(code__startswith='acme-test')),
                                ('partners', Partner.objects.filter(name__in=scenarios.PARTNERS))):
            try:
                with transaction.atomic():
                    counts[label] = delete_counted(queryset)
            except ProtectedError:
                # Non-seed data uses a seeded class or partner: leave those rows alone.
                counts['{} kept (in use)'.format(label)] = queryset.count()
        return counts


def delete_counted(queryset):
    count = queryset.count()
    queryset.delete()
    return count


def child_upc(parent_upc, color, size):
    return '{}-{}-{}'.format(parent_upc, color.upper(), size.upper())
