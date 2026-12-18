from django.db import migrations

from apps.dashboard.banners.legacy import convert_legacy_html

FIELDS = ['position', 'heading', 'subheading', 'button_text', 'link_type', 'link_url', 'alt_text', 'is_visible']


def forwards(apps, schema_editor):
    """Number slides in creation order and fill the structured fields from the old HTML.
    The HTML itself stays in legacy_content, so the reverse step has nothing to undo."""
    Banner = apps.get_model('banners', 'Banner')
    Slide = apps.get_model('banners', 'BannerImage')
    for banner in Banner.objects.all():
        for position, slide in enumerate(Slide.objects.filter(banner=banner).order_by('pk')):
            converted = convert_legacy_html(slide.legacy_content)
            slide.position = position
            slide.heading = converted['heading']
            slide.subheading = converted['subheading']
            slide.button_text = converted['button_text']
            slide.link_type = 'url' if converted['link_url'] else ''
            slide.link_url = converted['link_url']
            slide.alt_text = banner.title[:255]
            slide.is_visible = True
            slide.save(update_fields=FIELDS)


class Migration(migrations.Migration):

    dependencies = [
        ('banners', '0005_slide_editor_fields'),
    ]

    operations = [
        migrations.RunPython(forwards, migrations.RunPython.noop),
    ]
