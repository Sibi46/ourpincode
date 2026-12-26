from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('relay_quiz', '0002_question_image_question_image_alt')]
    operations = [
        migrations.AddField(model_name='challenge', name='cover_image', field=models.ImageField(blank=True, upload_to='relay_covers/%Y/%m/')),
        migrations.AddField(model_name='challenge', name='shop_name', field=models.CharField(blank=True, max_length=180)),
        migrations.AddField(model_name='challenge', name='owner_name', field=models.CharField(blank=True, max_length=150)),
        migrations.AddField(model_name='challenge', name='shop_details', field=models.TextField(blank=True, max_length=1500)),
        migrations.AddField(model_name='challenge', name='start_date', field=models.DateField(blank=True, null=True)),
        migrations.AddField(model_name='challenge', name='end_date', field=models.DateField(blank=True, null=True)),
    ]
