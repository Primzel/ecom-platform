import colorfield.fields
import django.db.models.deletion
from django.db import migrations, models

import apps.dashboard.banners.models
import apps.dashboard.configurable_menu.links


class Migration(migrations.Migration):

    dependencies = [
        ('banners', '0004_alter_bannerimage_color'),
        ('catalogue', '0029_product_code'),
        ('flatpages', '0001_initial'),
    ]

    operations = [
        # Existing rows get the migration time (the schema editor fills auto_now fields).
        migrations.AddField(model_name='banner', name='created_at',
                            field=models.DateTimeField(auto_now_add=True)),
        migrations.AddField(model_name='banner', name='updated_at', field=models.DateTimeField(auto_now=True)),
        migrations.RenameField(model_name='bannerimage', old_name='content', new_name='legacy_content'),
        migrations.AlterField(model_name='bannerimage', name='legacy_content',
                              field=models.TextField(blank=True, verbose_name='Original content')),
        migrations.AlterField(model_name='bannerimage', name='image', field=models.ImageField(
            blank=True, max_length=255, upload_to=apps.dashboard.banners.models.banner_image_upload_to, verbose_name='Desktop image')),
        migrations.AddField(model_name='bannerimage', name='mobile_image', field=models.ImageField(
            blank=True, max_length=255, upload_to=apps.dashboard.banners.models.banner_image_upload_to, verbose_name='Mobile image')),
        migrations.AddField(model_name='bannerimage', name='alt_text',
                            field=models.CharField(blank=True, max_length=255, verbose_name='Alt text')),
        migrations.AddField(model_name='bannerimage', name='heading',
                            field=models.CharField(blank=True, max_length=120, verbose_name='Heading')),
        migrations.AddField(model_name='bannerimage', name='subheading',
                            field=models.CharField(blank=True, max_length=255, verbose_name='Subheading')),
        migrations.AddField(model_name='bannerimage', name='button_text',
                            field=models.CharField(blank=True, max_length=40, verbose_name='Button text')),
        migrations.AddField(model_name='bannerimage', name='link_type', field=models.CharField(
            blank=True, choices=[('category', 'Category'), ('product', 'Product'), ('page', 'Page'), ('url', 'URL')],
            default='', max_length=16, verbose_name='Links to')),
        migrations.AddField(model_name='bannerimage', name='link_category', field=models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='catalogue.category', verbose_name='Category')),
        migrations.AddField(model_name='bannerimage', name='link_product', field=models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='catalogue.product', verbose_name='Product')),
        migrations.AddField(model_name='bannerimage', name='link_page', field=models.ForeignKey(
            blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+',
            to='flatpages.flatpage', verbose_name='Page')),
        migrations.AddField(model_name='bannerimage', name='link_url', field=models.CharField(
            blank=True, max_length=500, validators=[apps.dashboard.configurable_menu.links.validate_menu_url],
            verbose_name='URL')),
        migrations.AddField(model_name='bannerimage', name='text_color', field=colorfield.fields.ColorField(
            default='#222222', image_field=None, max_length=25, samples=None, verbose_name='Text colour')),
        migrations.AddField(model_name='bannerimage', name='position',
                            field=models.PositiveIntegerField(default=0, verbose_name='Position')),
        migrations.AddField(model_name='bannerimage', name='is_visible',
                            field=models.BooleanField(default=True, verbose_name='Visible')),
        migrations.AddField(model_name='bannerimage', name='starts_at',
                            field=models.DateTimeField(blank=True, null=True, verbose_name='Show from')),
        migrations.AddField(model_name='bannerimage', name='ends_at',
                            field=models.DateTimeField(blank=True, null=True, verbose_name='Show until')),
        migrations.AlterModelOptions(name='bannerimage', options={'ordering': ['position', 'id']}),
    ]
